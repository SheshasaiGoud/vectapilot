"""H2 — one §6 target's verdict, and a hard item's claim (D33 (a): Claude's at shesha's request,
as H2 in M4-M9; this PR is the interface and its strict-xfail tests, the body comes in its own PR).

ADR 0013 decision 10, word for word: a target is **met** when the point estimate reaches it,
always shown with its Wilson interval, and **not shown at 95 % confidence** when the interval's
lower end is below it (so both can appear together); **no verdict** below n = `RATE_MIN_N` on any
split, for a dry, partial or failed run, or while answers are unlabelled; per business too.

Decision 10 is already implemented and tested in `evalrun/report.py` (`_target_row`,
`TargetRow.shown_at_95`). So that two implementations cannot drift, H2's tests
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

from vectapilot_api.evalrun.report import RATE_MIN_N

NO_VERDICT: Final = "no verdict: "
"""Every verdict that is not "met" or "not met" starts with this (as `TargetRow.verdict`)."""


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
    """"<n> of <n> frozen hard cases of <dataset> <version>" when every one passed; otherwise
    "<k> of <n> frozen hard cases of <dataset> <version>: fails (one miss fails a hard item)";
    "no frozen hard case measured in <dataset> <version>" when n is 0 (not a pass)."""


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

    TODO (H2, Claude at shesha's request): the body, in its own PR."""
    raise NotImplementedError("H2 (target_verdict) is written in its own PR (D33 (a))")


def hard_verdict(passed: int, n: int, *, dataset: str, version: str) -> HardVerdict:
    """A hard item's verdict and claim (module docstring): zero tolerance, exact wording.

    TODO (H2, Claude at shesha's request): the body, in its own PR."""
    raise NotImplementedError("H2 (hard_verdict) is written in its own PR (D33 (a))")
