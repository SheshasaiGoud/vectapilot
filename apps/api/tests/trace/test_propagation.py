"""M9 PR 1, rule 7: how the request's buffer reaches the code inside a request, checked.

FastAPI runs a sync dependency in a worker thread with a *copied* context, and `asyncio.gather` and
`create_task` copy the context too. So the middleware sets the `ContextVar` once and everything
else appends to the one shared buffer: a sync dependency, an async one, children under `gather`
and an awaited task all reach the trace; a task that outlives its request is dropped and counted.
The first test shows why: a `ContextVar.set` in a sync dependency is never seen by the endpoint.
"""

import asyncio
import uuid
from contextvars import ContextVar
from typing import Annotated, Any, Final

from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient

from tests.trace.sinks import MemorySink
from vectapilot_api.trace.context import (
    TraceCounts,
    bind_business,
    bind_customer_session,
    span,
)
from vectapilot_api.trace.context import _append_record as append_record
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.types import RecordKind, SpanName, TraceDrop

TRACE: Final = "4bf92f3577b34da6a3ce929d0e0e4736"
SESSION: Final = uuid.UUID("0f0e0d0c-0b0a-4908-8706-050403020100")
PROBE: Final[ContextVar[str]] = ContextVar("probe", default="unset")


def sync_business() -> None:
    PROBE.set("set in a worker thread")
    bind_business("clinic-a")


async def async_session() -> None:
    bind_customer_session("clinic-a", SESSION)


def build() -> tuple[FastAPI, MemorySink, TraceCounts, dict[str, Any]]:
    sink, counts = MemorySink(), TraceCounts()
    held: dict[str, Any] = {}
    app = FastAPI()

    @app.post("/sync")
    async def from_sync(
        _: Annotated[None, Depends(sync_business)], response: Response
    ) -> dict[str, str]:
        response.headers["X-Trace-Id"] = TRACE
        return {"probe": PROBE.get()}

    @app.post("/async")
    async def from_async(_: Annotated[None, Depends(async_session)], response: Response) -> None:
        response.headers["X-Trace-Id"] = TRACE

    @app.post("/gather")
    async def from_gather(_: Annotated[None, Depends(async_session)], response: Response) -> None:
        async def child() -> None:
            async with span(SpanName.ROUTER):
                await asyncio.sleep(0)

        async with span(SpanName.TURN):
            await asyncio.gather(child(), child())
            await asyncio.create_task(child())
        response.headers["X-Trace-Id"] = TRACE

    @app.post("/late")
    async def late(_: Annotated[None, Depends(async_session)], response: Response) -> None:
        gate = asyncio.Event()

        async def outlives() -> None:
            await gate.wait()
            append_record(RecordKind.GUARD, {"business_id": "clinic-a", "trace_id": TRACE})

        held["task"] = asyncio.create_task(outlives())
        held["gate"] = gate
        response.headers["X-Trace-Id"] = TRACE

    app.add_middleware(TraceRoot, sink=sink, counts=counts, cap=256)
    return app, sink, counts, held


def test_a_context_variable_set_in_a_sync_dependency_is_never_seen_but_the_buffer_is() -> None:
    app, sink, counts, _ = build()

    with TestClient(app) as client:
        response = client.post("/sync")

    assert response.json() == {"probe": "unset"}  # the worker thread's copy, not the request's
    [trace] = sink.traces
    assert (trace.business_id, trace.session_id) == ("clinic-a", None)
    assert counts.dropped() == {}


def test_an_async_dependency_names_the_session() -> None:
    app, sink, _, _ = build()

    with TestClient(app) as client:
        client.post("/async")

    [trace] = sink.traces
    assert (trace.business_id, trace.session_id) == ("clinic-a", SESSION)


def test_children_under_gather_and_an_awaited_task_reach_the_trace_under_their_parent() -> None:
    app, sink, _, _ = build()

    with TestClient(app) as client:
        client.post("/gather")

    [trace] = sink.traces
    root, *children, turn = trace.spans
    assert turn.name is SpanName.TURN and turn.parent_span_id == root.span_id
    assert [c.name for c in children] == [SpanName.ROUTER] * 3
    assert {c.parent_span_id for c in children} == {turn.span_id}


def test_a_task_that_outlives_its_request_is_dropped_and_counted() -> None:
    app, sink, counts, held = build()

    with TestClient(app) as client:
        client.post("/late")

        async def release() -> None:
            held["gate"].set()
            await held["task"]

        client.portal.call(release)  # type: ignore[union-attr]

    [trace] = sink.traces
    assert trace.records == ()
    assert counts.dropped() == {TraceDrop.LATE_APPEND: 1}
