"""The ops report (M9 PR 4, `opsreport.report`; D5-D8, D20 (a), O9, O10, O15, zara Z12): unit, on
fixture rows. Determinism, one business, no ids in the files, the labels, the route-shaped call,
the CLI-shaped call with stand-ins that raise as the stubs did, and with H2 itself (written
2026-12-08).
"""

import json
import typing
from collections.abc import Sequence
from dataclasses import fields, replace
from decimal import Decimal
from fractions import Fraction

import pytest

from tests.opsreport.fixtures import (
    BUSINESS,
    OTHER_BUSINESS,
    WINDOW,
    Built,
    Planted,
    audit,
    confirm,
    confirmed,
    drop,
    emb,
    llm,
    pending_costs,
    pending_interval,
    rows_of,
    session,
    span_id,
    trace_id,
    turn,
)
from vectapilot_api.opsreport.conversation import ConversationCost, SessionRequest
from vectapilot_api.opsreport.cost import CostsFn
from vectapilot_api.opsreport.interval import LatencyInterval, session_latency_interval
from vectapilot_api.opsreport.latency import IntervalFn
from vectapilot_api.opsreport.report import (
    API_ONLY_LABEL,
    AT_LEAST_TEXT,
    DROPS_LABEL,
    INTERVAL_LABEL,
    KIND_SOURCE_LABELS,
    NO_TARGET_LABEL,
    SERVER_SIDE_LABEL,
    SYNTHETIC_LABEL,
    WINDOW_LABEL,
    OpsReport,
    ReportContext,
    build_report,
    render_json,
    render_markdown,
)
from vectapilot_api.opsreport.rows import EmbeddingCallRow, LlmCallRow, ReportRows
from vectapilot_api.opsreport.traffic import KindSource, ReportInputError

CONTEXT = ReportContext(
    report_commit="abc1234",
    uncommitted_changes=False,
    configuration={"rag_retrieval_mode": "vector", "rag_min_score": "0.3"},
)


def requests() -> list[Built]:
    built = [
        turn(1, session_n=1, ms=120.0, kind="answer", reason=None, outcome="answered",
             model_called=True, decided_by="classifier", intent="question", routing="on"),
        turn(2, session_n=1, ms=80.0, kind="answer", reason=None, outcome="dont_know",
             abstain="below_threshold", model_called=False),
        turn(3, session_n=2, ms=40.0, reason="safety"),
        turn(4, session_n=2, ms=45.0, reason="turn_timeout", with_row=False),
        turn(5, session_n=3, ms=10.0, http_status=429),
        confirm(6, session_n=1, ms=30.0),
    ]  # fmt: skip
    return built


def planted() -> Planted:
    return Planted(
        llm_calls=(llm(trace_id(1), "0.012"), llm(trace_id(2), "0", cache_hit=True)),
        embedding_calls=(
            emb(trace_id(1), "0.0000012"),
            emb(None, "0.0003", operation="kb-ingest"),
            emb(trace_id(2), "0", reported=None, estimate=1000),
        ),
        audits=(audit(trace_id(6)),),
        confirmed=(confirmed(trace_id(6)),),
    )


def fixture_rows() -> ReportRows:
    return rows_of(requests(), planted())


def canned_costs(
    requests: Sequence[SessionRequest],
    llm_calls: Sequence[LlmCallRow],
    embedding_calls: Sequence[EmbeddingCallRow],
) -> tuple[ConversationCost, ...]:
    """Made-up per-session results (never computed from the rows: that is H1's job)."""
    zero = Decimal(0)
    return (
        ConversationCost(session(1), 2, 1, Decimal("0.012"), Decimal("0.0000012"), 4, 0, 0, 1,
                         0, 1, Decimal("0.00006"), 0),
        ConversationCost(session(2), 2, 0, zero, zero, 0, 0, 0, 0, 0, 0, zero, 0),
    )  # fmt: skip


def flat_interval(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
    """A made-up interval for every cell (never computed: that is H2's job)."""
    turns = sum(len(s) for s in sessions)
    return LatencyInterval(
        p95_ms=50.0,
        low_ms=40.0,
        high_ms=60.0,
        sessions=len(sessions),
        turns=turns,
        resamples=10,
        seed=1,
        confidence=Fraction(95, 100),
    )


def full(costs: CostsFn = canned_costs) -> OpsReport:
    return build_report(
        fixture_rows(),
        business_id=BUSINESS,
        window=WINDOW,
        context=CONTEXT,
        interval=flat_interval,
        costs=costs,
    )


def test_the_same_rows_give_the_same_bytes() -> None:
    first, second = full(), full()

    assert render_json(first) == render_json(second)
    assert render_markdown(first) == render_markdown(second)


def test_the_rows_order_does_not_change_a_byte() -> None:
    # diego 7: the statements have no ORDER BY and the two arms change the order rows come in.
    extra = replace(
        planted(),
        audits=(*planted().audits, audit(trace_id(99))),
        confirmed=(*planted().confirmed, confirmed(trace_id(99))),
        drops=(drop(), drop("write_failed", 2)),
    )
    rows = rows_of(requests(), extra)
    tables = {f.name: getattr(rows, f.name) for f in fields(rows)}
    assert all(len(table) >= 2 for table in tables.values())  # so reversing moves every table
    reversed_rows = replace(rows, **{name: tuple(reversed(t)) for name, t in tables.items()})

    def report(given: ReportRows) -> OpsReport:
        return build_report(
            given,
            business_id=BUSINESS,
            window=WINDOW,
            context=CONTEXT,
            interval=flat_interval,
            costs=canned_costs,
        )

    first, second = report(rows), report(reversed_rows)
    assert render_json(first) == render_json(second)
    assert render_markdown(first) == render_markdown(second)


def test_the_llm_only_line_prints_llm_only() -> None:
    # kenji 3 (mutant M16): the line §6's cost per conversation is compared with.
    lines = render_markdown(full()).splitlines()

    assert "| All sessions: LLM only | mean $0.006, median $0.006, max $0.012 |" in lines
    assert (
        "| All sessions: total (LLM + embedding) |"
        " mean $0.0060006, median $0.0060006, max $0.0120012 |"
    ) in lines


def test_labels_from_columns_without_a_check_never_reach_a_file() -> None:
    # zara 3: `llm_calls`' alias, catalog version and model have no shape CHECK (0002).
    planted_text = "x | y\nsome text"
    rows = rows_of(
        requests(),
        Planted(
            llm_calls=(
                llm(trace_id(1), "0.01", alias=planted_text, model=planted_text),
                replace(llm(trace_id(2), "0"), catalog_version=planted_text),
            )
        ),
    )

    report = build_report(
        rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT, costs=canned_costs
    )
    files = render_json(report) + render_markdown(report)

    assert "some text" not in files and "x | y" not in files
    assert report.header.observed["catalog_versions"] == ("catalog-1", "unknown")
    assert report.header.observed["models_answered"] == ("model-large", "unknown")


def test_no_id_reaches_either_file() -> None:
    report = full()
    files = render_json(report) + render_markdown(report)
    planted_ids = [
        *(trace_id(n) for n in range(1, 7)),
        *(span_id(n * 100 + k) for n in range(1, 7) for k in range(3)),
        *(str(session(n)) for n in range(1, 4)),
        *(session(n).hex for n in range(1, 4)),
    ]

    assert [found for found in planted_ids if found in files] == []


def test_the_header_carries_every_label_and_what_the_rows_observed() -> None:
    report = full()
    header = report.header
    markdown = render_markdown(report)

    for label in (
        SYNTHETIC_LABEL,
        SERVER_SIDE_LABEL,
        API_ONLY_LABEL,
        DROPS_LABEL,
        WINDOW_LABEL,
        NO_TARGET_LABEL,
        INTERVAL_LABEL,
    ):
        assert label in header.labels
        assert label in markdown
    assert "handed to the" in SERVER_SIDE_LABEL  # PR 1's review (noah 4c)
    assert header.observed["catalog_versions"] == ("catalog-1",)
    assert header.observed["models_answered"] == ("model-large", "voyage-4")
    assert header.observed["routing"] == ("on",)
    assert header.bootstrap == {"seed": "20261201", "resamples": "2000", "confidence": "19/20"}
    assert (header.report_commit, header.configuration["rag_min_score"]) == ("abc1234", "0.3")


def test_the_traffic_counts() -> None:
    traffic = full().traffic

    # Turn 5 is a 429: counted beside, never a turn served.
    assert (traffic.turns, traffic.sessions, traffic.confirms) == (4, 2, 1)
    assert (traffic.rate_limited_turns, traffic.rate_limited_confirms) == (1, 0)
    assert traffic.turns_by_kind == {"answer": 2, "handoff": 2}
    assert traffic.handoffs_by_reason == {"safety": 1, "turn_timeout": 1}
    assert traffic.timeouts == 1
    # Turn 4 has no row: 1 of 4 (the 429 is not expected to have one).
    assert (traffic.turns_without_row.k, traffic.turns_without_row.n) == (1, 4)
    assert (traffic.confirms_without_audit.k, traffic.confirms_without_audit.n) == (0, 1)
    assert traffic.tool_calls[0].key == ("confirm", "executed")


def test_cost_is_reported_beside_its_bounds() -> None:
    cost = full().cost

    assert cost is not None
    assert cost.conversations.status == "computed"
    assert cost.totals.total_usd == Decimal("0.0123012")
    assert cost.kb.usd == Decimal("0.0003")
    assert cost.totals.bound.upper_bound_usd == Decimal("0.00006")


def test_decimals_are_strings_in_the_json() -> None:
    data = json.loads(render_json(full()))

    assert data["cost"]["totals"]["total_usd"] == "0.0123012"
    assert data["cost"]["conversations"]["target_usd"] == "0.02"


def test_the_route_shaped_call_has_no_interval_and_no_cost() -> None:
    report = build_report(fixture_rows(), business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    assert report.cost is None
    assert report.header.bootstrap is None
    # zara 4: no model and no catalog version without cost (D20 (a) lists neither for an admin).
    assert not {"catalog_versions", "models_answered"} & set(report.header.observed)
    assert INTERVAL_LABEL not in report.header.labels
    assert {cell.interval.status for cell in report.latency.cells} == {"not_requested"}
    markdown = render_markdown(report)
    assert "Cost per" not in markdown and "$" not in markdown
    assert "catalog" not in markdown and "model-large" not in markdown


def test_while_h1_and_h2_are_stubs_the_report_says_pending() -> None:
    # Stand-ins that raise as the stubs did (H2 is written since 2026-12-08; H1 is still a stub).
    twenty = [turn(100 + i, session_n=100 + i, ms=float(i)) for i in range(20)]
    report = build_report(
        rows_of([*requests(), *twenty], planted()),
        business_id=BUSINESS,
        window=WINDOW,
        context=CONTEXT,
        interval=pending_interval,
        costs=pending_costs,
    )
    markdown = render_markdown(report)

    assert report.cost is not None and report.cost.conversations.status == "pending_h1"
    assert "pending H1" in markdown and "pending H2" in markdown


def test_the_markdown_shows_each_number_with_its_n() -> None:
    markdown = render_markdown(full())

    assert "| all: all | 4 turns, 2 sessions |" in markdown
    assert "none (n < 20)" in markdown
    assert "none (n < 20) | 0 |" in markdown  # a cell of 4 turns: neither a p95 nor an interval
    assert "1 of 2 (95 % Wilson" in markdown  # under the target: session 2 is $0, session 1 not
    assert "4 turns, 2 sessions" in markdown


def test_every_kind_source_is_labelled_in_the_order_it_is_tried() -> None:
    # PR 3's `turn` span between the row and `agent_turn` (shesha 2026-12-07): the markdown names
    # each source a `kind_source` count can carry, in `traffic._turn`'s order.
    markdown = render_markdown(full())

    assert tuple(KIND_SOURCE_LABELS) == typing.get_args(KindSource)
    assert tuple(KIND_SOURCE_LABELS) == ("row", "turn", "agent_turn", "none")
    labels = "; ".join(f"`{source}` {label}" for source, label in KIND_SOURCE_LABELS.items())
    assert (
        f"| Where each turn's kind came from (first found: {labels}) | agent_turn 1, row 3 |"
        in markdown
    )
    assert (
        "| Timed-out turns (`turn_timeout`, or a `turn` span the bound ended: `timeout`, no"
        " `error_type`) | 1 |"
    ) in markdown


def test_rows_of_another_business_stop_the_report() -> None:
    mixed = rows_of([*requests(), turn(9, session_n=9, ms=1.0, business=OTHER_BUSINESS)])

    with pytest.raises(ReportInputError):
        build_report(mixed, business_id=BUSINESS, window=WINDOW, context=CONTEXT)


def test_a_report_of_nothing_renders() -> None:
    report = build_report(
        rows_of([]),
        business_id=BUSINESS,
        window=WINDOW,
        context=ReportContext(),
        costs=canned_costs,
    )
    markdown = render_markdown(report)

    assert report.cost is not None and report.cost.conversations.status == "no_sessions"
    assert "Report code: unknown" in markdown
    assert "Observed in the rows: catalog_versions none; models_answered none" in markdown


def test_a_computed_interval_is_shown_beside_a_cells_p95() -> None:
    twenty = [turn(100 + i, session_n=100 + i, ms=float(i + 1)) for i in range(20)]
    report = build_report(
        rows_of(twenty),
        business_id=BUSINESS,
        window=WINDOW,
        context=CONTEXT,
        interval=flat_interval,
    )

    assert "| all: all | 20 turns, 20 sessions |" in render_markdown(report)
    assert "40.0 ms to 60.0 ms" in render_markdown(report)


def test_with_h2_itself_each_cell_of_20_turns_shows_its_interval_and_its_caveat() -> None:
    # Synthetic test values: twenty turns of 1..20 ms in twenty sessions, then twenty turns of one
    # session. H2's own result decides the text; this pins the wiring, not a number.
    spread = [turn(100 + i, session_n=100 + i, ms=float(i + 1)) for i in range(20)]
    one_session = [turn(200 + i, session_n=200, ms=float(i + 1)) for i in range(20)]

    def report(built: list[Built]) -> OpsReport:
        return build_report(
            rows_of(built),
            business_id=BUSINESS,
            window=WINDOW,
            context=CONTEXT,
            interval=session_latency_interval,
        )

    computed, degenerate = report(spread), report(one_session)
    cell, alone = computed.latency.cells[0], degenerate.latency.cells[0]
    markdown = render_markdown(computed)

    assert (cell.dimension, cell.turns, cell.sessions) == ("all", 20, 20)
    assert cell.interval.status == "computed"
    assert cell.interval.low_ms is not None and cell.interval.high_ms is not None
    assert cell.interval.low_ms < cell.interval.high_ms
    assert f"{cell.interval.low_ms:.1f} ms to {cell.interval.high_ms:.1f} ms" in markdown
    assert "pending H2" not in markdown
    assert "undercovers at small n" in markdown and INTERVAL_LABEL in computed.header.labels
    assert "n is the cell's sessions, not its turns" in markdown  # kenji 1: the bootstrap's n
    assert "Bootstrap: seed 20261201, resamples 2000, confidence 19/20." in markdown
    # One session: every resample is that session again, so the report says degenerate.
    assert (alone.turns, alone.sessions, alone.interval.status) == (20, 1, "degenerate")
    assert "degenerate (zero width)" in render_markdown(degenerate)


def test_a_censored_cells_interval_says_at_least_as_its_p95_does() -> None:
    # kenji 2 (2026-12-08): more than 5 % of a cell timed out, so its resampled p95s are lower
    # bounds too. Synthetic test values: 20 turns, 2 of them timed out (2 * 20 > 20), then 1 (not
    # more than 5 %: no marker).
    def cells(timed_out: int, sessions: int) -> list[Built]:
        return [
            turn(
                300 + i,
                session_n=300 + (i % sessions),
                ms=float(i + 1),
                reason="turn_timeout" if i < timed_out else "guard_error",
                with_row=i >= timed_out,
            )
            for i in range(20)
        ]

    def markdown(built: list[Built], interval: IntervalFn) -> str:
        report = build_report(
            rows_of(built), business_id=BUSINESS, window=WINDOW, context=CONTEXT, interval=interval
        )
        return render_markdown(report)

    censored = markdown(cells(2, 20), flat_interval)
    assert "40.0 ms to 60.0 ms (at least: > 5 % timed out) | 2 |" in censored
    alone = markdown(cells(2, 1), session_latency_interval)  # one session: degenerate
    assert "degenerate (zero width) (at least: > 5 % timed out) | 2 |" in alone
    assert AT_LEAST_TEXT not in markdown(cells(1, 20), flat_interval)


def test_stored_drops_are_counted_by_reason_with_their_units() -> None:
    rows = rows_of(
        requests(), Planted(drops=(drop("queue_full", 2), drop("records_dropped", 5), drop()))
    )

    report = build_report(rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    # Two queue_full rows (2 + 1 requests) and one of 5 records: summed per reason.
    assert report.traffic.drops == {"queue_full": 3, "records_dropped": 5}
    assert "queue_full 3 requests, records_dropped 5 records" in render_markdown(report)


def test_untraced_app_errors_are_counted_as_requests() -> None:
    # M10 PR 12 (D28 (a)): one row per class name; the report sums them under `app_error`, in
    # requests (`rows.DROP_UNITS`), never by class name or message.
    rows = rows_of(requests(), Planted(drops=(drop("app_error", 2), drop("app_error"))))

    report = build_report(rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    assert report.traffic.drops == {"app_error": 3}
    assert "app_error 3 requests" in render_markdown(report)


def test_an_unknown_drop_reason_is_counted_without_a_unit() -> None:
    rows = rows_of(requests(), Planted(drops=(drop("disk_full"),)))

    report = build_report(rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    assert "disk_full 1 unknown units" in render_markdown(report)


def test_stored_turn_rows_without_a_trace_are_k_of_m() -> None:
    extra = turn(40, session_n=9, ms=1.0).row
    assert extra is not None
    rows = rows_of(requests(), Planted(turns=(extra,)))

    report = build_report(rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    # Turns 1-3 have rows and traces; turn 40's row has no stored trace: 1 of 4.
    assert (report.traffic.rows_without_trace, report.traffic.turn_rows) == (1, 4)
    assert (
        "| `widget_turns` rows naming none of the window's traces (in flight at its start,"
        " expired or dropped), of those read (created in the window or of its traces) | 1 of 4 |"
    ) in render_markdown(report)
