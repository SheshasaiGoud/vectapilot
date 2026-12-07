"""M9 PR 1 (ananya A5, P7): M3's answer path is unchanged with `trace_store` on, not only off.

With tracing off the replays elsewhere prove nothing about tracing alone. So here, with
`trace_store = "on"` and the traces handed to memory:
- M7 PR 8's goldens for `POST /v1/answer` and `GET /v1/kb/search` (status, every header in order,
  body, and the `rag_answer`, `llm_call` and `embedding_call` lines) replay byte for byte, and no
  `guard` record is written (tests/answer/test_answer_goldens.py's checks, on the same recording);
- every route-level test of tests/answer/test_hybrid_answer.py and
  tests/retrieval/test_hybrid_search.py (each one that takes the `settings` fixture) runs again
  here, unchanged: this module's `settings` fixture turns tracing on, and pytest resolves a test's
  fixtures from the module that collects it.
Since PR 2 the record sink is attached to these routes' loggers while the app runs (its
lifespan), so these replays cover it too: the goldens replay byte for byte with it attached, and
the records reach the traces (the positive controls below).
"""

import inspect
from collections.abc import Callable
from types import ModuleType
from typing import Final

import pytest

from tests.answer import test_hybrid_answer
from tests.answer.apps import post_answer, serve
from tests.answer.goldens import UnusedLimiter, load_goldens, off_settings, record
from tests.answer.test_answer_goldens import differences
from tests.conftest import UNREACHABLE_SETTINGS
from tests.retrieval import test_hybrid_search
from tests.trace.sinks import MemorySink, use_memory_sink
from vectapilot_api.config import Settings
from vectapilot_api.guards.types import GUARD_RECORD
from vectapilot_api.trace.sink import record_sink_installed
from vectapilot_api.trace.types import RecordKind

ON: Final = {"trace_store": "on"}


@pytest.fixture
def settings() -> Settings:
    """conftest's `settings`, with tracing on."""
    return UNREACHABLE_SETTINGS.model_copy(update=ON)


@pytest.fixture(autouse=True)
def memory(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> MemorySink:
    if "settings" in request.fixturenames:  # every replay resolves this module's fixture
        assert request.getfixturevalue("settings").trace_store == "on"
    return use_memory_sink(monkeypatch)


def route_tests(module: ModuleType) -> dict[str, Callable[..., object]]:
    """`module`'s tests that take `settings` (the ones that build the app), by name."""
    return {
        name: test
        for name, test in vars(module).items()
        if name.startswith("test_")
        and inspect.isfunction(test)
        and "settings" in inspect.signature(test).parameters
    }


REPLAYED: Final = {
    f"test_trace_on__{module.__name__.rsplit('.', 1)[-1]}__{name}": test
    for module in (test_hybrid_answer, test_hybrid_search)
    for name, test in route_tests(module).items()
}
globals().update(REPLAYED)  # collected by pytest as this module's tests


def test_the_replays_cover_both_modules_route_tests() -> None:
    answer, search = route_tests(test_hybrid_answer), route_tests(test_hybrid_search)
    assert len(answer) >= 10 and len(search) >= 3  # a rename or a move fails here, never silently
    assert len(REPLAYED) == len(answer) + len(search)


def test_the_goldens_replay_byte_for_byte_with_tracing_on(memory: MemorySink) -> None:
    limiter = UnusedLimiter()

    recording = record(limiter=limiter, settings=off_settings().model_copy(update=ON))

    goldens = load_goldens()
    assert [e["name"] for e in recording.exchanges] == [g["name"] for g in goldens]
    assert differences(recording.exchanges, goldens) == []
    assert all(exchange["joined"] for exchange in recording.exchanges)
    assert limiter.calls == []
    assert GUARD_RECORD not in recording.messages
    # PR 2 (ananya A5): the record sink was attached to the answer and embeddings loggers while
    # the goldens replayed, and the records reached the traces.
    kinds = [{record.kind for record in trace.records} for trace in memory.traces]
    assert {RecordKind.EMBEDDING_CALL, RecordKind.LLM_CALL, RecordKind.RAG_ANSWER} in kinds
    assert not record_sink_installed()  # removed at the app's shutdown


def test_tracing_on_saw_the_answer_route_with_its_trace_id_and_records(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, memory: MemorySink
) -> None:
    # The positive control: the middleware read a valid `X-Trace-Id`, and since PR 2 the route's
    # records name its business, so the request is traced, its records under its root.
    with serve(settings, monkeypatch) as client:
        response = post_answer(client, {"question": "Do you open on Sundays?"})
        counts = client.app.state.trace_counts  # type: ignore[attr-defined]

    assert response.status_code == 200
    assert counts.untraced_counts() == {} and counts.dropped() == {}
    [trace] = memory.traces
    assert trace.trace_id == response.headers["x-trace-id"]
    # No hit, so no model call: the query's embedding and the answer's record.
    assert {record.kind for record in trace.records} == {
        RecordKind.EMBEDDING_CALL,
        RecordKind.RAG_ANSWER,
    }
    assert {record.parent_span_id for record in trace.records} == {trace.root.span_id}
