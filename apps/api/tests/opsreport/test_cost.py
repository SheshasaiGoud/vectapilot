"""Cost sections (M9 PR 4, `opsreport.cost`; D5, D12 (a), O10; kenji 2, 4, 5): unit, on fixtures.

Per-session numbers are H1's. These tests never compute them: they hand the section canned
`ConversationCost` results (made up, checked by hand) and check what the team's code does with
them, and a stand-in stub (`fixtures.pending_costs`) to check "pending H1", so they never wait for
or run the real one. Amounts are synthetic.
"""

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.opsreport.fixtures import (
    BUSINESS,
    WINDOW,
    Built,
    Planted,
    confirm,
    drop,
    emb,
    llm,
    pending_costs,
    root,
    rows_of,
    session,
    trace_id,
    turn,
)
from vectapilot_api.evalrun.budget import embedding_usd
from vectapilot_api.evalrun.intervals import wilson_interval
from vectapilot_api.opsreport.conversation import ConversationCost, SessionRequest
from vectapilot_api.opsreport.cost import (
    CostSection,
    CostsFn,
    cost_section,
    row_bound,
    session_requests,
    share,
)
from vectapilot_api.opsreport.rows import EmbeddingCallRow, LlmCallRow, ReportRows
from vectapilot_api.opsreport.traffic import ReportInputError, collect_traffic


def build(rows: ReportRows, costs: CostsFn = pending_costs) -> CostSection:
    return cost_section(rows, collect_traffic(rows, BUSINESS), costs, WINDOW)


def canned(*results: ConversationCost) -> CostsFn:
    def costs(
        requests: Sequence[SessionRequest],
        llm_calls: Sequence[LlmCallRow],
        embedding_calls: Sequence[EmbeddingCallRow],
    ) -> tuple[ConversationCost, ...]:
        return results

    return costs


def result(n: int, llm_usd: str, emb_usd: str = "0", **counts: object) -> ConversationCost:
    fields: dict[str, object] = {
        "turns": 1,
        "confirms": 0,
        "cost_rows": 2,
        "cost_incomplete": 0,
        "incomplete_traces": 0,
        "cache_hits": 0,
        "refusals": 0,
        "maybe_billed_rows": 0,
        "upper_bound_usd": Decimal(0),
        "unpriced_rows": 0,
    } | counts
    return ConversationCost(
        session_id=session(n),
        llm_usd=Decimal(llm_usd),
        embedding_usd=Decimal(emb_usd),
        **fields,  # type: ignore[arg-type]
    )


def four_sessions() -> list[Built]:
    return [
        turn(1, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered"),
        turn(2, session_n=2, ms=1.0, kind="answer", reason=None, outcome="answered"),
        turn(3, session_n=3, ms=1.0, reason="safety"),
        turn(4, session_n=4, ms=1.0, reason="guard_error"),
        turn(5, session_n=4, ms=1.0, reason="safety"),
    ]


def test_h1_gets_every_request_with_a_session_in_trace_order() -> None:
    built = [
        turn(2, session_n=1, ms=1.0, reason="budget"),
        confirm(1, session_n=1, ms=1.0),
        turn(3, session_n=2, ms=1.0, kind="reply", reason=None, lost_records=1),
        Built(trace_id(4), (root(4, ms=1.0),)),  # a widget turn without a session: left out
    ]

    traffic = collect_traffic(rows_of(built), BUSINESS)
    requests = session_requests(traffic)

    assert requests == (
        SessionRequest(session(1), trace_id(1), "confirm", None, True),
        SessionRequest(session(1), trace_id(2), "turn", "budget", True),
        SessionRequest(session(2), trace_id(3), "turn", None, False),
    )
    # The sessionless turn is in no session's hand-off share either.
    conversations = cost_section(rows_of(built), traffic, pending_costs, WINDOW).conversations
    assert (conversations.handoff_share.k, conversations.handoff_share.n) == (1, 2)


def test_while_h1_is_a_stub_the_section_says_pending_and_the_rest_is_given() -> None:
    rows = rows_of(four_sessions(), Planted(llm_calls=(llm(trace_id(1), "0.01"),)))

    section = build(rows)

    conversations = section.conversations
    assert (conversations.status, conversations.all_sessions) == ("pending_h1", None)
    assert (conversations.handoff_share.k, conversations.handoff_share.n) == (2, 4)
    assert section.totals.llm_usd == Decimal("0.01")


def test_without_sessions_the_section_says_so() -> None:
    rows = rows_of([Built(trace_id(1), (root(1, ms=1.0, route="/v1/agent"),))])

    assert build(rows).conversations.status == "no_sessions"


def test_cost_per_conversation_from_h1s_results() -> None:
    costs = canned(
        result(1, "0.008", "0.002"),  # 0.010, under
        result(2, "0.030"),  # 0.030, over
        result(3, "0.004", "0.001", cost_incomplete=1),  # 0.005, a lower bound: never "under"
        result(  # 0.019 + up to 0.002 = 0.021: not surely under
            4, "0.015", "0.004", maybe_billed_rows=1, upper_bound_usd=Decimal("0.002"), turns=2
        ),
    )

    conversations = build(rows_of(four_sessions()), costs).conversations

    assert conversations.status == "computed"
    view = conversations.all_sessions
    assert view is not None
    # total: (0.010 + 0.030 + 0.005 + 0.019) / 4 = 0.016; median (0.010 + 0.019) / 2 = 0.0145
    assert (view.total.mean_usd, view.total.median_usd, view.total.max_usd) == (
        Decimal("0.0160000000"),
        Decimal("0.0145"),
        Decimal("0.030"),
    )
    # LLM only: (0.008 + 0.030 + 0.004 + 0.015) / 4 = 0.01425; median (0.008 + 0.015) / 2
    assert (view.llm_only.mean_usd, view.llm_only.median_usd, view.llm_only.max_usd) == (
        Decimal("0.0142500000"),
        Decimal("0.0115"),
        Decimal("0.030"),
    )
    assert (view.under_target.k, view.under_target.n) == (1, 4)
    assert view.under_target.low == wilson_interval(1, 4).low
    assert (view.lower_bound_sessions, view.upper_bound_usd, view.maybe_billed_rows) == (
        1,
        Decimal("0.002"),
        1,
    )


def test_the_answered_subset_and_the_hand_off_share_beside_it() -> None:
    costs = canned(result(1, "0.010"), result(2, "0.030"), result(3, "0"), result(4, "0", turns=2))

    conversations = build(rows_of(four_sessions()), costs).conversations

    answered = conversations.answered_sessions
    assert answered is not None
    # sessions 1 and 2: mean (0.010 + 0.030) / 2 = 0.020
    assert (answered.sessions, answered.total.mean_usd) == (2, Decimal("0.0200000000"))
    assert (answered.under_target.k, answered.under_target.n) == (1, 2)
    assert (conversations.handoff_share.k, conversations.handoff_share.n) == (2, 4)
    assert conversations.handoff_sessions_by_reason == {"guard_error": 1, "safety": 2}


def test_a_session_with_one_answered_turn_is_in_the_answered_subset() -> None:
    # kenji 1 (mutant M06): "at least one answered turn", never "every turn answered".
    built = [
        turn(1, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered"),
        turn(2, session_n=1, ms=1.0, reason="safety"),
        turn(3, session_n=2, ms=1.0, reason="safety"),
    ]
    costs = canned(result(1, "0.010", turns=2), result(2, "0"))

    answered = build(rows_of(built), costs).conversations.answered_sessions

    assert answered is not None
    assert (answered.sessions, answered.total.max_usd) == (1, Decimal("0.010"))


def test_llm_labels_without_a_check_print_only_in_a_codes_shape() -> None:
    # zara 3: `llm_calls`' operation and alias have no CHECK (0002); a sentence, a `|` or a newline
    # there is grouped and printed as `unknown`.
    planted = Planted(
        llm_calls=(
            llm(trace_id(1), "0.01", alias="x | y\nsome text"),
            llm(trace_id(1), "0.02", operation="Free Text", alias="large"),
        )
    )

    lines = build(rows_of(four_sessions()[:1], planted)).by_operation

    assert [(line.operation, line.alias, line.usd) for line in lines] == [
        ("rag-answer", "unknown", Decimal("0.01")),
        ("unknown", "large", Decimal("0.02")),
    ]


def test_zero_dollar_requests_are_summed_from_h1() -> None:
    costs = canned(
        result(1, "0", confirms=2, refusals=1, cache_hits=1, turns=1),
        result(2, "0.01", cache_hits=2),
    )

    conversations = build(rows_of(four_sessions()[:2]), costs).conversations

    assert (conversations.confirms, conversations.refusals, conversations.cache_hits) == (2, 1, 3)


def test_business_totals_bounds_and_lower_bound_flags() -> None:
    planted = Planted(
        llm_calls=(llm(trace_id(1), "0.010"), llm(trace_id(2), "0.005", complete=False)),
        embedding_calls=(
            emb(trace_id(1), "0.000001"),
            emb(trace_id(2), "0", reported=None, estimate=1000, price="0.06"),
            emb(trace_id(2), "0", reported=None, estimate=1000, price=None, complete=False),
        ),
    )

    totals = build(rows_of(four_sessions()[:2], planted)).totals

    assert (totals.llm_usd, totals.embedding_usd, totals.total_usd) == (
        Decimal("0.015"),
        Decimal("0.000001"),
        Decimal("0.015001"),
    )
    # Cost-incomplete: the LLM row and both unreported embedding rows (no response after an attempt
    # that timed out: maybe billed, so the writer stores them incomplete whatever their price).
    assert (totals.rows, totals.cost_incomplete, totals.lower_bound) == (5, 3, True)
    # 1 attempt x 1000 tokens x $0.06 per million = $0.00006 (evalrun's formula); the unpriced row
    # has no bound and is counted.
    assert totals.bound.upper_bound_usd == Decimal("0.00006")
    assert (totals.bound.maybe_billed_rows, totals.bound.unpriced_rows) == (2, 1)


def test_an_incomplete_trace_alone_makes_the_total_a_lower_bound() -> None:
    rows = rows_of([turn(1, session_n=1, ms=1.0, lost_records=1)])

    totals = build(rows).totals

    assert (totals.cost_incomplete, totals.incomplete_traces, totals.lower_bound) == (0, 1, True)


def test_cost_by_operation_and_alias() -> None:
    planted = Planted(
        llm_calls=(
            llm(trace_id(1), "0.01", operation="rag-answer", alias="large"),
            llm(trace_id(2), "0.02", operation="rag-answer", alias="large", cache_hit=True),
            llm(trace_id(2), "0.001", operation="route-intent", alias="small", complete=False),
            llm(None, "0", operation=None, alias="small"),
        ),
        embedding_calls=(
            emb(trace_id(1), "0.0001", operation="kb-search"),
            emb(trace_id(2), "0", operation="kb-search", reported=None, model=None),
        ),
    )

    lines = build(rows_of(four_sessions()[:2], planted)).by_operation

    summary = [
        (line.source, line.operation, line.alias, line.calls, line.usd, line.cost_incomplete)
        for line in lines
    ]
    assert summary == [
        ("llm", "none", "small", 1, Decimal("0"), 0),
        ("llm", "rag-answer", "large", 2, Decimal("0.03"), 0),
        ("llm", "route-intent", "small", 1, Decimal("0.001"), 1),
        ("embedding", "kb-search", "unknown", 1, Decimal("0"), 1),
        ("embedding", "kb-search", "voyage-4", 1, Decimal("0.0001"), 0),
    ]
    assert [line.cache_hits for line in lines] == [0, 1, 0, 0, 0]
    assert lines[3].bound.maybe_billed_rows == 1


def test_the_kb_line_and_rows_outside_sessions() -> None:
    header_route = Built(trace_id(9), (root(9, ms=1.0, route="/v1/agent"),))
    planted = Planted(
        llm_calls=(llm(trace_id(9), "0.004"),),
        embedding_calls=(
            emb(None, "0.0005", operation="kb-ingest"),
            emb(None, "0.0002", operation="kb-reindex", complete=False),
            emb(trace_id(1), "0.0001"),
        ),
    )

    section = build(rows_of([*four_sessions()[:1], header_route], planted))

    kb = section.kb
    assert (kb.calls, kb.usd, kb.cost_incomplete) == (2, Decimal("0.0007"), 1)
    assert "header seam, unverified business" in kb.label
    assert (section.rows_outside_sessions, section.rows_without_window_trace) == (1, 0)


def test_rag_answer_by_the_turns_intent_and_how_many_reached_the_model() -> None:
    built = [
        turn(1, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered",
             model_called=True, intent="question"),
        turn(2, session_n=1, ms=1.0, kind="answer", reason=None, outcome="dont_know",
             model_called=False, intent="question"),
        turn(3, session_n=2, ms=1.0, kind="answer", reason=None, outcome="answered",
             model_called=True),
        turn(4, session_n=2, ms=1.0),
    ]  # fmt: skip
    planted = Planted(
        llm_calls=(
            llm(trace_id(1), "0.01"),
            llm(trace_id(3), "0.02", complete=False),
            llm(trace_id(4), "0.5", operation="agent-step"),
        )
    )

    section = build(rows_of(built, planted))

    lines = [(i.intent, i.turns, i.calls, i.usd, i.cost_incomplete) for i in section.rag_by_intent]
    assert lines == [("none", 1, 1, Decimal("0.02"), 1), ("question", 2, 1, Decimal("0.01"), 0)]
    assert (section.rag_reached_model.k, section.rag_reached_model.n) == (2, 3)


def test_the_router_fallback_rate_cost_and_double_query_embedding() -> None:
    built = [
        turn(1, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered",
             decided_by="classifier"),
        turn(2, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered",
             decided_by="llm"),
        turn(3, session_n=2, ms=1.0, reason="router_failed", decided_by="fail_closed"),
        turn(4, session_n=2, ms=1.0, reason="safety", decided_by="safety_floor"),
        turn(5, session_n=3, ms=1.0),  # router off: not routed
    ]  # fmt: skip
    planted = Planted(
        llm_calls=(
            llm(trace_id(2), "0.001", operation="route-intent", alias="small"),
            llm(trace_id(3), "0.0005", operation="route-intent", alias="small", complete=False),
        ),
        embedding_calls=(
            emb(trace_id(1), "0.00001", operation="agent-route"),
            emb(trace_id(1), "0.00001", operation="kb-search"),
            emb(trace_id(2), "0.00002", operation="agent-route"),
            emb(trace_id(3), "0.00001", operation="agent-route"),
        ),
    )

    router = build(rows_of(built, planted)).router

    assert router.routed_turns == 4
    assert (router.fallback.k, router.fallback.n) == (2, 4)  # llm and fail_closed
    assert (router.route_intent_calls, router.route_intent_usd) == (2, Decimal("0.0015"))
    assert (router.agent_route_calls, router.agent_route_usd) == (3, Decimal("0.00004"))
    # Routed answer turns: 1 and 2; only 1 embedded for the router and again for the search.
    assert (router.double_embedded.k, router.double_embedded.n) == (1, 2)
    assert router.double_embedding_usd == Decimal("0.00001")


def test_a_share_of_nothing_has_no_interval() -> None:
    assert share(0, 0).model_dump() == {"k": 0, "n": 0, "low": None, "high": None}
    assert share(3, 3).high == 1.0


@pytest.mark.parametrize(
    "results",
    [
        (result(1, "0"),),  # a session missing
        (result(1, "0"), result(2, "0"), result(2, "0"), result(3, "0"), result(4, "0")),
        (result(1, "0"), result(2, "0"), result(3, "0"), result(9, "0")),  # a stranger
    ],
    ids=["missing", "twice", "stranger"],
)
def test_h1s_results_must_be_one_per_session(results: tuple[ConversationCost, ...]) -> None:
    with pytest.raises(ReportInputError, match="not one result per session"):
        build(rows_of(four_sessions()), canned(*results))


# ── Maybe billed (noah F1, PR 2's review) and windows past span retention (noah F3) ─────────────


@pytest.mark.parametrize(
    ("row", "maybe_billed", "billable"),
    [
        (emb(trace_id(1), "0.0001"), False, 0),  # one attempt, reported: all in cost_usd
        (emb(trace_id(1), "0.0001", attempts=3, retries=2), True, 2),  # 2 retried attempts
        (emb(trace_id(1), "0", reported=None, attempts=2), True, 2),  # timed out, no response
        (emb(trace_id(1), "0", reported=None, outcome="cancelled"), True, 1),
        (emb(trace_id(1), "0", reported=None, outcome="transient_exhausted", attempts=3), True, 3),
        (emb(trace_id(1), "0", reported=None, outcome="auth_failed"), False, 1),  # refused
        (emb(trace_id(1), "0", reported=None, outcome="invalid_request", attempts=0), False, 0),
        (emb(trace_id(1), "0", reported=None, outcome="internal_error", attempts=0), False, 0),
        (
            emb(trace_id(1), "0", reported=None, outcome="auth_failed", attempts=2, retries=1),
            True,
            2,
        ),
    ],
)
def test_which_rows_may_have_been_billed_and_for_how_many_attempts(
    row: EmbeddingCallRow, maybe_billed: bool, billable: int
) -> None:
    assert (row.maybe_billed, row.billable_attempts) == (maybe_billed, billable)
    # The fixture stores what PR 2's writer stores: a maybe-billed row is never complete.
    assert row.cost_complete is not maybe_billed


def test_the_upper_bound_counts_billable_attempts_at_the_token_bound() -> None:
    retried = emb(trace_id(1), "0.00006", reported=1000, estimate=1200, attempts=3, retries=2)
    unanswered = emb(trace_id(1), "0", reported=None, estimate=500, attempts=2)
    refused = emb(trace_id(1), "0", reported=None, estimate=500, outcome="auth_failed")
    unpriced = emb(trace_id(1), "0", reported=None, estimate=500, price=None)

    # retried: 2 retries x 1200 tokens x $0.06 / 1,000,000 = $0.000144 beside its $0.00006;
    # unanswered: 2 attempts x 500 = 1000 tokens, $0.00006; refused: not billed, no bound.
    assert row_bound(retried) == Decimal("0.000144") == embedding_usd(2400, Decimal("0.06"))
    assert row_bound(unanswered) == Decimal("0.00006")
    assert row_bound(refused) == 0
    assert row_bound(unpriced) is None

    totals = build(
        rows_of(
            four_sessions()[:1], Planted(embedding_calls=(retried, unanswered, refused, unpriced))
        )
    ).totals

    assert totals.embedding_usd == Decimal("0.00006")  # stored costs only
    assert totals.bound.upper_bound_usd == Decimal("0.000204")
    assert (totals.bound.maybe_billed_rows, totals.bound.unpriced_rows) == (3, 1)
    assert totals.cost_incomplete == 3  # the refused row is complete at $0


def test_business_lines_take_cost_rows_by_their_own_creation_time() -> None:
    after = WINDOW.until + timedelta(seconds=1)
    planted = Planted(
        llm_calls=(
            # A turn whose root started in the window and whose call row was written after its
            # end: in cost per conversation (its trace is the window's), not in the window's total.
            llm(trace_id(1), "0.5", created_at=after),
            # Created in the window, its trace expired (or started before the window).
            llm(trace_id(77), "0.01"),
        ),
        embedding_calls=(emb(trace_id(78), "0.0001"), emb(trace_id(1), "0.0002")),
    )
    rows = rows_of(four_sessions()[:1], planted)

    section = build(rows)

    assert (section.totals.llm_usd, section.totals.embedding_usd) == (
        Decimal("0.01"),
        Decimal("0.0003"),
    )
    assert section.totals.rows == 3
    assert (section.rows_without_window_trace, section.rows_outside_sessions) == (2, 0)
    # Cost per conversation is given every row of the window's traces, whenever created.
    seen: list[int] = []

    def counting(
        requests: Sequence[SessionRequest],
        llm_calls: Sequence[LlmCallRow],
        embedding_calls: Sequence[EmbeddingCallRow],
    ) -> tuple[ConversationCost, ...]:
        seen.append(len(llm_calls) + len(embedding_calls))
        return (result(1, "0.5", "0.0002"),)

    build(rows, counting)
    assert seen == [4]


def test_a_stored_drop_alone_makes_every_total_a_lower_bound() -> None:
    rows = rows_of(four_sessions(), Planted(drops=(drop("write_timeout", 3),)))

    section = build(rows, canned(*(result(n, "0") for n in (1, 2, 3, 4))))

    totals = section.totals
    assert (totals.cost_incomplete, totals.incomplete_traces) == (0, 0)
    assert (totals.drops_overlapping, totals.lower_bound) == (1, True)
    assert section.conversations.drops_overlapping == 1
