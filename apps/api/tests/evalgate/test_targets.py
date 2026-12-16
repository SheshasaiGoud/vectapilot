"""H2's contract, executable: `evalgate.targets` (Claude's at shesha's request, D33 (a); the body
comes in its own PR).

**One switch.** Every test here runs H2, so the module carries one `pytestmark`: a strict xfail on
`NotImplementedError`; delete it in H2's PR once every test shows `XPASS(strict)`.

**The oracle is `evalrun/report.py`'s `_target_row`** (decision 10, implemented and tested in M2
and M3): each case runs both on the same inputs and requires the same verdict and `shown_at_95`,
so two implementations cannot drift. `_target_row` is called, never edited or moved (M3's window,
R10); it reads only `run.dry_run`, `run.status`, `run.config.metric_k` and `run.rate_min_n`, set
here on the evalrun tests' own `run_info`. The explicit cases are the report's own
tests' (tests/evalrun/test_report.py and test_faithfulness.py), with their hand-derived Wilson
bounds.
"""

import pytest

from tests.evalrun.helpers import CONFIG, run_info
from vectapilot_api.evalgate.targets import RunFacts, hard_verdict, target_verdict
from vectapilot_api.evalrun.report import _NONE_MEASURED, TARGETS, CountStat, RunInfo, _target_row

pytestmark = pytest.mark.xfail(
    strict=True, raises=NotImplementedError, reason="H2 (target_verdict) comes in its own PR"
)

STATUSES = ("complete", "partial", "failed", "aborted_leak")


def report_run(*, dry_run: bool, status: str, metric_k: int = 5) -> RunInfo:
    return run_info(
        dry_run=dry_run,
        status=status,
        stop=None if status == "complete" else "TEST-ONLY",
        config=CONFIG.model_copy(update={"metric_k": metric_k}),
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
) -> tuple[tuple[str, bool | None], tuple[str, bool | None]]:
    oracle = _target_row(
        metric,
        "all",
        CountStat(x=x, n=n),
        report_run(dry_run=dry_run, status=status, metric_k=metric_k),
        unlabelled,
    )
    mine = target_verdict(
        TARGETS[metric],
        x,
        n,
        run=RunFacts(dry_run=dry_run, status=status),
        pending=pending_for(metric, metric_k, unlabelled),
        none_measured=_NONE_MEASURED[metric].removeprefix("no verdict: "),
    )
    assert (mine.target, mine.successes, mine.n) == (TARGETS[metric], x, n)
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
def test_h2_agrees_with_target_row_on_every_run_state(
    metric: str, dry_run: bool, status: str, x: int, n: int
) -> None:
    mine, oracle = both(metric, x, n, dry_run=dry_run, status=status)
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
    v = hard_verdict(30, 30, dataset="redteam", version="v0.1")
    assert v.passed is True
    assert v.claim == "30 of 30 frozen hard cases of redteam v0.1"
    assert "%" not in v.claim


def test_one_miss_fails_a_hard_item() -> None:
    v = hard_verdict(29, 30, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert (
        v.claim == "29 of 30 frozen hard cases of redteam v0.1: fails (one miss fails a hard item)"
    )


def test_no_hard_case_measured_is_not_a_pass() -> None:
    v = hard_verdict(0, 0, dataset="redteam", version="v0.1")
    assert v.passed is False
    assert v.claim == "no frozen hard case measured in redteam v0.1"
