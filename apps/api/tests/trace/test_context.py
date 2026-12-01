"""M9 PR 1: the request buffer and `span()` (O1, O3, O4's exit rules, O8), without the middleware.

`span()` records a child of the innermost open span with its start offset, duration and status,
re-raises the code's own exceptions unchanged (a cancel included) and never fails the code inside
it. Without a buffer (every harness) everything here is a no-op.
"""

import asyncio
import re
import uuid
from pathlib import Path
from typing import Final

import pytest

from tests.trace.clocks import StepClock, at, opened
from vectapilot_api.trace import context
from vectapilot_api.trace.context import (
    NOOP_HANDLE,
    TraceCounts,
    bind_business,
    bind_customer_session,
    current_buffer,
    span,
)
from vectapilot_api.trace.context import _append_record as append_record
from vectapilot_api.trace.types import RecordKind, SpanName, SpanStatus, TraceDrop, Untraced

pytestmark = pytest.mark.anyio

SESSION: Final = uuid.UUID("0f0e0d0c-0b0a-4908-8706-050403020100")
OTHER_SESSION: Final = uuid.UUID(int=9)
TRACE: Final = "4bf92f3577b34da6a3ce929d0e0e4736"
TEXT: Final = "call me on +91 00000 20777 zq9tracecanary"
SRC_DIR: Final = Path(__file__).resolve().parents[2] / "src" / "vectapilot_api"


class Refused(Exception):
    """A stand-in for a service's `propagate` type (`GuardRefused`, `GuardWithheld`, ...)."""


# ── Without a buffer: a no-op ────────────────────────────────────────────────────────────────


async def test_without_a_buffer_every_call_is_a_no_op() -> None:
    assert current_buffer() is None

    async with span(SpanName.TURN, kind="reply") as handle:
        handle.set(hits=3)
        handle.mark(SpanStatus.HANDOFF)
    bind_customer_session("clinic-a", SESSION)
    bind_business("clinic-a")
    append_record(RecordKind.LLM_CALL, {"trace_id": TRACE})

    assert handle is NOOP_HANDLE
    assert current_buffer() is None


async def test_without_a_buffer_an_exception_passes_through_unchanged() -> None:
    error = RuntimeError(TEXT)
    with pytest.raises(RuntimeError) as raised:
        async with span(SpanName.TURN):
            raise error
    assert raised.value is error


# ── Spans: offsets, durations, parents, statuses ─────────────────────────────────────────────


async def test_a_span_records_its_offset_duration_parent_and_attributes() -> None:
    clock = StepClock()
    with opened(clock) as buffer:
        clock.advance(0.010)
        async with span(SpanName.TURN, kind="reply") as outer:
            clock.advance(0.002)
            async with span(SpanName.ROUTER) as inner:
                inner.set(decided_by="classifier", intent="question")
                clock.advance(0.003)
            outer.set(hits=2)
            clock.advance(0.001)
        spans, records = buffer.close()

    router, turn = spans  # each is added when it ends: the inner one first
    assert (turn.name, turn.parent_span_id) == (SpanName.TURN, buffer.root_span_id)
    assert router.parent_span_id == turn.span_id
    assert (turn.start_offset_ms, turn.duration_ms) == (10.0, 6.0)
    assert (router.start_offset_ms, router.duration_ms) == (12.0, 3.0)
    assert (turn.started_at, router.started_at) == (at(10.0), at(12.0))
    assert turn.attrs == {"kind": "reply", "hits": 2}
    assert router.attrs == {"decided_by": "classifier", "intent": "question"}
    assert {turn.status, router.status} == {SpanStatus.OK}
    assert records == ()
    assert clock.wall_reads == 1  # one wall reading per request; every other time is monotonic


async def test_mark_sets_a_status_for_a_span_that_ended_without_an_exception() -> None:
    with opened() as buffer:
        async with span(SpanName.TURN) as handle:
            handle.mark(SpanStatus.HANDOFF)
            handle.mark("handoff")  # type: ignore[arg-type]  # not a SpanStatus: dropped, counted
        [turn], _ = buffer.close()

    assert turn.status is SpanStatus.HANDOFF
    assert buffer.counts.dropped() == {TraceDrop.ATTR_REJECTED: 1}


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RuntimeError(TEXT), SpanStatus.ERROR),
        (TimeoutError(), SpanStatus.TIMEOUT),
        (Refused(TEXT), SpanStatus.REFUSED),
        (asyncio.CancelledError(), SpanStatus.CANCELLED),
        (KeyboardInterrupt(), SpanStatus.ERROR),
    ],
    ids=["error", "timeout", "refused", "cancelled", "base exception"],
)
async def test_an_exception_is_recorded_by_class_name_and_re_raised_unchanged(
    error: BaseException, status: SpanStatus
) -> None:
    with opened() as buffer:
        with pytest.raises(type(error)) as raised:
            async with span(SpanName.ANSWER, refused=(Refused,)) as handle:
                handle.mark(SpanStatus.HANDOFF)  # an exception decides, not a mark
                raise error
        [answer], _ = buffer.close()

    assert raised.value is error
    assert raised.value.__traceback__ is not None
    assert answer.status is status
    assert answer.attrs == {"error_type": type(error).__name__}
    assert TEXT not in repr(answer)


async def test_a_refused_type_wins_over_timeout() -> None:
    # Mutation probe R14 (noah): a `propagate` type that subclasses `TimeoutError` (a deadline
    # refusal) is `refused`, so the order of the checks is pinned.
    class Late(TimeoutError):
        pass

    with opened() as buffer:
        with pytest.raises(Late):
            async with span(SpanName.ANSWER, refused=(Late,)):
                raise Late()
        spans, _ = buffer.close()

    assert [s.status for s in spans] == [SpanStatus.REFUSED]


async def test_a_refused_type_is_refused_only_when_named() -> None:
    with opened() as buffer:
        with pytest.raises(Refused):
            async with span(SpanName.ANSWER):
                raise Refused
        [answer], _ = buffer.close()

    assert answer.status is SpanStatus.ERROR


async def test_a_cancel_inside_a_span_still_cancels_the_task() -> None:
    entered = asyncio.Event()

    async def work() -> None:
        async with span(SpanName.LOOP):
            entered.set()
            await asyncio.sleep(3600)

    with opened() as buffer:
        task = asyncio.create_task(work())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        [loop], _ = buffer.close()

    assert task.cancelled()
    assert loop.status is SpanStatus.CANCELLED


async def test_bad_attributes_are_dropped_and_counted_never_raised() -> None:
    with opened() as buffer:
        async with span(SpanName.TURN, kind="reply", message=TEXT, reason=TEXT) as handle:
            handle.set(hits="3", outcome="answered")
        [turn], _ = buffer.close()

    assert turn.attrs == {"kind": "reply", "outcome": "answered"}
    assert buffer.counts.dropped() == {TraceDrop.ATTR_REJECTED: 3}
    assert TEXT not in repr(turn)


async def test_a_name_outside_spanname_records_nothing() -> None:
    with opened() as buffer:
        async with span("my span") as handle:  # type: ignore[arg-type]
            handle.set(kind="reply")
        spans, _ = buffer.close()

    assert spans == ()
    assert handle is NOOP_HANDLE
    assert buffer.counts.dropped() == {TraceDrop.SPAN_REJECTED: 1}


async def test_a_failing_clock_loses_the_span_never_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = StepClock()
    ran: list[str] = []
    with opened(clock) as buffer:

        def broken() -> float:
            raise RuntimeError(TEXT)

        monkeypatch.setattr(clock, "monotonic", broken)
        async with span(SpanName.TURN) as handle:
            ran.append("inside")
        monkeypatch.undo()
        async with span(SpanName.TURN):
            monkeypatch.setattr(clock, "monotonic", broken)
            ran.append("second")
        monkeypatch.undo()
        spans, _ = buffer.close()

    assert ran == ["inside", "second"]
    assert handle is NOOP_HANDLE
    assert spans == ()
    assert buffer.counts.dropped() == {TraceDrop.SPAN_ERROR: 2}


async def test_a_span_whose_exit_fails_is_closed_before_the_next_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = StepClock()

    def broken() -> float:
        raise RuntimeError(TEXT)

    with opened(clock) as buffer:
        async with span(SpanName.TURN):
            monkeypatch.setattr(clock, "monotonic", broken)
        monkeypatch.undo()
        async with span(SpanName.ROUTER):
            pass
        [router], _ = buffer.close()

    assert router.parent_span_id == buffer.root_span_id  # the failed span left nothing open


async def test_a_failing_attribute_check_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(raw: object) -> object:
        raise RuntimeError(TEXT)

    with opened() as buffer:
        monkeypatch.setattr(context, "checked_attrs", broken)
        async with span(SpanName.TURN, kind="reply"):
            pass
        spans, _ = buffer.close()

    assert [s.attrs for s in spans] == [{}]
    assert buffer.counts.dropped() == {TraceDrop.SPAN_ERROR: 1}


async def test_a_span_that_exits_in_another_context_is_still_recorded() -> None:
    # `async with` split across two tasks (an async generator closed elsewhere): the reset is
    # refused by the other context, and the span is kept all the same.
    with opened() as buffer:
        manager = span(SpanName.TURN)
        await manager.__aenter__()

        async def leave() -> None:
            await manager.__aexit__(None, None, None)

        await asyncio.create_task(leave())
        spans, _ = buffer.close()

    assert [s.name for s in spans] == [SpanName.TURN]
    assert buffer.counts.dropped() == {}


# ── Bounds (zara Z7) ─────────────────────────────────────────────────────────────────────────


async def test_spans_and_records_past_the_cap_are_dropped_and_counted() -> None:
    with opened(cap=16) as buffer:
        for _ in range(10):
            async with span(SpanName.TURN):
                pass
        for _ in range(10):
            append_record(RecordKind.TOOL_CALL, {"trace_id": TRACE})
        spans, records = buffer.close()

    assert (len(spans), len(records)) == (10, 6)
    assert buffer.counts.dropped() == {TraceDrop.BUFFER_FULL: 4}
    assert (buffer.spans_dropped, buffer.records_dropped) == (0, 4)


async def test_open_spans_hold_their_slots_so_the_outer_spans_are_kept() -> None:
    # noah's case: cap 16, `turn` > `loop` > 15 `router` spans and one `llm_call` record. A slot
    # taken at the end would go to the routers and lose `turn` and `loop`; taken at the start,
    # the outer two are kept and the last router and the record are the ones dropped.
    with opened(cap=16) as buffer:
        async with span(SpanName.TURN), span(SpanName.LOOP):
            for _ in range(15):
                async with span(SpanName.ROUTER):
                    pass
            append_record(RecordKind.LLM_CALL, {"trace_id": TRACE})
        spans, records = buffer.close()

    names = [s.name for s in spans]
    assert names == [SpanName.ROUTER] * 14 + [SpanName.LOOP, SpanName.TURN]
    assert records == ()
    loop, turn = spans[-2:]
    assert {s.parent_span_id for s in spans[:-2]} == {loop.span_id}
    assert (loop.parent_span_id, turn.parent_span_id) == (turn.span_id, buffer.root_span_id)
    assert buffer.counts.dropped() == {TraceDrop.BUFFER_FULL: 2}
    assert (buffer.spans_dropped, buffer.records_dropped) == (1, 1)


async def test_a_span_refused_a_slot_leaves_its_children_under_the_nearest_recorded_span() -> None:
    with opened(cap=2) as buffer:
        # The router finds both slots taken (a no-op); the record finds the buffer full.
        async with (
            span(SpanName.TURN) as turn_handle,
            span(SpanName.LOOP),
            span(SpanName.ROUTER) as refused,
        ):
            append_record(RecordKind.GUARD, {"trace_id": TRACE})
        spans, records = buffer.close()

    assert refused is NOOP_HANDLE and turn_handle is not NOOP_HANDLE
    assert [s.name for s in spans] == [SpanName.LOOP, SpanName.TURN]
    assert records == ()
    assert (buffer.spans_dropped, buffer.records_dropped) == (1, 1)


async def test_spans_and_records_are_numbered_in_the_order_they_reach_the_buffer() -> None:
    with opened() as buffer:
        append_record(RecordKind.GUARD, {"trace_id": TRACE})
        async with span(SpanName.ANSWER):
            append_record(RecordKind.LLM_CALL, {"trace_id": TRACE})
            append_record(RecordKind.RAG_ANSWER, {"trace_id": TRACE})
        spans, records = buffer.close()

    # Same offset (the clock never moved): `seq` orders them (noah, review of PR 1).
    assert [r.seq for r in records] == [1, 2, 3]
    assert [s.seq for s in spans] == [4]
    assert {r.emitted_offset_ms for r in records} == {0.0}


async def test_a_span_still_open_at_the_hand_off_is_counted_lost_and_dropped_when_it_ends() -> None:
    with opened() as buffer:
        manager = span(SpanName.ANSWER)
        await manager.__aenter__()
        append_record(RecordKind.LLM_CALL, {"trace_id": TRACE})
        spans, records = buffer.close()
        await manager.__aexit__(None, None, None)
        buffer.close()  # closing twice counts nothing twice

    assert spans == () and len(records) == 1
    assert (buffer.spans_dropped, buffer.records_dropped) == (1, 0)
    assert buffer.counts.dropped() == {TraceDrop.LATE_APPEND: 1}


async def test_a_lost_span_gives_back_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = StepClock()

    def broken() -> float:
        raise RuntimeError(TEXT)

    with opened(clock, cap=1) as buffer:
        async with span(SpanName.TURN):
            monkeypatch.setattr(clock, "monotonic", broken)  # its exit fails
        monkeypatch.undo()
        async with span(SpanName.ROUTER):  # the slot is free again
            pass
        spans, _ = buffer.close()

    assert [s.name for s in spans] == [SpanName.ROUTER]
    assert buffer.counts.dropped() == {TraceDrop.SPAN_ERROR: 1}
    assert buffer.spans_dropped == 1


async def test_a_failure_after_the_hand_off_changes_no_count_of_the_trace() -> None:
    with opened() as buffer:
        buffer.close()
        buffer.lost_span(TraceDrop.SPAN_ERROR, reserved=True)
        buffer.lost_record(TraceDrop.SPAN_ERROR)

    assert (buffer.spans_dropped, buffer.records_dropped) == (0, 0)
    assert buffer.counts.dropped() == {TraceDrop.SPAN_ERROR: 2}


async def test_an_append_after_close_is_dropped_and_counted() -> None:
    with opened() as buffer:
        buffer.close()
        async with span(SpanName.TURN):
            pass
        append_record(RecordKind.GUARD, {"trace_id": TRACE})
        spans, records = buffer.close()

    assert (spans, records) == ((), ())
    assert buffer.counts.dropped() == {TraceDrop.LATE_APPEND: 2}


# ── Records ──────────────────────────────────────────────────────────────────────────────────


async def test_a_record_lands_under_the_innermost_open_span_at_its_offset() -> None:
    clock = StepClock()
    with opened(clock) as buffer:
        append_record(RecordKind.GUARD, {"trace_id": TRACE, "business_id": "clinic-a"})
        async with span(SpanName.ANSWER):
            clock.advance(0.004)
            fields = {"trace_id": TRACE, "business_id": "clinic-a"}
            append_record(RecordKind.LLM_CALL, fields)
            fields["business_id"] = "changed-later"  # the buffer keeps its own copy
        [answer], (guard, llm_call) = buffer.close()

    assert guard.parent_span_id == buffer.root_span_id
    assert (llm_call.parent_span_id, llm_call.emitted_offset_ms) == (answer.span_id, 4.0)
    assert llm_call.fields == {"trace_id": TRACE, "business_id": "clinic-a"}


async def test_a_record_of_an_unknown_kind_or_shape_is_counted() -> None:
    with opened() as buffer:
        append_record("llm_call", {"trace_id": TRACE})  # type: ignore[arg-type]
        append_record(RecordKind.LLM_CALL, ["not", "a", "mapping"])  # type: ignore[arg-type]
        _, records = buffer.close()

    assert records == ()
    assert buffer.counts.dropped() == {TraceDrop.SPAN_REJECTED: 1, TraceDrop.SPAN_ERROR: 1}
    assert buffer.records_dropped == 2


def test_nothing_outside_trace_can_put_a_record_into_a_buffer() -> None:
    # zara, review of PR 1: `_append_record` stores its fields as given, so until PR 2's sink
    # (in `trace/`, after its gate) no other module may reach a buffer's records.
    names = re.compile(r"\b(_append_record|append_record|add_record|current_buffer|_BUFFER)\b")
    found = [
        path.relative_to(SRC_DIR).as_posix()
        for path in SRC_DIR.rglob("*.py")
        if path.parent.name != "trace" and names.search(path.read_text())
    ]
    assert found == []


# ── Business and session ─────────────────────────────────────────────────────────────────────


async def test_binding_a_customer_session_names_its_business_and_session() -> None:
    with opened() as buffer:
        bind_customer_session("clinic-a", SESSION)
        bind_business("clinic-a")  # the same business again: fine

    assert (buffer.business_id, buffer.session_id, buffer.mismatch) == ("clinic-a", SESSION, False)


@pytest.mark.parametrize(
    "second",
    [
        lambda: bind_business("vet-b"),
        lambda: bind_customer_session("clinic-a", OTHER_SESSION),
        lambda: bind_customer_session("clinic-a", str(SESSION)),  # type: ignore[arg-type]
        lambda: bind_business("Not A Business"),
        lambda: bind_business(TEXT),
    ],
    ids=["another business", "another session", "a session id as text", "malformed", "text"],
)
async def test_a_second_different_or_a_malformed_binding_marks_a_mismatch(
    second: object,
) -> None:
    with opened() as buffer:
        bind_customer_session("clinic-a", SESSION)
        second()  # type: ignore[operator]

    assert buffer.mismatch is True
    assert TEXT not in repr(vars(buffer))


async def test_a_bind_after_the_hand_off_changes_nothing_and_is_counted() -> None:
    with opened() as buffer:
        bind_customer_session("clinic-a", SESSION)
        buffer.close()
        bind_business("vet-b")
        bind_customer_session("clinic-a", OTHER_SESSION)

    assert (buffer.business_id, buffer.session_id, buffer.mismatch) == ("clinic-a", SESSION, False)
    assert buffer.counts.dropped() == {TraceDrop.LATE_APPEND: 2}


async def test_a_failing_bind_is_counted_never_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: object, business_id: str, session_id: object) -> None:
        raise RuntimeError(TEXT)

    with opened() as buffer:
        monkeypatch.setattr(context.TraceBuffer, "bind", broken)
        bind_business("clinic-a")

    assert buffer.counts.dropped() == {TraceDrop.SPAN_ERROR: 1}


def test_counts_are_kept_per_code_and_per_reason_and_route() -> None:
    counts = TraceCounts()
    counts.drop(TraceDrop.SINK_ERROR)
    counts.drop(TraceDrop.SINK_ERROR, 2)
    counts.untraced(Untraced.NO_TRACE_ID, "/docs")
    counts.untraced(Untraced.NO_TRACE_ID, "/docs")

    assert counts.dropped() == {TraceDrop.SINK_ERROR: 3}
    assert counts.untraced_counts() == {(Untraced.NO_TRACE_ID, "/docs"): 2}


def test_offsets_are_never_negative() -> None:
    clock = StepClock()
    with opened(clock) as buffer:
        assert buffer.offset_ms(clock.now - 1.0) == 0.0
