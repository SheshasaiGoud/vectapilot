"""H2's type and constants, built by the team (`opsreport.interval`): they pass now."""

from fractions import Fraction

import pytest

from vectapilot_api.evalrun.report import DEFAULT_RESAMPLES
from vectapilot_api.measure.summary import P95_MIN_DISTINCT_PROMPTS
from vectapilot_api.opsreport.interval import (
    BOOTSTRAP_RESAMPLES,
    P95_MIN_TURNS,
    LatencyInterval,
)


def interval(**changes: object) -> LatencyInterval:
    fields: dict[str, object] = {
        "p95_ms": 900.0,
        "low_ms": 700.0,
        "high_ms": 1100.0,
        "sessions": 5,
        "turns": 20,
        "resamples": 2000,
        "seed": 1,
        "confidence": Fraction(95, 100),
    } | changes
    return LatencyInterval(**fields)  # type: ignore[arg-type]


def test_the_constants_follow_the_other_harnesses() -> None:
    assert P95_MIN_TURNS == P95_MIN_DISTINCT_PROMPTS == 20
    assert BOOTSTRAP_RESAMPLES == DEFAULT_RESAMPLES


def test_degenerate_means_zero_width() -> None:
    assert not interval().degenerate
    assert interval(low_ms=800.0, high_ms=800.0).degenerate


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"p95_ms": 900}, "p95_ms must be a finite float"),
        ({"low_ms": -1.0}, "low_ms must be a finite float"),
        ({"high_ms": float("inf")}, "high_ms must be a finite float"),
        ({"low_ms": 1200.0}, "low_ms <= high_ms"),
        ({"sessions": 0}, "sessions must be an int >= 1"),
        ({"turns": True}, "turns must be an int >= 1"),
        ({"sessions": 21}, "sessions <= turns"),
        ({"seed": "1"}, "seed must be an int"),
        ({"confidence": 0.95}, "confidence must be a Fraction"),
        ({"confidence": Fraction(1)}, "confidence must be a Fraction"),
    ],
)
def test_an_impossible_interval_raises_naming_the_rule(
    changes: dict[str, object], rule: str
) -> None:
    with pytest.raises(ValueError, match=rule):
        interval(**changes)
