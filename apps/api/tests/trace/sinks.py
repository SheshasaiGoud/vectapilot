"""The in-memory test sink (M9 PR 1): what `TraceRoot` hands on, kept for a test to read.

`create_app` asks `main.trace_sink(settings)` for its sink while `trace_store` is "on"; tests
replace that function (`use_memory_sink`), so the app is built exactly as production builds it,
with no test-only argument (as tests/test_fastapi_telemetry.py does for its providers).
"""

import dataclasses
import json

import pytest

from vectapilot_api import main
from vectapilot_api.config import Settings
from vectapilot_api.trace.types import FinishedTrace, TraceSink


class MemorySink:
    """Every finished trace, in order. A test sink only: unbounded."""

    def __init__(self) -> None:
        self.traces: list[FinishedTrace] = []

    def __call__(self, trace: FinishedTrace) -> None:
        self.traces.append(trace)


def use_memory_sink(monkeypatch: pytest.MonkeyPatch) -> MemorySink:
    """Make every app built after this call (with `trace_store = "on"`) hand its traces here."""
    sink = MemorySink()

    def picked(settings: Settings) -> TraceSink:
        return sink

    monkeypatch.setattr(main, "trace_sink", picked)
    return sink


def as_text(trace: FinishedTrace) -> str:
    """Everything a trace holds, as one JSON text (what a canary is searched in)."""
    return json.dumps(dataclasses.asdict(trace), default=str, sort_keys=True)


def as_texts(traces: list[FinishedTrace]) -> list[str]:
    return [as_text(trace) for trace in traces]
