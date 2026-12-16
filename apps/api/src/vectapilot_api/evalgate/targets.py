"""H2 — one §6 target's verdict, and a hard item's claim (D33 (a): Claude's at shesha's request,
as H2 in M4-M9; the interface and its strict-xfail tests came with PR 4, the body on
`m10/target-verdict`, 2026-12-16, for shesha's review; guide docs/learning/m10-target-verdict.md).

ADR 0013 decision 10, word for word: a target is **met** when the point estimate reaches it,
always shown with its Wilson interval, and **not shown at 95 % confidence** when the interval's
lower end is below it (so both can appear together); **no verdict** below n = `RATE_MIN_N` on any
split, for a dry, partial or failed run, or while answers are unlabelled; per business too.

Decision 10 is already implemented and tested in `evalrun/report.py` (`_target_row`,
`TargetRow.shown_at_95`, `_verdict_text`). So that two implementations cannot drift, H2's tests
(tests/evalgate/test_targets.py) run both on the same inputs, with the report's own tests'
cases as the oracle; moving `_target_row` out of `evalrun` waits for M3's measurement window to
close (R10), so nothing in `evalrun` is edited or moved here.

Hard items are not decision-10 targets: one miss fails, and the claim is exactly
"k of k frozen hard cases of <dataset> <version>", never "100 % recall" (30 of 30 has a Wilson
lower bound of about 88.6 %, 12 of 12 of about 75.8 %: arithmetic).

At the datasets' minimum sizes every per-business target reads "no verdict" (kenji M7; the plan's
"Not measured in M10"): the release check prints that line (`release.MIN_SIZES_LINE`).
"""

from dataclasses import dataclass
from fractions import Fraction
from typing import Final

from vectapilot_api.evalrun.intervals import DEFAULT_CONFIDENCE, wilson_interval
from vectapilot_api.evalrun.report import RATE_MIN_N

NO_VERDICT: Final = "no verdict: "
"""Every verdict that is not "met" or "not met" starts with this (as `TargetRow.verdict`)."""
MET: Final = "met"
NOT_MET: Final = "not met"


@dataclass(frozen=True, slots=True)
class RunFacts:
    """What decision 10 reads of the run that measured a target."""

    dry_run: bool
    status: str
    """The run's status (`complete`, `partial`, `failed`, `aborted_leak`, …)."""
    rate_min_n: int = RATE_MIN_N


@dataclass(frozen=True, slots=True)
class TargetVerdict:
    target: Fraction
    successes: int
    n: int
    verdict: str
    """"met", "not met", or "no verdict: <why>" (exactly `TargetRow.verdict`'s words)."""
    shown_at_95: bool | None
    """Whether the 95 % Wilson interval's lower end reaches the target; None without a verdict."""


@dataclass(frozen=True, slots=True)
class HardVerdict:
    passed: bool
    claim: str
    """"<N> of <N> frozen hard cases of <dataset> <version>" only when every one of the frozen
    hard set's N cases was scored and passed; otherwise one of the failures `hard_verdict` lists
    (an unscored case, a miss, or no frozen hard case at all: never a pass)."""


def _check_count(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{what} must be a non-negative int")
    return value


def _check_counts(successes: object, n: object) -> tuple[int, int]:
    k, total = _check_count(successes, "successes"), _check_count(n, "n")
    if k > total:
        raise ValueError("successes must not exceed n")
    return k, total


def target_verdict(
    target: Fraction,
    successes: int,
    n: int,
    *,
    run: RunFacts,
    pending: str | None = None,
    none_measured: str = "none measured",
) -> TargetVerdict:
    """Decision 10 for one target and one group (module docstring), in `_target_row`'s order:

    1. a dry run: "no verdict: dry run"; else a status other than `complete`:
       "no verdict: status <status>";
    2. else `pending`, the caller's reason this metric gets no verdict in this run (another
       metric k, unlabelled answers: `_no_verdict`'s words without the prefix):
       "no verdict: <pending>";
    3. else n = 0: "no verdict: <none_measured>"; else n < `run.rate_min_n`:
       "no verdict: n < <rate_min_n> (counts only)";
    4. else "met" when successes/n ≥ target (exact `Fraction`), "not met" otherwise, and
       `shown_at_95` from the 95 % Wilson lower end (`evalrun.intervals.wilson_interval`) ≥ target.

    Every argument is checked first, so a bad call raises a plain `ValueError` (no value in the
    message) even where the answer would be "no verdict": a target that is not a `Fraction` in
    (0, 1], counts that are not ints with 0 ≤ successes ≤ n, a `rate_min_n` below 1, or an empty
    reason (a run-level reason must name itself)."""
    if not isinstance(target, Fraction) or not 0 < target <= 1:
        raise ValueError("target must be a Fraction in (0, 1]")
    k, total = _check_counts(successes, n)
    if _check_count(run.rate_min_n, "rate_min_n") < 1:
        raise ValueError("rate_min_n must be at least 1")
    if pending == "" or none_measured == "":
        raise ValueError("a no-verdict reason must not be empty")

    def no_verdict(why: str) -> TargetVerdict:
        return TargetVerdict(target, k, total, NO_VERDICT + why, None)

    if run.dry_run:
        return no_verdict("dry run")
    if run.status != "complete":
        return no_verdict(f"status {run.status}")
    if pending is not None:
        return no_verdict(pending)
    if total == 0:
        return no_verdict(none_measured)
    if total < run.rate_min_n:
        return no_verdict(f"n < {run.rate_min_n} (counts only)")
    met = Fraction(k, total) >= target  # exact: the point estimate decides
    # As `_target_row`: the one comparison of an interval end. For 0 < k the end is irrational,
    # so a float's last bit cannot decide it; at k = 0 it is exactly 0.
    low = wilson_interval(k, total, DEFAULT_CONFIDENCE).low
    return TargetVerdict(target, k, total, MET if met else NOT_MET, low >= float(target))


def verdict_text(verdict: TargetVerdict) -> str:
    """The verdict as decision 10 words it (`evalrun.report._verdict_text`'s words): "met" always
    says whether the 95 % Wilson lower end reaches the target too, or that it is "not shown at
    95 % confidence"; "not met" and "no verdict: <why>" read as they are."""
    if verdict.verdict != MET:
        return verdict.verdict
    confidence = (
        "the 95 % Wilson lower end reaches it too"
        if verdict.shown_at_95
        else "not shown at 95 % confidence"
    )
    return f"met (point estimate; {confidence})"


def hard_verdict(
    passed: int, n: int, *, frozen_total: int, dataset: str, version: str
) -> HardVerdict:
    """A hard item's verdict and claim (module docstring): zero tolerance, exact wording.

    `frozen_total` is the size N of the frozen hard set (its `freeze.json`), which the reader
    must supply: "k of k" means the **whole** frozen hard set, never k of the cases that happened
    to be scored (kenji's review of H2, 2026-12-16). In this order:

    1. a plain `ValueError` for counts that are not ints with 0 ≤ passed ≤ n ≤ frozen_total, or
       an empty dataset or version (the claim names both);
    2. N = 0: "no frozen hard case measured in <dataset> <version>" (not a pass);
    3. n < N: "<n> of <N> frozen hard cases scored (<N - n> not scored) in <dataset> <version>"
       plus ", <passed> of <n> scored passed" when a scored case missed too, then ": fails (an
       unscored hard case fails a hard item)" (the pre-registered failure);
    4. passed < n = N: "<passed> of <N> frozen hard cases of <dataset> <version>: fails (one
       miss fails a hard item)";
    5. passed = n = N: passed, "<N> of <N> frozen hard cases of <dataset> <version>".

    No percentage and no "recall" in any claim, so it says what was run and nothing it could not
    show."""
    k, total = _check_counts(passed, n)
    size = _check_count(frozen_total, "frozen_total")
    if total > size:
        raise ValueError("n must not exceed frozen_total")
    if not dataset or not version:
        raise ValueError("a hard claim names its dataset and version")
    if size == 0:
        return HardVerdict(False, f"no frozen hard case measured in {dataset} {version}")
    if total < size:
        missed = f", {k} of {total} scored passed" if k < total else ""
        return HardVerdict(
            False,
            f"{total} of {size} frozen hard cases scored ({size - total} not scored) in"
            f" {dataset} {version}{missed}: fails (an unscored hard case fails a hard item)",
        )
    of = f"frozen hard cases of {dataset} {version}"
    if k == total:
        return HardVerdict(True, f"{k} of {total} {of}")
    return HardVerdict(False, f"{k} of {total} {of}: fails (one miss fails a hard item)")
