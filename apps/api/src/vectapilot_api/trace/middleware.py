"""`TraceRoot`: the request's root span, as a pure ASGI middleware (M9 PR 1; D1 (a), D6 (a), O3, O7,
O8, P7).

**What it times (O8, D6 (a)).** From the moment it is called (the request's headers received,
never the first `http.request` receive: Starlette never calls `receive` on a GET, or on a request
refused before its body) to the last byte handed to the server: the final `http.response.body`
(`more_body` false) or `http.response.pathsend` (a file response), read just before that message
is passed to the server: "handed to the server" in PR 4's report header (noah, review of PR 1).
Work after it inside the app (a background task, a dependency's teardown) is not counted.
Monotonic. Server-side only.

**What it reads (O7, O8; leo 4, zara Z9).** It wraps `receive` and `send` and never calls `receive`
itself. Of a message it reads only `type`, `status`, `more_body` and, from `http.response.start`,
the one `X-Trace-Id` header (no other header's value, never `Set-Cookie`), which it uses only if it
is 32 lowercase hex digits, not all zeros, and present once. It never reads or keeps a body byte,
and every message reaches the server as the very object the app sent: it adds, changes or removes
nothing. The route is the matched route's template (`guards.redact.route_template`), `unmatched`
when none matched, never `scope["path"]`. The trace id is the server's own (`new_trace_id`, ADR
0011 decision 9): an inbound `traceparent` is never read.

**What it hands on.** At the end of the request (after the app returned or raised) it closes the
buffer and builds the root span: status `ok` for a completed response; for an exception that
escaped, `context.exception_status`'s (`cancelled`, `timeout` or `error`, as a child span's), with
`error_type` the class name; `cancelled` (the client went away) or `error` for a response that
never finished; and the route, method and HTTP status as attributes, plus `spans_dropped` and
`records_dropped` when the trace lost any. Of an exception it keeps only the class name and the
status, never the object: a kept exception would hold its traceback's frames, and their locals,
in memory (zara, review of PR 1). A span or record whose parent span was lost is re-parented to
the root and counted (`orphaned`), so the stored tree is always whole (noah, review of PR 1). A
request with no valid trace id, or with no verified business, stores nothing and is counted per
route template (`Untraced`; `app_error` when an exception escaped before a response started); a
request that named two businesses, or whose records name another trace id, is dropped whole and
counted (zara Z7). Otherwise the sink gets one `FinishedTrace`, root first.

**App errors that leave no trace (M10 PR 12, D28 (a)).** An `app_error` request whose business is
verified, as a traced request's would be (the one its session bound, with no record naming another,
or else the one every record names; its records naming one trace id at most), also hands the sink
an `UntracedError`: that business and the exception's class name (already through the allow-list:
None if it failed), nothing else, so the writer stores a count per business (`trace_drops`,
`app_error`). One with no business, or two, stays a log line only, as before. Never the exception,
its message, the route or the session.

**KB ingest and reindex (PR 2; decided 2026-12-01, shesha: (b)).** `/v1/kb/documents` and
`/v1/kb/reindex` set no `X-Trace-Id`, and their `embedding_call` records carry no trace id. A
request without a trace id whose every record is such a call (`KB_OPERATIONS`), all naming one
business (and the one it bound, if any), hands the sink its records as `BusinessRecords`:
business-level cost rows with no span, and the count of records it lost before its hand-off (with
no root to carry it, the writer stores that for the business). It is not counted untraced: it
ended, as that. Any other request without a trace id is counted as before.

**Fail open (O3).** Its own failures (starting the buffer, reading a message, finishing, the sink)
are caught, counted and never re-raised; the app's exceptions re-raise unchanged (the same object,
its traceback untouched). Health probes (`/healthz`, `/readyz`) and non-HTTP scopes pass straight
through: no buffer, no span, no count.
"""

from dataclasses import replace
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vectapilot_api.guards.redact import UNMATCHED as REDACT_UNMATCHED
from vectapilot_api.guards.redact import route_template
from vectapilot_api.trace.context import (
    TraceBuffer,
    TraceCounts,
    checked_business,
    exception_status,
    open_buffer,
    release_buffer,
)
from vectapilot_api.trace.types import (
    KB_OPERATIONS,
    SYSTEM_CLOCK,
    UNMATCHED,
    BusinessRecords,
    FinishedTrace,
    RecordEntry,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
    TraceClock,
    Traced,
    TraceDrop,
    TraceSink,
    Untraced,
    UntracedError,
    checked_attrs,
    valid_trace_id,
)

PROBES: Final = frozenset({"/healthz", "/readyz"})
"""Liveness and readiness: no spans (O7)."""
TRACE_HEADER: Final = b"x-trace-id"
"""`retrieval.router.TRACE_HEADER`, as an ASGI header name (lower case bytes)."""


class TraceRoot:
    """The root span middleware (module docstring). Built by `create_app` with the sink P2's
    switch picks, the app's drop counters and the per-request cap."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        sink: TraceSink,
        counts: TraceCounts,
        cap: int,
        clock: TraceClock = SYSTEM_CLOCK,
    ) -> None:
        self.app = app
        self.sink = sink
        self.counts = counts
        self.cap = cap
        self.clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PROBES:
            await self.app(scope, receive, send)
            return
        request = self._start()
        if request is None:
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, request.wrap_receive(receive), request.wrap_send(send))
        except BaseException as error:
            request.failed(error)
            raise
        finally:
            request.finish(scope)

    def _start(self) -> "_Request | None":
        try:
            buffer = TraceBuffer(clock=self.clock, counts=self.counts, cap=self.cap)
            return _Request(self, buffer)
        except Exception:
            self.counts.drop(TraceDrop.MIDDLEWARE_ERROR)
            return None


class _Request:
    """One request's view of the messages, and its finish (module docstring)."""

    def __init__(self, root: TraceRoot, buffer: TraceBuffer) -> None:
        self.root = root
        self.buffer = buffer
        self.status: int | None = None
        self.trace_id: str | None = None
        self.ended: float | None = None
        self.started = False
        self.disconnected = False
        self.broken = False
        self.error_type: str | None = None
        self.error_status: SpanStatus | None = None
        self.token = open_buffer(buffer)

    def failed(self, error: BaseException) -> None:
        """An exception escaped the app: its class name and status only (module docstring)."""
        try:
            self.error_type = type(error).__name__
            self.error_status = exception_status(error, ())
        except Exception:
            self._broke()

    def wrap_receive(self, receive: Receive) -> Receive:
        async def traced_receive() -> Message:
            message = await receive()
            self._observe_receive(message)
            return message

        return traced_receive

    def wrap_send(self, send: Send) -> Send:
        async def traced_send(message: Message) -> None:
            self._observe_send(message)
            await send(message)

        return traced_send

    def _observe_receive(self, message: Message) -> None:
        try:
            if message["type"] == "http.disconnect":
                self.disconnected = True
        except Exception:
            self._broke()

    def _observe_send(self, message: Message) -> None:
        try:
            kind = message["type"]
            if kind == "http.response.start":
                self.started = True
                status = message.get("status")
                self.status = status if type(status) is int else None
                self.trace_id = _trace_id(message.get("headers", ()))
            elif kind == "http.response.body":
                if not message.get("more_body", False):
                    self.ended = self.root.clock.monotonic()
            elif kind == "http.response.pathsend":
                self.ended = self.root.clock.monotonic()
        except Exception:
            self._broke()

    def _broke(self) -> None:
        if not self.broken:
            self.broken = True
            self.root.counts.drop(TraceDrop.MIDDLEWARE_ERROR)

    def finish(self, scope: Scope) -> None:
        """Close the buffer, build the root and hand the trace on (module docstring). Never
        raises; always releases the buffer."""
        finished: Traced | None = None
        try:
            finished = self._finished(scope)
        except Exception:
            self._broke()
        try:
            release_buffer(self.token)
        except Exception:  # another context than the one that opened it: nothing to undo here
            self._broke()
        if finished is None:
            return
        try:
            self.root.sink(finished)
        except Exception:
            self.root.counts.drop(TraceDrop.SINK_ERROR)

    def _finished(self, scope: Scope) -> Traced | None:
        buffer, counts = self.buffer, self.root.counts
        end = self.ended if self.ended is not None else self.root.clock.monotonic()
        spans, records = buffer.close()
        if self.broken:
            return None
        route = _route(scope)
        attrs, rejected = checked_attrs(
            {"route": route, "method": scope.get("method"), "http_status": self.status}
        )
        status = self._status()
        if self.error_type is not None:
            error_attrs, error_rejected = checked_attrs({"error_type": self.error_type})
            attrs |= error_attrs
            rejected += error_rejected
        if rejected:
            counts.drop(TraceDrop.ATTR_REJECTED, rejected)
        trace_id = self.trace_id
        if trace_id is None:
            business_level = self._business_level(records)
            if business_level is not None:
                return business_level
            crashed = self.error_type is not None and not self.started
            counts.untraced(Untraced.APP_ERROR if crashed else Untraced.NO_TRACE_ID, route)
            return self._untraced_error(records, attrs.get("error_type")) if crashed else None
        business = self._business(records, trace_id, route)
        if business is None:
            return None
        lost, _ = checked_attrs(
            {
                "spans_dropped": buffer.spans_dropped or None,
                "records_dropped": buffer.records_dropped or None,
            }
        )
        spans, records = _whole(buffer.root_span_id, spans, records, counts)
        root = Span(
            span_id=buffer.root_span_id,
            parent_span_id=None,
            name=SpanName.HTTP_REQUEST,
            started_at=buffer.started_at,
            start_offset_ms=0.0,
            duration_ms=buffer.offset_ms(end),
            status=status,
            attrs=attrs | lost,
        )
        return FinishedTrace(
            business_id=business,
            trace_id=trace_id,
            session_id=buffer.session_id,
            spans=(root, *spans),
            records=records,
        )

    def _business_level(self, records: tuple[RecordEntry, ...]) -> BusinessRecords | None:
        """A request without a trace id whose every record is a KB ingest or reindex embedding
        call (`KB_OPERATIONS`, no trace id), all naming one business that agrees with any the
        request bound: its records, business-level (module docstring). None otherwise: such a
        request is counted as before."""
        if not records or self.buffer.mismatch:
            return None
        for record in records:
            fields = record.fields
            if (
                record.kind is not RecordKind.EMBEDDING_CALL
                or fields.get("trace_id") is not None
                or fields.get("operation") not in KB_OPERATIONS
            ):
                return None
        named = {record.fields.get("business_id") for record in records}
        bound = self.buffer.business_id
        if len(named) != 1 or (bound is not None and named != {bound}):
            return None
        [business] = named
        valid = checked_business(business)
        if valid is None:
            return None
        return BusinessRecords(
            business_id=valid, records=records, records_dropped=self.buffer.records_dropped
        )

    def _untraced_error(
        self, records: tuple[RecordEntry, ...], error_type: object
    ) -> UntracedError | None:
        """A crashed request's verified business and class name (module docstring), or None: no
        business, two of them, a malformed one, or records naming two trace ids (`_business`'s
        rule, zara N1; there is no response's id to compare with): the `app_error` log line
        only."""
        buffer = self.buffer
        if buffer.mismatch:
            return None
        if len({record.fields.get("trace_id") for record in records}) > 1:
            return None
        named = {record.fields.get("business_id") for record in records}
        business = buffer.business_id
        if business is None:
            if len(named) != 1:
                return None
            [value] = named
            business = checked_business(value)
        elif named - {business}:
            return None
        if business is None:
            return None
        return UntracedError(
            business_id=business,
            error_type=error_type if isinstance(error_type, str) else None,
        )

    def _status(self) -> SpanStatus:
        if self.error_status is not None:
            return self.error_status
        if self.ended is None:
            return SpanStatus.CANCELLED if self.disconnected else SpanStatus.ERROR
        return SpanStatus.OK

    def _business(self, records: tuple[RecordEntry, ...], trace_id: str, route: str) -> str | None:
        """The request's one verified business (module docstring), or None (counted)."""
        buffer, counts = self.buffer, self.root.counts
        if buffer.mismatch:
            counts.drop(TraceDrop.BUSINESS_MISMATCH)
            return None
        if any(record.fields.get("trace_id") != trace_id for record in records):
            counts.drop(TraceDrop.TRACE_MISMATCH)
            return None
        named = {record.fields.get("business_id") for record in records}
        if buffer.business_id is not None:
            if named - {buffer.business_id}:
                counts.drop(TraceDrop.BUSINESS_MISMATCH)
                return None
            return buffer.business_id
        if not records:
            counts.untraced(Untraced.NO_BUSINESS, route)
            return None
        [business, *others] = named
        if others or not isinstance(business, str):
            counts.drop(TraceDrop.BUSINESS_MISMATCH)
            return None
        # One business named by every record: checked as a session's would be (the buffer is
        # closed by now, so it is checked here, not bound).
        valid = checked_business(business)
        if valid is None:
            counts.drop(TraceDrop.BUSINESS_MISMATCH)
        return valid


def _whole(
    root_span_id: str,
    spans: tuple[Span, ...],
    records: tuple[RecordEntry, ...],
    counts: TraceCounts,
) -> tuple[tuple[Span, ...], tuple[RecordEntry, ...]]:
    """`spans` and `records` with every one whose parent span is not in the trace re-parented to
    the root, each counted `orphaned` (module docstring)."""
    known = {root_span_id, *(span.span_id for span in spans)}
    orphans = 0
    kept_spans: list[Span] = []
    for span in spans:
        if span.parent_span_id not in known:
            orphans += 1
            span = replace(span, parent_span_id=root_span_id)
        kept_spans.append(span)
    kept_records: list[RecordEntry] = []
    for record in records:
        if record.parent_span_id not in known:
            orphans += 1
            record = replace(record, parent_span_id=root_span_id)
        kept_records.append(record)
    if orphans:
        counts.drop(TraceDrop.ORPHANED, orphans)
    return tuple(kept_spans), tuple(kept_records)


def _trace_id(headers: object) -> str | None:
    """The one `X-Trace-Id` value, if valid (module docstring); None otherwise."""
    if not isinstance(headers, list | tuple):
        return None
    found = [value for name, value in headers if bytes(name).lower() == TRACE_HEADER]
    if len(found) != 1 or not isinstance(found[0], bytes):
        return None
    try:
        text = found[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    return valid_trace_id(text)


def _route(scope: Scope) -> str:
    """The matched route's template, `unmatched` otherwise (never the raw path)."""
    template = route_template(scope)
    if template == REDACT_UNMATCHED:
        return UNMATCHED
    kept, _ = checked_attrs({"route": template})
    route = kept.get("route")
    return route if isinstance(route, str) else UNMATCHED
