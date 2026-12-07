"""M9 PR 2: tracing fails open on the escalation path (O3, zara Z1, sofia 11).

`POST /v1/widget/messages` with the guards on, the sample businesses' folders and an emergency
(an urgent `safety` hand-off: `tests/widget/guarded.py`), first with tracing off, then on with the
writer hung at its bound and its queue full, with every write refused, with a dead task and with a
sink that raises. Each time every response is byte-identical to tracing off (status, every header
in order but our own trace id's value, the body with its trace id normalised), no 5xx, every
urgent hand-off is stored, and the drop counter moves. Against Postgres, the writer's own engine
(one connection) is checked in tests/trace/test_store_db.py.
"""

import json
from typing import Any, Final

import httpx2
import pytest

from tests.auth.fakes import customer_row
from tests.trace.stores import MemoryStore, use_memory_store
from tests.widget.guarded import RAT_POISON, RecordingHandoffStore, serve_guarded
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.sink import record_sink_installed
from vectapilot_api.trace.types import Traced, TraceDrop
from vectapilot_api.trace.writer import TraceWriter

TURNS: Final = 4
TRACE_HEADER: Final = "x-trace-id"


def turns(**overrides: Any) -> tuple[list[httpx2.Response], RecordingHandoffStore, TraceCounts]:
    """`TURNS` emergencies on one session, through the real app; what it answered, what its
    hand-off store holds, and its trace counts (read after shutdown)."""
    store = RecordingHandoffStore()
    with serve_guarded(**overrides) as served:
        served.use_store(store)
        served.script(*([[customer_row()]] * (TURNS - 1)))  # each message's session lookup
        responses = [served.send(RAT_POISON) for _ in range(TURNS)]
        counts: TraceCounts = served.app.state.trace_counts
    return responses, store, counts


def normalised(response: httpx2.Response) -> tuple[int, list[tuple[str, str]], object]:
    """Status, every header in order (our trace id's value replaced), and the body with its trace
    id replaced: what must not move."""
    trace_id = response.headers[TRACE_HEADER]
    headers = [
        (name, "<trace-id>" if name == TRACE_HEADER else value)
        for name, value in response.headers.multi_items()
    ]
    body = json.loads(response.text.replace(trace_id, "<trace-id>"))
    if body["handoff"]["id"] is not None:  # the in-memory store draws a fresh id per run
        body["handoff"]["id"] = "<handoff-id>"
    return response.status_code, headers, body


@pytest.fixture(scope="module")
def off() -> tuple[list[object], int]:
    responses, store, _ = turns()
    assert {r.status_code for r in responses} == {200}
    return [normalised(r) for r in responses], len(store.turns)


ON: Final[dict[str, Any]] = {"trace_store": "on"}


def check_unchanged(
    off: tuple[list[object], int], responses: list[httpx2.Response], store: RecordingHandoffStore
) -> None:
    expected, stored_turns = off
    assert [normalised(r) for r in responses] == expected
    assert len(store.turns) == stored_turns == TURNS
    # Every urgent hand-off reached its store (one open row per session, raised each time).
    assert [h.priority.value for h in store.written] == ["urgent"]
    assert store.open and all(o.stored.count == TURNS for o in store.open.values())


def test_with_the_writer_hung_and_its_queue_full_the_urgent_hand_offs_are_stored_and_unchanged(
    off: tuple[list[object], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_store = use_memory_store(monkeypatch, MemoryStore(hang_first=True))

    responses, store, counts = turns(
        **ON, trace_queue_size=1, trace_flush_rows=1, trace_write_timeout_seconds=5.0
    )

    check_unchanged(off, responses, store)
    dropped = counts.dropped()
    assert dropped.get(TraceDrop.QUEUE_FULL, 0) >= 1  # the queue was full
    assert trace_store.closed  # the lifespan closed the store after the final flush


def test_with_every_write_refused_nothing_changes_and_the_drops_are_counted(
    off: tuple[list[object], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_memory_store(monkeypatch, MemoryStore(fail=OSError("refused")))

    responses, store, counts = turns(**ON)

    check_unchanged(off, responses, store)
    assert counts.dropped() == {TraceDrop.WRITE_FAILED: TURNS}


def test_with_the_writers_task_dead_nothing_changes_and_the_drops_are_counted(
    off: tuple[list[object], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_memory_store(monkeypatch)

    async def dead(self: TraceWriter, queue: object) -> None:
        raise RuntimeError("the task died")

    monkeypatch.setattr(TraceWriter, "_run", dead)

    responses, store, counts = turns(**ON, trace_queue_size=1)

    check_unchanged(off, responses, store)
    # One fits the queue (written by the final flush); the rest found it full.
    assert counts.dropped() == {TraceDrop.QUEUE_FULL: TURNS - 1}


def test_with_a_sink_that_raises_nothing_changes(
    off: tuple[list[object], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_memory_store(monkeypatch)

    def raising(self: TraceWriter, trace: Traced) -> None:
        raise RuntimeError("the sink broke")

    monkeypatch.setattr(TraceWriter, "__call__", raising)

    responses, store, counts = turns(**ON)

    check_unchanged(off, responses, store)
    assert counts.dropped() == {TraceDrop.SINK_ERROR: TURNS}


def test_the_lifespan_starts_and_stops_the_writer_and_the_record_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace_store = use_memory_store(monkeypatch)

    with serve_guarded(**ON) as served:
        writer = served.app.state.trace_writer
        assert isinstance(writer, TraceWriter) and writer.running
        assert record_sink_installed()
        served.script()
        assert served.send(RAT_POISON).status_code == 200

    assert not writer.running and not record_sink_installed() and trace_store.closed
    [rows] = trace_store.written  # written by the final flush, at shutdown
    names = [span["name"] for span in rows.spans]
    assert names[0] == "http.request" and "guard" in names
