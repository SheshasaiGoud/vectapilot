"""Latency cells (M9 PR 4, `opsreport.latency`; D6, D7 (c), D8, O9): unit, on fixture turns.

Expected p95s are derived by hand with the inclusive method (`statistics.quantiles(..., n=20,
method="inclusive")[-1]`, H3's): for sorted data x of length L, j, d = divmod(19 * (L - 1), 20) and
p95 = (x[j] * (20 - d) + x[j + 1] * d) / 20.
"""

import dataclasses
from collections.abc import Sequence
from fractions import Fraction

import pytest

from tests.opsreport.fixtures import BUSINESS, Built, confirm, root, rows_of, trace_id, turn
from vectapilot_api.opsreport.interval import LatencyInterval
from vectapilot_api.opsreport.latency import LatencyCell, LatencySection, latency_section
from vectapilot_api.opsreport.traffic import Traffic, collect_traffic


def traffic_of(built: Sequence[Built]) -> Traffic:
    return collect_traffic(rows_of(built), BUSINESS)


def section(built: Sequence[Built], interval: object = None) -> LatencySection:
    return latency_section(traffic_of(built), interval)  # type: ignore[arg-type]


def cell(result: LatencySection, dimension: str, value: str) -> LatencyCell:
    (found,) = [c for c in result.cells if (c.dimension, c.value) == (dimension, value)]
    return found


def handoffs(start: int, latencies: Sequence[float], *, reason: str = "guard_error") -> list[Built]:
    return [
        turn(start + i, session_n=start + i, ms=ms, reason=reason) for i, ms in enumerate(latencies)
    ]


def answers(start: int, latencies: Sequence[float]) -> list[Built]:
    return [
        turn(
            start + i,
            session_n=start + i,
            ms=ms,
            kind="answer",
            reason=None,
            outcome="answered",
            model_called=True,
        )
        for i, ms in enumerate(latencies)
    ]


def test_no_p95_below_20_turns_and_one_at_20() -> None:
    nineteen = section(handoffs(1, [float(i) for i in range(1, 20)]))
    twenty = section(handoffs(1, [float(i) for i in range(1, 21)]))

    assert cell(nineteen, "all", "all").latency.p95_ms is None
    assert cell(nineteen, "all", "all").latency.n == 19
    # 1..20: j, d = divmod(19 * 19, 20) = (18, 1): (19 * 19 + 20 * 1) / 20 = 19.05
    assert cell(twenty, "all", "all").latency.p95_ms == pytest.approx(19.05)


def test_d7_the_worse_of_all_turns_and_answered_turns_decides() -> None:
    fast = handoffs(1, [10.0] * 20)
    slow = answers(21, [100.0 * i for i in range(1, 21)])

    judged = section([*fast, *slow]).judged

    # answered (100..2000): j, d = (18, 1): (1900 * 19 + 2000) / 20 = 1905
    assert judged.answered_turns_p95_ms == pytest.approx(1905.0)
    # all 40 (twenty 10s, then 100..2000): j, d = divmod(19 * 39, 20) = (37, 1):
    # (x[37] * 19 + x[38]) / 20 = (1800 * 19 + 1900) / 20 = 1805
    assert judged.all_turns_p95_ms == pytest.approx(1805.0)
    assert judged.judged_p95_ms == pytest.approx(1905.0)
    assert not judged.at_least


def test_the_judged_p95_is_at_least_when_either_cell_timed_out_too_often() -> None:
    slow = answers(21, [100.0 * i for i in range(1, 21)])
    timed_out = handoffs(1, [60_000.0] * 3, reason="turn_timeout")  # 3 of 23 > 5 %

    judged = section([*timed_out, *slow]).judged

    assert judged.judged_p95_ms is not None
    assert judged.at_least


def test_no_judged_p95_unless_both_cells_have_20_turns() -> None:
    result = section([*handoffs(1, [10.0] * 20), *answers(21, [100.0] * 19)])

    assert result.judged.all_turns_p95_ms is not None
    assert result.judged.answered_turns_p95_ms is None
    assert result.judged.judged_p95_ms is None


def test_more_than_5_percent_timed_out_makes_the_p95_at_least_the_bound() -> None:
    two = section([*handoffs(1, [5.0] * 18), *handoffs(19, [60_000.0] * 2, reason="turn_timeout")])
    one = section([*handoffs(1, [5.0] * 19), *handoffs(20, [60_000.0], reason="turn_timeout")])

    assert (cell(two, "all", "all").timeouts, cell(two, "all", "all").p95_at_least_bound) == (
        2,
        True,
    )
    # 1 of 20 is exactly 5 %: not more.
    assert (cell(one, "all", "all").timeouts, cell(one, "all", "all").p95_at_least_bound) == (
        1,
        False,
    )


def test_timeouts_stay_at_their_measured_time() -> None:
    result = section(handoffs(1, [5.0, 60_000.0], reason="turn_timeout"))

    assert cell(result, "all", "all").latency.max_ms == 60_000.0


def test_429s_are_counted_beside_the_cells_never_in_them() -> None:
    limited = turn(9, session_n=9, ms=1.0, http_status=429)
    limited_confirm = confirm(8, session_n=8, ms=1.0, http_status=429)

    result = section([*handoffs(1, [50.0, 60.0]), limited, limited_confirm])

    assert result.rate_limited == 1
    assert cell(result, "all", "all").turns == 2
    assert result.confirm_cells == ()


def test_cells_by_kind_outcome_reason_model_called_router_channel_and_language() -> None:
    built = [
        turn(1, session_n=1, ms=10.0, channel="web", ui_language="hi"),
        turn(
            2,
            session_n=1,
            ms=20.0,
            kind="answer",
            reason=None,
            outcome="dont_know",
            abstain="below_threshold",
            model_called=False,
            decided_by="classifier",
        ),
        turn(
            3,
            session_n=2,
            ms=30.0,
            kind="answer",
            reason=None,
            outcome="answered",
            model_called=True,
        ),
        turn(4, session_n=2, ms=40.0, kind="reply", reason=None, with_row=False),
    ]

    result = section(built)

    keys = [(c.dimension, c.value, c.turns, c.sessions) for c in result.cells]
    assert keys == [
        ("all", "all", 4, 2),
        ("answered", "answered", 1, 1),
        ("kind", "answer", 2, 2),
        ("kind", "reply", 1, 1),
        ("kind", "handoff", 1, 1),
        ("answer_outcome", "answered", 1, 1),
        ("answer_outcome", "dont_know", 1, 1),
        ("abstain_reason", "below_threshold", 1, 1),
        ("model_called", "False", 1, 1),
        ("model_called", "True", 1, 1),
        ("decided_by", "classifier", 1, 1),
        ("decided_by", "none", 3, 2),
        ("channel", "unknown", 1, 1),
        ("channel", "web", 3, 2),
        ("ui_language", "en", 2, 2),  # turn 2 (session 1) and turn 3 (session 2)
        ("ui_language", "hi", 1, 1),
        ("ui_language", "unknown", 1, 1),
    ]


def test_router_fail_closed_hand_offs_are_counted_beside_by_reason() -> None:
    built = [
        turn(1, session_n=1, ms=1.0, reason="router_failed", decided_by="fail_closed"),
        turn(2, session_n=1, ms=1.0, reason="router_failed", decided_by="fail_closed"),
        turn(3, session_n=1, ms=1.0, reason="safety", decided_by="safety_floor"),
    ]

    assert section(built).fail_closed_by_reason == {"router_failed": 2}


def test_a_turn_without_a_session_stands_alone_and_is_counted() -> None:
    lone = Built(trace_id(5), (root(5, ms=7.0),))

    result = section([*handoffs(1, [1.0]), lone])

    assert result.turns_without_session == 1
    assert cell(result, "all", "all").sessions == 2


def test_confirm_requests_get_their_own_cells() -> None:
    built = [
        confirm(1, session_n=1, ms=30.0),
        confirm(2, session_n=1, ms=50.0, outcome="refused"),
        *handoffs(10, [5.0]),
    ]

    result = section(built)

    confirms = [(c.dimension, c.value, c.turns) for c in result.confirm_cells]
    assert confirms == [
        ("confirm", "all", 2),
        ("confirm_outcome", "executed", 1),
        ("confirm_outcome", "refused", 1),
    ]
    assert cell(result, "all", "all").turns == 1


# ── The interval: the CLI passes H2, the route passes nothing (D8) ──────────────────────────


def made(low: float, high: float, *, sessions: int = 2, turns: int = 20) -> LatencyInterval:
    return LatencyInterval(
        p95_ms=high,
        low_ms=low,
        high_ms=high,
        sessions=sessions,
        turns=turns,
        resamples=10,
        seed=1,
        confidence=Fraction(95, 100),
    )


def test_without_an_interval_function_every_cell_says_not_requested() -> None:
    result = section(handoffs(1, [1.0] * 3))

    assert {c.interval.status for c in result.cells} == {"not_requested"}


def test_the_interval_gets_the_cells_turns_grouped_by_session_in_id_order() -> None:
    seen: list[list[list[float]]] = []

    def interval(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        seen.append([list(s) for s in sessions])
        return made(1.0, 2.0)

    built = [
        turn(1, session_n=2, ms=30.0),
        turn(2, session_n=1, ms=10.0),
        turn(3, session_n=2, ms=40.0),
        *handoffs(10, [5.0] * 17),  # sessions 10..26: 20 turns in all
    ]
    result = section(built, interval)

    # The `all` cell: session 1, then session 2, then sessions 10..26 (ids in order).
    assert seen[0] == [[10.0], [30.0, 40.0], *([5.0] for _ in range(17))]
    first = result.cells[0]
    assert (first.interval.status, first.interval.low_ms, first.interval.high_ms) == (
        "computed",
        1.0,
        2.0,
    )


def test_interval_statuses_below_min_n_and_degenerate() -> None:
    def below(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        return None

    def flat(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        return made(5.0, 5.0)

    twenty = handoffs(1, [1.0] * 20)
    assert section(twenty, below).cells[0].interval.status == "below_min_n"
    degenerate = section(twenty, flat).cells[0].interval
    assert (degenerate.status, degenerate.low_ms, degenerate.high_ms) == ("degenerate", None, None)


def test_while_h2_is_a_stub_every_cell_says_pending_and_it_is_called_once() -> None:
    calls = 0

    def stub(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        nonlocal calls
        calls += 1
        raise NotImplementedError("H2")

    confirms = [confirm(100 + i, session_n=100 + i, ms=3.0) for i in range(20)]
    result = section([*handoffs(1, [1.0] * 20), *confirms], stub)

    assert {c.interval.status for c in (*result.cells, *result.confirm_cells)} == {"pending_h2"}
    assert calls == 1


def test_no_interval_is_asked_for_a_cell_below_20_turns() -> None:
    def never(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        raise AssertionError("asked for an interval below n = 20")

    result = section(handoffs(1, [1.0] * 19), never)

    assert {c.interval.status for c in result.cells} == {"below_min_n"}


def test_sessions_reach_the_interval_in_id_order_whatever_the_turn_order() -> None:
    # kenji 2 (mutant M09): latency.py sorts the sessions itself, so a seed means the same draw
    # whatever order `Traffic.turns` arrives in (D8), not only because traffic.py sorts them.
    seen: list[list[list[float]]] = []

    def interval(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
        seen.append([list(s) for s in sessions])
        return made(1.0, 2.0)

    traffic = traffic_of(handoffs(1, [float(n) for n in range(1, 21)]))
    reordered = dataclasses.replace(traffic, turns=tuple(reversed(traffic.turns)))
    latency_section(traffic, interval)
    first = list(seen)
    seen.clear()
    latency_section(reordered, interval)

    assert first and seen == first
