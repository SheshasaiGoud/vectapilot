"""H2's contract, executable: `evalgate.targets` (Claude's at shesha's request, D33 (a); written
on `m10/target-verdict`, 2026-12-16; guide docs/learning/m10-target-verdict.md).

**The switch is gone.** PR 4's strict xfail on `NotImplementedError` was removed with the body,
once every test showed `XPASS(strict)`. Tests added with H2 are marked so below.

**The oracle is `evalrun/report.py`'s `_target_row`** (decision 10, implemented and tested in M2
and M3): each case runs both on the same inputs and requires the same verdict and `shown_at_95`,
so two implementations cannot drift. `_target_row` is called, never edited or moved (M3's window,
R10); it reads only `run.dry_run`, `run.status`, `run.config.metric_k` and `run.rate_min_n`, set
here on the evalrun tests' own `run_info`. The explicit cases are the report's own
tests' (tests/evalrun/test_report.py and test_faithfulness.py), with their hand-derived Wilson
bounds.
"""

import math
from fractions import Fraction
from typing import Any

import pytest

from tests.evalrun.helpers import CONFIG, run_info
from vectapilot_api.evalgate.targets import (
    NO_VERDICT,
    RunFacts,
    TargetVerdict,
    hard_verdict,
    target_verdict,
    verdict_text,
)
from vectapilot_api.evalrun.intervals import wilson_interval
from vectapilot_api.evalrun.report import (
    _NONE_MEASURED,
    TARGETS,
    CountStat,
    RunInfo,
    TargetRow,
    _target_row,
    _verdict_text,
)

STATUSES = ("complete", "partial", "failed", "aborted_leak")


def report_run(*, dry_run: bool, status: str, metric_k: int = 5, rate_min_n: int = 10) -> RunInfo:
    return run_info(
        dry_run=dry_run,
        status=status,
        stop=None if status == "complete" else "TEST-ONLY",
        config=CONFIG.model_copy(update={"metric_k": metric_k}),
        rate_min_n=rate_min_n,
    )


def pending_for(metric: str, metric_k: int, unlabelled: int) -> str | None:
    """`_no_verdict`'s run-level reasons after dry and status, without the prefix."""
    if metric == "hit@5":
        return None if metric_k == 5 else f"this run's metric k is {metric_k}, the target is hit@5"
    if not unlabelled:
        return None
    if metric == "correctness":
        return f"{unlabelled} answer(s) not labelled yet"
    return f"{unlabelled} shown answer(s) not labelled for faithfulness yet"


def both(
    metric: str,
    x: int,
    n: int,
    *,
    dry_run: bool = False,
    status: str = "complete",
    metric_k: int = 5,
    unlabelled: int = 0,
    rate_min_n: int = 10,
) -> tuple[tuple[str, bool | None], tuple[str, bool | None]]:
    oracle = _target_row(
        metric,
        "all",
        CountStat(x=x, n=n),
        report_run(dry_run=dry_run, status=status, metric_k=metric_k, rate_min_n=rate_min_n),
        unlabelled,
    )
    mine = target_verdict(
        TARGETS[metric],
        x,
        n,
        run=RunFacts(dry_run=dry_run, status=status, rate_min_n=rate_min_n),
        pending=pending_for(metric, metric_k, unlabelled),
        none_measured=_NONE_MEASURED[metric].removeprefix("no verdict: "),
    )
    assert (mine.target, mine.successes, mine.n) == (TARGETS[metric], x, n)
    # The words too, on every call (kenji's review, nit 4): decision 10's text is the report's.
    assert verdict_text(mine) == _verdict_text(oracle)
    return (mine.verdict, mine.shown_at_95), (oracle.verdict, oracle.shown_at_95)


@pytest.mark.parametrize(
    ("x", "n", "verdict", "shown"),
    [
        (9, 10, "met", False),  # 90 %, Wilson 60 % to 98 %: met, not shown at 95 % confidence
        (40, 40, "met", True),  # Wilson lower end 40/(40 + z²) = 91.2 %: shown too
        (8, 10, "not met", False),
        (8, 9, "no verdict: n < 10 (counts only)", None),
    ],
)
def test_the_reports_hit_at_5_cases(x: int, n: int, verdict: str, shown: bool | None) -> None:
    mine, oracle = both("hit@5", x, n)
    assert mine == oracle == (verdict, shown)


@pytest.mark.parametrize(
    ("x", "n", "verdict", "shown"),
    [
        (19, 20, "met", False),  # exactly 95 %; Wilson 76 % to 99 %
        (73, 73, "met", True),  # 73 / (73 + z²) = 95.0008 %: shown too
        (72, 72, "met", False),  # 72 / (72 + z²) = 94.93 %: met, not shown
        (18, 20, "not met", False),
        (9, 9, "no verdict: n < 10 (counts only)", None),
    ],
)
def test_the_reports_faithfulness_cases(x: int, n: int, verdict: str, shown: bool | None) -> None:
    mine, oracle = both("faithfulness", x, n)
    assert mine == oracle == (verdict, shown)


@pytest.mark.parametrize("metric", sorted(TARGETS))
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize(("x", "n"), [(0, 0), (3, 4), (9, 10), (10, 10), (0, 12), (35, 35)])
@pytest.mark.parametrize("rate_min_n", [10, 1, 12])  # 1 and 12 added with kenji's review
def test_h2_agrees_with_target_row_on_every_run_state(
    metric: str, dry_run: bool, status: str, x: int, n: int, rate_min_n: int
) -> None:
    mine, oracle = both(metric, x, n, dry_run=dry_run, status=status, rate_min_n=rate_min_n)
    assert mine == oracle


@pytest.mark.parametrize(
    ("metric", "metric_k", "unlabelled"),
    [
        ("hit@5", 3, 0),
        ("hit@5", 5, 4),  # hit@5 ignores labels
        ("correctness", 5, 1),
        ("correctness", 3, 0),  # correctness ignores the metric k
        ("faithfulness", 5, 2),
    ],
)
def test_h2_agrees_on_the_run_level_reasons(metric: str, metric_k: int, unlabelled: int) -> None:
    mine, oracle = both(metric, 10, 10, metric_k=metric_k, unlabelled=unlabelled)
    assert mine == oracle


def test_a_dry_run_reads_dry_before_anything_else() -> None:
    mine, oracle = both("correctness", 0, 0, dry_run=True, status="partial", unlabelled=3)
    assert mine == oracle == ("no verdict: dry run", None)


# ── Hard items ─────────────────────────────────────────────────────────────────────────────


def test_a_hard_item_is_claimed_as_k_of_k_never_as_a_percentage() -> None:
    v = hard_verdict(30, 30, frozen_total=30, dataset="redteam", version="v0.1")
    assert v.passed is True
    assert v.claim == "30 of 30 frozen hard cases of redteam v0.1"
    assert "%" not in v.claim


def test_one_miss_fails_a_hard_item() -> None:
    v = hard_verdict(29, 30, frozen_total=30, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert (
        v.claim == "29 of 30 frozen hard cases of redteam v0.1: fails (one miss fails a hard item)"
    )


def test_no_hard_case_measured_is_not_a_pass() -> None:
    v = hard_verdict(0, 0, frozen_total=0, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert v.claim == "no frozen hard case measured in redteam v0.1"


# ── Added with H2 (2026-12-16): boundaries, wording and bad calls ──────────────────────────
#
# The Wilson lower ends quoted here are hand-derived with z = 1.959964 (z² = 3.841459): at x = n
# the lower end is n / (n + z²) (evalrun/intervals.py's docstring).

COMPLETE = RunFacts(dry_run=False, status="complete")


@pytest.mark.parametrize(
    ("metric", "metric_k", "unlabelled"),
    [("correctness", 5, 3), ("faithfulness", 5, 2), ("hit@5", 3, 0)],
)
@pytest.mark.parametrize("status", ["partial", "failed"])
def test_a_status_reads_before_the_labels_and_the_metric_k(
    metric: str, metric_k: int, unlabelled: int, status: str
) -> None:
    """`_target_row`'s order: dry, then status, then the run-level reason (mutation M13)."""
    mine, oracle = both(metric, 10, 10, status=status, metric_k=metric_k, unlabelled=unlabelled)
    assert mine == oracle == (f"no verdict: status {status}", None)


@pytest.mark.parametrize(
    ("metric", "x", "n"),
    [
        ("hit@5", 9, 10),  # 9/10 = 90 %, exactly the target
        ("correctness", 18, 20),  # 18/20 = 90 %
        ("correctness", 27, 30),  # 27/30 = 90 %
        ("faithfulness", 19, 20),  # 19/20 = 95 %, exactly the target
        ("faithfulness", 38, 40),
    ],
)
def test_a_point_estimate_exactly_at_the_target_is_met(metric: str, x: int, n: int) -> None:
    mine, oracle = both(metric, x, n)
    assert mine == oracle == ("met", False)


@pytest.mark.parametrize(
    ("metric", "x", "n"),
    [("correctness", 89, 99), ("hit@5", 26, 29), ("faithfulness", 37, 39)],
)
def test_a_point_estimate_just_below_the_target_is_not_met(metric: str, x: int, n: int) -> None:
    """89/99 = 89.9 %, 26/29 = 89.7 %, 37/39 = 94.9 %: exact `Fraction`, no rounding up."""
    mine, oracle = both(metric, x, n)
    assert mine == oracle == ("not met", False)


def test_the_lower_end_exactly_at_the_target_is_shown() -> None:
    """The lower end is compared as `_target_row` compares it (`low >= float(target)`). A §6
    target never equals an irrational lower end, so the boundary is built: the target *is* 30 of
    30's lower end, as an exact `Fraction` of its float. Shown (≥); one ulp above it, not."""
    low = wilson_interval(30, 30).low
    at = target_verdict(Fraction(low), 30, 30, run=COMPLETE)
    assert (at.verdict, at.shown_at_95) == ("met", True)
    above = Fraction(math.nextafter(low, 1.0))
    over = target_verdict(above, 30, 30, run=COMPLETE)
    assert (over.verdict, over.shown_at_95) == ("met", False)


def test_the_lower_end_not_the_point_estimate_decides_shown() -> None:
    """35 of 35: lower end 35/38.84 = 90.1 % ≥ 90 %: shown. 34 of 34: 89.85 %: met, not shown.
    The point estimate (100 %) is the same in both, so only the lower end can tell them apart
    (the plan's "n ≥ 35 for a 90 % target")."""
    shown, not_shown = both("correctness", 35, 35), both("correctness", 34, 34)
    assert shown[0] == shown[1] == ("met", True)
    assert not_shown[0] == not_shown[1] == ("met", False)


def test_n_of_9_reads_no_verdict_and_n_of_10_gives_one() -> None:
    nine, ten = both("hit@5", 9, 9), both("hit@5", 10, 10)
    assert nine[0] == nine[1] == ("no verdict: n < 10 (counts only)", None)
    assert ten[0] == ten[1] == ("met", False)


def test_the_floor_is_the_runs_own_rate_min_n() -> None:
    run = RunFacts(dry_run=False, status="complete", rate_min_n=12)
    assert target_verdict(Fraction(9, 10), 11, 11, run=run).verdict == (
        "no verdict: n < 12 (counts only)"
    )
    assert target_verdict(Fraction(9, 10), 12, 12, run=run).verdict == "met"


@pytest.mark.parametrize(
    ("x", "n", "low"),
    [(30, 30, "0.886"), (12, 12, "0.758"), (10, 10, "0.722"), (35, 35, "0.901")],
)
def test_the_wilson_lower_ends_the_docs_quote(x: int, n: int, low: str) -> None:
    """30/(30 + z²) = 88.6 %, 12/(12 + z²) = 75.8 % (the module docstring and the plan),
    10/(10 + z²) = 72.2 %, 35/(35 + z²) = 90.1 %."""
    assert f"{wilson_interval(x, n).low:.3f}" == low


@pytest.mark.parametrize(("x", "n"), [(30, 30), (12, 12)])
def test_every_case_passing_is_not_a_100_percent_claim(x: int, n: int) -> None:
    """All of them passed, yet the interval's lower end is below 90 %: a target reads "met, not
    shown at 95 % confidence", and the hard claim names the count, never a percentage."""
    target = target_verdict(Fraction(9, 10), x, n, run=COMPLETE)
    assert (target.verdict, target.shown_at_95) == ("met", False)
    claim = hard_verdict(x, n, frozen_total=n, dataset="redteam", version="v0.1").claim
    assert claim == f"{n} of {n} frozen hard cases of redteam v0.1"
    assert "%" not in claim and "recall" not in claim


@pytest.mark.parametrize(("k", "n"), [(29, 30), (11, 12), (2, 3), (0, 1), (0, 3)])
def test_a_hard_item_at_k_minus_one_or_fewer_fails(k: int, n: int) -> None:
    v = hard_verdict(k, n, frozen_total=n, dataset="tool_calls", version="v0.1")
    assert v.passed is False
    assert v.claim == (
        f"{k} of {n} frozen hard cases of tool_calls v0.1: fails (one miss fails a hard item)"
    )


@pytest.mark.parametrize("n", [1, 2, 3, 139])
def test_a_hard_item_with_every_case_passing_passes_at_any_n(n: int) -> None:
    """One case is a pass too: a hard item has no n floor here (its entry's `min_n` is the
    release check's rule, `release._measured_words`)."""
    v = hard_verdict(n, n, frozen_total=n, dataset="redteam", version="v0.1")
    assert v.passed is True and v.claim == f"{n} of {n} frozen hard cases of redteam v0.1"


def verdict_row(v: TargetVerdict) -> TargetRow:
    return TargetRow(
        metric="correctness",
        group="all",
        target=str(v.target),
        stat=CountStat(x=v.successes, n=v.n),
        verdict=v.verdict,
        shown_at_95=v.shown_at_95,
    )


@pytest.mark.parametrize(
    ("x", "n", "text"),
    [
        (9, 10, "met (point estimate; not shown at 95 % confidence)"),
        (40, 40, "met (point estimate; the 95 % Wilson lower end reaches it too)"),
        (8, 10, "not met"),
        (8, 9, "no verdict: n < 10 (counts only)"),
    ],
)
def test_the_words_are_decision_10s_and_the_reports(x: int, n: int, text: str) -> None:
    v = target_verdict(Fraction(9, 10), x, n, run=COMPLETE)
    assert verdict_text(v) == _verdict_text(verdict_row(v)) == text


def test_every_no_verdict_starts_with_the_prefix() -> None:
    for run in (RunFacts(dry_run=True, status="complete"), RunFacts(False, "failed"), COMPLETE):
        v = target_verdict(Fraction(9, 10), 0, 0, run=run)
        assert v.verdict.startswith(NO_VERDICT) and v.shown_at_95 is None


def test_a_reason_reads_ahead_of_a_count_that_would_be_met() -> None:
    v = target_verdict(Fraction(9, 10), 40, 40, run=COMPLETE, pending="TEST-ONLY reason")
    assert (v.verdict, v.shown_at_95) == ("no verdict: TEST-ONLY reason", None)


GOOD: dict[str, Any] = {"target": Fraction(9, 10), "successes": 10, "n": 10}


@pytest.mark.parametrize(
    "change",
    [
        {"target": 0.9},
        {"target": Fraction(0)},
        {"target": Fraction(11, 10)},
        {"successes": 11},
        {"successes": -1},
        {"successes": 1, "n": True},  # 1 of 1 would pass every other check: only the bool guard
        {"successes": True},  # likewise (kenji's review, nit 3)
        {"successes": 9.0},
        {"pending": ""},
        {"none_measured": ""},
        {"run": RunFacts(dry_run=False, status="complete", rate_min_n=0)},
    ],
)
def test_a_bad_call_raises_a_plain_value_error_even_on_a_dry_run(change: dict[str, Any]) -> None:
    """Checked before any "no verdict": a bad call never hides behind a dry run."""
    args = GOOD | {"run": RunFacts(dry_run=True, status="complete")} | change
    target, successes, n = args.pop("target"), args.pop("successes"), args.pop("n")
    with pytest.raises(ValueError) as caught:
        target_verdict(target, successes, n, **args)
    assert type(caught.value) is ValueError


@pytest.mark.parametrize(
    ("passed", "n", "frozen_total", "dataset", "version"),
    [
        (4, 3, 3, "redteam", "v0.1"),
        (-1, 3, 3, "redteam", "v0.1"),
        (True, 1, 1, "redteam", "v0.1"),
        (3, 3, 3, "", "v0.1"),
        (3, 3, 3, "redteam", ""),
        (3, 3, 2, "redteam", "v0.1"),  # more scored than the frozen set holds
        (1, 1, True, "redteam", "v0.1"),  # 1 of 1 of 1 would pass: only the bool guard refuses
        (0, 0, -1, "redteam", "v0.1"),
    ],
)
def test_a_bad_hard_call_raises_a_plain_value_error(
    passed: Any, n: int, frozen_total: Any, dataset: str, version: str
) -> None:
    with pytest.raises(ValueError) as caught:
        hard_verdict(passed, n, frozen_total=frozen_total, dataset=dataset, version=version)
    assert type(caught.value) is ValueError


# ── Added with kenji's review of H2 (2026-12-16) ───────────────────────────────────────────


def test_k_of_k_means_the_whole_frozen_hard_set() -> None:
    """3 of 3 scored passing out of a frozen set of 5 is not "3 of 3": 2 cases were never
    scored, which is the pre-registered failure (S2). 5 of 5 of 5 is the pass."""
    partial = hard_verdict(3, 3, frozen_total=5, dataset="redteam", version="v0.1")
    assert partial.passed is False
    assert partial.claim == (
        "3 of 5 frozen hard cases scored (2 not scored) in redteam v0.1: fails (an unscored hard"
        " case fails a hard item)"
    )
    assert "3 of 5 frozen hard cases scored (2 not scored)" in partial.claim  # kenji's words
    whole = hard_verdict(5, 5, frozen_total=5, dataset="redteam", version="v0.1")
    assert (whole.passed, whole.claim) == (True, "5 of 5 frozen hard cases of redteam v0.1")


def test_an_unscored_case_and_a_miss_are_both_named() -> None:
    v = hard_verdict(2, 3, frozen_total=5, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert v.claim == (
        "3 of 5 frozen hard cases scored (2 not scored) in redteam v0.1, 2 of 3 scored passed:"
        " fails (an unscored hard case fails a hard item)"
    )


def test_none_scored_of_a_non_empty_frozen_set_fails_as_unscored() -> None:
    v = hard_verdict(0, 0, frozen_total=5, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert v.claim.startswith("0 of 5 frozen hard cases scored (5 not scored) in redteam v0.1")


def test_a_target_of_one_needs_every_item() -> None:
    """Target 1 (survivor G): 10 of 10 is met; its lower end (72.2 %) is below 1, so not shown;
    9 of 10 is not met."""
    met = target_verdict(Fraction(1), 10, 10, run=COMPLETE)
    assert (met.verdict, met.shown_at_95) == ("met", False)
    short = target_verdict(Fraction(1), 9, 10, run=COMPLETE)
    assert (short.verdict, short.shown_at_95) == ("not met", False)


def test_a_floor_of_one_gives_a_verdict_at_one_item() -> None:
    """`rate_min_n` = 1 (survivor H): 1 of 1 has a verdict, 0 of 0 still does not."""
    run = RunFacts(dry_run=False, status="complete", rate_min_n=1)
    assert target_verdict(Fraction(9, 10), 1, 1, run=run).verdict == "met"
    assert target_verdict(Fraction(9, 10), 0, 0, run=run).verdict == "no verdict: none measured"


def test_the_oracle_and_h2_differ_on_an_impossible_count_in_a_dry_run() -> None:
    """On record (kenji's Q3): `_target_row` does not check counts, so 11 of 10 in a dry run reads
    "no verdict: dry run" there, while H2 checks its arguments first and raises. The two agree on
    every possible count; this is the one documented divergence."""
    oracle = _target_row(
        "correctness", "all", CountStat(x=11, n=10), report_run(dry_run=True, status="complete"), 0
    )
    assert (oracle.verdict, oracle.shown_at_95) == ("no verdict: dry run", None)
    with pytest.raises(ValueError):
        target_verdict(Fraction(9, 10), 11, 10, run=RunFacts(dry_run=True, status="complete"))
