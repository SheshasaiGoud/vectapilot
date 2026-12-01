"""A scripted clock and an opened buffer, for tests of `trace.context` without the middleware."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Final

from vectapilot_api.trace.context import TraceBuffer, TraceCounts, open_buffer, release_buffer

T0: Final = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class StepClock:
    """Monotonic time that moves only when a test says so (seconds), and a fixed wall clock."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.wall_reads = 0

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> datetime:
        self.wall_reads += 1
        return T0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@contextmanager
def opened(
    clock: StepClock | None = None, *, cap: int = 256, counts: TraceCounts | None = None
) -> Iterator[TraceBuffer]:
    """A buffer opened in the caller's context, as `TraceRoot` opens one, released after."""
    buffer = TraceBuffer(clock=clock or StepClock(), counts=counts or TraceCounts(), cap=cap)
    token = open_buffer(buffer)
    try:
        yield buffer
    finally:
        release_buffer(token)


def at(offset_ms: float) -> datetime:
    return T0 + timedelta(milliseconds=offset_ms)
