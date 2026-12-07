"""Stored traces to turns served (M9 PR 4, `opsreport.traffic`): unit, on fixture rows."""

from dataclasses import replace

import pytest
from fastapi.routing import APIRoute

from tests.opsreport.fixtures import (
    BUSINESS,
    OTHER_BUSINESS,
    Built,
    Planted,
    audit,
    child,
    confirm,
    confirmed,
    drop,
    emb,
    llm,
    root,
    rows_of,
    session,
    trace_id,
    turn,
)
from vectapilot_api.opsreport.rows import (
    WIDGET_CONFIRM_ROUTE,
    WIDGET_MESSAGES_ROUTE,
    ReportRows,
    TurnRow,
)
from vectapilot_api.opsreport.traffic import ReportInputError, collect_traffic
from vectapilot_api.widget.confirm import router as confirm_router
from vectapilot_api.widget.messages import router as messages_router


def test_the_route_templates_are_the_widget_routers_own() -> None:
    # The root's `route` attribute is the matched route's template (`guards.redact.route_template`).
    messages = {route.path for route in messages_router.routes if isinstance(route, APIRoute)}
    confirms = {route.path for route in confirm_router.routes if isinstance(route, APIRoute)}

    assert WIDGET_MESSAGES_ROUTE in messages
    assert WIDGET_CONFIRM_ROUTE in confirms


def test_a_turn_takes_its_kind_from_its_row_first() -> None:
    # The row says hand-off (guard_error); the agent_turn span says answer: the row wins.
    built = turn(1, session_n=1, ms=120.0, kind="handoff", reason="guard_error")
    spans = (built.spans[0], child(1, 1, "agent_turn", {"kind": "answer"}))
    traffic = collect_traffic(rows_of([Built(built.trace, spans, built.row)]), BUSINESS)

    (only,) = traffic.turns
    assert (only.kind, only.reason, only.kind_from) == ("handoff", "guard_error", "row")
    assert (only.latency_ms, only.session_id, only.has_row) == (120.0, session(1), True)


def test_without_a_row_the_agent_turn_decides_and_the_cells_say_unknown() -> None:
    built = turn(1, session_n=1, ms=50.0, kind="reply", reason=None, with_row=False)

    (only,) = collect_traffic(rows_of([built]), BUSINESS).turns

    assert (only.kind, only.kind_from, only.has_row) == ("reply", "agent_turn", False)
    assert (only.channel, only.ui_language) == ("unknown", "unknown")


def test_without_a_row_or_an_agent_turn_the_kind_is_unknown() -> None:
    built = turn(1, session_n=1, ms=50.0, with_row=False, with_agent=False)

    (only,) = collect_traffic(rows_of([built]), BUSINESS).turns

    assert (only.kind, only.kind_from, only.reason) == ("unknown", "none", None)


def test_an_answer_turn_reads_its_rag_answer_span() -> None:
    built = turn(
        1,
        session_n=1,
        ms=900.0,
        kind="answer",
        reason=None,
        outcome="dont_know",
        abstain="below_threshold",
        model_called=False,
        decided_by="classifier",
        intent="question",
        routing="on",
    )

    (only,) = collect_traffic(rows_of([built]), BUSINESS).turns

    assert (only.answer_outcome, only.abstain_reason, only.model_called) == (
        "dont_know",
        "below_threshold",
        False,
    )
    assert (only.decided_by, only.intent, only.routing) == ("classifier", "question", "on")
    assert not only.answered


def test_an_answer_without_a_rag_answer_span_takes_the_rows_outcome() -> None:
    built = turn(1, session_n=1, ms=900.0, kind="answer", reason=None, outcome="answered")
    spans = tuple(span for span in built.spans if span.name != "rag_answer")

    (only,) = collect_traffic(rows_of([Built(built.trace, spans, built.row)]), BUSINESS).turns

    assert (only.answer_outcome, only.abstain_reason, only.model_called) == ("answered", None, None)
    assert only.answered


def test_values_outside_the_code_shape_are_never_kept() -> None:
    spans = (
        root(1, ms=10.0, session_n=1),
        child(1, 1, "agent_turn", {"kind": "reply", "reason": "Chest Pain!", "intent": 7}),
    )

    (only,) = collect_traffic(rows_of([Built(trace_id(1), spans)]), BUSINESS).turns

    assert (only.reason, only.intent) == ("unknown", "unknown")


def test_completeness_and_drops_come_from_the_root() -> None:
    complete = turn(1, session_n=1, ms=10.0)
    lossy = turn(2, session_n=1, ms=10.0, lost_records=2)
    spans_lost = Built(trace_id(3), (root(3, ms=5.0, route="/v1/agent", lost_spans=1),))

    traffic = collect_traffic(rows_of([complete, lossy, spans_lost]), BUSINESS)

    assert (traffic.traces, traffic.complete_traces) == (3, 1)
    assert (traffic.spans_dropped, traffic.records_dropped) == (1, 2)
    assert [t.complete for t in traffic.turns] == [True, False]


def test_a_trace_without_exactly_one_root_is_malformed_and_left_out() -> None:
    no_root = Built(trace_id(1), (child(1, 1, "agent_turn", {"kind": "reply"}),))
    two_roots = Built(trace_id(2), (root(2, ms=1.0, session_n=1), root(2, ms=2.0, session_n=1)))

    traffic = collect_traffic(rows_of([no_root, two_roots, turn(3, session_n=1, ms=1.0)]), BUSINESS)

    assert (traffic.malformed_traces, len(traffic.turns), traffic.traces) == (2, 1, 3)


def test_other_routes_are_counted_by_template_only() -> None:
    requests = [
        Built(trace_id(1), (root(1, ms=1.0, route="/v1/agent"),)),
        Built(trace_id(2), (root(2, ms=1.0, route="/v1/agent"),)),
        Built(trace_id(3), (root(3, ms=1.0, route="unmatched"),)),
    ]
    no_route = Built(trace_id(4), (replace(root(4, ms=1.0), attrs={}),))

    traffic = collect_traffic(rows_of([*requests, no_route]), BUSINESS)

    assert traffic.other_routes == {"/v1/agent": 2, "unknown": 1, "unmatched": 1}
    assert traffic.turns == ()


def test_confirm_requests_reconcile_against_audit_rows_and_confirmed_actions() -> None:
    audited = confirm(1, session_n=1, ms=30.0)
    unaudited = confirm(2, session_n=1, ms=40.0, outcome=None)
    planted = Planted(audits=(audit(trace_id(1)),), confirmed=(confirmed(trace_id(1)),))

    traffic = collect_traffic(rows_of([audited, unaudited], planted), BUSINESS)

    first, second = traffic.confirms
    assert (first.outcome, first.audited, first.action_confirmed) == ("executed", True, True)
    assert (second.outcome, second.audited, second.action_confirmed) == ("unknown", False, False)
    assert traffic.turns == ()


def test_tool_calls_agent_turns_and_router_timeouts_are_counted() -> None:
    proposal = Built(
        trace_id(1),
        (
            root(1, ms=10.0, session_n=1),
            child(1, 1, "tool_call", {"phase": "propose", "outcome": "proposed"}),
            child(1, 2, "tool_call", {"phase": "propose", "outcome": "stored"}),
            child(1, 3, "agent_turn", {"kind": "confirmation_required"}),
        ),
    )
    timed = turn(2, session_n=1, ms=10.0, reason="router_failed", router_timeout=True)

    traffic = collect_traffic(rows_of([proposal, timed]), BUSINESS)

    assert traffic.tool_calls == {("propose", "proposed"): 1, ("propose", "stored"): 1}
    assert traffic.agent_turns == {
        ("confirmation_required", "none"): 1,
        ("handoff", "router_failed"): 1,
    }
    assert traffic.router_timeouts == 1


def test_rows_without_a_stored_trace_are_counted() -> None:
    orphan = TurnRow(
        business_id=BUSINESS,
        session_id=session(9),
        trace_id=trace_id(99),
        kind="reply",
        reason=None,
        answer_outcome=None,
        channel="web",
        ui_language="en",
    )

    traffic = collect_traffic(
        rows_of([turn(1, session_n=1, ms=1.0)], Planted(turns=(orphan,))), BUSINESS
    )

    assert traffic.rows_without_trace == 1


def test_turns_are_ordered_by_session_then_trace() -> None:
    requests = [
        turn(3, session_n=2, ms=1.0),
        turn(1, session_n=2, ms=1.0),
        turn(2, session_n=1, ms=1.0),
    ]

    traffic = collect_traffic(rows_of(requests), BUSINESS)

    assert [t.trace_id for t in traffic.turns] == [trace_id(2), trace_id(1), trace_id(3)]


def test_observed_versions_come_from_the_spans() -> None:
    answer = turn(
        1, session_n=1, ms=1.0, kind="answer", reason=None, outcome="answered", routing="off"
    )

    odd = Built(
        trace_id(2), (root(2, ms=1.0, session_n=1), child(2, 1, "rag_answer", {"min_score": "x"}))
    )
    traffic = collect_traffic(rows_of([answer, odd]), BUSINESS)

    assert traffic.observed == {
        "min_score": ("0.3",),
        "prompt_version": ("agent-step.1",),
        "routing": ("off",),
    }


def lone_turn_row() -> TurnRow:
    """Another business's `widget_turns` row with no span of its own (zara 2)."""
    row = turn(1, session_n=1, ms=1.0, business=OTHER_BUSINESS).row
    assert row is not None
    return row


@pytest.mark.parametrize(
    ("rows", "table"),
    [
        (rows_of([turn(1, session_n=1, ms=1.0, business=OTHER_BUSINESS)]), "trace_spans"),
        (
            rows_of(
                [turn(1, session_n=1, ms=1.0)],
                Planted(llm_calls=(llm(None, "0.1", business=OTHER_BUSINESS),)),
            ),
            "llm_calls",
        ),
        (
            rows_of([], Planted(embedding_calls=(emb(None, "0", business=OTHER_BUSINESS),))),
            "embedding_calls",
        ),
        (rows_of([], Planted(turns=(lone_turn_row(),))), "widget_turns"),
        (rows_of([], Planted(audits=(audit(trace_id(1), business=OTHER_BUSINESS),))), "tool_audit"),
        (
            rows_of([], Planted(confirmed=(confirmed(trace_id(1), business=OTHER_BUSINESS),))),
            "pending_actions",
        ),
        (rows_of([], Planted(drops=(drop(business=OTHER_BUSINESS),))), "trace_drops"),
    ],
    ids=["span", "llm_call", "embedding_call", "turn_row", "audit", "pending_action", "drop"],
)
def test_a_row_of_another_business_stops_the_report(rows: ReportRows, table: str) -> None:
    # Each table's own check catches its row (zara 2): the message names that table.
    with pytest.raises(ReportInputError, match=f"^{table}: a row of another business") as raised:
        collect_traffic(rows, BUSINESS)

    assert OTHER_BUSINESS not in str(raised.value)


def test_spans_are_ordered_by_seq_never_by_their_wall_clock() -> None:
    # Two confirm `tool_call` spans: seq 1 executed, seq 2 failed. `child` runs the wall clock
    # backwards with seq (a record span's start is derived, `approximate`): seq decides.
    built = Built(
        trace_id(1),
        (
            root(1, ms=5.0, route=WIDGET_CONFIRM_ROUTE, session_n=1),
            child(1, 2, "tool_call", {"phase": "confirm", "outcome": "failed"}),
            child(1, 1, "tool_call", {"phase": "confirm", "outcome": "executed"}),
        ),
    )

    (request,) = collect_traffic(rows_of([built]), BUSINESS).confirms

    assert request.outcome == "executed"


def test_an_agent_turn_that_ended_in_an_exception_is_an_error_turn() -> None:
    # PR 2 stores no `kind` for it (`error` is no `KindCode`): its span's status says it.
    built = Built(
        trace_id(1),
        (
            root(1, ms=5.0, session_n=1, http_status=500, status="error"),
            child(1, 1, "agent_turn", {"router_timeout": False}, status="error"),
        ),
    )

    traffic = collect_traffic(rows_of([built]), BUSINESS)

    (served,) = traffic.turns
    assert (served.kind, served.kind_from, served.reason) == ("error", "agent_turn", None)
    assert traffic.agent_turns == {("error", "none"): 1}


def test_an_agent_turn_without_a_kind_that_did_not_fail_is_unknown() -> None:
    built = Built(
        trace_id(1),
        (root(1, ms=5.0, session_n=1), child(1, 1, "agent_turn", {"router_timeout": False})),
    )

    traffic = collect_traffic(rows_of([built]), BUSINESS)

    assert (traffic.turns[0].kind, traffic.turns[0].kind_from) == ("unknown", "none")
    assert traffic.agent_turns == {("unknown", "none"): 1}


def test_every_attribute_the_report_reads_is_listed() -> None:
    # `ATTRS_READ` is compared with 0012's `ATTR_KEYS` (test_pr2_alignment.py): it must be whole.
    import re
    from pathlib import Path

    from vectapilot_api.opsreport import traffic

    source = Path(traffic.__file__).read_text("utf-8")
    read = set(re.findall(r'attrs\.get\("([a-z_]+)"\)', source))
    read |= set(re.findall(r'_count\((?:root|span)\.attrs, "([a-z_]+)"\)', source))
    read |= {"prompt_version", "routing"}  # `_observe` reads these by a loop variable

    assert read == traffic.ATTRS_READ
