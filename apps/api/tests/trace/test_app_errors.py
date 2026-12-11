"""M10 PR 12 (D28 (a)): app errors that leave no trace, counted per business (O1, O3, noah F2 (c)).

A request an exception ends before its response starts has no trace id, so no span of it is
stored. `TraceRoot` hands the sink its verified business and the exception's class name
(`UntracedError`), nothing else; the writer keeps it as that business's pending `app_error` drop at
once (so a full queue never loses it) and writes it in the next batch. Here, without a database:
what the middleware hands on and when it hands nothing; that the request's own exception is never
changed; the writer's exact counts, its business scope and its failures; and the purge's statement.
Against Postgres: tests/trace/test_app_errors_db.py and tests/test_migration_0013.py.
"""

import asyncio
from collections.abc import Callable, Sequence
from typing import Final
from uuid import UUID

import pytest

from tests.trace.records import BUSINESS, OTHER
from tests.trace.sinks import MemorySink
from tests.trace.stores import MemoryStore
from tests.trace.test_middleware import (
    OTHER_TRACE,
    ROUTE,
    SESSION,
    TEXT,
    TRACE,
    Server,
    body,
    customer,
    http_scope,
    sending,
    start,
)
from tests.trace.test_writer import NOW, make_writer, trace
from vectapilot_api.trace import writer as writer_module
from vectapilot_api.trace.context import TraceCounts, bind_business, bind_customer_session
from vectapilot_api.trace.context import _append_record as append_record
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.purge import PURGE_STATEMENTS
from vectapilot_api.trace.rows import TraceRows
from vectapilot_api.trace.types import (
    RecordKind,
    Traced,
    TraceDrop,
    TraceSink,
    Untraced,
    UntracedError,
)

pytestmark = pytest.mark.anyio
CLINIC: Final = "clinic-a"
"""`test_middleware.customer`'s business."""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Crash(Exception):
    """An app's own exception (its message is the canary text)."""


Before = Callable[[], object] | None


async def crash(
    before: Before = None, *, error: BaseException | None = None, sink: TraceSink | None = None
) -> tuple[MemorySink, TraceCounts, BaseException]:
    """A request whose app runs `before`, then raises `error` before any response started."""
    memory = MemorySink()
    counts = TraceCounts()
    raised = error or Crash(TEXT)

    def run_before() -> None:
        if before is not None:
            before()

    app = sending(before=run_before, error=raised)
    root = TraceRoot(app, sink=sink or memory, counts=counts, cap=256)
    with pytest.raises(BaseException) as caught:
        await root(http_scope(), Server().receive, Server().send)
    return memory, counts, caught.value


def records_of(*businesses: object) -> Callable[[], None]:
    """A `before` that emits one guard record per business named, without binding any."""

    def emit() -> None:
        for business in businesses:
            append_record(RecordKind.GUARD, {"business_id": business, "trace_id": None})

    return emit


def records_with_trace_ids(*trace_ids: object) -> Callable[[], None]:
    """A `before` that emits one guard record of `BUSINESS` per trace id named."""

    def emit() -> None:
        for trace_id in trace_ids:
            append_record(RecordKind.GUARD, {"business_id": BUSINESS, "trace_id": trace_id})

    return emit


def bound_and_a_record_naming_another() -> None:
    customer()
    append_record(RecordKind.GUARD, {"business_id": OTHER})


def bound_to_two_businesses() -> None:
    customer()
    bind_business(OTHER)


def two_sessions() -> None:
    bind_customer_session(CLINIC, UUID(int=1))
    bind_customer_session(CLINIC, UUID(int=2))


# ── The middleware: a business and a class name, or nothing ───────────────────────────────────


async def test_a_crashed_customer_request_hands_on_its_business_and_class_name_alone() -> None:
    memory, counts, raised = await crash(customer)

    assert isinstance(raised, Crash) and raised.args == (TEXT,)  # the app's own, unchanged
    assert memory.errors == [UntracedError(CLINIC, "Crash")]
    assert (memory.traces, memory.business_level) == ([], [])
    assert counts.untraced_counts() == {(Untraced.APP_ERROR, ROUTE): 1}  # the log line stays
    assert counts.dropped() == {}
    assert TEXT not in repr(memory.errors) and str(SESSION) not in repr(memory.errors)


async def test_a_crashed_staff_request_counts_for_its_business() -> None:
    memory, _, _ = await crash(lambda: bind_business(OTHER), error=KeyError(TEXT))

    assert memory.errors == [UntracedError(OTHER, "KeyError")]


async def test_a_crash_whose_one_business_only_its_records_name_counts_for_it() -> None:
    # As a traced request's business (`_business`): every record names the same valid one.
    memory, _, _ = await crash(records_of(BUSINESS, BUSINESS))

    assert memory.errors == [UntracedError(BUSINESS, "Crash")]


async def test_a_crash_whose_records_name_one_trace_id_counts_for_its_business() -> None:
    # zara N1: the positive control for the two-trace-id case below.
    memory, _, _ = await crash(records_with_trace_ids(TRACE, TRACE))

    assert memory.errors == [UntracedError(BUSINESS, "Crash")]


@pytest.mark.parametrize(
    "before",
    [
        pytest.param(None, id="no business"),
        pytest.param(records_of(BUSINESS, OTHER), id="records name two"),
        pytest.param(records_of("Not A Business!"), id="a malformed one"),
        pytest.param(records_of(None), id="a record naming none"),
        pytest.param(bound_and_a_record_naming_another, id="bound, a record naming another"),
        pytest.param(bound_to_two_businesses, id="bound twice: mismatched"),
        pytest.param(two_sessions, id="two sessions: mismatched"),
        # zara N1: `_business`'s rule, records naming two trace ids (or one and none).
        pytest.param(records_with_trace_ids(TRACE, OTHER_TRACE), id="records name two traces"),
        pytest.param(records_with_trace_ids(TRACE, None), id="a trace id and none"),
    ],
)
async def test_a_crash_without_one_verified_business_stays_a_log_line(before: Before) -> None:
    memory, counts, _ = await crash(before)

    assert memory.errors == []
    assert counts.untraced_counts() == {(Untraced.APP_ERROR, ROUTE): 1}
    # zara S2: decided, never a middleware failure (a broken check would count
    # `middleware_error` and hand nothing on for the wrong reason).
    assert counts.dropped() == {}


async def test_a_class_name_outside_the_allow_list_is_counted_without_it() -> None:
    long_named = type("E" * 101, (Exception,), {})

    memory, counts, _ = await crash(customer, error=long_named(TEXT))

    assert memory.errors == [UntracedError(CLINIC, None)]
    assert counts.dropped() == {TraceDrop.ATTR_REJECTED: 1}


@pytest.mark.parametrize("traced", [True, False], ids=["with a trace id", "without one"])
async def test_an_exception_after_the_response_started_is_never_an_untraced_error(
    traced: bool,
) -> None:
    # Traced (its root has `error_type`) or `no_trace_id`: neither is an app error with no trace.
    memory, counts = MemorySink(), TraceCounts()
    headers = start() if traced else start(trace=None)
    app = sending(headers, body(more=True), before=customer, error=Crash(TEXT))
    root = TraceRoot(app, sink=memory, counts=counts, cap=256)

    with pytest.raises(Crash):
        await root(http_scope(), Server().receive, Server().send)

    assert memory.errors == []
    assert [t.trace_id for t in memory.traces] == ([TRACE] if traced else [])
    if not traced:
        assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, ROUTE): 1}


async def test_a_sink_that_fails_on_the_count_never_changes_the_requests_exception() -> None:
    # O3: the request ends with its own exception, the very object; the sink's is counted.
    def failing(item: Traced) -> None:
        raise RuntimeError(TEXT)

    error = Crash(TEXT)
    _, counts, raised = await crash(customer, error=error, sink=failing)

    assert raised is error
    assert counts.dropped() == {TraceDrop.SINK_ERROR: 1}


# ── The writer: exact counts, per business, never a lost request ───────────────────────────────


def app_errors(store: MemoryStore) -> list[tuple[object, ...]]:
    """Every stored `app_error` row, as (business, class name, count)."""
    return [
        (row["business_id"], row["error_type"], row["count"])
        for row in store.drops()
        if row["reason"] == "app_error"
    ]


async def test_an_app_error_is_stored_for_its_business_in_the_next_batch() -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts)
    await writer.start(store)

    writer(UntracedError(BUSINESS, "ValueError"))
    await writer.flush()  # the wake-up: no trace of the business needed

    [rows] = store.written
    assert rows.business_id == BUSINESS
    assert (rows.spans, rows.llm_calls, rows.embedding_calls) == ((), (), ())
    assert rows.drops == (
        {
            "business_id": BUSINESS,
            "reason": "app_error",
            "count": 1,
            "first_at": NOW,
            "last_at": NOW,
            "retention_days": 90,
            "error_type": "ValueError",
        },
    )
    await writer.stop()
    assert store.calls == 1 and counts.dropped() == {}  # stored once; nothing was lost


async def test_concurrent_app_errors_add_up_exactly_even_when_the_queue_is_full() -> None:
    # The count is kept in the sink (the event loop's thread, no await inside), the queue only
    # wakes the task: 100 errors from 100 tasks over a 2-slot queue are all counted, none as a
    # lost request.
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts, queue_size=2)
    await writer.start(store)

    async def request(n: int) -> None:
        await asyncio.sleep(0)
        writer(UntracedError(BUSINESS if n % 2 else OTHER, "KeyError" if n % 5 else "ValueError"))

    await asyncio.gather(*(request(n) for n in range(100)))
    await writer.stop()

    totals: dict[tuple[object, object], int] = {}
    for business, error_type, count in app_errors(store):
        assert isinstance(count, int)
        totals[business, error_type] = totals.get((business, error_type), 0) + count
    assert totals == {
        (BUSINESS, "KeyError"): 40,
        (BUSINESS, "ValueError"): 10,
        (OTHER, "KeyError"): 40,
        (OTHER, "ValueError"): 10,
    }
    assert counts.dropped() == {}


async def test_each_business_writes_its_own_app_errors_alone() -> None:
    store = MemoryStore()
    writer = make_writer()
    await writer.start(store)

    writer(UntracedError(BUSINESS, "KeyError"))
    writer(UntracedError(OTHER, "ValueError"))
    writer(trace(OTHER))
    await writer.flush()
    await writer.stop()

    by_business = {rows.business_id: rows for rows in store.written}
    assert set(by_business) == {BUSINESS, OTHER}
    for business, rows in by_business.items():
        assert {row["business_id"] for row in rows.drops} == {business}
    assert [(r["reason"], r["error_type"]) for r in by_business[BUSINESS].drops] == [
        ("app_error", "KeyError")
    ]
    assert [(r["reason"], r["error_type"]) for r in by_business[OTHER].drops] == [
        ("app_error", "ValueError")
    ]
    assert len(by_business[OTHER].spans) == 4  # beside the business's own trace, one write


async def test_an_app_error_before_the_start_is_kept_and_never_a_lost_request() -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts)

    writer(UntracedError(BUSINESS, "KeyError"))  # no queue yet: kept, no wake-up
    await writer.start(store)
    await writer.stop()  # written by the stop with the business's pending drops

    assert app_errors(store) == [(BUSINESS, "KeyError", 1)]
    assert counts.dropped() == {}


async def test_a_refused_write_keeps_the_app_error_for_the_businesss_next_write() -> None:
    counts = TraceCounts()
    store = MemoryStore(fail_first=1)
    writer = make_writer(counts)
    await writer.start(store)

    writer(UntracedError(BUSINESS, "KeyError"))
    await writer.flush()  # refused: the count is put back, no second transaction for it alone

    assert (store.written, store.calls) == ([], 1)
    assert counts.dropped() == {}  # a wake-up is not a request: nothing was lost
    writer(trace(BUSINESS))
    await writer.flush()
    await writer.stop()
    [rows] = store.written
    assert len(rows.spans) == 4 and app_errors(store) == [(BUSINESS, "KeyError", 1)]


async def test_wake_ups_left_queued_at_the_stop_are_never_counted_as_lost_requests() -> None:
    # One item per batch and a store that hangs: the task hangs on the first wake-up, the stop's
    # final flush on the next, and its bound runs out with the rest still queued. Those are
    # wake-ups, not requests: their counts are the business's pending drops already.
    counts = TraceCounts()
    store = MemoryStore(hang=True)
    writer = make_writer(counts, flush_rows=1, write_timeout_s=0.05)
    await writer.start(store)

    for _ in range(5):
        writer(UntracedError(BUSINESS, "KeyError"))
    await asyncio.sleep(0.01)  # the task takes the first and hangs on its write
    async with asyncio.timeout(5):
        await writer.stop()

    assert store.calls >= 2  # the task's write and the final flush's, both hung
    assert counts.dropped() == {}


async def test_the_writer_checks_the_class_name_again_before_it_becomes_a_row() -> None:
    # A sink caller other than `TraceRoot` (or a bug in it) cannot store a message: the stored
    # row's boundary re-runs the allow-list, and a failing name is stored as None.
    store = MemoryStore()
    writer = make_writer()
    await writer.start(store)

    writer(UntracedError(BUSINESS, TEXT))
    writer(UntracedError(BUSINESS, None))
    await writer.stop()

    assert app_errors(store) == [(BUSINESS, None, 2)]
    assert TEXT not in repr(store.written)


class SlowStore(MemoryStore):
    """A store whose every write takes a moment (the task is busy while requests arrive)."""

    async def write(self, rows: TraceRows) -> None:
        await asyncio.sleep(0.01)
        await super().write(rows)


async def test_a_burst_of_crashes_takes_one_queue_slot_and_never_costs_another_business() -> None:
    # zara S1: one wake-up per business at a time. Five slots: one trace, one wake-up for the
    # five crashes, one more trace; no `queue_full`, both traces stored, the count exactly five.
    counts = TraceCounts()
    store = SlowStore()
    writer = make_writer(counts, queue_size=5)
    await writer.start(store)

    writer(trace(OTHER))
    for _ in range(5):
        writer(UntracedError(BUSINESS, "KeyError"))
    writer(trace(OTHER))
    await writer.stop()

    assert counts.dropped() == {}
    assert sum(len(rows.spans) for rows in store.written if rows.business_id == OTHER) == 2 * 4
    assert app_errors(store) == [(BUSINESS, "KeyError", 5)]


async def test_a_business_queues_a_new_wake_up_once_the_task_took_the_last() -> None:
    store = MemoryStore()
    writer = make_writer(queue_size=5)
    await writer.start(store)

    writer(UntracedError(BUSINESS, "KeyError"))
    await writer.flush()
    writer(UntracedError(BUSINESS, "KeyError"))
    await writer.flush()  # written now, not left for the stop
    assert app_errors(store) == [(BUSINESS, "KeyError", 1), (BUSINESS, "KeyError", 1)]
    await writer.stop()
    assert store.calls == 2


async def test_a_failing_write_of_wake_ups_alone_counts_no_lost_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara N2: a bug in `_write` on a batch of wake-ups only: no request was in it, so nothing
    # is counted `write_failed`; the counts stay pending and the stop writes them once.
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts)
    await writer.start(store)
    real = writer_module.TraceWriter._write
    calls: list[int] = []

    async def failing_once(self: writer_module.TraceWriter, batch: Sequence[Traced]) -> None:
        calls.append(len(batch))
        if len(calls) == 1:
            raise RuntimeError(TEXT)
        await real(self, batch)

    monkeypatch.setattr(writer_module.TraceWriter, "_write", failing_once)
    writer(UntracedError(BUSINESS, "KeyError"))
    await writer.flush()

    assert calls == [1] and counts.dropped() == {}
    writer(UntracedError(BUSINESS, "KeyError"))  # its business may wake the task again
    await writer.flush()
    await writer.stop()
    assert [n for n in calls if n] == [1, 1]  # the stop's own empty batch aside
    assert app_errors(store) == [(BUSINESS, "KeyError", 2)]


def class_name(n: int) -> str:
    return f"Error{n:02d}"


async def test_past_the_cap_new_class_names_are_counted_without_their_name() -> None:
    # zara, answer 5: at most `MAX_PENDING_CLASS_NAMES` names pending per business; the rest are
    # counted under None, and a name already pending keeps its own count.
    cap = writer_module.MAX_PENDING_CLASS_NAMES
    store = MemoryStore()
    writer = make_writer()
    for n in range(cap + 8):  # before the start: all pending at once
        writer(UntracedError(BUSINESS, class_name(n)))
    writer(UntracedError(BUSINESS, class_name(0)))  # already pending: its own count
    writer(UntracedError(OTHER, class_name(99)))  # another business has its own room
    await writer.start(store)
    await writer.stop()

    stored = app_errors(store)
    named = [row for row in stored if row[0] == BUSINESS and row[1] is not None]
    assert cap == 32 and len(named) == cap
    assert (BUSINESS, class_name(0), 2) in named
    assert (BUSINESS, None, 8) in stored and (OTHER, class_name(99), 1) in stored
    assert sum(count for _, _, count in stored if isinstance(count, int)) == cap + 8 + 2


async def test_the_cap_holds_when_a_refused_write_puts_its_counts_back() -> None:
    cap = writer_module.MAX_PENDING_CLASS_NAMES
    store = MemoryStore(fail_first=1)
    writer = make_writer()
    await writer.start(store)

    for n in range(30):
        writer(UntracedError(BUSINESS, class_name(n)))
    await writer.flush()  # refused: the 30 go back
    for n in range(30, 60):
        writer(UntracedError(BUSINESS, class_name(n)))
    await writer.stop()

    stored = app_errors(store)
    assert len([row for row in stored if row[1] is not None]) == cap
    assert (BUSINESS, None, 60 - cap) in stored


# ── The purge (owner, by hand) ─────────────────────────────────────────────────────────────────


def test_the_purge_deletes_expired_drops_whatever_their_reason() -> None:
    # Retention as every stored drop: the purge's statement filters by business and expiry only,
    # never by reason, so `app_error` rows go with the rest (red with a reason clause).
    statement = dict(PURGE_STATEMENTS)["trace_drops"].text

    assert statement == (
        "DELETE FROM trace_drops WHERE business_id = :business_id AND expires_at < now()"
    )
