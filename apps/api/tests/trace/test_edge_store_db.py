"""M9 PR 3 against Postgres: the edge spans of real widget turns, written by the real writer as the
app role under RLS, pass migration 0012's own CHECKs (names, `attrs` keys and value shapes) and read
back as the same tree. Integration only (`make up`, migrations at head).

The turns are made in process exactly as tests/trace/test_edge_app.py makes them (the fixture app,
the stand-in router and loop, an empty search, the pending-action store in memory: none is a
hand-write), then moved to a fresh business and session of this test (the spans carry neither;
the trace does), and written through `open_trace_store`, as the app's lifespan builds it. 0012 is
merged and frozen: a refusal here means PR 3 needs a new migration, never an edit of 0012.
"""

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Final
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import integration
from tests.trace.sinks import use_memory_sink
from tests.trace.test_edge_app import ON, PROPOSE, QUESTION, REPLY, routed_world
from tests.trace.test_store_db import anyio_backend, app_url, businesses, new_session, owner, writer
from tests.widget.guarded import RAT_POISON, RecordingHandoffStore, serve_guarded
from vectapilot_api.db import business_transaction, create_api_engine
from vectapilot_api.trace.types import FinishedTrace
from vectapilot_api.trace.writer import open_trace_store

pytestmark = [integration, pytest.mark.anyio]

__all__ = ["anyio_backend", "businesses", "owner"]  # test_store_db's fixtures

EDGE_ROWS: Final = text(
    "SELECT span_id, parent_span_id, name, seq, session_id, start_offset_ms, duration_ms,"
    " approximate, status, attrs FROM trace_spans WHERE trace_id = :t ORDER BY seq"
)


@pytest.fixture(scope="module")
def turns(tmp_path_factory: pytest.TempPathFactory) -> Iterator[list[FinishedTrace]]:
    """One widget turn per kind (a red-flag hand-off, an answer, a reply, a proposal) and a widget
    confirm, as the fixture app traced them."""
    from tests.actions.test_confirm_route import EXECUTED, StandIn
    from tests.widget.guarded import BEARER
    from vectapilot_api.actions.router import get_confirm_service

    with pytest.MonkeyPatch.context() as patch:
        sink = use_memory_sink(patch)
        world = routed_world(patch, tmp_path_factory.mktemp("router"))
        for message in (RAT_POISON, QUESTION, REPLY, PROPOSE):
            with serve_guarded(**world, **ON) as served_app:
                served_app.use_store(RecordingHandoffStore())
                served_app.script()
                assert served_app.send(message).status_code == 200
        with serve_guarded(**world, **ON) as served_app:
            served_app.app.dependency_overrides[get_confirm_service] = lambda: StandIn(EXECUTED)
            served_app.script()
            confirmed = served_app.client.post(
                f"/v1/widget/actions/{EXECUTED.action_id}/confirm",
                json={"confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
                headers=BEARER,
            )
            assert confirmed.status_code == 200
        yield list(sink.traces)


def moved(trace: FinishedTrace, business: str, session: UUID) -> FinishedTrace:
    """`trace` for this test's business and session; its records name the business too."""
    records = tuple(
        replace(record, fields=dict(record.fields) | {"business_id": business})
        for record in trace.records
    )
    return replace(trace, business_id=business, session_id=session, records=records)


async def test_every_edge_span_of_a_widget_turn_is_stored_as_0012_accepts_it(
    owner: AsyncEngine, businesses: tuple[str, str], turns: list[FinishedTrace]
) -> None:
    a, b = businesses
    session = await new_session(owner, a)
    traces = [moved(trace, a, session) for trace in turns]
    assert len(traces) == 5
    store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
    traced, counts = writer()
    await traced.start(store)
    for trace in traces:
        traced(trace)
    await traced.flush()
    await traced.stop()
    await store.aclose()

    app = create_api_engine(app_url())
    try:
        stored = {}
        async with business_transaction(app, a) as connection:
            for trace in traces:
                stored[trace.trace_id] = (
                    await connection.execute(EDGE_ROWS, {"t": trace.trace_id})
                ).all()
        async with business_transaction(app, b) as connection:
            seen_by_b = await connection.scalar(
                text("SELECT count(*) FROM trace_spans WHERE trace_id = ANY(:t)"),
                {"t": [trace.trace_id for trace in traces]},
            )
    finally:
        await app.dispose()

    assert counts.dropped() == {}  # no batch refused by a CHECK, none dropped
    assert seen_by_b == 0  # RLS: b sees none of a's spans
    for trace in traces:
        rows = stored[trace.trace_id]
        names = {row.name for row in rows}
        edges = {span.name.value for span in trace.spans}
        assert edges <= names, (edges, names)  # every edge span became a row
        [root] = [row for row in rows if row.parent_span_id is None]
        assert root.session_id == session
        assert {row.session_id for row in rows if row is not root} == {None}
        by_id = {span.span_id: span for span in trace.spans}
        assert by_id.keys() <= {row.span_id for row in rows}  # each span its own row
        for row in rows:
            if row.span_id in by_id:  # an edge span (record spans get their own ids)
                span = by_id[row.span_id]
                assert (row.name, row.status) == (span.name.value, span.status.value)
                # noah F4 (review of PR 3): what PR 4 orders and links by, at column precision
                # (`double precision` holds a Python float exactly), and measured, not derived.
                assert (row.parent_span_id, row.seq) == (span.parent_span_id, span.seq)
                assert (row.start_offset_ms, row.duration_ms) == (
                    span.start_offset_ms,
                    span.duration_ms,
                )
                assert row.approximate is False
                attrs = row.attrs if isinstance(row.attrs, dict) else json.loads(row.attrs)
                assert attrs == json.loads(json.dumps(dict(span.attrs)))


def test_the_fixture_turns_cover_every_edge_span_name(turns: list[FinishedTrace]) -> None:
    names = {span.name.value for trace in turns for span in trace.spans}
    assert {
        "http.request",
        "session.lookup",
        "turn",
        "router",
        "answer",
        "loop",
        "proposal.store",
        "turn.store",
        "confirm",
    } <= names
