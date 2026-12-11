"""The trace writer: a bounded queue drained by a lifespan task on its own engine (M9 PR 2; D2 (a),
O2, O3, P3, zara Z1, sofia 11).

**Off the request path.** `TraceWriter` is the sink `TraceRoot` hands each finished request to
(`__call__`): one `put_nowait` on a bounded `asyncio.Queue` (`trace_queue_size`) and it returns.
A full queue drops the trace and counts it (`queue_full`); so does a writer that is not running
(`writer_not_running`). Nothing here ever waits, raises or logs inside a request.

**The task.** `start` opens the queue and starts one task; it takes a batch (up to
`trace_flush_rows` rows, or what arrived within `trace_flush_seconds` of the first), turns each
request into rows (`rows.trace_rows`) and writes them **one transaction per business** through
`business_transaction`, unchanged (ADR 0009), each write bounded by `trace_write_timeout_seconds`
(`asyncio.timeout`, plus `statement_timeout` set for that transaction alone, so the server ends
a slow statement and rolls it back itself). A write that fails or runs out of time drops that
business's traces and counts them (`write_failed`, `write_timeout`). `stop` cancels the task
(waiting for it at most one write's bound), makes a final flush bounded by one write's bound, and
counts whatever is left (`writer_not_running`); what it leaves is counted even when its own caller
is cancelled.

**Every drop is logged, by the task (noah F2 (a), review of PR 2).** After each batch, and after
`trace_flush_seconds` with nothing queued, the task logs what `TraceCounts` gained since its last
line: one `trace_dropped` line per code (`reason`, `count`, `unit`: a fixed code and a count,
never a value), the middleware's drops (`trace_mismatch`, `business_mismatch`, `sink_error`,
`buffer_full`, ...) as well as its own, and one `trace_untraced` line per untraced reason and route
template (closed labels, never a path). Never inside a request; once more at the stop.

**Every drop a business can be told of is stored for it (noah F2 (c)).** The report reads
Postgres one business at a time under RLS, so a drop only in the log could never make that
business's cost a lower bound. The writer keeps, per business, what it lost (`StoredDrop`: whole
requests at a full queue, a stopped writer, a refused or timed-out write; a KB request's lost
records) with the first and last time each was counted, and writes them as `trace_drops` rows in
that business's next transaction, beside its rows. A write that fails puts them back. After a
refused write (not a timeout: the database may be slow), one more transaction carries the drops
alone, so a batch the database keeps refusing (a CHECK, noah F4) never hides its own loss; the
stop writes what is left the same way. A drop whose business is not known stays in the log only.
The businesses kept are verified ones (in local, test and ci also the header seam's): a closed,
small set.

**App errors that leave no trace (M10 PR 12, D28 (a)).** A request an exception ended before its
response started stores no span (it has no trace id); the middleware hands on its verified
business and the exception's class name (`UntracedError`). The sink adds it at once to that
business's pending drops (`app_error`, one per class name: `rows.DropKey`), so a full queue or a
stopped writer never loses its count, then queues it as a wake-up only, so the task writes the
business's drops in its next batch, as above, instead of waiting for that business's next trace.
A wake-up is never a request: nothing counts it as one if it is dropped. **One wake-up per
business at a time** (zara S1, review of PR 12): a business with one queued takes no second slot
until the task takes it, so a burst of crashes never fills the queue and costs another business
its traces (`queue_full`). **At most `MAX_PENDING_CLASS_NAMES` class names per business** (zara,
answer 5): past them a new name is counted under None, so the pending counts, and the rows of one
write, stay bounded whatever the app raises. **Concurrent errors are
counted exactly**: every count lives in `_lost`, which only the event loop's thread touches, each
change synchronous (no `await` between a read and its write), so no increment is lost between
requests or against the task; and each `trace_drops` row is inserted, never updated (the app role
has no UPDATE), so two API processes each insert their own rows and a reader sums them.

**Its own engine (zara Z1, sofia 11).** `open_trace_store` builds an engine of its own: the app
role, `pool_size=1`, `max_overflow=0`, `hide_parameters=True` (`db.create_api_engine`, with the
pool-return reset), never the app's shared engine. A hung batch can therefore hold one connection
only, never one the urgent hand-off store needs. Its role is checked before its first write, as
the app's (`Database.verify_role`).

**Fails open (O3).** Tracing never changes a response, never makes a 5xx, never becomes a guard
failure: everything here runs after the response's last byte, and its failures are counted.
"""

import asyncio
import contextlib
import functools
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Final, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vectapilot_api.config import Environment
from vectapilot_api.db import Database, create_api_engine
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.rows import (
    DEFAULT_RETENTION,
    DropKey,
    Lost,
    Prices,
    Retention,
    RetentionFor,
    TraceRows,
    default_retention,
    drop_rows,
    trace_rows,
)
from vectapilot_api.trace.types import (
    DROP_UNITS,
    BusinessRecords,
    FinishedTrace,
    StoredDrop,
    Traced,
    TraceDrop,
    Untraced,
    UntracedError,
    checked_attrs,
)

TRACE_DROPPED: Final = "trace_dropped"
"""The writer task's warning when something was dropped: `reason` (a `TraceDrop` code), `count`
and `unit` (`DROP_UNITS`: requests, records, ...). Never a value of a trace."""
TRACE_UNTRACED: Final = "trace_untraced"
"""The writer task's line for requests that stored nothing by design: `reason` (an `Untraced`
code), `route` (the matched route's template, or `unmatched`) and `count`."""

logger = logging.getLogger("vectapilot_api.trace")

SPAN_COLUMNS: Final = (
    "business_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "seq",
    "session_id",
    "started_at",
    "start_offset_ms",
    "duration_ms",
    "approximate",
    "status",
    "attrs",
    "retention_days",
)
"""`trace_spans`' columns the app role may insert (migration 0012's grant)."""
LLM_CALL_COLUMNS: Final = (
    "record_version",
    "business_id",
    "alias",
    "model_requested",
    "model_answered",
    "catalog_version",
    "inference_geo",
    "outcome",
    "stop_reason",
    "attempts",
    "retries",
    "repairs",
    "attempt_timeouts",
    "first_try_valid",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_5m_tokens",
    "cache_write_1h_tokens",
    "cost_usd",
    "cost_complete",
    "cache_hit",
    "latency_ms",
    "request_ids",
    "trace_id",
    "operation",
    "retention_days",
)
"""`CallRecord`'s fields plus the retention (migration 0012's grant on `llm_calls`)."""
EMBEDDING_CALL_COLUMNS: Final = (
    "business_id",
    "operation",
    "input_type",
    "model_requested",
    "model_answered",
    "outcome",
    "inputs",
    "token_estimate",
    "reported_tokens",
    "attempts",
    "retries",
    "latency_ms",
    "trace_id",
    "cost_usd",
    "cost_complete",
    "usd_per_million_tokens",
    "price_checked",
    "retention_days",
)
"""`EmbeddingCallRecord`'s fields plus the cost and the retention (migration 0012's grant)."""
DROP_COLUMNS: Final = (
    "business_id",
    "reason",
    "count",
    "first_at",
    "last_at",
    "retention_days",
    "error_type",
)
"""`trace_drops`' columns the app role may insert (migration 0012's grant, and 0013's
`error_type`): `rows.drop_rows`."""


def _insert(table: str, columns: Sequence[str], casts: dict[str, str] | None = None) -> str:
    """`INSERT INTO table (columns) VALUES (:columns)`, a cast where `casts` names one."""
    values = [
        "CAST(:" + column + " AS " + (casts or {})[column] + ")"
        if column in (casts or {})
        else ":" + column
        for column in columns
    ]
    head = "INSERT INTO " + table + " (" + ", ".join(columns) + ")"
    return head + " VALUES (" + ", ".join(values) + ")"


INSERT_SPANS: Final = text(_insert("trace_spans", SPAN_COLUMNS, {"attrs": "jsonb"}))
INSERT_LLM_CALLS: Final = text(_insert("llm_calls", LLM_CALL_COLUMNS))
INSERT_EMBEDDING_CALLS: Final = text(_insert("embedding_calls", EMBEDDING_CALL_COLUMNS))
INSERT_DROPS: Final = text(_insert("trace_drops", DROP_COLUMNS))
STATEMENT_TIMEOUT: Final = text(
    "SELECT set_config('statement_timeout', CAST(CAST(:ms AS integer) AS text), true)"
)
"""The write's bound on the server, for this transaction only (`true`: local). Not D19's role-wide
`statement_timeout`: it binds the writer's own transactions and nothing else."""

_STORED: Final[Mapping[TraceDrop, StoredDrop]] = {
    TraceDrop.QUEUE_FULL: StoredDrop.QUEUE_FULL,
    TraceDrop.WRITER_NOT_RUNNING: StoredDrop.WRITER_NOT_RUNNING,
    TraceDrop.WRITE_FAILED: StoredDrop.WRITE_FAILED,
    TraceDrop.WRITE_TIMEOUT: StoredDrop.WRITE_TIMEOUT,
}
"""The writer's own whole-request drops, as the reasons `trace_drops` stores them under."""
MAX_PENDING_CLASS_NAMES: Final = 32
"""zara, answer 5 (review of PR 12): the most distinct `app_error` class names one business keeps
pending; a further name is counted under None (still `app_error`, still counted). A bound on the
writer's memory and on one write's rows, never on the count. A proposal, not a measurement: the
app raises a handful of classes, and 32 leaves room for every one of them."""


class BusinessTransactions(Protocol):
    """`Database.business_transaction`'s shape (a test double passes its own)."""

    def business_transaction(
        self, business_id: str
    ) -> contextlib.AbstractAsyncContextManager[AsyncConnection]: ...


class TraceStore(Protocol):
    """Writes one business's rows in one transaction; `aclose` releases what it holds."""

    async def write(self, rows: TraceRows) -> None: ...

    async def aclose(self) -> None: ...


class PostgresTraceStore:
    """`TraceStore` on the writer's own engine (module docstring)."""

    def __init__(
        self,
        database: BusinessTransactions,
        *,
        statement_timeout_ms: int,
        engine: AsyncEngine | None = None,
    ) -> None:
        self._database = database
        self._timeout_ms = statement_timeout_ms
        self._engine = engine

    async def write(self, rows: TraceRows) -> None:
        async with self._database.business_transaction(rows.business_id) as connection:
            await connection.execute(STATEMENT_TIMEOUT, {"ms": self._timeout_ms})
            batches = (
                (INSERT_SPANS, rows.spans),
                (INSERT_LLM_CALLS, rows.llm_calls),
                (INSERT_EMBEDDING_CALLS, rows.embedding_calls),
                (INSERT_DROPS, rows.drops),
            )
            for statement, batch in batches:
                if batch:
                    await connection.execute(statement, list(batch))

    async def aclose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()


def open_trace_store(
    url: str, *, statement_timeout_s: float, environment: Environment
) -> PostgresTraceStore:
    """The store on its own one-connection engine (module docstring). Connects lazily; its
    connection reads the database's deployment marker first (`environment`, M10 PR 5)."""
    engine = create_api_engine(url, environment=environment, pool_size=1, max_overflow=0)
    return PostgresTraceStore(
        Database(engine),
        statement_timeout_ms=max(1, round(statement_timeout_s * 1000)),
        engine=engine,
    )


def _size(item: Traced) -> int:
    """Rows a request will be, about: its spans and its records (a batch's flush rule); an app
    error's wake-up, one drop row at most."""
    if isinstance(item, FinishedTrace):
        return len(item.spans) + len(item.records)
    if isinstance(item, UntracedError):
        return 1
    return len(item.records)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _merged(lost: Mapping[DropKey, Lost], more: Mapping[DropKey, Lost]) -> dict[DropKey, Lost]:
    """`lost` and `more` together: counts added, the earliest first and the latest last time."""
    merged = dict(lost)
    for reason, item in more.items():
        before = merged.get(reason)
        merged[reason] = item if before is None else before.plus(item)
    return merged


def _capped(lost: dict[DropKey, Lost]) -> dict[DropKey, Lost]:
    """`lost` with its `app_error` class names past the first `MAX_PENDING_CLASS_NAMES` (in its
    order) folded into the unnamed `app_error` key: the counts and windows kept, the names not."""
    named = [k for k in lost if k.reason is StoredDrop.APP_ERROR and k.error_type is not None]
    if len(named) <= MAX_PENDING_CLASS_NAMES:
        return lost
    capped = dict(lost)
    unnamed = DropKey(StoredDrop.APP_ERROR)
    for key in named[MAX_PENDING_CLASS_NAMES:]:
        item = capped.pop(key)
        before = capped.get(unnamed)
        capped[unnamed] = item if before is None else before.plus(item)
    return capped


def _requests(items: Sequence[Traced]) -> int:
    """How many of `items` are requests: an app error's wake-up is not one (module docstring)."""
    return sum(1 for item in items if not isinstance(item, UntracedError))


def _drained(queue: "asyncio.Queue[Traced] | None") -> list[Traced]:
    """Whatever is still queued, taken off the queue."""
    items: list[Traced] = []
    while queue is not None and not queue.empty():
        items.append(queue.get_nowait())
    return items


class TraceWriter:
    """The sink and its task (module docstring)."""

    def __init__(
        self,
        *,
        counts: TraceCounts,
        prices: Prices,
        queue_size: int,
        flush_rows: int,
        flush_seconds: float,
        write_timeout_s: float,
        business_level: bool,
        retention: RetentionFor = default_retention,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._counts = counts
        self._prices = prices
        self._queue_size = queue_size
        self._flush_rows = flush_rows
        self._flush_seconds = flush_seconds
        self._write_timeout_s = write_timeout_s
        self._business_level = business_level
        """KB rows from the header seam: stored only where the seam exists (local, test, ci)."""
        self._retention = retention
        self._clock = clock
        self._wall = wall
        """The wall clock of a stored drop's first and last time (never a duration)."""
        self._queue: asyncio.Queue[Traced] | None = None
        self._task: asyncio.Task[None] | None = None
        self._store: TraceStore | None = None
        self._lost: dict[str, dict[DropKey, Lost]] = {}
        """Per business, what it lost and has not been stored yet (module docstring)."""
        self._logged: Counter[TraceDrop] = Counter()
        self._logged_untraced: Counter[tuple[Untraced, str]] = Counter()
        """What `TraceCounts` held at the last log lines: the next ones log what it gained."""
        self._assembling: list[Traced] = []
        """The batch the task is gathering: taken off the queue, not yet handed to a write. A stop
        that cancels the task then writes it in the final flush, so no request is lost unseen."""
        self._waking: set[str] = set()
        """Businesses with an app error's wake-up on the queue (one each, module docstring):
        cleared as a batch holding it is handed to `_write`, and at the stop."""

    # ── The sink (the request's task) ──

    def __call__(self, trace: Traced) -> None:
        if isinstance(trace, UntracedError):
            self._app_error(trace)
            return
        queue = self._queue
        if queue is None:
            self._lose(TraceDrop.WRITER_NOT_RUNNING, 1, trace.business_id)
            return
        if isinstance(trace, BusinessRecords) and not self._business_level:
            # An unverified business (the header seam does not exist here): the log only.
            self._counts.drop(TraceDrop.RECORD_REJECTED, len(trace.records))
            return
        try:
            queue.put_nowait(trace)
        except asyncio.QueueFull:
            self._lose(TraceDrop.QUEUE_FULL, 1, trace.business_id)

    def _app_error(self, error: UntracedError) -> None:
        """An app error that left no trace: one more `app_error` for its business and class name,
        kept at once, then a wake-up on the queue if it has room (module docstring). Its class
        name is checked again here, at the stored row's boundary: a name that fails is None."""
        kept, _ = checked_attrs({"error_type": error.error_type})
        error_type = kept.get("error_type")
        key = DropKey(StoredDrop.APP_ERROR, error_type if isinstance(error_type, str) else None)
        now = self._wall()
        self._restore(error.business_id, {key: Lost(1, now, now)})
        queue = self._queue
        if queue is None or error.business_id in self._waking:  # kept; one wake-up is enough
            return
        with contextlib.suppress(asyncio.QueueFull):  # kept, as above: never counted lost
            queue.put_nowait(error)
            self._waking.add(error.business_id)

    def _lose(self, code: TraceDrop, n: int, business_id: str) -> None:
        """`n` whole requests of `business_id` dropped (`code`): counted (the task logs it later,
        never inside a request), and kept for that business's next write. None lost (a business
        with only app errors' wake-ups in a write), nothing kept."""
        if n < 1:
            return
        self._counts.drop(code, n)
        now = self._wall()
        self._restore(business_id, {DropKey(_STORED[code]): Lost(n, now, now)})

    def _restore(self, business_id: str, lost: Mapping[DropKey, Lost]) -> None:
        """`lost` back among `business_id`'s pending drops (nothing kept for nothing), with at
        most `MAX_PENDING_CLASS_NAMES` class names (module docstring)."""
        merged = _capped(_merged(self._lost.get(business_id, {}), lost))
        if merged:
            self._lost[business_id] = merged

    # ── The task ──

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, store: TraceStore) -> None:
        """Open the queue and start the task (the app's startup)."""
        self._store = store
        queue: asyncio.Queue[Traced] = asyncio.Queue(maxsize=self._queue_size)
        self._queue = queue
        self._task = asyncio.create_task(self._run(queue), name="vectapilot-trace-writer")

    async def stop(self) -> None:
        """Stop the task (waiting for it at most one write's bound), flush what it was gathering,
        what is queued and the businesses' pending drops within one write's bound, count the rest
        (the app's shutdown). Its caller's own cancel is never swallowed, and what is left is
        counted and logged even then."""
        task, self._task = self._task, None
        batch: list[Traced] = []
        try:
            if task is not None:
                task.cancel()
                # A task that ignores its cancel past the bound is left to end on its own; what
                # it holds is counted by `_write` when it does.
                await asyncio.wait({task}, timeout=self._write_timeout_s)
                if task.done() and not task.cancelled():
                    task.exception()  # a task that died: read here, never raised into a shutdown
            batch, self._assembling = self._assembling, []
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._write_timeout_s):
                    gathered, batch = batch, []  # counted by `_write` if its bound runs out
                    await self._write_safely(gathered)
                    await self.flush()
                    await self._write_all_drops()
        finally:
            queue, self._queue = self._queue, None
            left = [*batch, *self._assembling, *_drained(queue)]
            self._assembling = []
            self._waking.clear()
            for item in left:
                if not isinstance(item, UntracedError):  # a wake-up: its count is in `_lost`
                    self._lose(TraceDrop.WRITER_NOT_RUNNING, 1, item.business_id)
            self._log_drops()

    async def flush(self) -> None:
        """Write everything queued now, in batches (stop's final flush; tests)."""
        queue = self._queue
        while queue is not None and not queue.empty():
            batch: list[Traced] = []
            rows = 0
            while rows < self._flush_rows and not queue.empty():
                item = queue.get_nowait()
                batch.append(item)
                rows += _size(item)
            await self._write_safely(batch)

    async def _run(self, queue: "asyncio.Queue[Traced]") -> None:
        while True:
            await self._gather(queue)
            # No await between: a cancel never finds a batch both gathered and handed on.
            batch, self._assembling = self._assembling, []
            if batch:
                await self._write_safely(batch)
            self._log_drops()

    async def _write_safely(self, batch: Sequence[Traced]) -> None:
        """`_write`, but a bug in it never ends the task or a shutdown: the batch's requests are
        counted (its wake-ups are none: their counts stay pending). The batch's wake-ups are
        handled from here on, so their businesses may queue another, even if `_write` fails."""
        for item in batch:
            if isinstance(item, UntracedError):
                self._waking.discard(item.business_id)
        try:
            await self._write(batch)
        except Exception:
            requests = _requests(batch)
            if requests:
                self._counts.drop(TraceDrop.WRITE_FAILED, requests)

    async def _gather(self, queue: "asyncio.Queue[Traced]") -> None:
        """Gather a batch into `_assembling`: the first request, then more until about
        `flush_rows` rows or `flush_seconds` after the first (module docstring). With nothing
        queued for `flush_seconds` it returns empty-handed, so the task logs the drops counted
        elsewhere (the middleware's) even when no request reaches it."""
        try:
            async with asyncio.timeout(self._flush_seconds):
                first = await queue.get()
        except TimeoutError:
            return
        self._assembling.append(first)
        rows = _size(first)
        deadline = self._clock() + self._flush_seconds
        while rows < self._flush_rows:
            try:
                item = queue.get_nowait()
            except asyncio.QueueEmpty:
                wait = deadline - self._clock()
                if wait <= 0:
                    break
                try:
                    async with asyncio.timeout(wait):
                        item = await queue.get()
                except TimeoutError:
                    break
            self._assembling.append(item)
            rows += _size(item)

    async def _write(self, batch: Sequence[Traced]) -> None:
        """Rows per business, one transaction each (module docstring)."""
        by_business: dict[str, list[TraceRows]] = {}
        for item in batch:
            if isinstance(item, UntracedError):  # a wake-up: the business's drops, written now
                by_business.setdefault(item.business_id, [])
                continue
            try:
                rows = trace_rows(
                    item, retention=self._retention(item.business_id), prices=self._prices
                )
            except Exception:  # a bug in the mapping: the request is counted, never raised
                self._lose(TraceDrop.WRITE_FAILED, 1, item.business_id)
                continue
            if rows.records_rejected:
                self._counts.drop(TraceDrop.RECORD_REJECTED, rows.records_rejected)
            if rows.attrs_rejected:
                self._counts.drop(TraceDrop.ATTR_REJECTED, rows.attrs_rejected)
            by_business.setdefault(rows.business_id, []).append(rows)
        pending = list(by_business.items())
        try:
            while pending:
                business_id, parts = pending.pop(0)
                await self._write_business(business_id, parts)
        except asyncio.CancelledError:  # stop() during a write: what was not written is counted
            for business_id, parts in pending:
                self._lose(TraceDrop.WRITER_NOT_RUNNING, len(parts), business_id)
            raise

    async def _write_business(self, business_id: str, parts: Sequence[TraceRows]) -> None:
        """One business's requests (none for an app error's wake-up alone) and its pending drops in
        one transaction (module docstring)."""
        merged = functools.reduce(TraceRows.plus, parts, TraceRows(business_id))
        retention = self._drop_retention(business_id)
        prior = self._lost.pop(business_id, {})
        lost = prior
        if merged.records_lost:
            now = self._wall()
            lost = _merged(
                prior, {DropKey(StoredDrop.RECORDS_DROPPED): Lost(merged.records_lost, now, now)}
            )
        rows = replace(merged, drops=drop_rows(business_id, lost, retention=retention))
        if not rows.count:
            return
        try:
            failed = await self._store_rows(rows)
        except asyncio.CancelledError:  # the stop's cancel: these requests were not written
            self._restore(business_id, prior)
            self._lose(TraceDrop.WRITER_NOT_RUNNING, len(parts), business_id)
            raise
        if failed is None:
            return
        # The requests are lost whole (their records' own losses with them): counted once, as
        # requests; the drops this write carried wait for the next one.
        self._restore(business_id, prior)
        self._lose(failed, len(parts), business_id)
        if parts and failed is TraceDrop.WRITE_FAILED:  # without parts it carried the drops alone
            await self._write_drops(business_id)

    async def _write_drops(self, business_id: str) -> None:
        """`business_id`'s pending drops alone, in a transaction of their own; put back if it
        fails (never counted again: no request is lost by it). Its callers have some."""
        retention = self._drop_retention(business_id)
        lost = self._lost.pop(business_id, {})
        rows = TraceRows(business_id, drops=drop_rows(business_id, lost, retention=retention))
        try:
            failed = await self._store_rows(rows)
        except asyncio.CancelledError:
            self._restore(business_id, lost)
            raise
        if failed is not None:
            self._restore(business_id, lost)

    async def _write_all_drops(self) -> None:
        """Every business's pending drops (the stop's, after the final flush)."""
        for business_id in list(self._lost):
            await self._write_drops(business_id)

    def _drop_retention(self, business_id: str) -> Retention:
        """The business's retention for its drop rows; the default if its source fails, so a bug
        there never costs a drop count."""
        try:
            return self._retention(business_id)
        except Exception:
            return DEFAULT_RETENTION

    async def _store_rows(self, rows: TraceRows) -> TraceDrop | None:
        """`rows` in one transaction within one write's bound: None, or why not (the caller
        counts it)."""
        store = self._store
        if store is None:  # never started
            return TraceDrop.WRITER_NOT_RUNNING
        try:
            async with asyncio.timeout(self._write_timeout_s):
                await store.write(rows)
        except TimeoutError:
            return TraceDrop.WRITE_TIMEOUT
        except Exception:  # refused, unreachable, an unsafe role: never formatted
            return TraceDrop.WRITE_FAILED
        return None

    def _log_drops(self) -> None:
        """What `TraceCounts` gained since the last lines: one `trace_dropped` line per code and
        one `trace_untraced` line per reason and route (the task's alone, module docstring)."""
        dropped = self._counts.dropped()
        for code in sorted(dropped):
            gained = dropped[code] - self._logged[code]
            if gained > 0:
                extra = {"reason": code.value, "count": gained, "unit": DROP_UNITS[code]}
                logger.warning(TRACE_DROPPED, extra=extra)
        self._logged = Counter(dropped)
        untraced = self._counts.untraced_counts()
        for key in sorted(untraced):
            gained = untraced[key] - self._logged_untraced[key]
            if gained > 0:
                reason, route = key
                extra = {"reason": reason.value, "route": route, "count": gained}
                logger.info(TRACE_UNTRACED, extra=extra)
        self._logged_untraced = Counter(untraced)
