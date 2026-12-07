"""H2's contract, executable: `opsreport.interval.session_latency_interval` (`[HAND-WRITE]`, D16
(a): Claude writes it at shesha's request; guide `docs/learning/m9-latency-interval.md`).

**One switch.** Every test here runs H2, so the module carries one `pytestmark`: a strict xfail on
`NotImplementedError`. While H2 is the stub, each shows `xfailed`; once it is written, delete the
`pytestmark` statement when every one shows `XPASS(strict)`.

**Expected values are derived by hand** in the comments. Most tests script the bootstrap's draws
(`draw`, passed through to `bootstrap_interval`): each resample takes one draw per **session**, as
index `int(draw * sessions)`, so a scripted list says exactly which sessions each resample holds.
For sorted turns x of length L, the inclusive p95 is (x[j] * (20 - d) + x[j + 1] * d) / 20 with
j, d = divmod(19 * (L - 1), 20). The percentile ranks for B resamples at confidence c are
ceil(B * (1 - c) / 2) (at least 1) and ceil(B * (1 + c) / 2).
"""

import math
from collections.abc import Callable, Sequence
from fractions import Fraction

import pytest

from vectapilot_api.measure.latency import latency_summary
from vectapilot_api.opsreport.interval import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    session_latency_interval,
)

pytestmark = pytest.mark.xfail(
    strict=True, raises=NotImplementedError, reason="H2 (session_latency_interval) is not written"
)


def scripted(values: Sequence[float]) -> tuple[Callable[[], float], list[int]]:
    """A `draw` that returns `values` in order (and raises past their end), and its call count."""
    remaining = list(values)
    calls = [0]

    def draw() -> float:
        calls[0] += 1
        return remaining.pop(0)

    return draw, calls


# ── 2. Below min_n: None, before any resampling ────────────────────────────────────────────


def test_below_20_turns_there_is_no_p95_and_no_interval() -> None:
    draw, calls = scripted([])

    assert session_latency_interval([[1.0] * 10, [2.0] * 9], draw=draw) is None  # 19 turns
    assert session_latency_interval([], draw=draw) is None
    assert calls == [0]


def test_min_n_is_the_threshold() -> None:
    sessions = [[10.0, 20.0], [30.0, 40.0]]
    draw, _ = scripted([0.0, 0.0, 0.75, 0.75])

    result = session_latency_interval(sessions, resamples=2, min_n=4, draw=draw)

    # Point: [10, 20, 30, 40], j, d = divmod(19 * 3, 20) = (2, 17): (30 * 3 + 40 * 17) / 20 = 38.5.
    # Resample (0, 0): [10, 10, 20, 20] -> (20 * 3 + 20 * 17) / 20 = 20.
    # Resample (1, 1): [30, 30, 40, 40] -> 40. B = 2 at 95 %: ranks 1 and 2 -> 20 and 40.
    assert result is not None
    assert result.p95_ms == pytest.approx(38.5)
    assert (result.low_ms, result.high_ms) == (20.0, 40.0)
    assert session_latency_interval(sessions, resamples=2, min_n=5) is None


# ── 3. The point value is H3's p95 over all turns ──────────────────────────────────────────


def test_the_point_value_is_h3s_p95_over_every_turn() -> None:
    sessions = [[float(i)] for i in range(1, 21)]
    draw, _ = scripted([0.0] * 60)

    result = session_latency_interval(sessions, resamples=3, draw=draw)

    # 1..20: j, d = (18, 1): (19 * 19 + 20) / 20 = 19.05, exactly H3's value.
    assert result is not None
    assert result.p95_ms == latency_summary([float(i) for i in range(1, 21)]).p95_ms
    assert result.p95_ms == pytest.approx(19.05)
    # Every draw is 0.0: every resample is twenty copies of session 0 (1 ms), p95 1.
    assert (result.low_ms, result.high_ms, result.degenerate) == (1.0, 1.0, True)


# ── 4. Sessions, never turns ───────────────────────────────────────────────────────────────


def test_it_resamples_sessions_not_turns() -> None:
    sessions = [[100.0] * 10, [300.0] * 10]
    draw, calls = scripted([0.0, 0.0, 0.75, 0.75, 0.0, 0.75])

    result = session_latency_interval(sessions, resamples=3, draw=draw)

    # Two draws per resample (two sessions), never twenty (turns): 6 in all.
    # (0, 0): twenty 100s -> 100. (1, 1): twenty 300s -> 300. (0, 1): ten 100s and ten 300s,
    # j, d = (18, 1): (300 * 19 + 300) / 20 = 300. Sorted [100, 300, 300]; B = 3 at 95 %:
    # ranks ceil(0.075) = 1 and ceil(2.925) = 3 -> 100 and 300. Point: all 20 turns -> 300.
    assert calls == [6]
    assert result is not None
    assert (result.p95_ms, result.low_ms, result.high_ms) == (300.0, 100.0, 300.0)
    assert (result.sessions, result.turns, result.resamples) == (2, 20, 3)


def test_the_confidence_picks_the_ranks() -> None:
    sessions = [[100.0] * 10, [200.0] * 10, [300.0] * 10]
    # int(draw * 3): 0.0 -> 0, 0.5 -> 1, 0.9 -> 2. Resamples (0,0,0), (1,1,1), (1,1,1), (2,2,2)
    # give 100, 200, 200 and 300: sorted [100, 200, 200, 300].
    draws = [0.0] * 3 + [0.5] * 3 + [0.5] * 3 + [0.9] * 3
    half_draw, _ = scripted(draws)
    full_draw, _ = scripted(draws)

    half = session_latency_interval(
        sessions, resamples=4, confidence=Fraction(1, 2), draw=half_draw
    )
    full = session_latency_interval(sessions, resamples=4, draw=full_draw)

    # 50 %: ranks ceil(4 * 1/4) = 1 and ceil(4 * 3/4) = 3 -> 100 and 200.
    # 95 %: ranks ceil(0.1) = 1 and ceil(3.9) = 4 -> 100 and 300.
    assert half is not None and full is not None
    assert (half.low_ms, half.high_ms, half.confidence) == (100.0, 200.0, Fraction(1, 2))
    assert (full.low_ms, full.high_ms, full.confidence) == (100.0, 300.0, Fraction(95, 100))
    # Point: thirty turns, j, d = divmod(19 * 29, 20) = (27, 11): x[27] = x[28] = 300.
    assert full.p95_ms == 300.0


def test_one_session_gives_a_degenerate_interval() -> None:
    sessions = [[float(i) for i in range(1, 21)]]

    result = session_latency_interval(sessions, resamples=50)

    # Every resample is that one session again: every resampled p95 is 19.05.
    assert result is not None
    assert result.low_ms == result.high_ms == result.p95_ms
    assert result.degenerate


# ── 5 and 7. What it names; deterministic ──────────────────────────────────────────────────


def test_the_result_names_its_inputs_and_defaults() -> None:
    sessions = [[float(i), float(i) + 0.5] for i in range(1, 11)]  # 10 sessions, 20 turns

    result = session_latency_interval(sessions, resamples=40)

    assert result is not None
    assert (result.sessions, result.turns, result.resamples) == (10, 20, 40)
    assert (result.seed, result.confidence) == (BOOTSTRAP_SEED, Fraction(95, 100))
    assert BOOTSTRAP_RESAMPLES == 2000


def test_the_same_seed_gives_the_same_interval_twice_and_the_input_is_untouched() -> None:
    sessions = [[float((7 * i) % 23 + 1), float((11 * i) % 29 + 1)] for i in range(1, 16)]
    before = [list(s) for s in sessions]

    first = session_latency_interval(sessions, seed=7, resamples=200)
    second = session_latency_interval(sessions, seed=7, resamples=200)

    assert first is not None
    assert first == second
    assert first.seed == 7
    assert sessions == before


# ── 6. Errors ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("sessions", "options"),
    [
        ([[1.0] * 20, []], {}),  # a session with no turns
        ([[1.0] * 19 + [-5.25]], {}),  # a negative latency
        ([[1.0] * 19 + [math.nan]], {}),
        ([[1.0] * 19 + [math.inf]], {}),
        ([[1.0] * 20], {"min_n": 1}),
        ([[1.0] * 20], {"resamples": 0}),
        ([[1.0] * 20], {"confidence": Fraction(3, 2)}),
    ],
    ids=["empty-session", "negative", "nan", "inf", "min-n", "resamples", "confidence"],
)
def test_bad_input_raises_a_plain_value_error_without_a_value(
    sessions: list[list[float]], options: dict[str, object]
) -> None:
    with pytest.raises(ValueError) as raised:
        session_latency_interval(sessions, **options)  # type: ignore[arg-type]

    assert type(raised.value) is ValueError
    assert "5.25" not in str(raised.value)
