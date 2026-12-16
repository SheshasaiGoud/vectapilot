"""M9 PR 2: the writer (D2 (a), O2, O3, P3, zara Z1, sofia 11, 12).

Off the request path: the sink only puts a request on a bounded queue; a task writes batches, one
transaction per business, each write bounded; every failure drops and counts, and is logged by the
task as `trace_dropped` (counts only), never inside a request. What a business lost is stored for
it in its next write (`trace_drops`, noah F2). No real sleep of P3's 1 s flush: tests flush
explicitly, or give the task a short flush. Each await that a regression could hang is bounded
(`asyncio.timeout(5)`): no plugin times a test out, so a hang would only end at CI's job limit.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

import pytest
from sqlalchemy.pool import QueuePool

from tests.trace.records import (
    BUSINESS,
    OTHER,
    embedding_call,
    entry,
    finished,
    kb_records,
    llm_call,
)
from tests.trace.stores import MemoryStore
from vectapilot_api.db import Database, reset_business_on_return
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.runner import EmbeddingCallRecord
from vectapilot_api.gateway.types import CallRecord
from vectapilot_api.trace import writer as writer_module
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.rows import (
    DropKey,
    Lost,
    Retention,
    TraceRows,
    catalog_prices,
    drop_rows,
)
from vectapilot_api.trace.types import (
    DROP_UNITS,
    STORED_DROP_UNITS,
    RecordKind,
    StoredDrop,
    Traced,
    TraceDrop,
    Untraced,
)
from vectapilot_api.trace.writer import (
    DROP_COLUMNS,
    EMBEDDING_CALL_COLUMNS,
    INSERT_DROPS,
    INSERT_EMBEDDING_CALLS,
    INSERT_LLM_CALLS,
    INSERT_SPANS,
    LLM_CALL_COLUMNS,
    SPAN_COLUMNS,
    STATEMENT_TIMEOUT,
    TRACE_DROPPED,
    TRACE_UNTRACED,
    PostgresTraceStore,
    TraceWriter,
    open_trace_store,
)

pytestmark = pytest.mark.anyio
PRICES: Final = catalog_prices(load_embedding_catalog())
NOW: Final = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def make_writer(
    counts: TraceCounts | None = None,
    *,
    queue_size: int = 10,
    flush_rows: int = 1_000,
    flush_seconds: float = 30.0,
    write_timeout_s: float = 2.0,
    business_level: bool = True,
    retention: Any = None,
) -> TraceWriter:
    kwargs: dict[str, Any] = {} if retention is None else {"retention": retention}
    return TraceWriter(
        counts=counts or TraceCounts(),
        prices=PRICES,
        queue_size=queue_size,
        flush_rows=flush_rows,
        flush_seconds=flush_seconds,
        write_timeout_s=write_timeout_s,
        business_level=business_level,
        wall=lambda: NOW,
        **kwargs,
    )


def trace(business: str = BUSINESS) -> Traced:
    return finished(
        entry(RecordKind.LLM_CALL, llm_call(business)),
        entry(RecordKind.EMBEDDING_CALL, embedding_call(business)),
        business=business,
    )


def dropped_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [
        {"reason": r.reason, "count": r.count, "unit": r.unit}  # type: ignore[attr-defined]
        for r in caplog.records
        if r.getMessage() == TRACE_DROPPED
    ]


def untraced_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [
        {"reason": r.reason, "route": r.route, "count": r.count}  # type: ignore[attr-defined]
        for r in caplog.records
        if r.getMessage() == TRACE_UNTRACED
    ]


def stored(rows: TraceRows) -> list[tuple[object, object]]:
    """A write's `trace_drops` rows, as (reason, count)."""
    return [(drop["reason"], drop["count"]) for drop in rows.drops]


# ── The sink: never waits, never raises ──────────────────────────────────────────────────────


async def test_a_trace_before_the_start_or_after_the_stop_is_dropped_and_counted() -> None:
    counts = TraceCounts()
    writer = make_writer(counts)

    writer(trace())
    await writer.start(MemoryStore())
    await writer.stop()
    writer(trace())

    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 2}
    assert not writer.running


async def test_a_full_queue_drops_and_counts_and_the_task_logs_it_later(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts, queue_size=2)
    await writer.start(store)
    caplog.set_level(logging.WARNING, logger="vectapilot_api.trace")

    for _ in range(5):
        writer(trace())  # no await in between: the task has not run yet

    assert counts.dropped() == {TraceDrop.QUEUE_FULL: 3}
    assert dropped_lines(caplog) == []  # never logged inside the request
    await writer.stop()
    [rows] = store.written  # two traces, one write, and what the business lost (noah F2 (c))
    assert len(rows.spans) + len(rows.llm_calls) + len(rows.embedding_calls) == 2 * 6
    assert stored(rows) == [("queue_full", 3)]
    assert dropped_lines(caplog) == [{"reason": "queue_full", "count": 3, "unit": "requests"}]


async def test_business_level_rows_outside_the_header_seam_are_refused() -> None:
    counts = TraceCounts()
    writer = make_writer(counts, business_level=False)
    store = MemoryStore()
    await writer.start(store)

    writer(kb_records(n=2))
    await writer.stop()

    assert store.written == [] and counts.dropped() == {TraceDrop.RECORD_REJECTED: 2}


async def test_a_stop_without_a_start_and_a_write_before_it_count_and_change_nothing() -> None:
    counts = TraceCounts()
    writer = make_writer(counts)

    await writer._write([trace()])  # no store yet: nothing written, counted
    await writer.stop()

    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 1}


async def test_business_level_records_that_all_fail_store_only_their_loss() -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts)
    await writer.start(store)
    [one] = kb_records(n=1).records
    broken = type(one)(one.kind, one.parent_span_id, 1.0, {"operation": "kb-ingest"}, 1)

    writer(type(kb_records())(BUSINESS, (broken,)))
    await writer.flush()
    await writer.stop()

    assert counts.dropped() == {TraceDrop.RECORD_REJECTED: 1}
    [rows] = store.written  # no row to store, but the business is told what it lost
    assert rows.count == 1 and stored(rows) == [("records_dropped", 1)]


# ── Batches: one transaction per business ───────────────────────────────────────────────────


async def test_a_flush_writes_one_transaction_per_business() -> None:
    store = MemoryStore()
    writer = make_writer()
    await writer.start(store)

    writer(trace(BUSINESS))
    writer(trace(OTHER))
    writer(trace(BUSINESS))
    writer(kb_records(BUSINESS))
    await writer.flush()

    assert [rows.business_id for rows in store.written] == [BUSINESS, OTHER]
    mine, theirs = store.written
    assert (len(mine.spans), len(mine.llm_calls), len(mine.embedding_calls)) == (8, 2, 4)
    assert (len(theirs.spans), len(theirs.llm_calls), len(theirs.embedding_calls)) == (4, 1, 1)
    await writer.stop()
    assert store.closed is False  # the store is the lifespan's to close


async def test_the_task_writes_a_batch_once_it_holds_enough_rows() -> None:
    store = MemoryStore()
    writer = make_writer(flush_rows=8, flush_seconds=30.0)
    await writer.start(store)

    writer(trace())  # 4 rows' worth (2 spans, 2 records)
    await asyncio.sleep(0)
    assert store.written == []  # waiting for more
    writer(trace())
    for _ in range(20):
        await asyncio.sleep(0)
        if store.written:
            break

    assert len(store.written) == 1 and store.written[0].count == 12
    await writer.stop()


async def test_a_batch_whose_time_was_up_on_the_task_clock_is_written_without_waiting() -> None:
    store = MemoryStore()
    ticks = iter([0.0, 100.0])  # the deadline, then a reading past it
    writer = TraceWriter(
        counts=TraceCounts(),
        prices=PRICES,
        queue_size=10,
        flush_rows=1_000,
        flush_seconds=1.0,
        write_timeout_s=2.0,
        business_level=True,
        clock=lambda: next(ticks, 100.0),
    )
    await writer.start(store)

    writer(trace())
    for _ in range(20):
        await asyncio.sleep(0)
        if store.written:
            break

    assert len(store.written) == 1
    await writer.stop()


async def test_the_task_writes_a_short_batch_when_its_time_is_up() -> None:
    store = MemoryStore()
    writer = make_writer(flush_rows=1_000, flush_seconds=0.01)
    await writer.start(store)

    writer(trace())
    for _ in range(200):
        await asyncio.sleep(0.005)
        if store.written:
            break

    assert len(store.written) == 1
    await writer.stop()


async def test_retention_is_per_business() -> None:
    store = MemoryStore()

    def retention(business_id: str) -> Retention:
        return Retention(spans=3, calls=7) if business_id == OTHER else Retention()

    writer = make_writer(retention=retention)
    await writer.start(store)
    writer(trace(BUSINESS))
    writer(trace(OTHER))
    await writer.flush()
    await writer.stop()

    by_business = {rows.business_id: rows for rows in store.written}
    assert {s["retention_days"] for s in by_business[OTHER].spans} == {3}
    assert {r["retention_days"] for r in by_business[OTHER].llm_calls} == {7}
    assert {s["retention_days"] for s in by_business[BUSINESS].spans} == {14}


async def test_rejected_records_and_attributes_are_counted() -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts)
    await writer.start(store)
    bad = entry(RecordKind.TOOL_CALL, {"business_id": BUSINESS, "trace_id": None})  # no duration
    odd = entry(RecordKind.TOOL_CALL)
    odd = type(odd)(odd.kind, odd.parent_span_id, 1.0, dict(odd.fields) | {"tool": "rm_rf"}, 3)

    writer(finished(bad, odd))
    await writer.flush()
    await writer.stop()

    assert counts.dropped() == {TraceDrop.RECORD_REJECTED: 1, TraceDrop.ATTR_REJECTED: 1}
    assert [s["name"] for s in store.spans()] == ["http.request", "turn", "tool_call"]


# ── Failures: dropped, counted, logged by the task (O3) ──────────────────────────────────────


async def test_a_refused_write_drops_that_businesss_traces_and_the_task_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts = TraceCounts()
    store = MemoryStore(fail=OSError("connection refused: zq9tracecanary"))
    writer = make_writer(counts, flush_seconds=0.01)
    await writer.start(store)
    caplog.set_level(logging.WARNING, logger="vectapilot_api.trace")

    writer(trace())
    writer(trace(OTHER))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if sum(counts.dropped().values()) == 2:
            break
    assert writer.running  # the task survives
    await writer.stop()

    assert counts.dropped() == {TraceDrop.WRITE_FAILED: 2}
    assert dropped_lines(caplog) == [{"reason": "write_failed", "count": 2, "unit": "requests"}]
    assert "zq9tracecanary" not in caplog.text  # never an error's message


async def test_a_hung_write_ends_at_its_bound_and_is_counted() -> None:
    counts = TraceCounts()
    store = MemoryStore(hang=True)
    writer = make_writer(counts, write_timeout_s=0.02)
    await writer.start(store)

    writer(trace())
    async with asyncio.timeout(5):  # mutation W5: without the bound this hangs, never fails
        await writer.flush()
        await writer.stop()

    assert counts.dropped() == {TraceDrop.WRITE_TIMEOUT: 1}


async def test_a_bug_in_the_mapping_is_counted_and_the_task_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = TraceCounts()
    store = MemoryStore()
    writer = make_writer(counts, flush_seconds=0.01)

    def broken(item: Traced, **kwargs: object) -> TraceRows:
        raise RuntimeError("a bug")

    monkeypatch.setattr(writer_module, "trace_rows", broken)
    await writer.start(store)
    writer(trace())
    await writer.flush()
    await writer.stop()

    assert counts.dropped() == {TraceDrop.WRITE_FAILED: 1}
    [rows] = store.written  # the business's loss alone, at the stop
    assert rows.spans == () and stored(rows) == [("write_failed", 1)]


async def test_a_bug_in_the_write_path_never_ends_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = TraceCounts()
    writer = make_writer(counts, flush_seconds=0.01)

    async def broken(batch: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(writer, "_write", broken)
    await writer.start(MemoryStore())
    writer(trace())
    for _ in range(200):
        await asyncio.sleep(0.005)
        if counts.dropped():
            break

    assert writer.running and counts.dropped() == {TraceDrop.WRITE_FAILED: 1}
    await writer.stop()


async def test_a_dead_task_fills_the_queue_and_every_later_trace_is_counted() -> None:
    counts = TraceCounts()
    writer = make_writer(counts, queue_size=1)
    await writer.start(MemoryStore())
    assert writer._task is not None
    writer._task.cancel()
    await asyncio.sleep(0)

    for _ in range(3):
        writer(trace())

    assert counts.dropped() == {TraceDrop.QUEUE_FULL: 2}
    await writer.stop()


# ── The stop: a bounded final flush, nothing lost unseen ─────────────────────────────────────


async def test_the_stop_writes_the_batch_the_task_was_gathering() -> None:
    store = MemoryStore()
    writer = make_writer(flush_rows=1_000, flush_seconds=30.0)
    await writer.start(store)

    writer(trace())
    await asyncio.sleep(0)  # the task took it and waits for more
    await asyncio.sleep(0)
    await writer.stop()

    assert len(store.written) == 1


async def test_a_stop_during_one_businesss_write_counts_the_businesses_still_waiting() -> None:
    counts = TraceCounts()
    store = MemoryStore(hang_first=True)
    writer = make_writer(counts, flush_rows=1_000, flush_seconds=0.01, write_timeout_s=5.0)
    await writer.start(store)
    writer(trace(BUSINESS))
    writer(trace(OTHER))  # one batch: BUSINESS's write hangs, OTHER's waits behind it
    for _ in range(200):
        await asyncio.sleep(0.005)
        if store.calls:
            break

    async with asyncio.timeout(5):
        await writer.stop()

    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 2}
    by_business = {rows.business_id: stored(rows) for rows in store.written}
    assert by_business == {
        BUSINESS: [("writer_not_running", 1)],
        OTHER: [("writer_not_running", 1)],
    }


async def test_a_request_with_nothing_to_store_is_never_a_write() -> None:
    store = MemoryStore()
    writer = make_writer()
    await writer.start(store)

    writer(type(kb_records())(BUSINESS, ()))  # no records, nothing lost
    await writer.flush()
    await writer.stop()

    assert store.calls == 0


async def test_a_stop_during_a_write_counts_what_was_not_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts = TraceCounts()
    store = MemoryStore(hang_first=True)
    writer = make_writer(counts, flush_rows=1, write_timeout_s=0.5)
    caplog.set_level(logging.WARNING, logger="vectapilot_api.trace")
    writer(trace(BUSINESS))  # before the start: lost, and kept for the business
    await writer.start(store)

    writer(trace(BUSINESS))
    writer(trace(OTHER))
    for _ in range(20):  # the task is inside its first write, which hangs
        await asyncio.sleep(0)
    async with asyncio.timeout(5):  # mutation W6: a swallowed cancel hangs here, never fails
        await writer.stop()  # cancels it: counted; the final flush writes the queued one

    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 2}
    # The queued trace, then the business's losses alone: the one before the start (carried by
    # the cancelled write, so put back) and the cancelled one.
    other, mine = store.written
    assert (other.business_id, other.drops) == (OTHER, ())
    assert (mine.business_id, mine.spans, stored(mine)) == (
        BUSINESS,
        (),
        [("writer_not_running", 2)],
    )
    assert dropped_lines(caplog) == [
        {"reason": "writer_not_running", "count": 2, "unit": "requests"}
    ]


async def test_the_final_flush_is_bounded_and_counts_the_rest() -> None:
    counts = TraceCounts()
    store = MemoryStore(hang=True)
    writer = make_writer(counts, queue_size=5, flush_rows=1, write_timeout_s=0.05)
    await writer.start(store)
    assert writer._task is not None
    writer._task.cancel()  # nothing written before the stop
    await asyncio.sleep(0)

    for _ in range(3):
        writer(trace())
    await writer.stop()

    # The first write times out at its own bound; the flush's whole bound (the same) ends the
    # second mid-write; the third never started.
    assert sum(counts.dropped().values()) == 3
    assert set(counts.dropped()) <= {TraceDrop.WRITE_TIMEOUT, TraceDrop.WRITER_NOT_RUNNING}


async def test_a_stop_waits_at_most_one_bound_for_a_task_that_ignores_its_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara 5: `stop` no longer waits for the task without a bound.
    release = asyncio.Event()

    async def stubborn(self: TraceWriter, queue: object) -> None:
        with contextlib.suppress(asyncio.CancelledError):  # ignores the stop's cancel
            await asyncio.Event().wait()
        await release.wait()

    monkeypatch.setattr(TraceWriter, "_run", stubborn)
    writer = make_writer(write_timeout_s=0.05)
    await writer.start(MemoryStore())
    task = writer._task
    assert task is not None
    await asyncio.sleep(0)

    async with asyncio.timeout(5):
        await writer.stop()

    assert not task.done() and not writer.running
    release.set()
    await task


async def test_a_stop_whose_caller_is_cancelled_still_counts_and_logs_what_is_left(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Mutation 7: the stop's tail runs even when its own caller is cancelled.
    release = asyncio.Event()

    async def stubborn(self: TraceWriter, queue: object) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        await release.wait()

    monkeypatch.setattr(TraceWriter, "_run", stubborn)
    counts = TraceCounts()
    writer = make_writer(counts, write_timeout_s=5.0)
    caplog.set_level(logging.WARNING, logger="vectapilot_api.trace")
    await writer.start(MemoryStore())
    task = writer._task
    assert task is not None
    writer(trace())
    writer(trace(OTHER))

    stopping = asyncio.create_task(writer.stop())
    await asyncio.sleep(0.01)  # waiting for the stubborn task
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping

    assert writer._queue is None
    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 2}
    assert dropped_lines(caplog) == [
        {"reason": "writer_not_running", "count": 2, "unit": "requests"}
    ]
    writer(trace())  # after the stop: counted, never queued without a task
    assert counts.dropped() == {TraceDrop.WRITER_NOT_RUNNING: 3}
    release.set()
    await task


async def test_a_stop_never_swallows_its_callers_cancel() -> None:
    writer = make_writer(write_timeout_s=5.0)
    store = MemoryStore(hang=True)
    await writer.start(store)
    writer(trace())
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    stopping = asyncio.create_task(writer.stop())
    await asyncio.sleep(0.01)  # inside the final flush's hung write
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping


# ── Every drop logged by the task (noah F2 (a)) ──────────────────────────────────────────────


async def test_the_task_logs_what_the_middleware_counted_even_with_nothing_queued(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts = TraceCounts()
    writer = make_writer(counts, flush_seconds=0.01)
    caplog.set_level(logging.INFO, logger="vectapilot_api.trace")
    await writer.start(MemoryStore())

    counts.drop(TraceDrop.TRACE_MISMATCH)  # the middleware's: no trace ever reaches the writer
    counts.drop(TraceDrop.BUFFER_FULL, 3)
    counts.untraced(Untraced.NO_TRACE_ID, "unmatched")
    for _ in range(200):  # the task wakes after `flush_seconds` with nothing queued
        await asyncio.sleep(0.005)
        if untraced_lines(caplog):
            break
    counts.untraced(Untraced.NO_TRACE_ID, "unmatched")  # one more, after the first lines
    counts.untraced(Untraced.NO_BUSINESS, "/v1/answer")
    counts.untraced(Untraced.NO_BUSINESS, "/v1/answer")
    async with asyncio.timeout(5):
        await writer.stop()

    assert dropped_lines(caplog) == [
        {"reason": "buffer_full", "count": 3, "unit": "items"},
        {"reason": "trace_mismatch", "count": 1, "unit": "requests"},
    ]
    # What each line adds, never the running total; a key with nothing new gets no line.
    assert untraced_lines(caplog) == [
        {"reason": "no_trace_id", "route": "unmatched", "count": 1},
        {"reason": "no_business", "route": "/v1/answer", "count": 2},
        {"reason": "no_trace_id", "route": "unmatched", "count": 1},
    ]


def test_every_drop_code_has_a_unit_and_the_stored_ones_keep_the_writers() -> None:
    assert set(DROP_UNITS) == set(TraceDrop)
    assert set(STORED_DROP_UNITS) == set(StoredDrop)
    # The writer's own codes keep their unit when stored; records and app errors (M10 PR 12: a
    # request, counted untraced in the log, never a `TraceDrop`) are stored drops only.
    for reason in set(StoredDrop) - {StoredDrop.RECORDS_DROPPED, StoredDrop.APP_ERROR}:
        assert DROP_UNITS[TraceDrop(reason.value)] == STORED_DROP_UNITS[reason] == "requests"
    assert STORED_DROP_UNITS[StoredDrop.RECORDS_DROPPED] == "records"
    assert STORED_DROP_UNITS[StoredDrop.APP_ERROR] == "requests"
    assert StoredDrop.APP_ERROR.value not in {code.value for code in TraceDrop}


# ── Every drop a business can be told of, stored for it (noah F2 (c)) ───────────────────────


async def test_a_drop_is_stored_for_its_business_in_its_next_write_and_only_once() -> None:
    store = MemoryStore()
    writer = make_writer()
    writer(trace(OTHER))  # before the start: lost
    await writer.start(store)

    writer(trace(OTHER))
    await writer.flush()
    writer(trace(OTHER))
    await writer.flush()
    await writer.stop()

    first, second = store.written
    assert first.drops == (
        {
            "business_id": OTHER,
            "reason": "writer_not_running",
            "count": 1,
            "first_at": NOW,
            "last_at": NOW,
            "retention_days": 90,
            "error_type": None,
        },
    )
    assert len(first.spans) == 4 and second.drops == ()  # stored once, beside its rows


async def test_a_refused_write_puts_its_drops_back_and_stores_them_at_once_alone() -> None:
    counts = TraceCounts()
    store = MemoryStore(fail_first=1)
    writer = make_writer(counts, queue_size=1)
    await writer.start(store)
    writer(trace())
    writer(trace())  # the queue is full

    await writer.flush()  # refused: the trace and the queue-full drop it carried

    assert counts.dropped() == {TraceDrop.QUEUE_FULL: 1, TraceDrop.WRITE_FAILED: 1}
    [alone] = store.written  # then one transaction with the drops alone (a CHECK, noah F4)
    assert (alone.spans, stored(alone)) == ((), [("queue_full", 1), ("write_failed", 1)])
    await writer.stop()
    assert store.calls == 2  # nothing pending is left for the stop


async def test_drops_whose_own_write_is_refused_too_wait_for_the_stop() -> None:
    counts = TraceCounts()
    store = MemoryStore(fail_first=2)  # the trace's write, then the drops' own write
    writer = make_writer(counts)
    await writer.start(store)
    writer(trace())

    await writer.flush()

    assert store.written == [] and store.calls == 2
    await writer.stop()  # put back, then written by the stop
    [alone] = store.written
    assert stored(alone) == [("write_failed", 1)]
    assert counts.dropped() == {TraceDrop.WRITE_FAILED: 1}  # the drops' own failure is not a loss


async def test_a_timed_out_write_keeps_its_drops_for_the_businesss_next_write() -> None:
    counts = TraceCounts()
    store = MemoryStore(hang_first=True)
    writer = make_writer(counts, write_timeout_s=0.02)
    await writer.start(store)

    writer(trace())
    async with asyncio.timeout(5):
        await writer.flush()  # times out: no second transaction (the database may be slow)
    assert store.calls == 1
    writer(trace())
    await writer.flush()
    await writer.stop()

    [rows] = store.written
    assert len(rows.spans) == 4 and stored(rows) == [("write_timeout", 1)]


async def test_a_kb_requests_lost_records_are_stored_unless_the_request_is_lost_whole() -> None:
    store = MemoryStore(fail_first=1)
    writer = make_writer()
    await writer.start(store)

    writer(kb_records(n=1, dropped=2))
    await writer.flush()  # refused: the request is lost whole, counted once as a request
    writer(kb_records(n=1, dropped=2))
    await writer.flush()
    await writer.stop()

    alone, written = store.written
    assert stored(alone) == [("write_failed", 1)]
    assert len(written.embedding_calls) == 1 and stored(written) == [("records_dropped", 2)]


async def test_drops_take_the_businesss_retention_or_the_default_when_its_source_fails() -> None:
    store = MemoryStore()

    def retention(business_id: str) -> Retention:
        if business_id == BUSINESS:
            raise RuntimeError("a bug in the source")
        return Retention(calls=7)

    writer = make_writer(retention=retention)
    writer(trace(OTHER))  # lost before the start
    await writer.start(store)
    writer(trace(BUSINESS))  # its rows cannot be made: counted, its loss kept
    await writer.flush()
    await writer.stop()

    by_business = {rows.business_id: rows for rows in store.written}
    assert [d["retention_days"] for d in by_business[OTHER].drops] == [7]
    assert [d["retention_days"] for d in by_business[BUSINESS].drops] == [90]  # the default


async def test_a_cancel_during_the_drops_own_write_puts_them_back_for_the_stop() -> None:
    class RefuseThenHang(MemoryStore):
        async def write(self, rows: TraceRows) -> None:
            self.calls += 1
            if self.calls == 1:
                raise OSError("refused")
            if self.calls == 2:
                await asyncio.Event().wait()  # the drops' own write hangs
            self.written.append(rows)

    counts = TraceCounts()
    store = RefuseThenHang()
    writer = make_writer(counts, flush_seconds=0.01, write_timeout_s=5.0)
    await writer.start(store)
    writer(trace())
    for _ in range(200):
        await asyncio.sleep(0.005)
        if store.calls == 2:
            break

    async with asyncio.timeout(5):
        await writer.stop()  # cancels the hung write; the stop writes the drops again

    assert counts.dropped() == {TraceDrop.WRITE_FAILED: 1}  # counted once, never as not running
    [rows] = store.written
    assert stored(rows) == [("write_failed", 1)]


# ── The store: its own engine, one transaction per business (zara Z1) ─────────────────────


@dataclass
class FakeConnection:
    executed: list[tuple[str, object]] = field(default_factory=list)

    async def execute(self, statement: Any, params: object = None) -> None:
        self.executed.append((statement.text, params))


@dataclass
class FakeDatabase:
    connection: FakeConnection = field(default_factory=FakeConnection)
    opened: list[str] = field(default_factory=list)

    @asynccontextmanager
    async def business_transaction(self, business_id: str) -> AsyncIterator[Any]:
        self.opened.append(business_id)
        yield self.connection


async def test_the_store_bounds_its_transaction_then_inserts_each_kind_of_row() -> None:
    database = FakeDatabase()
    store = PostgresTraceStore(database, statement_timeout_ms=2_000)
    rows = TraceRows(
        BUSINESS, spans=({"a": 1}, {"a": 2}), embedding_calls=({"b": 1},), drops=({"c": 1},)
    )

    await store.write(rows)
    await store.aclose()  # no engine of its own here: nothing to dispose

    assert database.opened == [BUSINESS]
    assert database.connection.executed == [
        (STATEMENT_TIMEOUT.text, {"ms": 2_000}),
        (INSERT_SPANS.text, [{"a": 1}, {"a": 2}]),
        (INSERT_EMBEDDING_CALLS.text, [{"b": 1}]),
        (INSERT_DROPS.text, [{"c": 1}]),
    ]
    # Mutation W7: the bound is the transaction's own (`true`), never the session's.
    assert STATEMENT_TIMEOUT.text.endswith(", true)")


async def test_the_writers_engine_is_its_own_one_connection_app_role_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vectapilot_api import db as db_module

    checked: list[str] = []
    real_check = db_module.check_deployment_on_connect

    def recording(engine: Any, environment: str) -> None:
        checked.append(environment)
        real_check(engine, environment)  # type: ignore[arg-type]

    monkeypatch.setattr(db_module, "check_deployment_on_connect", recording)
    store = open_trace_store(
        # TLS: a staging engine refuses a plain URL (M10 PR 6, D15 (a')).
        "postgresql+asyncpg://vectapilot_app:not-a-real-secret@127.0.0.1:1/vectapilot?ssl=verify-full",
        statement_timeout_s=2.0,
        environment="staging",
    )
    assert checked == ["staging"]  # M10 PR 5: the marker is read on the writer's connection too
    engine = store._engine
    assert engine is not None
    pool = engine.pool
    try:
        assert isinstance(pool, QueuePool)
        assert (pool.size(), pool._max_overflow) == (1, 0)
        assert engine.sync_engine.hide_parameters is True
        assert isinstance(store._database, Database)
        assert store._timeout_ms == 2_000
        from sqlalchemy import event

        assert event.contains(engine.sync_engine, "reset", reset_business_on_return)
    finally:
        await store.aclose()


def test_the_statements_name_exactly_the_granted_columns_and_the_records_fields() -> None:
    assert set(LLM_CALL_COLUMNS) == set(CallRecord.model_fields) | {"retention_days"}
    assert set(EMBEDDING_CALL_COLUMNS) == set(EmbeddingCallRecord.model_fields) | {
        "cost_usd",
        "cost_complete",
        "usd_per_million_tokens",
        "price_checked",
        "retention_days",
    }
    lost = {DropKey(StoredDrop.QUEUE_FULL): Lost(1, NOW, NOW)}
    assert tuple(drop_rows(BUSINESS, lost, retention=Retention())[0]) == DROP_COLUMNS
    for statement, columns in (
        (INSERT_SPANS, SPAN_COLUMNS),
        (INSERT_LLM_CALLS, LLM_CALL_COLUMNS),
        (INSERT_EMBEDDING_CALLS, EMBEDDING_CALL_COLUMNS),
        (INSERT_DROPS, DROP_COLUMNS),
    ):
        named = statement.text.split("(", 1)[1].split(")", 1)[0]
        assert tuple(c.strip() for c in named.split(",")) == columns
        assert tuple(re.findall(r":(\w+)", statement.text)) == columns
    assert "CAST(:attrs AS jsonb)" in INSERT_SPANS.text
    assert INSERT_LLM_CALLS.text.startswith("INSERT INTO llm_calls (record_version, business_id,")
    assert INSERT_DROPS.text.startswith("INSERT INTO trace_drops (business_id, reason, count,")
    for statement in (INSERT_SPANS, INSERT_LLM_CALLS, INSERT_EMBEDDING_CALLS, INSERT_DROPS):
        assert "created_at" not in statement.text and "expires_at" not in statement.text
