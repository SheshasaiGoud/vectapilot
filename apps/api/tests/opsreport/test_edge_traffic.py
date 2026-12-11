"""The ops report reads PR 3's real span trees (M9 PR 3; noah F1-F3, decided by shesha 2026-12-07).

The trees are tests/trace/test_edge_app.py's own: the app served with tracing on and its routed
stand-ins (`widget_turn`: a stub router and a scripted loop in M4's and M5's hand-writes' places),
each request's trace written by the real writer into memory (`use_memory_store`) and read back
through the reader's own parsers (`reader.span_row`, `reader.turn_row`), so `collect_traffic` and
`build_report` see the rows migration 0012 and 0009 would hold, not hand-written dicts. A turn's
`widget_turns` row, when the store wrote one, is the one `RecordingHandoffStore` received.

- **A red-flag hand-off whose store failed** has no row and no `agent_turn`: its kind and reason
  come from the route's `turn` span (`kind_from == "turn"`), never `unknown`.
- **The 0.2 s outer bound with a hung proposal store** (noah's probe; its hand-off store fails
  too): no row, an `agent_turn` that says only `error`, and a `turn` span `timeout` with
  `turn_timeout`: the turn is a timed-out hand-off, read from the `turn` span.
- **A normal turn with a row** still takes its kind from the row.
- **A stray `TimeoutError`** (not the bound's: `bounded_turn` re-raises it) would end the `turn`
  span `timeout` too, but with `error_type`; today its request stores no trace at all (diego 1,
  review of PR 3 round 2).
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from tests.auth.fakes import BUSINESS
from tests.trace.stores import use_memory_store
from tests.trace.test_edge_app import (
    ORIGINAL_TRACE_SINK,
    PROPOSE,
    QUESTION,
    REPLY,
    hang,
    registered,
    widget_turn,
)
from tests.widget.guarded import RAT_POISON, RecordingHandoffStore
from vectapilot_api import main
from vectapilot_api.actions.pending import PendingActionStore
from vectapilot_api.agent.router import get_agent_guard
from vectapilot_api.handoffs.store import TurnRow as StoredTurnRow
from vectapilot_api.opsreport.reader import span_row, turn_row
from vectapilot_api.opsreport.report import (
    ReportContext,
    build_report,
    render_json,
    render_markdown,
)
from vectapilot_api.opsreport.rows import (
    WIDGET_MESSAGES_ROUTE,
    ReportRows,
    ReportWindow,
    SpanRow,
)
from vectapilot_api.opsreport.traffic import TURN_SPAN, Turn, collect_traffic
from vectapilot_api.trace.types import Untraced

__all__ = ["registered"]  # test_edge_app's autouse fixture (the registry), as it uses it

BOUND_S: Final = 0.2
"""test_edge_app's outer-bound probe: the turn's bound, with the proposal store hung past it."""
CONTEXT: Final = ReportContext(report_commit="abc1234", uncommitted_changes=False)


@dataclass(frozen=True)
class Served:
    """One widget request as the report reads it, and what the response sent."""

    rows: ReportRows
    sent: dict[str, Any]
    trace_id: str


def stored_row(turn: StoredTurnRow) -> dict[str, object]:
    """The `widget_turns` row the store received, as the reader's statement returns it."""
    return {
        "business_id": turn.business_id,
        "session_id": turn.session_id,
        "trace_id": turn.trace_id,
        "kind": str(turn.kind),
        "reason": None if turn.reason is None else str(turn.reason),
        "answer_outcome": None if turn.answer_outcome is None else str(turn.answer_outcome),
        "channel": str(turn.channel),
        "ui_language": turn.ui_language,
    }


def serve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    message: str,
    *,
    store: RecordingHandoffStore,
    bound_s: float | None = None,
) -> Served:
    """`message` through test_edge_app's `widget_turn`, its trace through the real writer; with
    `bound_s`, test_edge_app's outer-bound probe (a hung proposal store, the turn's bound
    shortened)."""
    written = use_memory_store(monkeypatch)
    monkeypatch.setattr(main, "trace_sink", ORIGINAL_TRACE_SINK)
    with widget_turn(monkeypatch, tmp_path) as served_app:
        served_app.use_store(store)
        if bound_s is not None:
            monkeypatch.setattr(PendingActionStore, "create", hang)
            settings = served_app.app.state.settings
            served_app.app.state.settings = settings.model_copy(
                update={"widget_turn_bound_seconds": bound_s}
            )
        response = served_app.send(message)

    assert response.status_code == 200, response.text
    rows = ReportRows(
        spans=tuple(span_row(row) for row in written.spans()),
        turns=tuple(turn_row(stored_row(turn)) for turn in store.turns),
    )
    return Served(rows, response.json()["turn"], response.headers["x-trace-id"])


def business_of(rows: ReportRows) -> str:
    [business] = {span.business_id for span in rows.spans}
    return business


def window_of(rows: ReportRows) -> ReportWindow:
    starts = [span.started_at for span in rows.spans]
    return ReportWindow(
        since=min(starts) - timedelta(hours=1), until=max(starts) + timedelta(hours=1)
    )


def only_turn(rows: ReportRows) -> Turn:
    [turn] = collect_traffic(rows, business_of(rows)).turns
    return turn


def joined(served: Iterable[Served]) -> ReportRows:
    requests = list(served)
    return ReportRows(
        spans=tuple(span for one in requests for span in one.rows.spans),
        turns=tuple(row for one in requests for row in one.rows.turns),
    )


def report_of(rows: ReportRows) -> tuple[str, str]:
    report = build_report(
        rows, business_id=business_of(rows), window=window_of(rows), context=CONTEXT
    )
    return render_json(report), render_markdown(report)


def without_turn_attrs(rows: ReportRows) -> ReportRows:
    """`rows` with the `turn` span's attributes gone, its status kept (left out and counted)."""
    [edge] = [span for span in rows.spans if span.name == TURN_SPAN]
    spans: tuple[SpanRow, ...] = tuple(
        replace(span, attrs={}) if span is edge else span for span in rows.spans
    )
    return replace(rows, spans=spans)


def without_turn_span(rows: ReportRows) -> ReportRows:
    return replace(rows, spans=tuple(span for span in rows.spans if span.name != TURN_SPAN))


# ── A red-flag hand-off whose store failed ───────────────────────────────────────────────────


@pytest.fixture
def red_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Served:
    return serve(
        monkeypatch, tmp_path, RAT_POISON, store=RecordingHandoffStore(fail=OSError("refused"))
    )


def test_a_red_flag_hand_off_whose_store_failed_is_read_from_its_turn_span(
    red_flag: Served,
) -> None:
    rows = red_flag.rows
    assert rows.turns == ()  # the store failed: no `widget_turns` row
    assert "agent_turn" not in {span.name for span in rows.spans}  # the screen came first
    turn = only_turn(rows)

    assert (red_flag.sent["kind"], red_flag.sent["reason"]) == ("handoff", "safety")
    assert (turn.kind, turn.reason, turn.kind_from) == ("handoff", "safety", "turn")
    assert (turn.has_row, turn.timed_out, turn.trace_id) == (False, False, red_flag.trace_id)
    traffic = build_report(
        rows, business_id=business_of(rows), window=window_of(rows), context=CONTEXT
    ).traffic
    assert traffic.kind_source == {"turn": 1}
    assert traffic.turns_by_kind == {"handoff": 1}
    assert traffic.handoffs_by_reason == {"safety": 1}
    assert (traffic.turns_without_row.k, traffic.turns_without_row.n) == (1, 1)
    assert traffic.timeouts == 0


def test_without_its_turn_span_the_red_flag_hand_off_would_be_unknown(red_flag: Served) -> None:
    # Red proof: PR 4's reading before this round had no source for this turn.
    turn = only_turn(without_turn_span(red_flag.rows))

    assert (turn.kind, turn.reason, turn.kind_from) == ("unknown", None, "none")


# ── The outer bound (0.2 s) with a hung proposal store and a failing hand-off store ──────────


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Served:
    return serve(
        monkeypatch,
        tmp_path,
        PROPOSE,
        store=RecordingHandoffStore(fail=OSError("refused")),
        bound_s=BOUND_S,
    )


def test_an_outer_bound_timeout_whose_store_failed_is_a_timed_out_hand_off(bound: Served) -> None:
    rows = bound.rows
    assert rows.turns == ()
    traffic = collect_traffic(rows, business_of(rows))
    # The `agent_turn` an outer-bound expiry records says only `error`: never `turn_timeout`.
    assert traffic.agent_turns == {("error", "none"): 1}
    [turn] = traffic.turns

    assert (bound.sent["kind"], bound.sent["reason"]) == ("handoff", "turn_timeout")
    assert (turn.kind, turn.reason, turn.kind_from) == ("handoff", "turn_timeout", "turn")
    assert (turn.bound_expired, turn.timed_out, turn.has_row) == (True, True, False)
    report = build_report(
        rows, business_id=business_of(rows), window=window_of(rows), context=CONTEXT
    )
    assert report.traffic.timeouts == 1
    assert report.traffic.handoffs_by_reason == {"turn_timeout": 1}
    assert report.traffic.kind_source == {"turn": 1}
    [all_turns] = [c for c in report.latency.cells if (c.dimension, c.value) == ("all", "all")]
    assert (all_turns.turns, all_turns.timeouts) == (1, 1)


def test_a_turn_span_that_timed_out_times_the_turn_out_whatever_else_says(bound: Served) -> None:
    # Its attributes lost, its status kept: the kind falls back to the `agent_turn`'s `error`,
    # and no source says `turn_timeout`, yet the turn timed out. A synthetic shape (diego 1,
    # round 2): `turn_attrs` keeps each closed field on its own, so the writer never stores a
    # bound's `timeout` with no attributes; this pins that the bound's status alone decides,
    # down to the report's cell and row (mutation pass, R04).
    rows = without_turn_attrs(bound.rows)
    turn = only_turn(rows)

    assert (turn.kind, turn.reason, turn.kind_from) == ("error", None, "agent_turn")
    assert (turn.bound_expired, turn.timed_out) == (True, True)
    report = build_report(
        rows, business_id=business_of(rows), window=window_of(rows), context=CONTEXT
    )
    assert (report.traffic.timeouts, report.traffic.handoffs_by_reason) == (1, {})
    [all_turns] = [c for c in report.latency.cells if (c.dimension, c.value) == ("all", "all")]
    assert (all_turns.turns, all_turns.timeouts) == (1, 1)
    assert (
        "| Timed-out turns (`turn_timeout`, or a `turn` span the bound ended: `timeout`, no"
        " `error_type`) | 1 |"
    ) in render_markdown(report)


def test_without_its_turn_span_the_timeout_would_be_an_error_turn(bound: Served) -> None:
    # Red proof: before this round the report called this turn `error`, not timed out.
    turn = only_turn(without_turn_span(bound.rows))

    assert (turn.kind, turn.kind_from, turn.timed_out) == ("error", "agent_turn", False)


# ── A stray `TimeoutError` through the `turn` span: never the bound (diego 1) ───────────────


class StrayTimeoutGuard:
    """A guard whose `respond` raises a `TimeoutError` of its own, well inside the bound (as
    tests/widget/test_messages.py's `Raising`): `bounded_turn` re-raises it."""

    async def respond(self, *args: object, **kwargs: object) -> object:
        raise TimeoutError("raised inside, not the bound")


def test_a_stray_timeout_error_through_the_widget_route_stores_no_trace_but_its_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Such a request never reaches the report as a turn: the exception leaves `TraceRoot` before
    # Starlette's outer error middleware sends the 500, so it saw no `X-Trace-Id` and stores no
    # span (`untraced`, `app_error`). The report's rule for the shape (`timeout` with
    # `error_type` is never the bound) is pinned on fixture rows in test_traffic.py; if a later
    # change stores these traces, this test fails first. M10 PR 12 (D28 (a)): the crashed turn is
    # counted for its session's business, by class name alone (`trace_drops`, `app_error`), so
    # the report lists it among the stored drops and marks the business's totals lower bounds.
    written = use_memory_store(monkeypatch)
    monkeypatch.setattr(main, "trace_sink", ORIGINAL_TRACE_SINK)
    store = RecordingHandoffStore()
    with widget_turn(monkeypatch, tmp_path) as served_app:
        served_app.use_store(store)
        served_app.app.dependency_overrides[get_agent_guard] = StrayTimeoutGuard
        with pytest.raises(TimeoutError, match="raised inside"):
            served_app.send(REPLY)  # the test client re-raises the route's exception
        untraced = served_app.app.state.trace_counts.untraced_counts()

    assert (store.turns, written.spans()) == ([], [])
    assert untraced == {(Untraced.APP_ERROR, WIDGET_MESSAGES_ROUTE): 1}
    assert [
        (row["business_id"], row["reason"], row["error_type"], row["count"])
        for row in written.drops()
    ] == [(BUSINESS, "app_error", "TimeoutError", 1)]
    assert "raised inside" not in repr(written.written)  # the class name, never the message


# ── Normal turns with a row: the row still decides ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        pytest.param(QUESTION, "answer", id="answer"),
        pytest.param(REPLY, "reply", id="reply"),
        pytest.param(PROPOSE, "confirmation_required", id="confirmation_required"),
        pytest.param(RAT_POISON, "handoff", id="red flag, stored"),
    ],
)
def test_a_turn_with_a_row_takes_its_kind_from_the_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str, kind: str
) -> None:
    served = serve(monkeypatch, tmp_path, message, store=RecordingHandoffStore())
    [row] = served.rows.turns
    turn = only_turn(served.rows)

    assert (row.trace_id, row.kind) == (served.trace_id, kind)
    assert (turn.kind, turn.reason, turn.kind_from) == (kind, row.reason, "row")
    assert (turn.has_row, turn.channel, turn.ui_language) == (True, row.channel, row.ui_language)
    assert not turn.timed_out


def test_the_row_wins_where_it_and_the_turn_span_disagree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The served reply's own row, its kind changed: the `turn` span still says `reply`.
    served = serve(monkeypatch, tmp_path, REPLY, store=RecordingHandoffStore())
    [row] = served.rows.turns
    rows = replace(served.rows, turns=(replace(row, kind="handoff", reason="guard_error"),))
    [edge] = [span for span in rows.spans if span.name == TURN_SPAN]
    turn = only_turn(rows)

    assert edge.attrs == {"kind": "reply"}
    assert (turn.kind, turn.reason, turn.kind_from) == ("handoff", "guard_error", "row")


# ── Determinism over the three trees ─────────────────────────────────────────────────────────


def test_the_three_trees_give_the_same_bytes_in_any_row_order(
    red_flag: Served, bound: Served, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    normal = serve(monkeypatch, tmp_path, REPLY, store=RecordingHandoffStore())
    rows = joined((red_flag, bound, normal))
    backwards = joined((normal, bound, red_flag))
    reversed_rows = replace(
        backwards, spans=tuple(reversed(backwards.spans)), turns=tuple(reversed(backwards.turns))
    )
    traffic = build_report(
        rows, business_id=business_of(rows), window=window_of(rows), context=CONTEXT
    ).traffic

    assert report_of(rows) == report_of(reversed_rows)
    assert traffic.kind_source == {"row": 1, "turn": 2}
    assert traffic.turns_by_kind == {"handoff": 2, "reply": 1}
    assert (traffic.timeouts, traffic.turns_without_row.k, traffic.turns_without_row.n) == (1, 2, 3)
