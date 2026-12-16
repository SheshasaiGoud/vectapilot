"""The in-memory test sink (M9 PR 1): what `TraceRoot` hands on, kept for a test to read.

`create_app` asks `main.trace_sink(settings, counts, retention)` for its sink while `trace_store` is
"on"; tests replace that function (`use_memory_sink`), so the app is built exactly as production
builds it, with no test-only argument (as tests/test_fastapi_telemetry.py does for its providers).
Since PR 2 the record sink is installed too (the app's lifespan), so a trace carries its records; a
KB ingest or reindex hands on `BusinessRecords` instead of a trace. Since M10 PR 12 a request that
crashed before its response, with a verified business, hands on an `UntracedError` too.
"""

import dataclasses
import json

import pytest

from vectapilot_api import main
from vectapilot_api.config import Settings
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.rows import RetentionFor
from vectapilot_api.trace.types import (
    BusinessRecords,
    FinishedTrace,
    Traced,
    TraceSink,
    UntracedError,
)


class MemorySink:
    """Every finished trace, in order, every request's business-level records and every untraced
    app error (M10 PR 12). A test sink only: unbounded."""

    def __init__(self) -> None:
        self.traces: list[FinishedTrace] = []
        self.business_level: list[BusinessRecords] = []
        self.errors: list[UntracedError] = []

    def __call__(self, trace: Traced) -> None:
        if isinstance(trace, FinishedTrace):
            self.traces.append(trace)
        elif isinstance(trace, UntracedError):
            self.errors.append(trace)
        else:
            self.business_level.append(trace)


def use_memory_sink(monkeypatch: pytest.MonkeyPatch) -> MemorySink:
    """Make every app built after this call (with `trace_store = "on"`) hand its traces here."""
    sink = MemorySink()

    def picked(settings: Settings, counts: TraceCounts, retention: RetentionFor) -> TraceSink:
        return sink

    monkeypatch.setattr(main, "trace_sink", picked)
    return sink


def as_text(trace: Traced) -> str:
    """Everything a trace holds, as one JSON text (what a canary is searched in)."""
    return json.dumps(dataclasses.asdict(trace), default=str, sort_keys=True)


def as_texts(traces: list[FinishedTrace]) -> list[str]:
    return [as_text(trace) for trace in traces]
