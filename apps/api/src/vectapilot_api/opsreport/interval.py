"""H2 — the p95's interval, resampling sessions (`[HAND-WRITE]`, D16 (a): written by Claude at
shesha's request on 2026-12-08, for shesha's review and explain-back; guide
`docs/learning/m9-latency-interval.md`).

D8 (a): a seeded bootstrap that resamples sessions, not turns (turns in one session share a cache,
a router state and a network path, so they are not independent draws), shown with "undercovers at
small n", in the CLI only (the metrics page shows no interval: sofia 2). The type and the
constants below are team code (tests/opsreport/test_interval_types.py); the function reuses M2's
bootstrap (`evalrun.intervals.bootstrap_interval`) and M1's p95 (`measure.latency.latency_summary`)
and has no percentile or resampling code of its own. Its contract tests are
tests/opsreport/test_session_interval.py. The report prints each cell's interval beside its p95
("low to high"), "degenerate (zero width)" for a zero-width one and "none (n < 20)" below 20 turns.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

from vectapilot_api.evalrun.intervals import (
    DEFAULT_CONFIDENCE,
    bootstrap_interval,
    percentile_ranks,
)
from vectapilot_api.measure.latency import latency_summary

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
       a latency that is negative, NaN or infinite, `min_n` below 2 or not an int, and whatever
       `bootstrap_interval` refuses (seed, resamples, confidence). Checked before any resampling.
    7. **Deterministic.** The same input and seed give the same result twice; the input is never
       modified.
    """
    # 6. Every check first, whatever the turn count: messages name the rule, never a value.
    if not isinstance(min_n, int) or min_n < 2:  # a bool is an int below 2
        raise ValueError("min_n must be an int of at least 2")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an int")
    percentile_ranks(resamples, confidence)  # bootstrap_interval's own checks, run now
    groups = [tuple(session) for session in sessions]  # 7. copies: the input is never touched
    if any(len(group) == 0 for group in groups):
        raise ValueError("every session must have at least one turn")
    if not groups:
        return None  # 2. no sessions: no turns, no p95
    turns = [latency for group in groups for latency in group]
    point = latency_summary(turns, min_n=min_n)  # 3. also checks every latency (finite, >= 0)
    if point.p95_ms is None:
        return None  # 2. below min_n turns: no p95, so no interval

    def pooled_p95(resample: Sequence[tuple[float, ...]]) -> Fraction:
        """4. One resample's statistic: the inclusive p95 of its sessions' turns, pooled."""
        p95 = latency_summary([t for group in resample for t in group], min_n=2).p95_ms
        # Unreachable while min_n >= 2 (one session of n turns, or >= 2 sessions): kept on
        # purpose so a later change to that floor fails loudly (guide §5 Q6, shesha's call).
        if p95 is None:
            raise ValueError("a resample must hold at least 2 turns")
        return Fraction(p95)  # exact: every float is a binary fraction

    interval = bootstrap_interval(
        groups, pooled_p95, seed=seed, resamples=resamples, confidence=confidence, draw=draw
    )
    return LatencyInterval(  # 5.
        p95_ms=point.p95_ms,
        low_ms=float(interval.low),  # exact: each end is one resample's float
        high_ms=float(interval.high),
        sessions=len(groups),
        turns=len(turns),
        resamples=resamples,
        seed=seed,
        confidence=confidence,
    )
