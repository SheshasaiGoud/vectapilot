"""H1's team-built types (`evalgate/regression.py`): they pass now, before H1 is written.

The input refuses what H1 must never see (the test split, red-team, a pin on a dataset without
one, duplicate units) so shesha's body can assume a well-formed comparison.
"""

from typing import Any

import pytest

from vectapilot_api.evalgate.regression import (
    ALPHA,
    MIN_UNITS,
    PairedUnit,
    RegressionInput,
)


def unit(name: str = "u1", business: str = "paws-and-co", **changes: Any) -> PairedUnit:
    fields: dict[str, Any] = {
        "members": 1,
        "baseline_failures": 0,
        "candidate_failures": 0,
        "safety": False,
    } | changes
    return PairedUnit(name, business, **fields)


def test_the_constants_are_the_decided_ones() -> None:
    assert ALPHA.numerator == 1 and ALPHA.denominator == 20  # p ≤ 0.05, D23 (a)
    assert MIN_UNITS == 5  # 1/2^4 = 1/16 > 1/20: four units can never flag


@pytest.mark.parametrize(
    "changes",
    [
        {"members": 0},
        {"baseline_failures": -1},
        {"candidate_failures": 2},
        {"baseline_failures": True},
    ],
    ids=["no-members", "negative", "more-than-members", "bool"],
)
def test_a_paired_unit_refuses_impossible_counts(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"paired unit|count between"):
        unit(**changes)


def test_a_paired_unit_names_its_unit_and_business() -> None:
    with pytest.raises(ValueError, match="names its unit"):
        unit(business="")


def test_the_input_is_dev_only() -> None:
    with pytest.raises(ValueError, match="dev split only"):
        RegressionInput("support_qa", "v0.1", "test", (unit(),))


def test_red_team_is_not_an_h1_item() -> None:
    with pytest.raises(ValueError, match="not an H1 item"):
        RegressionInput("redteam", "v0.1", "dev", (unit(),))


def test_the_pin_is_for_intents_only() -> None:
    RegressionInput("intents", "v0.1", "dev", (unit(),), pin_identical=False)
    with pytest.raises(ValueError, match="intents only"):
        RegressionInput("support_qa", "v0.1", "dev", (unit(),), pin_identical=True)


def test_one_paired_unit_per_unit_and_business() -> None:
    twin = (unit("t1", "paws-and-co"), unit("t1", "sunrise-clinic"))
    RegressionInput("support_qa", "v0.1", "dev", twin)  # a twin: one part per business
    with pytest.raises(ValueError, match="one PairedUnit"):
        RegressionInput("support_qa", "v0.1", "dev", (unit("t1"), unit("t1")))


@pytest.mark.parametrize("changes", [{"family_size": 0}, {"unlabelled": -1}])
def test_counts_are_counts(changes: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="family_size"):
        RegressionInput("support_qa", "v0.1", "dev", (unit(),), **changes)  # type: ignore[arg-type]
