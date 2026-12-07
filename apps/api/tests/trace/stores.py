"""The writer's store in memory (M9 PR 2): what `TraceWriter` writes, kept for a test to read.

`create_app`'s lifespan asks `main.trace_store_for(settings)` for the writer's store while
`trace_store` is "on"; tests replace that function (`use_memory_store`), so the app, its writer and
its record sink are built exactly as production builds them, with no test-only argument (as
`tests/trace/sinks.py` does for the sink). A store can fail every write or only its first ones,
hang on its first one (a writer "hung at its bound"), or hang on every one.
"""

import asyncio
import dataclasses
import json
from dataclasses import dataclass, field

import pytest

from vectapilot_api import main
from vectapilot_api.config import Settings
from vectapilot_api.trace.rows import Row, TraceRows
from vectapilot_api.trace.writer import TraceStore


@dataclass
class MemoryStore:
    """Every business's rows as written, in order (module docstring)."""

    fail: BaseException | None = None
    fail_first: int = 0
    """Refuse this many writes first (an `OSError`), then write."""
    hang_first: bool = False
    hang: bool = False
    written: list[TraceRows] = field(default_factory=list)
    calls: int = 0
    closed: bool = False

    async def write(self, rows: TraceRows) -> None:
        self.calls += 1
        if self.hang or (self.hang_first and self.calls == 1):
            await asyncio.Event().wait()
        if self.fail is not None:
            raise self.fail
        if self.calls <= self.fail_first:
            raise OSError("refused")
        self.written.append(rows)

    async def aclose(self) -> None:
        self.closed = True

    def spans(self) -> list[Row]:
        return [span for rows in self.written for span in rows.spans]

    def llm_calls(self) -> list[Row]:
        return [row for rows in self.written for row in rows.llm_calls]

    def embedding_calls(self) -> list[Row]:
        return [row for rows in self.written for row in rows.embedding_calls]

    def drops(self) -> list[Row]:
        return [row for rows in self.written for row in rows.drops]


def use_memory_store(
    monkeypatch: pytest.MonkeyPatch, store: MemoryStore | None = None
) -> MemoryStore:
    """Make every app started after this call (with `trace_store = "on"`) write here."""
    kept = store or MemoryStore()

    def picked(settings: Settings) -> TraceStore:
        return kept

    monkeypatch.setattr(main, "trace_store_for", picked)
    return kept


def rows_text(store: MemoryStore) -> str:
    """Every row written, as one JSON text (what a canary is searched in)."""
    return json.dumps(
        [dataclasses.asdict(rows) for rows in store.written], default=str, sort_keys=True
    )
