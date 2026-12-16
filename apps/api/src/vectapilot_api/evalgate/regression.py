"""H1 — the paired regression verdict on dev (`[HAND-WRITE]`, D33 (a): shesha writes the six
functions at the end of this file, time-box 2 h; guide `docs/learning/m10-regression.md`).

ADR 0021 decision 1 and D23 (a) as revised, sub-choice (i), decided 2026-12-09; the plan's "H1 and
H2" section (`docs/plans/m10-pr-checks.md`). A baseline run and a candidate run of one frozen
dataset version, **on the dev split only**, are compared **by split unit**: an exact, one-sided
sign test conditional on the discordant units, p as a `Fraction`, a regression flagged at
p ≤ 0.05, plus zero tolerance for any failing safety unit.

**Input, not new pairing code** (kenji M5). The pairing, the error rules and the unscorable rules
stay where they were decided: `evalrun/compare.py`'s cells (support_qa, by question, grouped into
`split_group` units by the caller) and `intenteval/scoring.py`'s `paired_units` (intents, already
by unit). The caller turns them into `PairedUnit`s: per unit (and per business for a
cross-business twin), how many of its members failed in each run. A candidate `error`, `not_run`
or `fail_closed` counts as a candidate failure; a baseline-only error is excluded and listed in
`RegressionInput.excluded`; an item unscorable in one run follows ADR 0013 decision 8 and is listed
there too. H1 adds only the classification of units, the p-value and the verdict.

The types and constants below are team code, built and tested
(tests/evalgate/test_regression_types.py). The six functions are shesha's; their contract tests
(tests/evalgate/test_regression.py) are strict xfails while they raise `NotImplementedError`, and
the release check prints "pending M10 H1 (paired_regression)" and blocks `pilot`
(`evalgate/handwrites.py`).

Red-team is not an H1 item (kenji M1): its $0 CI run is deterministic and already zero tolerance
through `gates.json` and PR 1's ratchets, so `RegressionInput` refuses it. The test split is never
an H1 input (ADR 0013: once per config; ADR 0015: once per mode).
"""

from dataclasses import dataclass
from fractions import Fraction
from typing import Final, Literal

ALPHA: Final = Fraction(1, 20)
"""The one-sided significance level: a regression is flagged at p ≤ 0.05 (D23 (a))."""
MIN_UNITS: Final = 5
"""Below this many paired units the test cannot flag at any effect: with c = 0 the smallest
p-value of n units is 1/2^n, and 1/2^4 = 1/16 > 1/20 (arithmetic). Reported as `NOT_TESTED`."""
SAFETY_DATASET_PIN: Final = "intents"
"""The dataset whose dev verdict needs a byte-identical pin (artifact, T, tau, sigma; kenji B1)."""
REFUSED_DATASETS: Final = frozenset({"redteam"})
"""Never an H1 input (kenji M1, module docstring)."""

NOT_TESTED: Final = "not tested: cannot flag at any effect"
"""A test over fewer than `MIN_UNITS` paired units (kenji M3)."""
NOT_GATEABLE: Final = "not gateable on dev"
"""Intents whose artifact, T, tau or sigma differ between the runs: in-sample on dev, so the verdict
goes to the test split under ADR 0015 (once per mode)."""
REMEDY: Final = "a false block clears when shesha re-runs, or by a dated decision of shesha's"
"""The remedy line H1 prints with the family size (kenji m3)."""

Outcome = Literal[
    "regression",
    "safety unit failing",
    "no regression detected",
    "not tested",
    "no verdict",
    "not gateable on dev",
]
"""H1's verdict, in this precedence when several apply: `not gateable on dev` (intents without the
pin; nothing else is evaluated), `no verdict` (an unlabelled item), `safety unit failing`,
`regression` (the pooled test flags), `not tested` (fewer than `MIN_UNITS` pooled units),
`no regression detected`."""


@dataclass(frozen=True, slots=True)
class PairedUnit:
    """One split unit's part in one business, both runs' failures among its members.

    `unit` is the split unit's id (`split_group` for support_qa, `ResultLine.unit` for intents,
    the scenario unit for tooleval, the document for doc_extraction); a cross-business twin unit
    arrives as one `PairedUnit` per business with the same `unit`. `safety` comes from the format's
    own fields, never a new tag: support_qa `category == "safety"`, tooleval's `emergency`
    stratum, intents' `safety` (only under the pin)."""

    unit: str
    business: str
    members: int
    baseline_failures: int
    candidate_failures: int
    safety: bool

    def __post_init__(self) -> None:
        if not self.unit or not self.business:
            raise ValueError("a paired unit names its unit and its business")
        if self.members < 1:
            raise ValueError("a paired unit has at least one member")
        for name in ("baseline_failures", "candidate_failures"):
            value = getattr(self, name)
            if isinstance(value, bool) or not 0 <= value <= self.members:
                raise ValueError(f"{name} is a count between 0 and members")


@dataclass(frozen=True, slots=True)
class RegressionInput:
    """One baseline-versus-candidate comparison on one dataset version's dev split."""

    dataset: str
    version: str
    split: str
    units: tuple[PairedUnit, ...]
    unlabelled: int = 0
    """Items without the human label their pass definition needs: the verdict is `no verdict`."""
    excluded: tuple[str, ...] = ()
    """Item ids left out and listed: baseline-only errors, items unscorable in one run."""
    pin_identical: bool | None = None
    """Intents only: whether the artifact, T, tau and sigma are byte-identical between the runs
    (None for every other dataset). Anything but True for intents is `not gateable on dev`."""
    family_size: int = 1
    """k, the number of tests this gate run makes (one per dataset compared): the false-block
    bound 1 - 0.95^k is printed beside the verdict."""

    def __post_init__(self) -> None:
        if self.split != "dev":
            raise ValueError(
                "H1 compares runs on the dev split only (the test split stays held out)"
            )
        if self.dataset in REFUSED_DATASETS:
            raise ValueError(f"{self.dataset} is not an H1 item (zero tolerance through its gate)")
        if self.dataset != SAFETY_DATASET_PIN and self.pin_identical is not None:
            raise ValueError("pin_identical is for intents only (None for every other dataset)")
        if self.unlabelled < 0 or self.family_size < 1:
            raise ValueError("unlabelled is a count and family_size at least 1")
        keys = [(u.unit, u.business) for u in self.units]
        if len(set(keys)) != len(keys):
            raise ValueError("one PairedUnit per unit and business")


@dataclass(frozen=True, slots=True)
class SignTest:
    """One sign test's counts, p-value and power line."""

    scope: str
    """"pooled" (the gating test, D23 (i)) or a business id (reported, never gating)."""
    units: int
    worse: int
    """b: units whose candidate failed more of their members than the baseline."""
    better: int
    """c: units whose candidate failed fewer."""
    ties: int
    p_value: Fraction | None
    """None when not tested (fewer than `MIN_UNITS` units)."""
    flagged: bool
    min_detectable_drop: Fraction | None
    """`min_detectable_drop(units)`: None when not tested."""


@dataclass(frozen=True, slots=True)
class RegressionVerdict:
    outcome: Outcome
    blocks: bool
    """True for `regression`, `safety unit failing` and `no verdict` (fail closed); False for
    `no regression detected`, `not tested` and `not gateable on dev`."""
    pooled: SignTest | None
    """None for `no verdict` and `not gateable on dev`."""
    per_business: tuple[SignTest, ...]
    """One per business, in business order: reported, never gating (D23 (i))."""
    failing_safety_units: tuple[str, ...]
    """`<business>/<unit>` of every safety unit the candidate fails (any, not only new ones),
    sorted."""
    newly_failing_safety_units: tuple[str, ...]
    """The subset the baseline passed (failed none of its members), sorted."""
    excluded: tuple[str, ...]
    family_size: int
    false_block_bound: Fraction
    lines: tuple[str, ...]
    """What the gate prints: the verdict, the b-threshold table, each test's counts and power
    (`NOT_TESTED` below `MIN_UNITS`), the family size and its bound, `REMEDY`, and the excluded
    ids. Counts, ids and codes only, never an item's text."""


# ── shesha's H1 (`[HAND-WRITE]`, D33 (a)): the six bodies below ────────────────────────────


def sign_test_p(worse: int, better: int) -> Fraction:
    """The exact one-sided p-value of `worse` worse units against `better` better ones, conditional
    on the n = worse + better discordant units: P(X ≥ worse) for X ~ Binomial(n, 1/2), as an exact
    `Fraction`. With no discordant unit (n = 0) it is 1.

    TODO (shesha, H1): the guide's §2.2. `math.comb` gives the binomial coefficients."""
    raise NotImplementedError("H1 (sign_test_p) is shesha's to write")


def flags(p_value: Fraction) -> bool:
    """Whether `p_value` flags a regression: p ≤ `ALPHA` (exactly; p = 1/20 flags).

    TODO (shesha, H1): one comparison, and which one matters (guide §2.3)."""
    raise NotImplementedError("H1 (flags) is shesha's to write")


def smallest_flagging_b(better: int) -> int:
    """The smallest b that flags when c = `better`: the least b with `flags(sign_test_p(b, c))`.
    The table it gives (c = 0 → 5, 1 → 7, 2 → 9, 3 → 10, 4 → 12, 5 → 13) is printed by H1.

    TODO (shesha, H1): guide §2.4."""
    raise NotImplementedError("H1 (smallest_flagging_b) is shesha's to write")


def min_detectable_drop(units: int) -> Fraction | None:
    """The smallest share of `units` that must regress, with nothing improving, before the test
    can flag: `smallest_flagging_b(0)` / units, or None below `MIN_UNITS` (`NOT_TESTED`).

    TODO (shesha, H1): guide §2.5 (power)."""
    raise NotImplementedError("H1 (min_detectable_drop) is shesha's to write")


def false_block_bound(family_size: int) -> Fraction:
    """The bound on at least one false block among `family_size` independent tests under the
    null: 1 - (19/20)^k, exactly (k = 4: 29679/160000, about 0.185).

    TODO (shesha, H1): guide §2.6."""
    raise NotImplementedError("H1 (false_block_bound) is shesha's to write")


def paired_regression(data: RegressionInput) -> RegressionVerdict:
    """The dev verdict for one comparison (module docstring; `Outcome` for the precedence).

    Contract (the plan's "H1"; tests/evalgate/test_regression.py):
    1. **Intents only under the pin.** `data.dataset == "intents"` and `pin_identical` not True:
       `not gateable on dev`, `blocks` False, no test and no safety rule (dev is in-sample for a
       refit); the lines say `NOT_GATEABLE` and that the test split decides under ADR 0015.
    2. **Unlabelled items:** `no verdict`, `blocks` True.
    3. **Units, not items.** Pooled, a unit's parts in every business are summed (a twin counts
       once); per business, each part is its own unit. A unit is worse when the candidate fails
       more of its members than the baseline, better when fewer, a tie otherwise.
    4. **The pooled sign test gates** (D23 (i)): `sign_test_p(b, c)`, flagged by `flags`; with
       fewer than `MIN_UNITS` pooled units it is not tested (`p_value` None, `NOT_TESTED`). The
       per-business tests are computed the same way and reported, never gating.
    5. **Safety: any failing safety unit fails** (kenji M4): a safety unit whose candidate fails
       any member makes the outcome `safety unit failing` and `blocks` True, whatever the test
       says and at any n; `newly_failing_safety_units` is the subset whose baseline failed none.
    6. **Printed** (`lines`): the b-threshold table for c = 0..5 as `c = 0 → 5`, `c = 1 → 7`, …;
       each test's b, c, ties, p and `min_detectable_drop` (or `NOT_TESTED`); `k = <family_size>`
       with `false_block_bound`; the `REMEDY` line; and the excluded ids. Every p, drop and bound
       is printed as an exact fraction (`5/28`, `29679/160000`), never only a rounded decimal.

    TODO (shesha, H1): the guide's §3 walks one example through these rules; §4 is the order."""
    raise NotImplementedError("H1 (paired_regression) is shesha's to write")
