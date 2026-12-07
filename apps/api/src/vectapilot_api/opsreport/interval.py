"""H2 — the p95's interval, resampling sessions (`[HAND-WRITE]`, D16 (a): Claude writes
`session_latency_interval` at shesha's request, later; guide
`docs/learning/m9-latency-interval.md`).

D8 (a): a seeded bootstrap that resamples sessions, not turns (turns in one session share a cache,
a router state and a network path, so they are not independent draws), shown with "undercovers at
small n", in the CLI only (the metrics page shows no interval: sofia 2). The type and the
constants below are team code (tests/opsreport/test_interval_types.py); the function is a stub
until H2 is written, and its contract tests (tests/opsreport/test_session_interval.py) are strict
xfails. While it is a stub, the report prints "interval: pending H2" beside each p95.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

from vectapilot_api.evalrun.intervals import DEFAULT_CONFIDENCE

P95_MIN_TURNS: Final = 20
"""ADR 0007's rule, as `measure.latency.latency_summary`'s `min_n`: no p95 below 20 turns."""
BOOTSTRAP_RESAMPLES: Final = 2000
"""As the eval harness (`evalrun.report.DEFAULT_RESAMPLES`): ranks 50 and 1950 at 95 %."""
BOOTSTRAP_SEED: Final = 20261201
"""Fixed before any run (the day D8 was decided), never a flag and never changed to move an
interval (the `evalrun` rule)."""


@dataclass(frozen=True, slots=True)
class LatencyInterval:
    """A cell's p95 and its session-bootstrap interval, in milliseconds.

    `p95_ms` is the cell's own p95 over all its turns; `low_ms` and `high_ms` are two of the
    resampled p95s (exact: each is one resample's float value). Checks itself when built."""

    p95_ms: float
    low_ms: float
    high_ms: float
    sessions: int
    turns: int
    resamples: int
    seed: int
    confidence: Fraction

    @property
    def degenerate(self) -> bool:
        """Every resample gave one value (one session, or equal sessions): zero width is not a 95 %
        interval, and the report says so instead of printing it as one."""
        return self.low_ms == self.high_ms

    def __post_init__(self) -> None:
        for name in ("p95_ms", "low_ms", "high_ms"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, float) or not 0 <= value < 1e12:
                raise ValueError(f"{name} must be a finite float >= 0")
        if self.low_ms > self.high_ms:
            raise ValueError("low_ms <= high_ms must hold")
        for name in ("sessions", "turns", "resamples"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an int >= 1")
        if self.sessions > self.turns:
            raise ValueError("every session has at least one turn: sessions <= turns")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an int")
        if not isinstance(self.confidence, Fraction) or not 0 < self.confidence < 1:
            raise ValueError("confidence must be a Fraction strictly between 0 and 1")


def session_latency_interval(
    sessions: Sequence[Sequence[float]],
    *,
    seed: int = BOOTSTRAP_SEED,
    resamples: int = BOOTSTRAP_RESAMPLES,
    confidence: Fraction = DEFAULT_CONFIDENCE,
    min_n: int = P95_MIN_TURNS,
    draw: Callable[[], float] | None = None,
) -> LatencyInterval | None:
    """One cell's p95 with a seeded percentile bootstrap that resamples sessions. Pure.

    The contract (`docs/plans/m9-pr-checks.md`, "H2" and D8; guide §2):
    1. **Input.** `sessions` holds one cell's turns grouped by session: each inner sequence is one
       session's turn latencies in milliseconds, in the caller's order (the report sorts sessions
       by id, so a seed means the same draw on every machine). n is the number of turns.
    2. **Below `min_n` turns, None** (no p95, so no interval), before any resampling: also for no
       sessions at all.
    3. **The point value** `p95_ms` is `measure.latency.latency_summary` over all n turns with
       `min_n` (the inclusive p95, H3's).
    4. **The interval** is `evalrun.intervals.bootstrap_interval` over the sessions (the items are
       sessions, never turns) with `seed`, `resamples`, `confidence` and `draw` passed through.
       Its statistic, for one resample, pools the resampled sessions' turns and returns their
       inclusive p95 (`latency_summary(pooled, min_n=2)`) as an exact `Fraction` of the float
       (`Fraction(p95)`; a resample always holds at least 2 turns here, since n >= `min_n` >= 2).
       `low_ms` and `high_ms` are the interval's ends as floats (exact: each was one float).
    5. **The result** names `sessions`, `turns` (n), `resamples`, `seed` and `confidence`.
    6. **Errors** are plain `ValueError`s, never a value in the message: a session with no turns,
       a latency that is negative, NaN or infinite, `min_n` below 2, and whatever
       `bootstrap_interval` refuses (seed, resamples, confidence). Checked before any resampling.
    7. **Deterministic.** The same input and seed give the same result twice; the input is never
       modified.
    """
    # TODO(H2, Claude at shesha's request, D16 (a)): implement the contract above. Its tests are
    # tests/opsreport/test_session_interval.py, behind one switch (its `pytestmark`).
    raise NotImplementedError("H2: session_latency_interval is not written yet")
