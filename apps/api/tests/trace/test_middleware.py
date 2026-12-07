"""M9 PR 1: `TraceRoot`, driven directly over ASGI (O3, O7, O8; leo 4, leo 10, zara Z7, Z9).

The server side is a recorder: every message the app sends must reach it as the very same object,
in order, and `receive` must never be called by the middleware. What the sink gets, and what is
counted instead, is checked case by case.
"""

import asyncio
import uuid
from collections.abc import Callable
from types import TracebackType
from typing import Any, Final

import pytest
from starlette.types import Message, Receive, Scope, Send

from tests.trace.clocks import T0, StepClock
from tests.trace.sinks import MemorySink
from vectapilot_api.trace import context, middleware
from vectapilot_api.trace.context import (
    TraceCounts,
    bind_business,
    bind_customer_session,
    current_buffer,
    span,
)
from vectapilot_api.trace.context import _append_record as append_record
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.types import (
    RecordKind,
    SpanName,
    SpanStatus,
    TraceDrop,
    TraceSink,
    Untraced,
)

pytestmark = pytest.mark.anyio

TRACE: Final = "4bf92f3577b34da6a3ce929d0e0e4736"
OTHER_TRACE: Final = "0af7651916cd43dd8448eb211c80319c"
ROUTE: Final = "/v1/widget/messages"
SESSION: Final = uuid.UUID("0f0e0d0c-0b0a-4908-8706-050403020100")
TEXT: Final = "call me on +91 00000 20777 zq9tracecanary"


class Named:
    def __init__(self, path: str) -> None:
        self.path = path


def http_scope(
    path: str = ROUTE,
    method: str = "POST",
    route: str | None = ROUTE,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Scope:
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": TEXT.encode(),
        "headers": [(b"user-agent", TEXT.encode()), (b"cookie", TEXT.encode()), *(headers or [])],
    }
    if route is not None:
        scope["route"] = Named(route)
    return scope


def start(
    status: Any = 200, trace: bytes | None = TRACE.encode(), extra: list[Any] | None = None
) -> Message:
    headers: list[Any] = [(b"content-type", b"application/json"), (b"set-cookie", TEXT.encode())]
    headers += extra or []
    if trace is not None:
        headers.append((b"x-trace-id", trace))
    return {"type": "http.response.start", "status": status, "headers": headers}


def body(more: bool = False) -> Message:
    return {"type": "http.response.body", "body": TEXT.encode(), "more_body": more}


class Server:
    """What the server sees: every message, and a `receive` the middleware must never call."""

    def __init__(self, inbound: list[Message] | None = None) -> None:
        self.sent: list[Message] = []
        self.inbound = list(inbound or [])
        self.received = 0

    async def send(self, message: Message) -> None:
        self.sent.append(message)

    async def receive(self) -> Message:
        self.received += 1
        return self.inbound.pop(0)


App = Callable[[Scope, Receive, Send], Any]


def sending(
    *messages: Message,
    before: Callable[[], None] | None = None,
    clock: StepClock | None = None,
    error: BaseException | None = None,
    reads: int = 0,
) -> App:
    """An app that optionally runs `before`, reads `reads` messages, sends `messages` (the clock
    moving 5 ms before each) and optionally raises `error`."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if before is not None:
            before()
        for _ in range(reads):
            await receive()
        for message in messages:
            if clock is not None:
                clock.advance(0.005)
            await send(message)
        if error is not None:
            raise error

    return app


async def serve(
    app: App,
    scope: Scope | None = None,
    *,
    sink: TraceSink | None = None,
    clock: StepClock | None = None,
    server: Server | None = None,
) -> tuple[Server, MemorySink, TraceCounts]:
    memory = MemorySink()
    counts = TraceCounts()
    server = server or Server()
    root = TraceRoot(app, sink=sink or memory, counts=counts, cap=256, clock=clock or StepClock())
    await root(scope or http_scope(), server.receive, server.send)
    return server, memory, counts


def customer() -> None:
    bind_customer_session("clinic-a", SESSION)


# ── The response is untouched; the root is complete ──────────────────────────────────────────


async def test_every_message_reaches_the_server_unchanged_and_receive_is_never_called() -> None:
    clock = StepClock()
    messages = (start(), body(more=True), body())
    server, sink, counts = await serve(
        sending(*messages, before=customer, clock=clock), clock=clock
    )

    assert len(server.sent) == 3
    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    assert server.received == 0
    [trace] = sink.traces
    assert (trace.business_id, trace.trace_id, trace.session_id) == ("clinic-a", TRACE, SESSION)
    root = trace.root
    assert (root.name, root.parent_span_id, root.status) == (
        SpanName.HTTP_REQUEST,
        None,
        SpanStatus.OK,
    )
    assert root.span_id == trace.spans[0].span_id and len(trace.spans) == 1
    assert (root.started_at, root.start_offset_ms, root.duration_ms) == (T0, 0.0, 15.0)
    assert root.attrs == {"route": ROUTE, "method": "POST", "http_status": 200}
    assert counts.dropped() == {} and counts.untraced_counts() == {}


async def test_the_root_ends_at_the_last_byte_not_when_the_app_returns() -> None:
    # Mutation probe R06 (noah): work after the last byte (a background task, a dependency's
    # teardown) is not the request's server-side time.
    clock = StepClock()
    inner = sending(start(), body(), before=customer, clock=clock)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await inner(scope, receive, send)
        clock.advance(1.0)

    _, sink, _ = await serve(app, clock=clock)

    [trace] = sink.traces
    assert trace.root.duration_ms == 10.0


async def test_a_file_response_ends_at_pathsend_not_when_the_app_returns() -> None:
    clock = StepClock()
    pathsend: Message = {"type": "http.response.pathsend", "path": "/srv/ui/staff.html"}
    inner = sending(start(), pathsend, before=customer, clock=clock)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await inner(scope, receive, send)
        clock.advance(1.0)

    _, sink, _ = await serve(app, http_scope("/staff/", "GET", "/staff/"), clock=clock)

    [trace] = sink.traces
    assert trace.root.duration_ms == 10.0


async def test_a_file_response_ends_at_pathsend() -> None:
    clock = StepClock()
    pathsend: Message = {"type": "http.response.pathsend", "path": "/srv/ui/staff.html"}
    app = sending(start(), pathsend, before=customer, clock=clock)

    server, sink, _ = await serve(app, http_scope("/staff/", "GET", "/staff/"), clock=clock)

    assert server.sent[1] is pathsend
    [trace] = sink.traces
    assert trace.root.duration_ms == 10.0
    assert trace.root.attrs == {"route": "/staff/", "method": "GET", "http_status": 200}
    assert "/srv/ui" not in repr(trace)


async def test_a_request_body_read_by_the_app_passes_through_and_only_its_type_is_read() -> None:
    inbound: list[Message] = [{"type": "http.request", "body": TEXT.encode(), "more_body": False}]
    server = Server(inbound)

    _, sink, _ = await serve(sending(start(), body(), before=customer, reads=1), server=server)

    assert server.received == 1
    [trace] = sink.traces
    assert TEXT not in repr(trace)


async def test_nothing_of_the_request_or_response_but_ids_and_codes_is_kept() -> None:
    _, sink, _ = await serve(sending(start(), body(), before=customer))

    [trace] = sink.traces
    assert TEXT not in repr(trace)
    assert "zq9tracecanary" not in repr(trace)


# ── The trace id (O7) ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"x-trace-id", b"0" * 32)],
        [(b"x-trace-id", TRACE.upper().encode())],
        [(b"x-trace-id", TRACE[:-1].encode())],
        [(b"x-trace-id", TEXT.encode())],
        [(b"x-trace-id", "é".encode() * 16)],
        [(b"x-trace-id", TRACE.encode()), (b"x-trace-id", TRACE.encode())],
        [(b"X-Trace-Id", TRACE.encode()), (b"x-trace-id", OTHER_TRACE.encode())],
        [(b"x-trace-id", TRACE)],  # a str, not bytes
    ],
    ids=[
        "missing",
        "all zeros",
        "upper case",
        "short",
        "text",
        "not ascii",
        "twice",
        "two values",
        "not bytes",
    ],
)
async def test_without_one_valid_trace_id_nothing_is_stored_and_the_route_is_counted(
    headers: list[Any],
) -> None:
    app = sending(start(trace=None, extra=headers), body(), before=customer)

    _, sink, counts = await serve(app)

    assert sink.traces == []
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}
    assert counts.dropped() == {}


INBOUND: Final = [
    (b"traceparent", f"00-{OTHER_TRACE}-00f067aa0ba902b7-01".encode()),
    (b"x-trace-id", OTHER_TRACE.encode()),
]
"""A W3C `traceparent` and an `X-Trace-Id` on the request: never read (O7, zara, review of PR 1)."""


async def test_an_inbound_trace_id_is_never_used_when_the_response_sets_none() -> None:
    scope = http_scope(headers=INBOUND)

    _, sink, counts = await serve(sending(start(trace=None), body(), before=customer), scope)

    assert sink.traces == []
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}


async def test_the_stored_trace_id_is_the_responses_never_the_requests() -> None:
    scope = http_scope(headers=INBOUND)

    _, sink, _ = await serve(sending(start(), body(), before=customer), scope)

    [trace] = sink.traces
    assert trace.trace_id == TRACE
    assert OTHER_TRACE not in repr(trace)


async def test_an_unmatched_request_is_labelled_unmatched_never_by_its_path() -> None:
    scope = http_scope(f"/v1/{TEXT}", "GET", route=None)

    _, sink, counts = await serve(sending(start(404, trace=None), body()), scope)

    assert sink.traces == []
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, "unmatched"): 1}


async def test_headers_that_are_not_a_list_give_no_trace_id() -> None:
    message = start()
    message["headers"] = iter(message["headers"])

    _, sink, counts = await serve(sending(message, body(), before=customer))

    assert sink.traces == []
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}


# ── Statuses ─────────────────────────────────────────────────────────────────────────────────


async def test_an_app_exception_re_raises_unchanged_and_the_root_records_its_class() -> None:
    error = RuntimeError(TEXT)
    app = sending(start(), body(more=True), before=customer, error=error)
    sink = MemorySink()

    with pytest.raises(RuntimeError) as raised:
        await serve(app, sink=sink)

    assert raised.value is error
    [trace] = sink.traces
    assert trace.root.status is SpanStatus.ERROR
    assert trace.root.attrs["error_type"] == "RuntimeError"
    assert TEXT not in repr(trace)


async def test_an_exception_before_the_response_stores_nothing_and_is_counted_apart() -> None:
    # noah, review of PR 1: a crashed request is not counted as a refusal (a 401, 404 or 422).
    error = ValueError(TEXT)
    counts = TraceCounts()
    root = TraceRoot(sending(error=error), sink=MemorySink(), counts=counts, cap=256)

    with pytest.raises(ValueError) as raised:
        await root(http_scope(), Server().receive, Server().send)

    assert raised.value is error
    assert counts.untraced_counts() == {(Untraced.APP_ERROR, ROUTE): 1}


async def test_an_exception_after_the_response_started_without_a_trace_id_is_no_trace_id() -> None:
    app = sending(start(trace=None), before=customer, error=ValueError(TEXT))
    counts = TraceCounts()
    root = TraceRoot(app, sink=MemorySink(), counts=counts, cap=256)
    server = Server()

    with pytest.raises(ValueError):
        await root(http_scope(), server.receive, server.send)

    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TimeoutError(), SpanStatus.TIMEOUT),
        (KeyboardInterrupt(), SpanStatus.ERROR),
    ],
    ids=["timeout", "base exception"],
)
async def test_the_root_maps_an_exception_as_a_child_span_does(
    error: BaseException, status: SpanStatus
) -> None:
    # noah, review of PR 1: one mapping (`context.exception_status`, no refused types).
    sink = MemorySink()
    app = sending(start(), body(more=True), before=customer, error=error)

    with pytest.raises(type(error)):
        await serve(app, sink=sink)

    [trace] = sink.traces
    assert trace.root.status is status
    assert trace.root.attrs["error_type"] == type(error).__name__


async def test_the_middleware_keeps_no_exception_object(monkeypatch: pytest.MonkeyPatch) -> None:
    # zara, review of PR 1: a kept exception holds its traceback's frames (and their locals).
    held: list[dict[str, object]] = []
    finish = middleware._Request.finish

    def spy(self: Any, scope: Scope) -> None:
        held.append(dict(vars(self)))
        finish(self, scope)

    monkeypatch.setattr(middleware._Request, "finish", spy)
    app = sending(start(), body(more=True), before=customer, error=RuntimeError(TEXT))

    with pytest.raises(RuntimeError):
        await serve(app)

    [state] = held
    assert state["error_type"] == "RuntimeError"
    assert not [v for v in state.values() if isinstance(v, BaseException | TracebackType)]


async def test_a_cancel_is_re_raised_and_recorded_cancelled() -> None:
    sink = MemorySink()
    app = sending(start(), before=customer, error=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await serve(app, sink=sink)

    [trace] = sink.traces
    assert trace.root.status is SpanStatus.CANCELLED


@pytest.mark.parametrize(
    ("inbound", "status"),
    [([{"type": "http.disconnect"}], SpanStatus.CANCELLED), ([], SpanStatus.ERROR)],
    ids=["client went away", "app returned early"],
)
async def test_a_response_that_never_finished_is_not_ok(
    inbound: list[Message], status: SpanStatus
) -> None:
    app = sending(start(), body(more=True), before=customer, reads=len(inbound))

    _, sink, _ = await serve(app, server=Server(inbound))

    [trace] = sink.traces
    assert trace.root.status is status


async def test_a_status_that_is_not_an_int_is_left_out() -> None:
    _, sink, _ = await serve(sending(start(status="200"), body(), before=customer))

    [trace] = sink.traces
    assert "http_status" not in trace.root.attrs


async def test_an_unknown_method_is_dropped_from_the_root_and_counted() -> None:
    scope = http_scope(method="BREW")

    _, sink, counts = await serve(sending(start(), body(), before=customer), scope)

    [trace] = sink.traces
    assert "method" not in trace.root.attrs
    assert counts.dropped() == {TraceDrop.ATTR_REJECTED: 1}


# ── Probes and other scopes ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "scope",
    [
        http_scope("/healthz", "GET", "/healthz"),
        http_scope("/readyz", "GET", "/readyz"),
        {"type": "lifespan"},
        {"type": "websocket", "path": ROUTE},
    ],
    ids=["healthz", "readyz", "lifespan", "websocket"],
)
async def test_probes_and_other_scopes_pass_straight_through(scope: Scope) -> None:
    seen: list[object] = []
    messages = (start(), body())

    def look() -> None:
        seen.append(current_buffer())

    server, sink, counts = await serve(sending(*messages, before=look), scope)

    assert seen == [None]
    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    assert sink.traces == []
    assert counts.dropped() == {} and counts.untraced_counts() == {}


# ── The business (zara Z7) ───────────────────────────────────────────────────────────────────


def then(*steps: Callable[[], None]) -> Callable[[], None]:
    def run() -> None:
        for step in steps:
            step()

    return run


def records(*pairs: tuple[str | None, str | None]) -> Callable[[], None]:
    def emit() -> None:
        for business, trace in pairs:
            append_record(RecordKind.GUARD, {"business_id": business, "trace_id": trace})

    return emit


async def test_without_a_session_the_records_name_the_business_when_they_all_agree() -> None:
    app = sending(start(), body(), before=records(("clinic-a", TRACE), ("clinic-a", TRACE)))

    _, sink, _ = await serve(app)

    [trace] = sink.traces
    assert (trace.business_id, trace.session_id, len(trace.records)) == ("clinic-a", None, 2)


async def test_without_a_session_or_a_record_nothing_is_stored_and_the_route_is_counted() -> None:
    _, sink, counts = await serve(sending(start(), body()))

    assert sink.traces == []
    assert counts.untraced_counts() == {(Untraced.NO_BUSINESS, ROUTE): 1}


@pytest.mark.parametrize(
    ("before", "code"),
    [
        (records(("clinic-a", TRACE), ("vet-b", TRACE)), TraceDrop.BUSINESS_MISMATCH),
        (records(("clinic-a", TRACE), (None, TRACE)), TraceDrop.BUSINESS_MISMATCH),
        (records(("Not A Business", TRACE)), TraceDrop.BUSINESS_MISMATCH),
        (records(("clinic-a", TRACE), ("clinic-a", OTHER_TRACE)), TraceDrop.TRACE_MISMATCH),
        (records(("clinic-a", None)), TraceDrop.TRACE_MISMATCH),
        (then(customer, records(("vet-b", TRACE))), TraceDrop.BUSINESS_MISMATCH),
        (then(customer, lambda: bind_business("vet-b")), TraceDrop.BUSINESS_MISMATCH),
    ],
    ids=[
        "two businesses",
        "a record without one",
        "malformed",
        "another trace id",
        "no trace id",
        "session and record differ",
        "session and staff binding differ",
    ],
)
async def test_a_request_that_names_two_businesses_or_another_trace_is_dropped_whole(
    before: Callable[[], None], code: TraceDrop
) -> None:
    _, sink, counts = await serve(sending(start(), body(), before=before))

    assert sink.traces == []
    assert counts.dropped() == {code: 1}


async def test_a_session_and_agreeing_records_keep_the_session_and_the_records() -> None:
    def before() -> None:
        customer()
        records(("clinic-a", TRACE))()

    _, sink, _ = await serve(sending(start(), body(), before=before))

    [trace] = sink.traces
    assert (trace.business_id, trace.session_id, len(trace.records)) == ("clinic-a", SESSION, 1)


async def test_child_spans_follow_the_root() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        customer()
        async with span(SpanName.TURN):
            pass
        await send(start())
        await send(body())

    _, sink, _ = await serve(app)

    [trace] = sink.traces
    root, turn = trace.spans
    assert (root.name, turn.name, turn.parent_span_id) == (
        SpanName.HTTP_REQUEST,
        SpanName.TURN,
        root.span_id,
    )


async def test_a_child_whose_parent_ended_after_the_hand_off_is_re_parented_and_counted() -> None:
    # noah's case: an `answer` span that outlives its request. Its `llm_call` record is kept, the
    # span is lost, and the record would point at a parent the trace does not have.
    held: dict[str, Any] = {}

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        customer()
        held["answer"] = manager = span(SpanName.ANSWER)
        await manager.__aenter__()
        append_record(RecordKind.LLM_CALL, {"business_id": "clinic-a", "trace_id": TRACE})
        await send(start())
        await send(body())

    _, sink, counts = await serve(app)
    await held["answer"].__aexit__(None, None, None)

    [trace] = sink.traces
    [record] = trace.records
    assert [s.name for s in trace.spans] == [SpanName.HTTP_REQUEST]
    assert record.parent_span_id == trace.root.span_id
    assert trace.root.attrs["spans_dropped"] == 1
    assert "records_dropped" not in trace.root.attrs
    assert counts.dropped() == {TraceDrop.ORPHANED: 1, TraceDrop.LATE_APPEND: 1}


async def test_the_root_counts_what_its_trace_lost_and_leaves_out_nothing_lost() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        customer()
        async with span(SpanName.TURN), span(SpanName.LOOP):
            for _ in range(3):
                async with span(SpanName.ROUTER):
                    pass
            append_record(RecordKind.LLM_CALL, {"business_id": "clinic-a", "trace_id": TRACE})
        await send(start())
        await send(body())

    sink, counts, server = MemorySink(), TraceCounts(), Server()
    root = TraceRoot(app, sink=sink, counts=counts, cap=4, clock=StepClock())
    await root(http_scope(), server.receive, server.send)
    _, complete, _ = await serve(sending(start(), body(), before=customer))

    [trace] = sink.traces
    assert [s.name for s in trace.spans] == [
        SpanName.HTTP_REQUEST,
        SpanName.ROUTER,
        SpanName.ROUTER,
        SpanName.LOOP,
        SpanName.TURN,
    ]
    assert (trace.root.attrs["spans_dropped"], trace.root.attrs["records_dropped"]) == (1, 1)
    assert counts.dropped() == {TraceDrop.BUFFER_FULL: 2}
    [whole] = complete.traces
    assert not {"spans_dropped", "records_dropped"} & set(whole.root.attrs)


async def test_a_span_whose_parent_was_lost_is_re_parented_to_the_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = StepClock()

    def broken() -> float:
        raise RuntimeError(TEXT)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        customer()
        async with span(SpanName.TURN):
            async with span(SpanName.ROUTER):
                pass
            monkeypatch.setattr(clock, "monotonic", broken)  # the turn's own end fails
        monkeypatch.undo()
        await send(start())
        await send(body())

    _, sink, counts = await serve(app, clock=clock)

    [trace] = sink.traces
    root, router = trace.spans
    assert (router.name, router.parent_span_id) == (SpanName.ROUTER, root.span_id)
    assert root.attrs["spans_dropped"] == 1
    assert counts.dropped() == {TraceDrop.SPAN_ERROR: 1, TraceDrop.ORPHANED: 1}


async def test_a_message_of_another_type_passes_through_and_ends_nothing() -> None:
    clock = StepClock()
    trailers: Message = {"type": "http.response.trailers", "headers": [], "more_trailers": False}
    messages = (start(), body(more=True), trailers, body())

    server, sink, _ = await serve(sending(*messages, before=customer, clock=clock), clock=clock)

    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    [trace] = sink.traces
    assert (trace.root.status, trace.root.duration_ms) == (SpanStatus.OK, 20.0)


# ── Its own failures (O3) ────────────────────────────────────────────────────────────────────


async def test_a_failure_recording_the_apps_exception_is_counted_and_the_exception_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object) -> SpanStatus:
        raise RuntimeError(TEXT)

    monkeypatch.setattr(middleware, "exception_status", broken)
    error = ValueError(TEXT)
    sink = MemorySink()
    app = sending(start(), body(more=True), before=customer, error=error)

    with pytest.raises(ValueError) as raised:
        await serve(app, sink=sink)

    assert raised.value is error
    assert sink.traces == []


async def test_two_broken_messages_are_counted_once() -> None:
    inbound: list[Message] = [{"no": "type"}, {"no": "type"}]

    _, sink, counts = await serve(
        sending(start(), body(), before=customer, reads=2), server=Server(inbound)
    )

    assert sink.traces == []
    assert counts.dropped() == {TraceDrop.MIDDLEWARE_ERROR: 1}


async def test_a_failing_sink_is_counted_and_the_response_is_untouched() -> None:
    def broken(trace: object) -> None:
        raise RuntimeError(TEXT)

    messages = (start(), body())
    server, _, counts = await serve(sending(*messages, before=customer), sink=broken)

    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    assert counts.dropped() == {TraceDrop.SINK_ERROR: 1}


async def test_a_failing_start_serves_the_request_untraced(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = StepClock()

    def broken() -> float:
        raise RuntimeError(TEXT)

    monkeypatch.setattr(clock, "monotonic", broken)
    seen: list[object] = []
    messages = (start(), body())

    server, sink, counts = await serve(
        sending(*messages, before=lambda: seen.append(current_buffer())), clock=clock
    )

    assert seen == [None]
    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    assert sink.traces == []
    assert counts.dropped() == {TraceDrop.MIDDLEWARE_ERROR: 1}


@pytest.mark.parametrize("where", ["send", "receive", "finish", "release"])
async def test_a_failure_inside_the_middleware_is_counted_once_and_changes_nothing(
    where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(TEXT)

    target = {
        "send": "_trace_id",
        "receive": None,
        "finish": "checked_attrs",
        "release": "release_buffer",
    }[where]
    inbound: list[Message] = []
    if target is not None:
        monkeypatch.setattr(middleware, target, broken)
    else:
        inbound = [{"no": "type"}]
    messages = (start(), body())
    reads = len(inbound)

    server, sink, counts = await serve(
        sending(*messages, before=customer, reads=reads), server=Server(inbound)
    )

    assert all(got is sent for got, sent in zip(server.sent, messages, strict=True))
    assert counts.dropped() == {TraceDrop.MIDDLEWARE_ERROR: 1}
    if where != "release":
        assert sink.traces == []
        assert current_buffer() is None
        return
    # The release failed after the trace was handed on: the buffer is still set in this context,
    # but closed, so anything later is dropped and counted, never added to a handed-on trace.
    [trace] = sink.traces
    append_record(RecordKind.GUARD, {"business_id": "clinic-a", "trace_id": TRACE})
    assert counts.dropped() == {TraceDrop.MIDDLEWARE_ERROR: 1, TraceDrop.LATE_APPEND: 1}
    assert trace.records == ()
    context._BUFFER.set(None)


# ── KB ingest and reindex: business-level records (PR 2; decided 2026-12-01, (b)) ────────────


def kb(
    business: str | None = "clinic-a", operation: str = "kb-ingest", trace: str | None = None
) -> Callable[[], None]:
    def emit() -> None:
        append_record(
            RecordKind.EMBEDDING_CALL,
            {"business_id": business, "trace_id": trace, "operation": operation},
        )

    return emit


async def test_a_kb_request_hands_on_its_business_level_records_and_is_not_counted() -> None:
    app = sending(start(trace=None), body(), before=then(kb(), kb(operation="kb-reindex")))

    _, sink, counts = await serve(app)

    assert sink.traces == []
    [business_level] = sink.business_level
    assert business_level.business_id == "clinic-a" and len(business_level.records) == 2
    assert counts.untraced_counts() == {} and counts.dropped() == {}


async def test_a_kb_request_hands_on_the_records_it_lost_before_its_hand_off() -> None:
    # noah F2 (c): with no root to carry them, the writer stores them for the business.
    def lost() -> None:
        append_record("not a kind", {"business_id": "clinic-a"})  # type: ignore[arg-type]

    app = sending(start(trace=None), body(), before=then(kb(), lost))

    _, sink, counts = await serve(app)

    [business_level] = sink.business_level
    assert (len(business_level.records), business_level.records_dropped) == (1, 1)
    assert counts.dropped() == {TraceDrop.SPAN_REJECTED: 1}


async def test_a_kb_request_whose_business_was_bound_the_same_is_business_level() -> None:
    app = sending(start(trace=None), body(), before=then(lambda: bind_business("clinic-a"), kb()))

    _, sink, _ = await serve(app)

    assert [b.business_id for b in sink.business_level] == ["clinic-a"]


@pytest.mark.parametrize(
    "before",
    [
        kb(operation="rag-search"),  # not a KB operation
        kb(trace=TRACE),  # a record with a trace id, on a response without one
        then(kb(), records(("clinic-a", None))),  # another kind of record beside it
        then(kb(), kb(business="vet-b")),  # two businesses
        then(lambda: bind_business("vet-b"), kb()),  # not the business the request bound
        kb(business="Not A Business"),  # malformed
        then(customer, lambda: bind_business("vet-b"), kb()),  # the request named two
    ],
    ids=[
        "another operation",
        "a trace id",
        "another kind",
        "two businesses",
        "another bound business",
        "malformed",
        "mismatched request",
    ],
)
async def test_anything_else_without_a_trace_id_is_counted_as_before(
    before: Callable[[], None],
) -> None:
    _, sink, counts = await serve(sending(start(trace=None), body(), before=before))

    assert sink.traces == [] and sink.business_level == []
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}
