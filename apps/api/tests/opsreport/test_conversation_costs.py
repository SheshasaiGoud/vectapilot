"""H1's contract, executable: `opsreport.conversation.conversation_costs` (shesha's `[HAND-WRITE]`,
D16 (a); guide `docs/learning/m9-conversation-costs.md`).

**One switch.** Every test here runs H1, so the module carries one `pytestmark`: a strict xfail on
`NotImplementedError`. While H1 is the stub, each shows `xfailed`. Once H1 is written, a test it
passes shows `XPASS(strict)` (a failure on purpose) and a test it fails shows `FAILED` with the
assert's diff. When every one is `XPASS(strict)`, delete the `pytestmark` statement below.

**Expected values are derived by hand** in the comments, never by running a cost function.
Amounts are synthetic, made up to exercise one rule each.

The contract (`conversation_costs`'s docstring): 1. one result per session, in session order;
2. a row belongs to the session whose request has its trace id, other rows are skipped; 3. exact
`Decimal` sums; 4. k of n: rows, cost-incomplete rows, cache hits; 5. the upper-bound line beside
the total, over maybe-billed rows (amended 2026-12-07 with PR 2's review, noah F1); 6. a missing
row is not $0 (incomplete traces); 7. $0 requests counted; 8. a duplicate trace id raises
`ValueError`.
"""

from decimal import Decimal

import pytest

from tests.opsreport.fixtures import emb, llm, session, trace_id
from vectapilot_api.evalrun.budget import embedding_usd
from vectapilot_api.opsreport.conversation import (
    ConversationCost,
    RequestKind,
    SessionRequest,
    conversation_costs,
)

pytestmark = pytest.mark.xfail(
    strict=True, raises=NotImplementedError, reason="H1 (conversation_costs) is shesha's to write"
)

ZERO = Decimal(0)


def request(
    session_n: int,
    trace_n: int,
    kind: RequestKind = "turn",
    reason: str | None = None,
    *,
    complete: bool = True,
) -> SessionRequest:
    return SessionRequest(session(session_n), trace_id(trace_n), kind, reason, complete)


def expected(session_n: int, **fields: object) -> ConversationCost:
    """A result with every count 0 and every amount $0, but `fields`."""
    values: dict[str, object] = {
        "turns": 0,
        "confirms": 0,
        "llm_usd": ZERO,
        "embedding_usd": ZERO,
        "cost_rows": 0,
        "cost_incomplete": 0,
        "incomplete_traces": 0,
        "cache_hits": 0,
        "refusals": 0,
        "maybe_billed_rows": 0,
        "upper_bound_usd": ZERO,
        "unpriced_rows": 0,
    } | fields
    return ConversationCost(session_id=session(session_n), **values)  # type: ignore[arg-type]


# ── 1. One result per session, in session order ────────────────────────────────────────────


def test_one_result_per_session_in_session_order_even_without_rows() -> None:
    requests = [request(2, 1), request(1, 2), request(2, 3)]

    results = conversation_costs(requests, [], [])

    # Session 1 has trace 2; session 2 has traces 1 and 3. No rows: $0 each.
    assert results == (expected(1, turns=1), expected(2, turns=2))


def test_session_order_is_the_uuids_not_the_inputs() -> None:
    requests = [request(10, 1), request(9, 2)]

    assert [r.session_id for r in conversation_costs(requests, [], [])] == [session(9), session(10)]


# ── 2. Rows join by trace id ────────────────────────────────────────────────────────────────


def test_rows_belong_to_the_session_whose_request_has_their_trace() -> None:
    requests = [request(1, 1), request(2, 2)]
    llm_calls = [llm(trace_id(1), "0.01"), llm(trace_id(2), "0.02")]
    embedding_calls = [emb(trace_id(1), "0.0001")]

    results = conversation_costs(requests, llm_calls, embedding_calls)

    # Session 1: LLM 0.01 and embedding 0.0001, 2 rows. Session 2: LLM 0.02, 1 row.
    assert results == (
        expected(1, turns=1, llm_usd=Decimal("0.01"), embedding_usd=Decimal("0.0001"), cost_rows=2),
        expected(2, turns=1, llm_usd=Decimal("0.02"), cost_rows=1),
    )


def test_rows_without_a_trace_or_with_anothers_trace_are_skipped() -> None:
    llm_calls = [llm(None, "1"), llm(trace_id(99), "1")]
    embedding_calls = [emb(None, "1", operation="kb-ingest"), emb(trace_id(98), "1")]

    results = conversation_costs([request(1, 1)], llm_calls, embedding_calls)

    assert results == (expected(1, turns=1),)


# ── 3. Exact Decimal sums ──────────────────────────────────────────────────────────────────


def test_money_is_summed_exactly_in_decimal() -> None:
    llm_calls = [llm(trace_id(1), "0.1"), llm(trace_id(1), "0.2")]

    (result,) = conversation_costs([request(1, 1)], llm_calls, [])

    # As floats, 0.1 + 0.2 is 0.30000000000000004; as Decimals it is exactly 0.3.
    assert isinstance(result.llm_usd, Decimal)
    assert result.llm_usd == Decimal("0.3")
    assert result.total_usd == Decimal("0.3")


# ── 4. k of n ───────────────────────────────────────────────────────────────────────────────


def test_cost_incomplete_rows_and_cache_hits_are_counted() -> None:
    llm_calls = [
        llm(trace_id(1), "0.01", complete=False),
        llm(trace_id(1), "0", cache_hit=True),
    ]
    # Reported, but its model was not priced: $0 known, incomplete, and not maybe billed.
    embedding_calls = [emb(trace_id(1), "0.0001", complete=False)]

    (result,) = conversation_costs([request(1, 1)], llm_calls, embedding_calls)

    # 3 rows, 2 cost-incomplete (one LLM, one embedding), 1 cache hit: a lower bound, no bound line.
    assert result == expected(
        1,
        turns=1,
        llm_usd=Decimal("0.01"),
        embedding_usd=Decimal("0.0001"),
        cost_rows=3,
        cost_incomplete=2,
        cache_hits=1,
    )
    assert result.is_lower_bound


# ── 5. The upper-bound line ────────────────────────────────────────────────────────────────


def test_maybe_billed_rows_go_on_the_upper_bound_line_never_into_the_total() -> None:
    embedding_calls = [
        emb(trace_id(1), "0.00003", reported=500),
        emb(trace_id(1), "0", reported=None, estimate=1000, price="0.06"),
        emb(trace_id(1), "0", reported=None, estimate=500, price=None),
    ]

    (result,) = conversation_costs([request(1, 1)], [], embedding_calls)

    # Rows 2 and 3 got no response after an attempt that timed out (`deadline_exceeded`, 1
    # attempt): maybe billed, so both are cost-incomplete. Total: only the stored costs, 0.00003.
    # Upper bound: 1 attempt x 1000 tokens x $0.06 / 1,000,000 = $0.00006 (row 2); row 3 has no
    # price: no bound, counted.
    assert result == expected(
        1,
        turns=1,
        embedding_usd=Decimal("0.00003"),
        cost_rows=3,
        cost_incomplete=2,
        maybe_billed_rows=2,
        upper_bound_usd=Decimal("0.00006"),
        unpriced_rows=1,
    )
    assert result.upper_bound_usd == embedding_usd(1000, Decimal("0.06"))  # evalrun's formula
    assert result.total_usd == Decimal("0.00003")


def test_a_retried_call_bounds_its_retried_attempts_beside_its_reported_cost() -> None:
    embedding_calls = [
        emb(trace_id(1), "0.00002", reported=300, estimate=400, attempts=3, retries=2, price="0.05")
    ]

    (result,) = conversation_costs([request(1, 1)], [], embedding_calls)

    # Stored: 0.00002 in the total (the attempt that answered). Its 2 retried attempts may have
    # been billed too: 2 x 400 tokens x $0.05 / 1,000,000 = $0.00004, beside the total.
    assert (result.embedding_usd, result.upper_bound_usd) == (
        Decimal("0.00002"),
        Decimal("0.00004"),
    )
    assert (result.maybe_billed_rows, result.unpriced_rows, result.cost_incomplete) == (1, 0, 1)


def test_an_unanswered_call_bounds_every_attempt() -> None:
    embedding_calls = [
        emb(
            trace_id(1), "0", reported=None, estimate=100, attempts=3, outcome="transient_exhausted"
        )
    ]

    (result,) = conversation_costs([request(1, 1)], [], embedding_calls)

    # No response after 3 attempts: 3 x 100 tokens x $0.06 / 1,000,000 = $0.000018.
    assert (result.embedding_usd, result.upper_bound_usd) == (ZERO, Decimal("0.000018"))
    assert result.maybe_billed_rows == 1


def test_a_refused_call_is_not_maybe_billed_and_adds_no_bound() -> None:
    embedding_calls = [
        emb(trace_id(1), "0", reported=None, estimate=100, outcome="auth_failed"),
        emb(trace_id(1), "0", reported=None, estimate=100, outcome="invalid_request", attempts=0),
    ]

    (result,) = conversation_costs([request(1, 1)], [], embedding_calls)

    # Refused outright: not billed, complete at $0 (PR 2's writer), nothing on the bound line.
    assert result == expected(1, turns=1, cost_rows=2)


def test_a_maybe_billed_rows_stored_cost_is_summed_like_any_row() -> None:
    embedding_calls = [
        emb(trace_id(1), "0.00002", reported=None, estimate=100, price="0.06", complete=False)
    ]

    (result,) = conversation_costs([request(1, 1)], [], embedding_calls)

    # Stored: 0.00002 in the total. Bound: 1 attempt x 100 x 0.06 / 1,000,000 = 0.000006, beside.
    assert (result.embedding_usd, result.upper_bound_usd) == (
        Decimal("0.00002"),
        Decimal("0.000006"),
    )
    assert (result.maybe_billed_rows, result.unpriced_rows) == (1, 0)


# ── 6. A missing row is not $0 ─────────────────────────────────────────────────────────────


def test_a_trace_that_lost_records_makes_the_session_a_lower_bound() -> None:
    requests = [request(1, 1), request(1, 2, complete=False)]

    (result,) = conversation_costs(requests, [llm(trace_id(1), "0.01")], [])

    # Its $0.01 is all that was stored; trace 2 may have lost a cost row.
    assert result == expected(1, turns=2, llm_usd=Decimal("0.01"), cost_rows=1, incomplete_traces=1)
    assert result.is_lower_bound


# ── 7. $0 requests are counted ─────────────────────────────────────────────────────────────


def test_confirms_and_budget_refusals_are_counted_at_zero() -> None:
    requests = [
        request(1, 1, "turn", "budget"),
        request(1, 2, "turn", "guard_error"),
        request(1, 3, "confirm"),
        request(1, 4, "confirm"),
    ]

    (result,) = conversation_costs(requests, [], [])

    # Two turns (one refused by the budget), two confirms, no row: $0, counted.
    assert result == expected(1, turns=2, confirms=2, refusals=1)


def test_a_session_of_one_confirm_request() -> None:
    (result,) = conversation_costs([request(3, 1, "confirm")], [], [])

    assert result == expected(3, confirms=1)


# ── 8. Errors ──────────────────────────────────────────────────────────────────────────────


def test_two_requests_with_one_trace_id_raise_without_naming_it() -> None:
    requests = [request(1, 7), request(2, 7)]

    with pytest.raises(ValueError) as raised:
        conversation_costs(requests, [], [])

    assert type(raised.value) is ValueError
    assert trace_id(7) not in str(raised.value)


# ── Everything at once ─────────────────────────────────────────────────────────────────────


def test_a_window_of_three_sessions() -> None:
    requests = [
        request(1, 1),
        request(1, 2, "confirm"),
        request(2, 3, "turn", "budget"),
        request(3, 4, complete=False),
        request(3, 5),
    ]
    llm_calls = [
        llm(trace_id(1), "0.012"),
        llm(trace_id(4), "0.004", complete=False),
        llm(trace_id(5), "0", cache_hit=True),
        llm(None, "0.5"),
    ]
    embedding_calls = [
        emb(trace_id(1), "0.000002"),
        emb(trace_id(5), "0", reported=None, estimate=2000, price="0.06"),
        emb(None, "0.003", operation="kb-reindex"),
    ]

    results = conversation_costs(requests, llm_calls, embedding_calls)

    # S1: one turn (0.012 LLM + 0.000002 embedding, 2 rows) and one confirm ($0).
    # S2: one turn the budget refused: no rows.
    # S3: two turns; trace 4 lost records and its LLM row is cost-incomplete (0.004); trace 5 a
    #     cache hit and an embedding that timed out with no response (maybe billed, so also
    #     cost-incomplete: 2 of 3 rows), bound 1 attempt x 2000 x 0.06 / 1,000,000 = 0.00012.
    # The two rows without a trace (0.5 and 0.003) belong to no session.
    assert results == (
        expected(
            1,
            turns=1,
            confirms=1,
            llm_usd=Decimal("0.012"),
            embedding_usd=Decimal("0.000002"),
            cost_rows=2,
        ),
        expected(2, turns=1, refusals=1),
        expected(
            3,
            turns=2,
            llm_usd=Decimal("0.004"),
            cost_rows=3,
            cost_incomplete=2,
            incomplete_traces=1,
            cache_hits=1,
            maybe_billed_rows=1,
            upper_bound_usd=Decimal("0.00012"),
        ),
    )
    assert [r.total_usd for r in results] == [Decimal("0.012002"), ZERO, Decimal("0.004")]
    assert [r.is_lower_bound for r in results] == [False, False, True]
