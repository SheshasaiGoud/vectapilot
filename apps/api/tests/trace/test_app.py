"""M9 PR 1: how `create_app` installs the root span, and the settings and fences around it (P2, P3,
O3, O6 as extended by ananya A4, O16).
"""

import ast
import os
import re
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.pool import QueuePool

from tests.conftest import make_settings
from tests.trace.sinks import MemorySink, use_memory_sink
from vectapilot_api import main
from vectapilot_api.business import HEADER_ENVIRONMENTS
from vectapilot_api.config import Settings
from vectapilot_api.guards.redact import RequestScope
from vectapilot_api.main import create_app
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.rows import default_retention
from vectapilot_api.trace.types import Untraced, discard
from vectapilot_api.trace.writer import PostgresTraceStore, TraceWriter

API_DIR: Final = Path(__file__).resolve().parents[2]
SRC: Final = API_DIR / "src" / "vectapilot_api"
REPO_DIR: Final = API_DIR.parents[1]


def middleware_kwargs(settings: Settings) -> dict[str, Any]:
    app = create_app(settings)
    [scope, root] = app.user_middleware  # outermost first
    classes: list[object] = [scope.cls, root.cls]
    assert classes == [RequestScope, TraceRoot]
    kwargs: dict[str, Any] = dict(root.kwargs)
    assert kwargs["counts"] is app.state.trace_counts
    return kwargs


# ── P2: the switch ───────────────────────────────────────────────────────────────────────────


def test_off_installs_the_root_with_the_no_op_sink_even_when_a_sink_is_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_memory_sink(monkeypatch)

    kwargs = middleware_kwargs(make_settings())

    assert kwargs["sink"] is discard
    assert kwargs["cap"] == 256


def test_on_hands_traces_to_the_sink_main_picks(monkeypatch: pytest.MonkeyPatch) -> None:
    sink = use_memory_sink(monkeypatch)

    kwargs = middleware_kwargs(make_settings(trace_store="on", trace_buffer_cap=32))

    assert kwargs["sink"] is sink
    assert kwargs["cap"] == 32


def test_on_hands_traces_to_the_writer_with_the_apps_own_counts() -> None:
    # PR 2: the sink `main.trace_sink` builds is the writer; the lifespan starts it.
    app = create_app(make_settings(trace_store="on", trace_queue_size=7))
    [_scope, root] = app.user_middleware
    writer = root.kwargs["sink"]

    assert isinstance(writer, TraceWriter) and writer is app.state.trace_writer
    assert writer._counts is app.state.trace_counts
    assert writer._queue_size == 7 and not writer.running


def test_off_builds_no_writer() -> None:
    assert create_app(make_settings()).state.trace_writer is None


@pytest.mark.parametrize("environment", ["local", "test", "ci", "production"])
def test_the_writer_stores_kb_rows_only_where_the_header_seam_exists(environment: str) -> None:
    # Mutation W2: this one line holds decision (b) for production: KB rows name the header
    # seam's business, which exists in local, test and ci only (`business.HEADER_ENVIRONMENTS`).
    settings = make_settings().model_copy(update={"environment": environment})

    writer = main.trace_sink(settings, TraceCounts(), default_retention)

    assert isinstance(writer, TraceWriter)
    assert writer._business_level is (environment in HEADER_ENVIRONMENTS)
    assert writer._business_level is (environment != "production")


def test_the_writers_store_is_its_own_one_connection_engine_of_the_app_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara 4: every other test replaces `trace_store_for`; this one runs it, through the app's own
    # lifespan. The DSN is the app role's (`database_url`, never the owner's), on an engine of
    # its own (one connection), never the app's shared engine.
    made: list[object] = []
    real = main.trace_store_for

    def recorded(settings: Settings) -> object:
        store = real(settings)
        made.append(store)
        return store

    monkeypatch.setattr(main, "trace_store_for", recorded)
    settings = make_settings(trace_store="on")
    app = create_app(settings)

    with TestClient(app):
        [store] = made
        assert isinstance(store, PostgresTraceStore) and store._engine is not None
        assert store._engine is not app.state.db_engine
        pool = store._engine.pool
        assert isinstance(pool, QueuePool) and (pool.size(), pool._max_overflow) == (1, 0)
        expected = make_url(str(settings.database_url.get_secret_value()))
        assert (store._engine.url.username, store._engine.url.database) == (
            expected.username,
            expected.database,
        )
        assert store._timeout_ms == round(settings.trace_write_timeout_seconds * 1000)


@pytest.mark.parametrize("trace_store", ["off", "on"])
def test_the_probes_leave_no_trace_and_no_count(
    trace_store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = use_memory_sink(monkeypatch)
    app = create_app(make_settings(trace_store=trace_store))

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503  # nothing listens on port 1

    assert sink.traces == []
    assert app.state.trace_counts.untraced_counts() == {}
    assert app.state.trace_counts.dropped() == {}


def test_a_404_and_the_docs_are_counted_by_label_never_by_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink: MemorySink = use_memory_sink(monkeypatch)
    app = create_app(make_settings(trace_store="on"))

    with TestClient(app) as client:
        client.get("/v1/no-such-route-zq9tracecanary")
        client.get("/openapi.json")

    assert sink.traces == []
    assert app.state.trace_counts.untraced_counts() == {
        (Untraced.NO_TRACE_ID, "unmatched"): 1,
        (Untraced.NO_TRACE_ID, "/openapi.json"): 1,
    }


# ── P2, P3: the settings ─────────────────────────────────────────────────────────────────────


def clean_settings(monkeypatch: pytest.MonkeyPatch, **values: Any) -> Settings:
    for name in [k for k in os.environ if k.startswith("VECTAPILOT_")]:
        monkeypatch.delenv(name)
    return Settings(
        _env_file=None, database_url="postgresql://u@h/d", redis_url="redis://h", **values
    )


def test_tracing_is_off_by_default_and_the_bounds_are_p3s_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = clean_settings(monkeypatch)

    assert (settings.trace_store, settings.trace_buffer_cap) == ("off", 256)
    # PR 2 (P3): queue 1,000 requests; flush at 100 rows or 1 s; each write at most 2 s.
    assert (
        settings.trace_queue_size,
        settings.trace_flush_rows,
        settings.trace_flush_seconds,
        settings.trace_write_timeout_seconds,
    ) == (1_000, 100, 1.0, 2.0)


@pytest.mark.parametrize(
    "values",
    [
        {"trace_store": "yes"},
        {"trace_buffer_cap": 15},
        {"trace_buffer_cap": 4_097},
        {"trace_queue_size": 0},
        {"trace_queue_size": 100_001},
        {"trace_flush_rows": 0},
        {"trace_flush_seconds": 0},
        {"trace_flush_seconds": float("inf")},
        {"trace_write_timeout_seconds": 0},
        {"trace_write_timeout_seconds": 10.5},
    ],
)
def test_out_of_range_trace_settings_stop_startup(
    values: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError):
        clean_settings(monkeypatch, **values)


M3_WINDOW_DEFAULTS: Final[dict[str, object]] = {
    "embeddings_provider": "fake",
    "embeddings_model": None,
    "embeddings_dimension": 1024,
    "embeddings_timeout_seconds": 30.0,
    "rag_min_score": 0.3,
    "rag_context_k": 5,
    "rag_weak_evidence_outcome": "dont_know",
    "rag_retrieval_mode": "vector",
    "rag_candidate_k": 20,
    "rag_rrf_k": 60,
}
"""O6 (ananya A4): M3's window fences the `rag_*` and `embeddings_*` defaults while M9's PRs add
settings to `config.py`. Every such field, by name and default."""


def test_the_m3_window_defaults_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = clean_settings(monkeypatch)

    fenced = {
        name: getattr(settings, name)
        for name in Settings.model_fields
        if name.startswith(("rag_", "embeddings_"))
    }
    assert fenced == M3_WINDOW_DEFAULTS


def test_compose_turns_tracing_on_for_make_up_once() -> None:
    compose = (REPO_DIR / "infra" / "compose.yaml").read_text(encoding="utf-8")

    assert compose.count("VECTAPILOT_TRACE_STORE") == 1
    assert '  VECTAPILOT_TRACE_STORE: "on"\n' in compose


# ── O1, O16: fences in the source ────────────────────────────────────────────────────────────


def python_files(root: Path) -> list[Path]:
    return sorted(root.rglob("*.py"))


def test_no_module_imports_opentelemetry() -> None:
    found = []
    for path in python_files(SRC):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            found += [f"{path.name}: {n}" for n in names if n.split(".")[0] == "opentelemetry"]
    assert found == []


PRINTS: Final = "cli.py"
"""The owner's purge command (M9 PR 2): it prints counts and fixed text to the owner's terminal and
builds no span, record or row, so the fence below exempts it alone, and the test after it checks
what it may import."""


def test_the_trace_package_formats_nothing() -> None:
    # O1, zara Z2: no `str()`, `repr()`, `format()`, f-string or `%` formatting anywhere in
    # `trace/`, so no validation error, exception message or value can be written into a span.
    found = []
    for path in python_files(SRC / "trace"):
        if path.name == PRINTS:
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.JoinedStr):
                found.append(f"{path.name}:{node.lineno} f-string")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in {"str", "repr", "format", "print"}:
                    found.append(f"{path.name}:{node.lineno} {node.func.id}()")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"format", "errors", "json", "format_exc"}:
                    found.append(f"{path.name}:{node.lineno} .{node.func.attr}()")
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
                found.append(f"{path.name}:{node.lineno} %")
    assert found == []


def test_the_one_module_that_prints_builds_no_span_record_or_row() -> None:
    tree = ast.parse((SRC / "trace" / PRINTS).read_text("utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module and "trace" in node.module
    }
    assert imported == {"vectapilot_api.trace.purge"}


def test_only_the_middleware_opens_a_buffer() -> None:
    sets = []
    opens = []
    for path in python_files(SRC):
        text = path.read_text("utf-8")
        sets += [path.name for _ in re.finditer(r"_BUFFER\.set\(", text)]
        opens += [path.name for _ in re.finditer(r"\bopen_buffer\(", text)]
    assert sets == ["context.py"]  # inside `open_buffer` itself
    assert sorted(opens) == ["context.py", "middleware.py"]  # its definition, its one caller
