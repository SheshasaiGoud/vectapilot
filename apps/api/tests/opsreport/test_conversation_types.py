"""H1's types, built by the team (`opsreport.conversation`): they pass now, before H1 exists."""

from decimal import Decimal

import pytest

from tests.opsreport.fixtures import session, trace_id
from vectapilot_api.opsreport.conversation import ConversationCost, SessionRequest


def cost(**changes: object) -> ConversationCost:
    fields: dict[str, object] = {
        "session_id": session(1),
        "turns": 2,
        "confirms": 1,
        "llm_usd": Decimal("0.010"),
        "embedding_usd": Decimal("0.002"),
        "cost_rows": 4,
        "cost_incomplete": 0,
        "incomplete_traces": 0,
        "cache_hits": 1,
        "refusals": 1,
        "maybe_billed_rows": 1,
        "upper_bound_usd": Decimal("0.0001"),
        "unpriced_rows": 0,
    } | changes
    return ConversationCost(**fields)  # type: ignore[arg-type]


def test_total_and_bounds() -> None:
    plain = cost()

    assert plain.total_usd == Decimal("0.012")
    assert not plain.is_lower_bound
    assert cost(cost_incomplete=1).is_lower_bound
    assert cost(incomplete_traces=1).is_lower_bound


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"llm_usd": 0.01}, "llm_usd must be a finite Decimal"),
        ({"embedding_usd": Decimal("-0.1")}, "embedding_usd must be a finite Decimal"),
        ({"upper_bound_usd": Decimal("NaN")}, "upper_bound_usd must be a finite Decimal"),
        ({"turns": -1}, "turns must be an int"),
        ({"cache_hits": True}, "cache_hits must be an int"),
        ({"turns": 0, "confirms": 0, "refusals": 0}, "at least one request"),
        ({"refusals": 3}, "refusals are turns"),
        ({"incomplete_traces": 4}, "incomplete_traces are requests"),
        ({"cost_incomplete": 5}, "cost_incomplete counts rows"),
        ({"cache_hits": 5}, "cache_hits counts rows"),
        ({"maybe_billed_rows": 5}, "maybe_billed_rows counts rows"),
        ({"unpriced_rows": 2}, "unpriced_rows are maybe-billed rows"),
        ({"unpriced_rows": 1}, "an upper bound needs at least one priced maybe-billed row"),
    ],
)
def test_an_impossible_cost_raises_naming_the_rule(changes: dict[str, object], rule: str) -> None:
    with pytest.raises(ValueError, match=rule) as raised:
        cost(**changes)

    assert "0.01" not in str(raised.value)


def test_a_session_without_maybe_billed_rows_has_no_upper_bound() -> None:
    assert cost(maybe_billed_rows=0, upper_bound_usd=Decimal(0)).upper_bound_usd == 0


def test_a_confirm_request_has_no_hand_off_reason() -> None:
    assert SessionRequest(session(1), trace_id(1), "turn", "budget", True).kind == "turn"
    with pytest.raises(ValueError, match="confirm request has no hand-off reason"):
        SessionRequest(session(1), trace_id(1), "confirm", "budget", True)
