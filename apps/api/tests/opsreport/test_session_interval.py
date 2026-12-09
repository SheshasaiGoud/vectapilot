"""H2's contract, executable: `opsreport.interval.session_latency_interval` (`[HAND-WRITE]`, D16
(a): Claude writes it at shesha's request; guide `docs/learning/m9-latency-interval.md`).

**The switch is off** (2026-12-08): H2 is written (Claude at shesha's request, D16 (a)), so the
module's strict-xfail `pytestmark` is gone and every test here runs. The tests after the scaffold's
nine (marked "added with H2") pin what the contract says and the scaffold left open.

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

from vectapilot_api.evalrun.intervals import bootstrap_interval
from vectapilot_api.measure.latency import latency_summary
from vectapilot_api.opsreport.interval import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    session_latency_interval,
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


# ── Added with H2 (2026-12-08): what the contract says and the scaffold's tests left open ───


def p95_fraction(turns: Sequence[float]) -> Fraction:
    """H3's inclusive p95 of `turns` as an exact `Fraction` (the contract's statistic)."""
    p95 = latency_summary(turns, min_n=2).p95_ms
    assert p95 is not None
    return Fraction(p95)


def test_resampling_sessions_and_resampling_turns_give_different_intervals() -> None:
    # Two sessions of ten equal turns each, the real seed and B = 2000.
    # Sessions: a resample is (0, 0), (1, 1) or mixed, each p95 100, 300 or 300, so about a quarter
    # of the 2000 values are 100 and rank 50 is 100: [100, 300].
    # Turns: a resample of 20 turns has p95 100 only with no 300 at all, and 110 with exactly one
    # (j, d = (18, 1)): together 21 in 2^20 of resamples, so rank 50 is 300: [300, 300], zero
    # width, as if the twenty correlated turns were twenty independent draws.
    sessions = [[100.0] * 10, [300.0] * 10]
    turns = [t for session in sessions for t in session]

    result = session_latency_interval(sessions)
    by_turns = bootstrap_interval(
        [[t] for t in turns],
        lambda resample: p95_fraction([t for one in resample for t in one]),
        seed=BOOTSTRAP_SEED,
        resamples=BOOTSTRAP_RESAMPLES,
    )

    assert result is not None
    assert (result.low_ms, result.high_ms, result.degenerate) == (100.0, 300.0, False)
    assert (by_turns.low, by_turns.high) == (Fraction(300), Fraction(300))
    assert (result.sessions, result.turns) == (2, 20)


def test_the_callers_session_order_decides_what_an_index_names() -> None:
    # Contract 1: one draw of 0.0 names the first session in the caller's order.
    forward, _ = scripted([0.0, 0.0])
    backward, _ = scripted([0.0, 0.0])
    sessions = [[100.0] * 10, [300.0] * 10]

    first = session_latency_interval(sessions, resamples=1, draw=forward)
    reversed_ = session_latency_interval(sessions[::-1], resamples=1, draw=backward)

    assert first is not None and reversed_ is not None
    assert (first.low_ms, first.high_ms) == (100.0, 100.0)
    assert (reversed_.low_ms, reversed_.high_ms) == (300.0, 300.0)
    assert first.p95_ms == reversed_.p95_ms == 300.0  # the point value ignores the order


def test_draw_is_passed_through_and_the_seed_is_only_recorded_then() -> None:
    # Three sessions, four resamples: exactly 3 * 4 = 12 draws, whatever the seed.
    sessions = [[100.0] * 10, [200.0] * 10, [300.0] * 10]
    draws = [0.0] * 3 + [0.5] * 3 + [0.5] * 3 + [0.9] * 3
    one, one_calls = scripted(draws)
    two, two_calls = scripted(draws)

    first = session_latency_interval(sessions, seed=1, resamples=4, draw=one)
    second = session_latency_interval(sessions, seed=2, resamples=4, draw=two)

    assert one_calls == two_calls == [12]
    assert first is not None and second is not None
    assert (first.low_ms, first.high_ms) == (second.low_ms, second.high_ms) == (100.0, 300.0)
    assert (first.seed, second.seed) == (1, 2)


def test_without_draw_the_seed_decides_the_draws() -> None:
    sessions = [[float((7 * i) % 23 + 1), float((11 * i) % 29 + 1)] for i in range(1, 16)]

    by_seed = session_latency_interval(sessions, seed=7, resamples=200)
    expected = bootstrap_interval(
        [tuple(s) for s in sessions],
        lambda resample: p95_fraction([t for one in resample for t in one]),
        seed=7,
        resamples=200,
    )

    assert by_seed is not None
    assert (by_seed.low_ms, by_seed.high_ms) == (float(expected.low), float(expected.high))


def test_the_ends_are_exactly_one_resamples_float() -> None:
    # Each end must be H3's float for that resample to the last bit (Fraction(x) and float()
    # round-trip exactly), never a re-rounded value. Resample (0, 0) pools [0.1, 0.1, 0.2, 0.2]:
    # p95 0.2. Resample (0, 1) pools every turn: (0.3 * 3 + 0.7 * 17) / 20, which is 0.64 in exact
    # arithmetic and 0.6399999999999999 in floats (17 significant digits: rounding to 15 or fewer
    # would give 0.64). It is the point value too.
    sessions = [[0.1, 0.2], [0.3, 0.7]]
    draw, _ = scripted([0.0, 0.0, 0.0, 0.75])

    result = session_latency_interval(sessions, resamples=2, min_n=4, draw=draw)

    every_turn = latency_summary([0.1, 0.2, 0.3, 0.7], min_n=4).p95_ms
    assert result is not None
    assert result.low_ms == latency_summary([0.1, 0.2, 0.1, 0.2], min_n=2).p95_ms
    assert result.high_ms == every_turn == result.p95_ms
    assert result.high_ms == 0.6399999999999999 != 0.64

    # The same value as the lower end: resamples (0, 1) and (1, 1), the latter [0.3, 0.3, 0.7, 0.7]
    # with p95 0.7.
    draw, _ = scripted([0.0, 0.75, 0.75, 0.75])
    lower = session_latency_interval(sessions, resamples=2, min_n=4, draw=draw)

    assert lower is not None
    assert (lower.low_ms, lower.high_ms) == (0.6399999999999999, 0.7)


def test_a_resample_with_fewer_than_min_n_turns_still_has_a_p95() -> None:
    # Inside a resample the 20-turn rule does not apply (guide 1.4): the statistic uses min_n=2.
    # 20 turns in 2 sessions; resample (1, 1) pools only [500, 500]: p95 500, not "no p95".
    sessions = [[1.0] * 19, [500.0]]
    draw, _ = scripted([0.75, 0.75])

    result = session_latency_interval(sessions, resamples=1, draw=draw)

    # Point: nineteen 1s and one 500, j, d = (18, 1): (1 * 19 + 500) / 20 = 25.95.
    assert result is not None
    assert (result.low_ms, result.high_ms) == (500.0, 500.0)
    assert result.p95_ms == pytest.approx(25.95)


def test_equal_sessions_give_a_degenerate_interval() -> None:
    # Every resample pools ten copies of the same two turns: one value for all 2000 resamples.
    result = session_latency_interval([[5.0, 7.0]] * 10)

    assert result is not None
    assert result.low_ms == result.high_ms == result.p95_ms
    assert result.degenerate


def test_tuples_and_lists_give_the_same_result_and_neither_is_modified() -> None:
    as_lists = [[30.0, 10.0, 20.0], [5.0, 1.0], [9.0, 2.0, 7.0, 4.0]] * 3  # 27 turns, unsorted
    as_tuples = tuple(tuple(s) for s in as_lists)
    inner = [id(s) for s in as_lists]
    before = [list(s) for s in as_lists]

    from_lists = session_latency_interval(as_lists, resamples=100)
    from_tuples = session_latency_interval(as_tuples, resamples=100)

    assert from_lists is not None
    assert from_lists == from_tuples
    assert as_lists == before  # same values, same order: nothing sorted in place
    assert [id(s) for s in as_lists] == inner  # same session objects, none replaced


@pytest.mark.parametrize(
    ("sessions", "options"),
    [
        ([[-5.25]], {}),  # a bad latency below min_n turns
        ([], {"min_n": 1}),  # min_n with no sessions
        ([[1.0]], {"resamples": 0}),
        ([[1.0]], {"confidence": Fraction(1)}),
        ([[1.0]], {"seed": True}),  # a bool is not a seed
        ([[1.0]], {"seed": 7.0}),
        ([[1.0], []], {}),
        ([], {"min_n": "3"}),  # not an int: a ValueError, never a TypeError from the comparison
        ([], {"min_n": 2.5}),
        ([], {"min_n": True}),
    ],
    ids=[
        "latency",
        "min-n",
        "resamples",
        "confidence",
        "seed-bool",
        "seed-float",
        "empty",
        "min-n-str",
        "min-n-float",
        "min-n-bool",
    ],
)
def test_bad_input_raises_even_below_min_n_turns(
    sessions: list[list[float]], options: dict[str, object]
) -> None:
    # Contract 6: the checks come first, so a bad call never hides behind "no p95 yet".
    with pytest.raises(ValueError) as raised:
        session_latency_interval(sessions, **options)  # type: ignore[arg-type]

    assert type(raised.value) is ValueError
    assert "5.25" not in str(raised.value)


@pytest.mark.parametrize(
    "options",
    [{"resamples": 0}, {"confidence": Fraction(0)}, {"seed": "7"}, {"min_n": 1}],
    ids=["resamples", "confidence", "seed", "min-n"],
)
def test_a_bad_option_never_draws(options: dict[str, object]) -> None:
    draw, calls = scripted([0.0] * 100)

    with pytest.raises(ValueError):
        session_latency_interval([[1.0] * 10, [2.0] * 10], draw=draw, **options)  # type: ignore[arg-type]

    assert calls == [0]


# ── Added after the review and mutation pass (2026-12-08) ─────────────────────────────────


def test_min_n_of_two_is_allowed() -> None:
    # Contract 6 refuses only min_n below 2 (mutation M02 refused 2 itself). Synthetic values.
    draw, _ = scripted([0.0, 0.0, 0.75, 0.75])

    result = session_latency_interval([[10.0], [20.0]], resamples=2, min_n=2, draw=draw)

    # [10, 20]: j, d = divmod(19, 20) = (0, 19): (10 * 1 + 20 * 19) / 20 = 19.5.
    # Resamples (0, 0) -> 10 and (1, 1) -> 20; B = 2: ranks 1 and 2.
    assert result is not None
    assert (result.p95_ms, result.low_ms, result.high_ms) == (19.5, 10.0, 20.0)


@pytest.mark.parametrize(
    "sessions",
    [[[1.0] * 20, []], [[1.0] * 10, [2.0] * 9 + [math.nan]]],
    ids=["empty-session", "nan"],
)
def test_bad_sessions_at_20_turns_or_more_never_draw(sessions: list[list[float]]) -> None:
    # Contract 6 at or above min_n turns (mutation M24 checked the empty session after drawing).
    draw, calls = scripted([0.0] * 100)

    with pytest.raises(ValueError):
        session_latency_interval(sessions, draw=draw)

    assert calls == [0]
