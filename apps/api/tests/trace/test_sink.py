"""M9 PR 2: the record sink (D3 (a), O3, O5, leo 11, zara Z2, Z7).

It reads the records the API already logs through stdout's own gate and their re-validation,
appends them to the request's buffer, and changes nothing anyone else sees: the `LogRecord` is
never mutated, so stdout is byte-identical with and without it. Without a buffer (every harness)
it does nothing. Its own failures are counted and never printed.
"""

import ast
import copy
import io
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tests.answer.apps import post_answer, serve
from tests.conftest import UNREACHABLE_SETTINGS
from tests.trace.records import SAMPLES, TRACE_ID, llm_call
from tests.trace.sinks import use_memory_sink
from vectapilot_api.actions import audit
from vectapilot_api.agent import service as agent_service
from vectapilot_api.answer import service as answer_service
from vectapilot_api.embeddings import runner
from vectapilot_api.extraction import service as extraction_service
from vectapilot_api.gateway import gateway
from vectapilot_api.guards import types as guard_types
from vectapilot_api.guards.redact import RedactingJsonFormatter, log_masker
from vectapilot_api.tools import executor
from vectapilot_api.trace import sink as sink_module
from vectapilot_api.trace.context import TraceBuffer, TraceCounts, open_buffer, release_buffer
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.sink import (
    RECORD_LOGGERS,
    RECORD_SINK,
    gated,
    install_record_sink,
    record_sink_installed,
    uninstall_record_sink,
)
from vectapilot_api.trace.types import SYSTEM_CLOCK, RecordKind, TraceDrop

SRC: Final = Path(__file__).resolve().parents[2] / "src" / "vectapilot_api"
LOGGER_OF: Final = {
    RecordKind.LLM_CALL: "vectapilot_api.gateway",
    RecordKind.EMBEDDING_CALL: "vectapilot_api.embeddings",
    RecordKind.RAG_ANSWER: "vectapilot_api.answer",
    RecordKind.AGENT_TURN: "vectapilot_api.agent",
    RecordKind.GUARD: "vectapilot_api.guards",
    RecordKind.TOOL_CALL: "vectapilot_api.tools",
    RecordKind.EXTRACTION: "vectapilot_api.extraction.service",
}


@pytest.fixture
def installed() -> Iterator[None]:
    install_record_sink()
    try:
        yield
    finally:
        uninstall_record_sink()


@pytest.fixture
def buffer() -> Iterator[TraceBuffer]:
    opened = TraceBuffer(clock=SYSTEM_CLOCK, counts=TraceCounts(), cap=64)
    token = open_buffer(opened)
    try:
        yield opened
    finally:
        release_buffer(token)


def make_record(kind: RecordKind, fields: dict[str, Any] | None = None) -> logging.LogRecord:
    """The `LogRecord` the record's own logger makes for `logger.info(NAME, extra={NAME: ...})`."""
    logger = logging.getLogger(LOGGER_OF[kind])
    extra = {kind.value: SAMPLES[kind]() if fields is None else fields}
    return logger.makeRecord(
        logger.name, logging.INFO, "x.py", 1, kind.value, (), None, extra=extra
    )


def emit(kind: RecordKind, fields: dict[str, Any] | None = None) -> None:
    logging.getLogger(LOGGER_OF[kind]).handle(make_record(kind, fields))


# ── Which loggers ────────────────────────────────────────────────────────────────────────────


def test_the_record_loggers_are_the_loggers_of_the_modules_that_write_the_records() -> None:
    emitters = {
        gateway.logger.name,  # llm_call
        runner.logger.name,  # embedding_call
        answer_service.logger.name,  # rag_answer
        agent_service.logger.name,  # agent_turn
        executor.logger.name,  # tool_call (the executor's)
        audit.logger.name,  # tool_call (the confirm audit's)
        guard_types.logger.name,  # guard
        extraction_service.logger.name,  # extraction
    }
    assert set(RECORD_LOGGERS) == emitters == set(LOGGER_OF.values())
    # Leaves only: no record logger is another's parent, so no record is handled twice.
    for name in RECORD_LOGGERS:
        assert not any(other.startswith(name + ".") for other in RECORD_LOGGERS), name


# ── The gate and the re-validation (O5, zara Z7) ─────────────────────────────────────────────


@pytest.mark.parametrize("kind", list(RecordKind))
def test_each_record_passes_the_gate_as_the_fields_its_line_carries(kind: RecordKind) -> None:
    record = make_record(kind)

    assert gated(record) == (kind, SAMPLES[kind]())


def test_any_other_line_is_ignored() -> None:
    logger = logging.getLogger("vectapilot_api.gateway")
    plain = logger.makeRecord(logger.name, logging.WARNING, "x.py", 1, "store_failed", (), None)
    other = logging.getLogger("uvicorn.error").makeRecord(
        "uvicorn.error", logging.INFO, "x.py", 1, "llm_call", (), None, extra={"llm_call": {}}
    )
    not_ours = make_record(RecordKind.LLM_CALL)
    not_ours.msg = "extraction_not_stored"  # a metadata line, but not one of the seven
    not_ours.extraction_not_stored = {"business_id": "paws-and-co"}

    assert gated(plain) is None and gated(other) is None and gated(not_ours) is None


REJECTED: Final = [
    (RecordKind.GUARD, {"trace_id": "not a trace id"}),  # stdout's id gate
    (RecordKind.TOOL_CALL, {"action_id": "+91 00000 20777"}),
    (RecordKind.AGENT_TURN, {"business_id": "Paws & Co"}),
    (RecordKind.LLM_CALL, {"cost_usd": 0.1}),  # CallRecord refuses a float
    (RecordKind.LLM_CALL, {"note": "free text"}),  # CallRecord forbids an extra key
    (RecordKind.EMBEDDING_CALL, {"inputs": -1}),
]
"""Records the gate or the re-validation drops whole."""


@pytest.mark.parametrize(("kind", "change"), REJECTED)
def test_a_record_failing_the_gate_or_revalidation_is_dropped_whole_and_counted(
    kind: RecordKind, change: dict[str, Any], installed: None, buffer: TraceBuffer
) -> None:
    emit(kind, SAMPLES[kind]() | change)

    _, records = buffer.close()
    assert records == ()
    assert buffer.counts.dropped() == {TraceDrop.RECORD_REJECTED: 1}
    assert buffer.records_dropped == 1


@pytest.mark.parametrize("kind", list(RecordKind))
def test_each_record_reaches_the_buffer_once_under_the_open_span(
    kind: RecordKind, installed: None, buffer: TraceBuffer
) -> None:
    install_record_sink()  # a second app: still one handler per logger
    try:
        emit(kind)
    finally:
        uninstall_record_sink()

    _, [entry] = buffer.close()
    assert (entry.kind, dict(entry.fields)) == (kind, SAMPLES[kind]())
    assert entry.parent_span_id == buffer.root_span_id


# ── It changes nothing anyone else sees (O5) ─────────────────────────────────────────────────


@pytest.mark.parametrize("kind", list(RecordKind))
def test_the_log_record_is_never_mutated_and_stdouts_line_is_byte_identical(
    kind: RecordKind, buffer: TraceBuffer
) -> None:
    formatter = RedactingJsonFormatter(log_masker())
    record = make_record(kind)
    before = copy.deepcopy(vars(record))
    line = formatter.format(record)

    RECORD_SINK.handle(record)

    assert vars(record) == before
    assert formatter.format(record) == line
    _, [entry] = buffer.close()
    assert entry.fields is not vars(record)[kind.value]  # a copy, never the line's own dict


@pytest.mark.parametrize(("kind", "change"), REJECTED)
def test_a_rejected_record_is_never_mutated_either(
    kind: RecordKind, change: dict[str, Any], buffer: TraceBuffer
) -> None:
    # Mutation S2: a sink that wrote its checked copy back into the line on the rejection path
    # would change what every later handler sees (caplog, a future error tracker), even where
    # stdout's own formatter happens to re-check the ids.
    formatter = RedactingJsonFormatter(log_masker())
    record = make_record(kind, SAMPLES[kind]() | change)
    before = copy.deepcopy(vars(record))
    line = formatter.format(record)

    RECORD_SINK.handle(record)

    assert vars(record) == before
    assert formatter.format(record) == line
    assert buffer.close()[1] == () and buffer.records_dropped == 1


def test_stdout_is_byte_identical_with_and_without_the_sink(buffer: TraceBuffer) -> None:
    # The app's own root handler (stdout's formatter) over the same records, sink off then on.
    root = logging.getLogger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingJsonFormatter(log_masker()))
    records = [make_record(kind) for kind in RecordKind]
    root.addHandler(handler)
    try:
        for record in records:
            logging.getLogger(record.name).handle(record)
        without = stream.getvalue()
        stream.truncate(0)
        stream.seek(0)
        install_record_sink()
        try:
            for record in records:
                logging.getLogger(record.name).handle(record)
        finally:
            uninstall_record_sink()
        with_sink = stream.getvalue()
    finally:
        root.removeHandler(handler)

    assert with_sink == without and without.count("\n") == len(records)
    assert len(buffer.close()[1]) == len(records)  # the sink did see every one


# ── Fail open (O3) ───────────────────────────────────────────────────────────────────────────


def test_inside_a_request_any_other_line_is_ignored_and_never_counted(
    installed: None, buffer: TraceBuffer
) -> None:
    logging.getLogger("vectapilot_api.tools").warning("tool_store_failed")

    assert buffer.close()[1] == () and buffer.counts.dropped() == {}


def test_without_a_buffer_the_sink_does_nothing(installed: None) -> None:
    emit(RecordKind.LLM_CALL)  # every harness: no request, no buffer
    emit(RecordKind.GUARD, {"trace_id": "bad"})  # not even a count: there is no request


def test_a_failure_inside_the_sink_is_counted_and_never_printed(
    installed: None,
    buffer: TraceBuffer,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    def broken(record: logging.LogRecord) -> object:
        raise RuntimeError("zq9tracecanary in a failure's message")

    monkeypatch.setattr(sink_module, "gated", broken)

    emit(RecordKind.LLM_CALL)

    assert buffer.counts.dropped() == {TraceDrop.RECORD_REJECTED: 1}
    RECORD_SINK.handleError(make_record(RecordKind.LLM_CALL))  # logging's own error path
    assert "zq9tracecanary" not in capfd.readouterr().err


def test_records_past_the_cap_and_after_the_hand_off_are_dropped_and_counted(
    installed: None,
) -> None:
    counts = TraceCounts()
    small = TraceBuffer(clock=SYSTEM_CLOCK, counts=counts, cap=16)
    token = open_buffer(small)
    try:
        for _ in range(18):
            emit(RecordKind.TOOL_CALL)
        _, records = small.close()
        emit(RecordKind.TOOL_CALL)  # a task that outlived its request
    finally:
        release_buffer(token)

    assert len(records) == 16
    assert counts.dropped() == {TraceDrop.BUFFER_FULL: 2, TraceDrop.LATE_APPEND: 1}


async def _mismatched(request: Request) -> JSONResponse:
    emit(RecordKind.LLM_CALL, llm_call(trace_id="ab" * 16))  # another trace id than the response's
    return JSONResponse({}, headers={"X-Trace-Id": TRACE_ID})


def test_a_record_naming_another_trace_drops_the_request_whole(installed: None) -> None:
    seen: list[object] = []
    counts = TraceCounts()
    app = Starlette(routes=[Route("/x", _mismatched, methods=["POST"])])
    traced = TraceRoot(app, sink=seen.append, counts=counts, cap=64)

    with TestClient(traced) as client:
        assert client.post("/x").status_code == 200

    assert seen == [] and counts.dropped() == {TraceDrop.TRACE_MISMATCH: 1}


# ── Installs: counted, one handler, removed with the last app (leo 11) ───────────────────────


def test_installs_are_counted_and_the_handler_goes_with_the_last() -> None:
    assert not record_sink_installed()
    install_record_sink()
    install_record_sink()
    for name in RECORD_LOGGERS:
        assert logging.getLogger(name).handlers.count(RECORD_SINK) == 1
    uninstall_record_sink()
    assert record_sink_installed()
    uninstall_record_sink()
    assert not record_sink_installed()
    uninstall_record_sink()  # one too many changes nothing
    install_record_sink()
    assert record_sink_installed()
    uninstall_record_sink()
    assert not record_sink_installed()


def test_two_apps_in_one_process_and_one_record_give_one_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = use_memory_sink(monkeypatch)
    settings = UNREACHABLE_SETTINGS.model_copy(update={"trace_store": "on"})

    with serve(settings, monkeypatch), serve(settings, monkeypatch) as client:
        assert record_sink_installed()
        response = post_answer(client, {"question": "Do you open on Sundays?"})
    assert not record_sink_installed()

    assert response.status_code == 200
    [trace] = memory.traces
    kinds = [record.kind for record in trace.records]
    assert sorted(kinds) == [RecordKind.EMBEDDING_CALL, RecordKind.RAG_ANSWER]


def test_tracing_off_installs_no_sink(monkeypatch: pytest.MonkeyPatch) -> None:
    with serve(UNREACHABLE_SETTINGS, monkeypatch):
        assert not record_sink_installed()


# ── No harness builds a sink (O4, P2) ───────────────────────────────────────────────────────

HARNESSES: Final = ("evalrun", "intenteval", "tooleval", "extracteval", "redteam", "measure")
BUILDERS: Final = frozenset(
    {"install_record_sink", "TraceWriter", "trace_sink", "trace_store_for", "open_trace_store"}
)


def harness_files() -> list[Path]:
    files = [SRC / "llm_cli.py"]
    for package in HARNESSES:
        files += sorted((SRC / package).rglob("*.py"))
    return files


def test_no_harness_module_imports_the_trace_package_or_names_a_builder() -> None:
    found = []
    for path in harness_files():
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("vectapilot_api.trace"):
                    found.append(f"{path.name}: {node.module}")
                found += [f"{path.name}: {a.name}" for a in node.names if a.name in BUILDERS]
            elif isinstance(node, ast.Import):
                found += [
                    f"{path.name}: {a.name}"
                    for a in node.names
                    if a.name.startswith("vectapilot_api.trace")
                ]
            elif isinstance(node, ast.Attribute | ast.Name):
                name = node.attr if isinstance(node, ast.Attribute) else node.id
                if name in BUILDERS:
                    found.append(f"{path.name}: {name}")
    assert len(harness_files()) > 20 and found == []


def test_a_harness_run_with_the_sink_installed_appends_nothing_and_builds_no_writer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The runtime half: M1's measurement CLI, a dry run of its tiny dataset, in a process where a
    # traced app left the record sink installed. Its records are logged outside any request, so
    # the sink appends nothing, and the CLI's own count check (one `llm_call` per trace id,
    # `llm_cli.own_record`) still passes.
    from tests.test_llm_cli import TINY_DIR, World, write_dataset
    from vectapilot_api import llm_cli
    from vectapilot_api.trace import writer

    def refused(*args: object, **kwargs: object) -> None:
        raise AssertionError("a harness built a trace writer")

    monkeypatch.setattr(writer.TraceWriter, "__init__", refused)
    appended: list[object] = []
    monkeypatch.setattr(sink_module, "_append_record", lambda *a: appended.append(a))
    world = World(root=tmp_path / "repo")
    tiny = write_dataset(world.root / TINY_DIR)

    install_record_sink()
    try:
        code = llm_cli.run(["--dataset", str(tiny)], world.io())
    finally:
        uninstall_record_sink()

    assert code == llm_cli.EXIT_OK, capsys.readouterr().out
    assert appended == []
