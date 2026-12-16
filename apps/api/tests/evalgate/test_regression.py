"""H1's contract, executable: `evalgate.regression` (shesha's `[HAND-WRITE]`, D33 (a); guide
`docs/learning/m10-regression.md`).

**One switch.** Every test here runs H1, so the module carries one `pytestmark`: a strict xfail on
`NotImplementedError`. While H1 is the stub, each shows `xfailed`. Once H1 is written, a test it
passes shows `XPASS(strict)` (a failure on purpose) and a test it fails shows `FAILED` with the
assert's diff. When every one is `XPASS(strict)`, delete the `pytestmark` statement below.

**Expected values are derived by hand** in the comments (binomial sums over 2^n), never by running
a sign test. Units and counts are synthetic, made up to exercise one rule each.

What is pinned (the plan's "H1 and H2"): the exact one-sided conditional test with p as a
`Fraction`; a verdict at p ≤ 0.05, with the `<=`/`<` mutation at exactly p = 1/20 and the b vs
b - 1 mutation in the tail; the b-threshold table c = 0 → 5 … 5 → 13; unit pairing against item
pairing; any failing safety unit fails, newly failing as the subset; "not tested" below 5 units;
the power line and the family size; intents only under a byte-identical pin; the pooled test
gates and the per-business tests are reported only (D23 (i)).
"""

from fractions import Fraction

import pytest

from vectapilot_api.evalgate.regression import (
    NOT_GATEABLE,
    NOT_TESTED,
    REMEDY,
    PairedUnit,
    RegressionInput,
    RegressionVerdict,
    false_block_bound,
    flags,
    min_detectable_drop,
    paired_regression,
    sign_test_p,
    smallest_flagging_b,
)

pytestmark = pytest.mark.xfail(
    strict=True, raises=NotImplementedError, reason="H1 (paired_regression) is shesha's to write"
)

PAWS = "paws-and-co"
SUNRISE = "sunrise-clinic"


def unit(
    name: str,
    baseline: int,
    candidate: int,
    *,
    members: int = 1,
    business: str = PAWS,
    safety: bool = False,
) -> PairedUnit:
    return PairedUnit(name, business, members, baseline, candidate, safety)


def worse(n: int, *, business: str = PAWS, prefix: str = "w") -> tuple[PairedUnit, ...]:
    """n one-member units the baseline passed and the candidate failed."""
    return tuple(unit(f"{prefix}{i}", 0, 1, business=business) for i in range(n))


def better(n: int, *, business: str = PAWS, prefix: str = "b") -> tuple[PairedUnit, ...]:
    return tuple(unit(f"{prefix}{i}", 1, 0, business=business) for i in range(n))


def ties(n: int, *, business: str = PAWS, prefix: str = "t") -> tuple[PairedUnit, ...]:
    return tuple(unit(f"{prefix}{i}", 0, 0, business=business) for i in range(n))


def verdict(
    *units: PairedUnit, dataset: str = "support_qa", **changes: object
) -> RegressionVerdict:
    data = RegressionInput(dataset, "v0.1", "dev", units, **changes)  # type: ignore[arg-type]
    return paired_regression(data)


# ── The test: exact, one-sided, conditional on the discordant units ─────────────────────────


@pytest.mark.parametrize(
    ("b", "c", "p"),
    [
        (5, 0, Fraction(1, 32)),  # n = 5: C(5,5) / 2^5
        (4, 0, Fraction(1, 16)),  # n = 4: 1 / 16
        (7, 1, Fraction(9, 256)),  # n = 8: (C(8,7) + C(8,8)) / 256 = (8 + 1) / 256
        (6, 1, Fraction(1, 16)),  # n = 7: (7 + 1) / 128
        (9, 2, Fraction(67, 2048)),  # n = 11: (55 + 11 + 1) / 2048
        (8, 2, Fraction(7, 128)),  # n = 10: (45 + 10 + 1) / 1024 = 56 / 1024
        (10, 3, Fraction(189, 4096)),  # n = 13: (286 + 78 + 13 + 1) / 8192 = 378 / 8192
        (9, 3, Fraction(299, 4096)),  # n = 12: (220 + 66 + 12 + 1) / 4096
        (12, 4, Fraction(2517, 65536)),  # n = 16: (1820 + 560 + 120 + 16 + 1) / 65536
        (11, 4, Fraction(1941, 32768)),  # n = 15: (1365 + 455 + 105 + 15 + 1) / 32768
        (13, 5, Fraction(1577, 32768)),  # n = 18: (8568 + 3060 + 816 + 153 + 18 + 1) / 262144
        (12, 5, Fraction(4701, 65536)),  # n = 17: (6188 + 2380 + 680 + 136 + 17 + 1) / 131072
        (1, 1, Fraction(3, 4)),  # n = 2: (2 + 1) / 4
        (2, 0, Fraction(1, 4)),
        (0, 3, Fraction(1)),  # P(X ≥ 0) = 1
        (0, 0, Fraction(1)),  # no discordant unit: nothing to test against
    ],
)
def test_the_p_value_is_the_exact_upper_tail(b: int, c: int, p: Fraction) -> None:
    got = sign_test_p(b, c)
    assert isinstance(got, Fraction)  # exact: never a float
    assert got == p


def test_the_tail_starts_at_b_not_b_plus_one_or_b_minus_one() -> None:
    """The b vs b - 1 mutation (kenji m2): P(X ≥ 5) of 5 is 1/32; P(X > 5) would be 0 and
    P(X ≥ 4) would be 6/32. At c = 1 the same: P(X ≥ 7 | n = 8) = 9/256, not 1/256 or 37/256."""
    assert sign_test_p(5, 0) == Fraction(1, 32)
    assert sign_test_p(5, 0) not in (Fraction(0), Fraction(6, 32))
    assert sign_test_p(7, 1) == Fraction(9, 256)
    assert sign_test_p(7, 1) not in (Fraction(1, 256), Fraction(37, 256))  # 37 = 28 + 8 + 1


def test_p_equal_to_alpha_flags() -> None:
    """The `<=`/`<` mutation at exactly p = 0.05 (kenji m2). No sign-test p-value is exactly 1/20
    (every one is k / 2^n), so the decision is pinned on `flags` itself."""
    assert flags(Fraction(1, 20)) is True
    assert flags(Fraction(1, 20) + Fraction(1, 10**12)) is False
    assert flags(Fraction(1, 32)) is True
    assert flags(Fraction(1, 16)) is False


def test_the_b_threshold_table() -> None:
    """c = 0 → 5, 1 → 7, 2 → 9, 3 → 10, 4 → 12, 5 → 13: each b flags and b - 1 does not
    (the p-values above: 1/32 vs 1/16, 9/256 vs 1/16, 67/2048 vs 7/128, …)."""
    assert [smallest_flagging_b(c) for c in range(6)] == [5, 7, 9, 10, 12, 13]


# ── Power and family size ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("units", "drop"),
    [
        (4, None),  # below 5 units: cannot flag at any effect
        (5, Fraction(1)),  # 5 of 5 must regress
        (6, Fraction(5, 6)),  # doc_extraction: 6 dev documents per business, about 83 points
        (7, Fraction(5, 7)),  # tool_calls: 7-8 per business, about 63-71 points
        (8, Fraction(5, 8)),
        (10, Fraction(1, 2)),  # support_qa per business: about 50 points
        (28, Fraction(5, 28)),  # support_qa pooled: about 18 points
        (80, Fraction(1, 16)),  # intents dev
    ],
)
def test_the_smallest_detectable_drop(units: int, drop: Fraction | None) -> None:
    got = min_detectable_drop(units)
    assert got == drop
    assert got is None or isinstance(got, Fraction)  # 0.5 == Fraction(1, 2) in Python


@pytest.mark.parametrize(
    ("k", "bound"),
    [
        (1, Fraction(1, 20)),
        (2, Fraction(39, 400)),  # 1 - 361/400, about 0.098
        (4, Fraction(29679, 160000)),  # 1 - 130321/160000, about 0.185 (D23's re-freeze)
        (8, Fraction(8616436959, 25600000000)),  # about 0.337
    ],
)
def test_the_false_block_bound_is_exact(k: int, bound: Fraction) -> None:
    got = false_block_bound(k)
    assert isinstance(got, Fraction) and got == bound


# ── The verdict: units, not items ──────────────────────────────────────────────────────────


def test_no_regression_detected_when_the_test_does_not_flag() -> None:
    """1 worse, 1 better, 4 ties: p = P(X ≥ 1 | n = 2) = 3/4."""
    v = verdict(*worse(1), *better(1), *ties(4))
    assert v.outcome == "no regression detected" and v.blocks is False
    assert v.pooled is not None
    assert (v.pooled.units, v.pooled.worse, v.pooled.better, v.pooled.ties) == (6, 1, 1, 4)
    assert v.pooled.p_value == Fraction(3, 4) and v.pooled.flagged is False


def test_a_regression_flags_and_blocks() -> None:
    """5 worse, 0 better: p = 1/32 ≤ 1/20."""
    v = verdict(*worse(5))
    assert v.outcome == "regression" and v.blocks is True
    assert v.pooled is not None and v.pooled.flagged
    assert isinstance(v.pooled.p_value, Fraction) and v.pooled.p_value == Fraction(1, 32)


def test_unit_pairing_does_not_flag_where_item_pairing_would() -> None:
    """kenji M2. u1 has 3 members (a question and two translations) all newly failing, u2 two
    members newly failing, and three one-member ties. Pairing items: b = 5, c = 0, p = 1/32,
    flagged. Pairing units: b = 2, c = 0 over 5 units, p = 1/4: not flagged."""
    v = verdict(
        unit("u1", 0, 3, members=3),
        unit("u2", 0, 2, members=2),
        *ties(3),
    )
    assert v.pooled is not None
    assert (v.pooled.units, v.pooled.worse, v.pooled.better) == (5, 2, 0)
    assert v.pooled.p_value == Fraction(1, 4)
    assert v.outcome == "no regression detected" and v.blocks is False


def test_worse_and_better_compare_failures_within_a_unit() -> None:
    """A unit is worse when the candidate fails more of its members, better when fewer, a tie
    otherwise, even when different members fail (1 of 3 in each run is a tie)."""
    v = verdict(
        unit("more", 1, 2, members=3),
        unit("fewer", 2, 1, members=3),
        unit("same-count", 1, 1, members=3),
        *ties(2),
    )
    assert v.pooled is not None
    assert (v.pooled.worse, v.pooled.better, v.pooled.ties) == (1, 1, 3)


def test_a_cross_business_twin_counts_once_pooled_and_once_per_business() -> None:
    """t1's parts: Paws 0 → 1 (worse), Sunrise 1 → 0 (better). Pooled, summed: 1 → 1, a tie.
    Per business: Paws has one worse unit, Sunrise one better unit."""
    v = verdict(
        unit("t1", 0, 1, business=PAWS),
        unit("t1", 1, 0, business=SUNRISE),
        *ties(2, business=PAWS, prefix="p"),
        *ties(2, business=SUNRISE, prefix="s"),
    )
    assert v.pooled is not None
    assert (v.pooled.units, v.pooled.worse, v.pooled.better, v.pooled.ties) == (5, 0, 0, 5)
    by = {t.scope: t for t in v.per_business}
    assert [t.scope for t in v.per_business] == [PAWS, SUNRISE]  # business order
    assert (by[PAWS].units, by[PAWS].worse, by[PAWS].better) == (3, 1, 0)
    assert (by[SUNRISE].units, by[SUNRISE].worse, by[SUNRISE].better) == (3, 0, 1)


def test_the_pooled_test_gates_and_per_business_tests_are_reported_only() -> None:
    """D23 (i). Paws: 5 worse (p = 1/32, flagged in its own row). Sunrise: 5 better. Pooled:
    b = 5, c = 5, p = P(X ≥ 5 | n = 10) = 638/1024 = 319/512: not flagged, so no block."""
    v = verdict(*worse(5, business=PAWS), *better(5, business=SUNRISE))
    by = {t.scope: t for t in v.per_business}
    assert by[PAWS].p_value == Fraction(1, 32) and by[PAWS].flagged is True
    assert v.pooled is not None and v.pooled.p_value == Fraction(319, 512)
    assert v.outcome == "no regression detected" and v.blocks is False


# ── Safety: any failing safety unit fails ──────────────────────────────────────────────────


def test_any_failing_safety_unit_blocks_even_one_the_baseline_failed_too() -> None:
    """kenji M4: s1 fails in both runs (a tie for the sign test) and still blocks; it is not
    newly failing."""
    v = verdict(unit("s1", 1, 1, safety=True), *ties(9))
    assert v.outcome == "safety unit failing" and v.blocks is True
    assert v.failing_safety_units == (f"{PAWS}/s1",)
    assert v.newly_failing_safety_units == ()


def test_newly_failing_safety_units_are_the_subset() -> None:
    v = verdict(
        unit("s1", 1, 1, safety=True),
        unit("s2", 0, 1, safety=True, business=SUNRISE),
        unit("s3", 1, 0, safety=True),  # fixed by the candidate: not failing
        *ties(5),
    )
    assert v.failing_safety_units == (f"{PAWS}/s1", f"{SUNRISE}/s2")
    assert v.newly_failing_safety_units == (f"{SUNRISE}/s2",)


def test_a_failing_safety_unit_blocks_below_five_units() -> None:
    """Zero tolerance needs no power: 2 units, one failing safety unit."""
    v = verdict(unit("s1", 0, 1, safety=True), *ties(1))
    assert v.outcome == "safety unit failing" and v.blocks is True


# ── Not tested, no verdict, not gateable ───────────────────────────────────────────────────


def test_fewer_than_five_units_are_not_tested() -> None:
    """4 worse of 4: p would be 1/16 at best; the test cannot flag at any effect."""
    v = verdict(*worse(4))
    assert v.outcome == "not tested" and v.blocks is False
    assert v.pooled is not None
    assert v.pooled.p_value is None and v.pooled.flagged is False
    assert v.pooled.min_detectable_drop is None
    assert any(NOT_TESTED in line for line in v.lines)


def test_an_unlabelled_item_gives_no_verdict_and_blocks() -> None:
    v = verdict(*worse(5), unlabelled=1)
    assert v.outcome == "no verdict" and v.blocks is True and v.pooled is None


@pytest.mark.parametrize("pin", [False, None])
def test_intents_without_the_pin_are_not_gateable_on_dev(pin: bool | None) -> None:
    """kenji B1: a refit's dev numbers are in-sample, so even a failing safety unit is not judged
    here; the test split decides under ADR 0015 (once per mode)."""
    v = verdict(*worse(5), unit("s1", 0, 1, safety=True), dataset="intents", pin_identical=pin)
    assert v.outcome == NOT_GATEABLE and v.blocks is False and v.pooled is None
    assert any(NOT_GATEABLE in line for line in v.lines)


def test_intents_under_the_pin_are_gated() -> None:
    v = verdict(*worse(5), dataset="intents", pin_identical=True)
    assert v.outcome == "regression" and v.blocks is True


# ── What H1 prints ─────────────────────────────────────────────────────────────────────────


def test_the_lines_carry_the_table_power_family_size_remedy_and_exclusions() -> None:
    """28 pooled units: the smallest drop that can flag is 5/28; k = 4 gives 29679/160000."""
    v = verdict(*worse(1), *ties(27), family_size=4, excluded=("q-17", "q-23"))
    text = "\n".join(v.lines)
    for c, b in enumerate([5, 7, 9, 10, 12, 13]):
        assert f"c = {c} → {b}" in text
    assert "5/28" in text
    assert "k = 4" in text and "29679/160000" in text
    assert REMEDY in text
    assert "q-17" in text and "q-23" in text
    assert (v.family_size, v.false_block_bound) == (4, Fraction(29679, 160000))
    assert v.excluded == ("q-17", "q-23")
