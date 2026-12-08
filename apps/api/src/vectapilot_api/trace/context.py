"""The request's trace buffer and `span()` (M9 PR 1; O1, O3, O8).

**One buffer per request, one `ContextVar`.** `TraceRoot` (the middleware) opens a `TraceBuffer`
and sets `_BUFFER` once at the start of a request; nothing else ever calls `_BUFFER.set`. Code
inside the request only reads the variable and appends to the shared object. That is what reaches
the middleware: FastAPI runs a sync dependency in a thread pool with a *copied* context, and
`asyncio.gather` and `create_task` copy it too, so a `set` there would never be seen, while an
append to the shared buffer is (tests/trace/test_propagation.py checks each case, rule 7).

**Fail open (O3).** Every function here catches its own failures, counts them (`TraceDrop`) and
returns: tracing never raises into a route. `span()` re-raises the code's own exceptions unchanged
(a `CancelledError` included), never suppresses one, and its exit is synchronous (no `await`).
Without a buffer (every harness, every test that calls a service directly) each call is a no-op.

**Bounds (zara Z7).** Spans and records per request share one cap (`trace_buffer_cap`); past it an
append is dropped and counted. A span takes its slot when it *opens* (noah, review of PR 1): spans
end inside out, so a slot taken at the end would go to the inner spans and lose the outer ones
(`turn`, `loop`) that latency reads; taken at the start, an outer span always has one, and a span
refused a slot leaves its children under the nearest recorded span. When the middleware hands the
buffer on, it is closed: a later append, bind or span end (a task that copied the context and
outlived the request) is dropped and counted. What one request lost before its hand-off, and the
spans still open then, are also counted on the buffer, for the root (`spans_dropped`,
`records_dropped`): PR 4 reports how many traces are complete and marks cost totals over
incomplete ones as lower bounds.

**Business and session.** M8's session dependencies name the request's business (and, for a
customer, the session's `sessions.id`) here, once verified: `bind_customer_session` and
`bind_business`. A second, different business marks the buffer mismatched, and the middleware
drops every row of the request (zara Z7). Never a token, its hash, `customer_ref` or a staff id.
"""

import asyncio
import contextlib
import threading
from collections import Counter
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import replace
from datetime import datetime, timedelta
from types import TracebackType
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter

from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.trace.types import (
    RecordEntry,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
    TraceClock,
    TraceDrop,
    Untraced,
    checked_attrs,
    new_span_id,
)

_BUFFER: Final[ContextVar["TraceBuffer | None"]] = ContextVar("vectapilot_trace", default=None)
_CURRENT_SPAN: Final[ContextVar[str | None]] = ContextVar("vectapilot_trace_span", default=None)
"""The innermost open span's id in this context (the root's when None). Set and reset by `span()`
in its own context only, so a copied context sees its parent's open span and nothing leaks back."""
_BUSINESS_ID: Final = TypeAdapter(BusinessId)


class TraceCounts:
    """What tracing dropped or did not store, for one app (O3, O7): counts only, under a lock (a
    sync dependency appends from a worker thread). PR 2's writer task logs what they gain
    (`trace_dropped`, `trace_untraced`), never inside a request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dropped: Counter[TraceDrop] = Counter()
        self._untraced: Counter[tuple[Untraced, str]] = Counter()

    def drop(self, code: TraceDrop, n: int = 1) -> None:
        with self._lock:
            self._dropped[code] += n

    def untraced(self, reason: Untraced, route: str) -> None:
        with self._lock:
            self._untraced[(reason, route)] += 1

    def dropped(self) -> dict[TraceDrop, int]:
        with self._lock:
            return dict(self._dropped)

    def untraced_counts(self) -> dict[tuple[Untraced, str], int]:
        with self._lock:
            return dict(self._untraced)


class TraceBuffer:
    """One request's spans and records, in memory until the middleware hands them on."""

    def __init__(
        self,
        *,
        clock: TraceClock,
        counts: TraceCounts,
        cap: int,
    ) -> None:
        self.clock = clock
        self.counts = counts
        self.cap = cap
        self.root_span_id = new_span_id()
        self.started = clock.monotonic()
        self.started_at = clock.wall()
        self.business_id: BusinessId | None = None
        self.session_id: UUID | None = None
        self.mismatch = False
        self.spans_dropped = 0
        self.records_dropped = 0
        self._lock = threading.Lock()
        self._spans: list[Span] = []
        self._records: list[RecordEntry] = []
        self._open = 0
        """Spans opened and not yet ended: each holds a slot (module docstring)."""
        self._seq = 0
        self._closed = False

    def offset_ms(self, now: float) -> float:
        """Milliseconds from the root's start to `now` (monotonic), never negative."""
        return max(0.0, round((now - self.started) * 1000, 3))

    def wall_at(self, offset_ms: float) -> datetime:
        """The wall-clock time `offset_ms` after the root's start (one wall reading per request)."""
        return self.started_at + timedelta(milliseconds=offset_ms)

    def _full(self) -> bool:
        return len(self._spans) + len(self._records) + self._open >= self.cap

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def reserve(self) -> bool:
        """A slot for a span about to open, or False (counted): closed, or the cap is reached."""
        with self._lock:
            if self._closed:
                self.counts.drop(TraceDrop.LATE_APPEND)
                return False
            if self._full():
                self.counts.drop(TraceDrop.BUFFER_FULL)
                self.spans_dropped += 1
                return False
            self._open += 1
            return True

    def add_span(self, span: Span) -> None:
        """A span that ends, into the slot it reserved; dropped and counted after the hand-off."""
        with self._lock:
            if self._closed:
                self.counts.drop(TraceDrop.LATE_APPEND)  # in `spans_dropped` since `close`
                return
            numbered = replace(span, seq=self._next_seq())
            self._open -= 1
            self._spans.append(numbered)

    def lost_span(self, code: TraceDrop, *, reserved: bool) -> None:
        """A span lost to its own failure (`code`), giving back its slot if it held one."""
        with self._lock:
            self.counts.drop(code)
            if self._closed:
                return
            if reserved:
                self._open -= 1
            self.spans_dropped += 1

    def add_record(self, record: RecordEntry) -> None:
        with self._lock:
            if self._closed:
                self.counts.drop(TraceDrop.LATE_APPEND)
                return
            if self._full():
                self.counts.drop(TraceDrop.BUFFER_FULL)
                self.records_dropped += 1
                return
            self._records.append(replace(record, seq=self._next_seq()))

    def lost_record(self, code: TraceDrop) -> None:
        """A record lost before it reached the buffer (`code`)."""
        with self._lock:
            self.counts.drop(code)
            if not self._closed:
                self.records_dropped += 1

    def bind(self, business_id: str, session_id: UUID | None) -> None:
        """Name the request's verified business (and customer session). A different business than
        one already named, or a malformed one, marks the buffer mismatched. After the hand-off it
        changes nothing and is counted (zara, review of PR 1)."""
        with self._lock:
            if self._closed:
                self.counts.drop(TraceDrop.LATE_APPEND)
                return
            valid = checked_business(business_id)
            if valid is None:
                self.mismatch = True
                return
            if self.business_id is not None and self.business_id != valid:
                self.mismatch = True
                return
            if session_id is not None and not isinstance(session_id, UUID):
                self.mismatch = True
                return
            if session_id is not None and self.session_id not in (None, session_id):
                self.mismatch = True
                return
            self.business_id = valid
            if session_id is not None:
                self.session_id = session_id

    def close(self) -> tuple[tuple[Span, ...], tuple[RecordEntry, ...]]:
        """Close the buffer (later appends are dropped and counted) and return what it holds. A
        span still open now is lost to this trace and counted in `spans_dropped`."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self.spans_dropped += self._open
            return tuple(self._spans), tuple(self._records)


def checked_business(value: object) -> BusinessId | None:
    """`value` if it is a `BusinessId`, else None (the error is never formatted)."""
    try:
        valid: BusinessId = _BUSINESS_ID.validate_python(value)
    except Exception:  # never formatted: it would quote the value
        return None
    return valid


def current_buffer() -> TraceBuffer | None:
    """This request's buffer, or None outside a traced request."""
    return _BUFFER.get()


def open_buffer(buffer: TraceBuffer) -> Token[TraceBuffer | None]:
    """Make `buffer` the request's buffer. `TraceRoot`'s alone (module docstring)."""
    return _BUFFER.set(buffer)


def release_buffer(token: Token[TraceBuffer | None]) -> None:
    """Undo `open_buffer` in the context that opened it. `TraceRoot`'s alone."""
    _BUFFER.reset(token)


def bind_customer_session(business_id: str, session_id: UUID) -> None:
    """The customer session's business and `sessions.id`, from `get_customer_session` once the
    session is found (M8 code, O4). Never the token, its hash or `customer_ref`. Never raises."""
    _bind(business_id, session_id)


def bind_business(business_id: str) -> None:
    """A staff session's business, from the staff dependency once the session is found: the
    business only, never the member or the staff session (zara Z8). Never raises."""
    _bind(business_id, None)


def _bind(business_id: str, session_id: UUID | None) -> None:
    buffer = _BUFFER.get()
    if buffer is None:
        return
    try:
        buffer.bind(business_id, session_id)
    except Exception:
        buffer.counts.drop(TraceDrop.SPAN_ERROR)


def _append_record(kind: RecordKind, fields: Mapping[str, object]) -> None:
    """Add one record to the request's buffer, under the innermost open span (O8); a no-op
    without a buffer. Never raises.

    Private: it stores `fields` as given, so it is not an entry point (zara, review of PR 1).
    `trace.sink.RecordSink`, in this package, is its one caller, after stdout's gate and the
    re-validation (O5, PR 2); tests/trace/test_context.py checks that no module outside `trace/`
    names it, `add_record` or `current_buffer`, and tests/trace/test_sink.py that the sink is its
    only caller in `src/`."""
    buffer = _BUFFER.get()
    if buffer is None:
        return
    try:
        if not isinstance(kind, RecordKind):
            buffer.lost_record(TraceDrop.SPAN_REJECTED)
            return
        entry = RecordEntry(
            kind=kind,
            parent_span_id=_CURRENT_SPAN.get() or buffer.root_span_id,
            emitted_offset_ms=buffer.offset_ms(buffer.clock.monotonic()),
            fields=dict(fields),
        )
        buffer.add_record(entry)
    except Exception:
        buffer.lost_record(TraceDrop.SPAN_ERROR)


class SpanHandle:
    """What `async with span(...)` gives the code inside: closed attributes from return values
    (`set`), and a status other than `ok` for a span that ended without an exception (`mark`).
    Neither ever raises. Outside a traced request it is the shared no-op handle."""

    __slots__ = ("_attrs", "_counts", "_status")

    def __init__(self, counts: TraceCounts | None) -> None:
        self._counts = counts
        self._attrs: dict[str, object] = {}
        self._status = SpanStatus.OK

    def set(self, **attrs: object) -> None:
        if self._counts is None:
            return
        try:
            kept, rejected = checked_attrs(attrs)
            self._attrs.update(kept)
            if rejected:
                self._counts.drop(TraceDrop.ATTR_REJECTED, rejected)
        except Exception:
            self._counts.drop(TraceDrop.SPAN_ERROR)

    def mark(self, status: SpanStatus) -> None:
        if self._counts is None:
            return
        if isinstance(status, SpanStatus):
            self._status = status
        else:
            self._counts.drop(TraceDrop.ATTR_REJECTED)

    def reject(self) -> None:
        """Count one attribute left out by its source rule, not by the allow-list (PR 3, zara 2):
        an `action_id` that is not a `PendingAction`'s or a confirm result's, a `router_artifact`
        that is not the loaded artifact's, or a return value of an unexpected type."""
        if self._counts is not None:
            self._counts.drop(TraceDrop.ATTR_REJECTED)


NOOP_HANDLE: Final = SpanHandle(None)


class span:  # used as `async with span(...)`, like a function
    """`async with span(SpanName.X, key=value) as handle:` records one child span of the innermost
    open span: start offset, duration and status (O1, O8).

    On an exception it records `exception_status`'s status, with `error_type` the class name, and
    re-raises it unchanged: `__aexit__` returns None, so nothing is ever suppressed, and it never
    awaits. Attributes pass the allow-list or are dropped and counted. It takes its buffer slot
    when it opens (module docstring). Without a buffer, without a slot, or if the span itself
    fails, the code inside runs unchanged."""

    __slots__ = (
        "_attrs",
        "_buffer",
        "_handle",
        "_name",
        "_parent",
        "_refused",
        "_reserved",
        "_span_id",
        "_start",
        "_token",
    )

    def __init__(
        self,
        name: SpanName,
        *,
        refused: tuple[type[BaseException], ...] = (),
        **attrs: object,
    ) -> None:
        self._name = name
        self._refused = refused
        self._attrs = attrs
        self._buffer: TraceBuffer | None = None
        self._handle = NOOP_HANDLE
        self._token: Token[str | None] | None = None
        self._parent = ""
        self._span_id = ""
        self._start = 0.0
        self._reserved = False

    async def __aenter__(self) -> SpanHandle:
        buffer = _BUFFER.get()
        if buffer is None:
            return NOOP_HANDLE
        try:
            if not isinstance(self._name, SpanName):
                buffer.lost_span(TraceDrop.SPAN_REJECTED, reserved=False)
                return NOOP_HANDLE
            if not buffer.reserve():
                return NOOP_HANDLE
            self._reserved = True
            handle = SpanHandle(buffer.counts)
            handle.set(**self._attrs)
            self._parent = _CURRENT_SPAN.get() or buffer.root_span_id
            span_id = new_span_id()
            self._start = buffer.clock.monotonic()
            self._token = _CURRENT_SPAN.set(span_id)
            self._span_id = span_id
            self._buffer, self._handle = buffer, handle
        except Exception:
            buffer.lost_span(TraceDrop.SPAN_ERROR, reserved=self._reserved)
            return NOOP_HANDLE
        return handle

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        buffer = self._buffer
        if buffer is None:
            return None
        if self._token is not None:
            # First, so a later failure never leaves this span open for the code after it. In
            # another context than it entered (an async generator closed elsewhere) there is
            # nothing to undo here.
            with contextlib.suppress(Exception):
                _CURRENT_SPAN.reset(self._token)
        try:
            self._finish(buffer, exc)
        except Exception:
            buffer.lost_span(TraceDrop.SPAN_ERROR, reserved=True)
        return None

    def _finish(self, buffer: TraceBuffer, exc: BaseException | None) -> None:
        end = buffer.clock.monotonic()
        handle = self._handle
        status = handle._status
        if exc is not None:
            status = exception_status(exc, self._refused)
            handle.set(error_type=type(exc).__name__)
        offset = buffer.offset_ms(self._start)
        buffer.add_span(
            Span(
                span_id=self._span_id,
                parent_span_id=self._parent,
                name=self._name,
                started_at=buffer.wall_at(offset),
                start_offset_ms=offset,
                duration_ms=max(0.0, round((end - self._start) * 1000, 3)),
                status=status,
                attrs=dict(handle._attrs),
            )
        )


def exception_status(exc: BaseException, refused: tuple[type[BaseException], ...]) -> SpanStatus:
    """How a span (or the root, with no `refused` types) that ended with `exc` ended: `cancelled`
    for a cancel, `refused` for one of `refused` (the service's `propagate` types: O4, leo 7;
    checked before `timeout`, so a refusal that subclasses `TimeoutError` stays a refusal),
    `timeout` for a `TimeoutError`, otherwise `error`."""
    if isinstance(exc, asyncio.CancelledError):
        return SpanStatus.CANCELLED
    if refused and isinstance(exc, refused):
        return SpanStatus.REFUSED
    if isinstance(exc, TimeoutError):
        return SpanStatus.TIMEOUT
    return SpanStatus.ERROR
