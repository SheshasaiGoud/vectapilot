"""M9 PR 2 against Postgres: the writer's rows under RLS, its own engine, its stored drops and its
transaction-local bound (O2, O3, D4 (a), zara Z1, Z6, noah F2). Integration only (`make up`,
migrations at head).

As tests/test_rls.py: the owner (VECTAPILOT_MIGRATION_DATABASE_URL) is the bootstrap superuser; it
registers two fictional businesses per test and removes them afterwards. The writer writes as the
app role, on its own one-connection engine (`open_trace_store`), exactly as the app's lifespan
builds it. The catalog-wide canary checks (every table, every key, the purge's clauses red without
them) are tests/canary/test_leakage.py's.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator
from dataclasses import replace
from decimal import Decimal
from typing import Final
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, QueuePool

from tests.conftest import integration
from tests.trace.records import embedding_call, entry, finished, kb_records, llm_call
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import Database, business_transaction, create_api_engine
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.handoffs.store import NewHandoff, Origin, store_handoff
from vectapilot_api.intents.policy import Priority
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.rows import TraceRows, catalog_prices
from vectapilot_api.trace.types import RecordKind, Traced, TraceDrop
from vectapilot_api.trace.writer import (
    INSERT_SPANS,
    STATEMENT_TIMEOUT,
    PostgresTraceStore,
    TraceWriter,
    open_trace_store,
)

pytestmark = [integration, pytest.mark.anyio]

PRICES: Final = catalog_prices(load_embedding_catalog())
SESSION_AS_OWNER: Final = text(
    "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, expires_at)"
    " VALUES (:b, 'customer', :sha256, 'web', 'en', now() + interval '1 hour') RETURNING id"
)
UPROOT: Final = (
    "DELETE FROM trace_spans WHERE business_id = :b",
    "DELETE FROM trace_drops WHERE business_id = :b",
    "DELETE FROM embedding_calls WHERE business_id = :b",
    "DELETE FROM llm_calls WHERE business_id = :b",
    "DELETE FROM handoffs WHERE business_id = :b",
    "DELETE FROM sessions WHERE business_id = :b",
    "DELETE FROM businesses WHERE business_id = :b",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def businesses(owner: AsyncEngine) -> AsyncIterator[tuple[str, str]]:
    made = [f"trace-{letter}-{secrets.token_hex(4)}" for letter in "ab"]
    for business in made:
        async with business_transaction(owner, business) as connection:
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
    try:
        yield made[0], made[1]
    finally:
        for business in made:
            async with business_transaction(owner, business) as connection:
                for statement in UPROOT:
                    await connection.execute(text(statement), {"b": business})


async def new_session(owner: AsyncEngine, business: str) -> UUID:
    async with business_transaction(owner, business) as connection:
        made = await connection.scalar(
            SESSION_AS_OWNER, {"b": business, "sha256": secrets.token_hex(32)}
        )
    assert isinstance(made, UUID)
    return made


def trace_of(business: str, session: UUID | None = None) -> Traced:
    """A widget turn of `business`: its root, a turn span, an LLM call and an embedding call."""
    made = finished(
        entry(RecordKind.LLM_CALL, llm_call(business), seq=2),
        entry(RecordKind.EMBEDDING_CALL, embedding_call(business), seq=3),
        business=business,
        session=None,
    )
    return replace(made, session_id=session)


def writer() -> tuple[TraceWriter, TraceCounts]:
    counts = TraceCounts()
    made = TraceWriter(
        counts=counts,
        prices=PRICES,
        queue_size=10,
        flush_rows=1_000,
        flush_seconds=30.0,
        write_timeout_s=5.0,
        business_level=True,
    )
    return made, counts


SPANS: Final = text("SELECT business_id, name, session_id FROM trace_spans ORDER BY seq")
COSTS: Final = text(
    "SELECT business_id, cost_usd FROM llm_calls UNION ALL"
    " SELECT business_id, cost_usd FROM embedding_calls ORDER BY 2"
)


async def test_the_writer_stores_each_business_under_rls_and_a_reads_only_its_own(
    owner: AsyncEngine, businesses: tuple[str, str]
) -> None:
    a, b = businesses
    session = await new_session(owner, a)
    store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
    traces, counts = writer()
    await traces.start(store)
    traces(trace_of(a, session))
    traces(trace_of(b))
    traces(kb_records(a, n=1))
    await traces.flush()
    await traces.stop()
    await store.aclose()

    app = create_api_engine(app_url())
    try:
        async with business_transaction(app, a) as connection:
            spans = (await connection.execute(SPANS)).all()
            costs = (await connection.execute(COSTS)).all()
            kb = await connection.scalar(
                text("SELECT count(*) FROM embedding_calls WHERE trace_id IS NULL")
            )
    finally:
        await app.dispose()

    assert counts.dropped() == {}
    assert {row.business_id for row in (*spans, *costs)} == {a}  # never b's
    assert [row.name for row in spans] == ["http.request", "turn", "llm_call", "embedding_call"]
    assert spans[0].session_id == session and {row.session_id for row in spans[1:]} == {None}
    # The LLM call's own cost; both embedding calls priced at write time (120,000 tokens at
    # voyage-4's $0.06 per million), the KB one without a trace.
    assert sorted(row.cost_usd for row in costs) == [
        Decimal("0.0042"),
        Decimal("0.0072"),
        Decimal("0.0072"),
    ]
    assert kb == 1


async def test_a_write_for_another_business_than_its_transaction_is_refused_whole(
    businesses: tuple[str, str],
) -> None:
    a, b = businesses
    engine = create_api_engine(app_url(), pool_size=1, max_overflow=0)
    store = PostgresTraceStore(Database(engine), statement_timeout_ms=2_000)
    rows = TraceRows(a, spans=tuple(_rows_of(b).spans))  # b's rows inside a's transaction
    try:
        with pytest.raises(Exception, match="row-level security"):
            await store.write(rows)
    finally:
        await engine.dispose()


def _rows_of(business: str) -> TraceRows:
    from vectapilot_api.trace.rows import DEFAULT_RETENTION, trace_rows

    return trace_rows(trace_of(business), retention=DEFAULT_RETENTION, prices=PRICES)


async def test_with_the_writers_one_connection_hung_an_urgent_hand_off_is_still_stored(
    owner: AsyncEngine, businesses: tuple[str, str]
) -> None:
    # zara Z1, sofia 11; zara 3 (review of PR 2): the production factory's engine
    # (`open_trace_store`, one connection) hung in the middle of a real write: its spans inserted,
    # the root on the very session the hand-off names, so the transaction holds the foreign-key
    # locks on that session and its business; then it sleeps. Its queue fills behind it, and the
    # app's own engine still stores an urgent hand-off for that session within the store's bound.
    a, _ = businesses
    session = await new_session(owner, a)
    base = open_trace_store(app_url(), statement_timeout_s=60.0, environment="test")
    assert base._engine is not None
    hung = asyncio.Event()
    writes: list[str] = []

    class SleepingStore(PostgresTraceStore):
        async def write(self, rows: TraceRows) -> None:
            writes.append(rows.business_id)
            if len(writes) > 1:  # the final flush at the stop: written at once
                return
            async with self._database.business_transaction(rows.business_id) as connection:
                await connection.execute(STATEMENT_TIMEOUT, {"ms": 60_000})
                await connection.execute(INSERT_SPANS, list(rows.spans))  # the session's locks
                hung.set()
                await connection.execute(text("SELECT pg_sleep(30)"))  # and holds them

    store = SleepingStore(base._database, statement_timeout_ms=60_000, engine=base._engine)
    counts = TraceCounts()
    traces = TraceWriter(
        counts=counts,
        prices=PRICES,
        queue_size=1,
        flush_rows=1,
        flush_seconds=0.01,
        write_timeout_s=10.0,
        business_level=True,
    )
    await traces.start(store)
    traces(trace_of(a, session))
    await asyncio.wait_for(hung.wait(), 5)
    traces(trace_of(a))  # queued behind the hung write
    traces(trace_of(a))  # the queue is full: dropped and counted
    pool = base._engine.pool
    assert isinstance(pool, QueuePool) and pool.checkedout() == 1

    app_engine = create_api_engine(app_url())
    handoff = NewHandoff(
        business_id=a,
        session_id=session,
        trace_id="b" * 32,
        origin=Origin.TURN,
        reason=HandoffReason.SAFETY,
        priority=Priority.URGENT,
        intent=None,
        ui_language="en",
        guidance_shown=("Call the clinic now.",),
        message_masked=None,
        retention_days=30,
    )
    try:
        async with asyncio.timeout(Settings().handoff_store_timeout_seconds):
            async with Database(app_engine).business_transaction(a) as connection:
                stored = await store_handoff(connection, handoff)
    finally:
        await app_engine.dispose()
        await traces.stop()
        await store.aclose()

    assert stored.priority is Priority.URGENT
    # The hung write was cancelled by the stop and counted; the queued trace was flushed, with
    # the business's drops beside it.
    assert counts.dropped() == {TraceDrop.QUEUE_FULL: 1, TraceDrop.WRITER_NOT_RUNNING: 1}
    assert writes == [a, a]


async def test_the_writers_statement_timeout_ends_with_its_transaction(
    businesses: tuple[str, str],
) -> None:
    # Mutation W7 (review of PR 2): the bound is set for the write's own transaction (`true`), so
    # the one pooled connection goes back to the role's own value, never keeps the writer's.
    a, _ = businesses
    store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
    assert store._engine is not None
    show = text("SHOW statement_timeout")
    try:
        async with store._engine.connect() as connection:
            before = await connection.scalar(show)
        async with store._database.business_transaction(a) as connection:
            await connection.execute(STATEMENT_TIMEOUT, {"ms": 2_000})
            inside = await connection.scalar(show)
        await store.write(TraceRows(a))  # sets the bound, inserts nothing
        async with store._engine.connect() as connection:  # pool_size=1: the same connection
            after = await connection.scalar(show)
    finally:
        await store.aclose()

    assert inside == "2s"
    assert after == before


async def test_a_businesss_drops_are_stored_for_it_and_read_by_it_alone(
    businesses: tuple[str, str],
) -> None:
    # noah F2 (c): what a business lost reaches Postgres, under RLS, for that business only.
    a, b = businesses
    store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
    traces, counts = writer()
    traces(trace_of(a))  # before the start: lost, and kept for a
    await traces.start(store)
    await traces.stop()  # writes a's drops alone
    await store.aclose()

    app = create_api_engine(app_url())
    seen: dict[str, list[tuple[object, ...]]] = {}
    try:
        for business in (a, b):
            async with business_transaction(app, business) as connection:
                rows = await connection.execute(
                    text("SELECT business_id, reason, count FROM trace_drops")
                )
                seen[business] = [tuple(row) for row in rows]
    finally:
        await app.dispose()

    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 1}
    assert seen == {a: [(a, "writer_not_running", 1)], b: []}
