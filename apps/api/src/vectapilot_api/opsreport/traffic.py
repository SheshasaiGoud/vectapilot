"""From stored traces to turns served (M9 PR 4; O7-O9, D6, D7, leo 8). Pure: rows in, no I/O.

**A turn** is a stored trace whose root (`http.request`, no parent) has the widget message route
(`rows.WIDGET_MESSAGES_ROUTE`) and is not a 429 (the limiter's refusals are counted beside: M8
writes no row for them, O9). Its latency is the root's duration (D6 (a): request received ->
final message handed to the server; server-side only). A **confirm request** (the widget confirm
route) is not a turn: it has its own cell, reconciled against `tool_audit` and
`pending_actions.confirm_trace_id` (leo 8). Every other route is counted by its template only.

**What a turn was** comes from three places, in this order (PR 3's `trace.edges.turn_attrs`;
noah F1-F3, decided by shesha 2026-12-07): M8's `widget_turns` row (the response's kind, a
hand-off's reason, an answer's outcome, the session's channel and UI language), then the route's
inline `turn` span (the response's kind and a hand-off's reason: the only source for a guard's
hand-off, which has no `agent_turn`, and for an outer-bound timeout, whose `agent_turn` says only
`error`), then the `agent_turn` span (kind and reason; an `agent_turn` whose span status is `error`
stores no kind, so its kind is `error`, PR 2's `trace.rows.record_attrs`). A span decides only
when its kind is one of `TURN_KINDS` (or, for `agent_turn`, `error`); otherwise the next source
does. Without any the kind is `unknown`. A turn is **timed out** when its reason is
`turn_timeout` or the outer bound ended its `turn` span, whatever the other sources say: status
`timeout` *without* `error_type`. Only the bound's own expiry marks `timeout` with no exception; a
stray `TimeoutError` that leaves the span (`widget.messages.bounded_turn` re-raises one that is not
its bound's) also ends it `timeout`, with `error_type`, and is not the bound (diego 1, review of
PR 3 round 2; today `TraceRoot` stores no trace for it: the exception leaves before a response,
so it is `untraced`). The `turn` span's `priority` and `intent` are not read: the report has no
priority cell, and the intent stays the router's (below). An answer turn's outcome, abstain
reason and `model_called` come from its `rag_answer` span, else the row's outcome. The router's
`decided_by`, `routing`, `router_timeout` and the intent come from `agent_turn` only: never from
a wrapper's status (leo 7).

**Span order** within a trace is `seq` (the order spans reached the request's buffer, 0012): a
record span's start is derived (`approximate`), so the wall clock never orders spans.

**Completeness** (PR 1's review round): a trace is complete when its root carries neither
`spans_dropped` nor `records_dropped`. A trace without exactly one root is malformed and left out
(counted). Rows of another business stop the report (`ReportInputError`): the reader names the
business in every statement, and this checks it again.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from vectapilot_api.opsreport.rows import (
    ROOT_SPAN,
    WIDGET_CONFIRM_ROUTE,
    WIDGET_MESSAGES_ROUTE,
    DropRow,
    ReportRows,
    SpanRow,
    TurnRow,
)

TURN_KINDS: Final = ("answer", "reply", "confirmation_required", "handoff")
"""Migration 0009's `KINDS` (`/v1/agent`'s four response kinds), in report order."""
UNKNOWN: Final = "unknown"
"""A value no row or record gave (a cell of its own, never dropped)."""
NONE: Final = "none"
"""A value the source left empty on purpose (a turn with no router decision)."""
TIMEOUT_REASON: Final = "turn_timeout"
"""`agent.responses.HandoffReason.TURN_TIMEOUT`: the turn hit its bound."""
RATE_LIMITED: Final = 429
CODE: Final = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
"""Migration 0006's `CODE`: a value read from `attrs` is used only in this shape."""
TURN_SPAN: Final = "turn"
"""`trace.types.SpanName.TURN`: the widget route's inline span around the turn (PR 3)."""
TIMEOUT_STATUS: Final = "timeout"
"""`trace.types.SpanStatus.TIMEOUT`: on a `turn` span without `error_type`, the outer bound ended
the turn (`trace.edges.turn_attrs` marks it); with one, an exception ended it (module docstring)."""
AGENT_TURN: Final = "agent_turn"
RAG_ANSWER: Final = "rag_answer"
TOOL_CALL: Final = "tool_call"
ERROR_KIND: Final = "error"
"""An `agent_turn` that ended in an exception: its span's status is `error` and it stores no
`kind` (`agent.service`'s `kind = "error"` is not an allowed `KindCode`)."""
ATTRS_READ: Final = frozenset(
    {
        "route",
        "http_status",
        "spans_dropped",
        "records_dropped",
        "kind",
        "reason",
        "intent",
        "decided_by",
        "routing",
        "router_timeout",
        "prompt_version",
        "outcome",
        "model_called",
        "min_score",
        "phase",
        "error_type",
    }
)
"""Every span attribute the report reads (a test finds each `.get("...")` here; another compares
the set with 0012's `ATTR_KEYS` once 0012 is on main)."""

KindSource = Literal["row", "turn", "agent_turn", "none"]
"""Where a turn's kind and reason came from, in the order they are tried (module docstring)."""


class ReportInputError(ValueError):
    """The rows contradict the report (a row of another business). Names the table, never a
    value."""


@dataclass(frozen=True, slots=True)
class Turn:
    """One widget turn served (module docstring). `trace_id` and `session_id` join rows; they never
    reach a report file."""

    trace_id: str
    session_id: UUID | None
    latency_ms: float
    http_status: int | None
    kind: str
    kind_from: KindSource
    reason: str | None
    answer_outcome: str | None
    abstain_reason: str | None
    model_called: bool | None
    decided_by: str | None
    routing: str | None
    router_timeout: bool
    intent: str | None
    channel: str
    ui_language: str
    has_row: bool
    complete: bool
    bound_expired: bool
    """Its `turn` span ended `timeout` without `error_type`: the outer bound ended the turn (PR 3;
    a stray `TimeoutError` is not the bound, module docstring)."""

    @property
    def timed_out(self) -> bool:
        """`turn_timeout` from any source, or a `turn` span the bound ended (module docstring)."""
        return self.reason == TIMEOUT_REASON or self.bound_expired

    @property
    def answered(self) -> bool:
        """D7: `rag_answer.outcome == answered` (the model was called, every citation verified)."""
        return self.kind == "answer" and self.answer_outcome == "answered"


@dataclass(frozen=True, slots=True)
class ConfirmRequest:
    """One widget confirm request (leo 8): its own cell, $0, never a turn."""

    trace_id: str
    session_id: UUID | None
    latency_ms: float
    http_status: int | None
    outcome: str
    """The confirm `tool_call` span's outcome; `unknown` without one."""
    audited: bool
    """A `tool_audit` row with `phase = confirm` has this trace id."""
    action_confirmed: bool
    """A `pending_actions` row names this trace as its confirm's (a confirmed action)."""
    complete: bool


@dataclass(frozen=True, slots=True)
class Traffic:
    """The window's stored traffic for one business."""

    turns: tuple[Turn, ...]
    """Turns served (no 429), sorted by session, then trace id: the session bootstrap's order is
    fixed by the rows."""
    confirms: tuple[ConfirmRequest, ...]
    """Confirm requests (no 429)."""
    rate_limited_turns: int
    """Widget message requests the limiter refused (429): counted beside, never a turn served, and
    never expected to have a `widget_turns` row (M8 writes none)."""
    rate_limited_confirms: int
    other_routes: Mapping[str, int]
    """Requests on any other route, by route template (`unmatched` stays a label)."""
    traces: int
    complete_traces: int
    spans_dropped: int
    records_dropped: int
    malformed_traces: int
    root_statuses: Mapping[str, int]
    tool_calls: Mapping[tuple[str, str], int]
    """`tool_call` spans by `(phase, outcome)` (leo 6: a proposal's two records are two counts)."""
    agent_turns: Mapping[tuple[str, str], int]
    """`agent_turn` spans by `(kind, reason)`, every route (`/v1/agent` included)."""
    router_timeouts: int
    rows_without_trace: int
    """`widget_turns` rows read whose trace is not among the window's (diego 5): in flight at the
    window's start (its root started before it), its spans expired, or never stored (dropped)."""
    turn_rows: int
    """`widget_turns` rows read: the m of "k of m stored turns without a trace". Both of the
    reader's arms (diego 5, confirmed by noah): rows created in the window, and rows of the
    window's traces created outside it (after `until`). Every row read either names one of the
    window's traces or does not, so k of m is a share of one population; it is not "turns stored
    in the window" (a turn row carries no `created_at` here)."""
    observed: Mapping[str, tuple[str, ...]]
    """Versions and settings seen in span attributes (`prompt_version`, `min_score`, `routing`)."""
    drops: Mapping[str, int]
    """`trace_drops` counts overlapping the window, by reason (units: `rows.DROP_UNITS`)."""


def collect_traffic(rows: ReportRows, business_id: str) -> Traffic:
    """The window's turns, confirm requests and counts (module docstring)."""
    _check_business(rows, business_id)
    by_trace: dict[str, list[SpanRow]] = defaultdict(list)
    for span in rows.spans:
        by_trace[span.trace_id].append(span)
    turn_rows = {row.trace_id: row for row in rows.turns}
    audited = {row.trace_id for row in rows.confirm_audits}
    confirmed = {row.trace_id for row in rows.confirmed_traces}

    turns: list[Turn] = []
    confirms: list[ConfirmRequest] = []
    other: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    tool_calls: Counter[tuple[str, str]] = Counter()
    agent_turns: Counter[tuple[str, str]] = Counter()
    observed: dict[str, set[str]] = defaultdict(set)
    malformed = complete = spans_dropped = records_dropped = router_timeouts = 0
    limited_turns = limited_confirms = 0

    for trace_id in sorted(by_trace):
        spans = sorted(by_trace[trace_id], key=lambda s: (s.seq, s.span_id))
        roots = [s for s in spans if s.name == ROOT_SPAN and s.parent_span_id is None]
        if len(roots) != 1:
            malformed += 1
            continue
        root = roots[0]
        lost = (_count(root.attrs, "spans_dropped"), _count(root.attrs, "records_dropped"))
        spans_dropped += lost[0]
        records_dropped += lost[1]
        is_complete = lost == (0, 0)
        complete += is_complete
        statuses[_code(root.status)] += 1
        for span in spans:
            if span.name == TOOL_CALL:
                phase = _code(span.attrs.get("phase"))
                tool_calls[phase, _code(span.attrs.get("outcome"))] += 1
            elif span.name == AGENT_TURN:
                kind = _agent_kind(span)
                agent_turns[kind, _code(span.attrs.get("reason"), NONE)] += 1
                router_timeouts += span.attrs.get("router_timeout") is True
            _observe(span, observed)
        route = root.attrs.get("route")
        limited = _status(root.attrs.get("http_status")) == RATE_LIMITED
        if route == WIDGET_MESSAGES_ROUTE and limited:
            limited_turns += 1
        elif route == WIDGET_MESSAGES_ROUTE:
            turns.append(_turn(root, spans, turn_rows.get(trace_id), is_complete))
        elif route == WIDGET_CONFIRM_ROUTE and limited:
            limited_confirms += 1
        elif route == WIDGET_CONFIRM_ROUTE:
            confirms.append(_confirm(root, spans, trace_id in audited, trace_id in confirmed))
        else:
            other[route if isinstance(route, str) else UNKNOWN] += 1

    traced = set(by_trace)
    return Traffic(
        turns=tuple(sorted(turns, key=lambda t: (str(t.session_id or ""), t.trace_id))),
        confirms=tuple(sorted(confirms, key=lambda c: c.trace_id)),
        rate_limited_turns=limited_turns,
        rate_limited_confirms=limited_confirms,
        other_routes=dict(sorted(other.items())),
        traces=len(by_trace),
        complete_traces=complete,
        spans_dropped=spans_dropped,
        records_dropped=records_dropped,
        malformed_traces=malformed,
        root_statuses=dict(sorted(statuses.items())),
        tool_calls=dict(sorted(tool_calls.items())),
        agent_turns=dict(sorted(agent_turns.items())),
        router_timeouts=router_timeouts,
        rows_without_trace=sum(row.trace_id not in traced for row in rows.turns),
        turn_rows=len(rows.turns),
        observed={key: tuple(sorted(values)) for key, values in sorted(observed.items())},
        drops=_drops(rows.drops),
    )


def _check_business(rows: ReportRows, business_id: str) -> None:
    tables: Iterable[tuple[str, Sequence[object]]] = (
        ("trace_spans", rows.spans),
        ("llm_calls", rows.llm_calls),
        ("embedding_calls", rows.embedding_calls),
        ("widget_turns", rows.turns),
        ("tool_audit", rows.confirm_audits),
        ("pending_actions", rows.confirmed_traces),
        ("trace_drops", rows.drops),
    )
    for table, table_rows in tables:
        if any(getattr(row, "business_id", None) != business_id for row in table_rows):
            raise ReportInputError(f"{table}: a row of another business; nothing is reported")


def _drops(drops: Sequence[DropRow]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for drop in drops:
        counts[_code(drop.reason)] += drop.count
    return dict(sorted(counts.items()))


def _agent_kind(span: SpanRow) -> str:
    """The `agent_turn`'s kind, `error` when its span ended in an exception (module docstring)."""
    if span.attrs.get("kind") is None and span.status == ERROR_KIND:
        return ERROR_KIND
    return _code(span.attrs.get("kind"))


def _first(spans: Sequence[SpanRow], name: str) -> SpanRow | None:
    return next((span for span in spans if span.name == name), None)


def _turn(root: SpanRow, spans: Sequence[SpanRow], row: TurnRow | None, complete: bool) -> Turn:
    edge = _first(spans, TURN_SPAN)
    agent = _first(spans, AGENT_TURN)
    answer = _first(spans, RAG_ANSWER)
    edge_attrs: Mapping[str, object] = {} if edge is None else edge.attrs
    agent_attrs: Mapping[str, object] = {} if agent is None else agent.attrs
    answer_attrs: Mapping[str, object] = {} if answer is None else answer.attrs
    edge_kind = _code(edge_attrs.get("kind"))
    kind_from: KindSource
    if row is not None:
        kind, reason, kind_from = row.kind, row.reason, "row"
    elif edge_kind in TURN_KINDS:
        # `trace.edges.turn_attrs` sets a reason on a hand-off only, as the row has one (0009).
        kind, kind_from = edge_kind, "turn"
        reason = _optional_code(edge_attrs.get("reason")) if kind == "handoff" else None
    elif agent is not None and _agent_kind(agent) in (*TURN_KINDS, ERROR_KIND):
        kind, kind_from = _agent_kind(agent), "agent_turn"
        reason = _optional_code(agent_attrs.get("reason"))
    else:
        kind, reason, kind_from = UNKNOWN, None, "none"
    outcome = _optional_code(answer_attrs.get("outcome"))
    if outcome is None and row is not None:
        outcome = row.answer_outcome
    called = answer_attrs.get("model_called")
    return Turn(
        trace_id=root.trace_id,
        session_id=root.session_id,
        latency_ms=root.duration_ms,
        http_status=_status(root.attrs.get("http_status")),
        kind=kind,
        kind_from=kind_from,
        reason=reason,
        answer_outcome=outcome if kind == "answer" else None,
        abstain_reason=_optional_code(answer_attrs.get("reason")) if kind == "answer" else None,
        model_called=called if isinstance(called, bool) and kind == "answer" else None,
        decided_by=_optional_text(agent_attrs.get("decided_by")),
        routing=_optional_code(agent_attrs.get("routing")),
        router_timeout=agent_attrs.get("router_timeout") is True,
        intent=_optional_code(agent_attrs.get("intent")),
        channel=UNKNOWN if row is None else row.channel,
        ui_language=UNKNOWN if row is None else row.ui_language,
        has_row=row is not None,
        complete=complete,
        bound_expired=edge is not None
        and edge.status == TIMEOUT_STATUS
        and edge.attrs.get("error_type") is None,
    )


def _confirm(
    root: SpanRow, spans: Sequence[SpanRow], audited: bool, confirmed: bool
) -> ConfirmRequest:
    call = next(
        (s for s in spans if s.name == TOOL_CALL and s.attrs.get("phase") == "confirm"), None
    )
    return ConfirmRequest(
        trace_id=root.trace_id,
        session_id=root.session_id,
        latency_ms=root.duration_ms,
        http_status=_status(root.attrs.get("http_status")),
        outcome=UNKNOWN if call is None else _code(call.attrs.get("outcome")),
        audited=audited,
        action_confirmed=confirmed,
        complete=_count(root.attrs, "spans_dropped") + _count(root.attrs, "records_dropped") == 0,
    )


def _observe(span: SpanRow, observed: dict[str, set[str]]) -> None:
    """Versions and settings a run used, as its own records state them (the report's header)."""
    if span.name == AGENT_TURN:
        for key in ("prompt_version", "routing"):
            value = _optional_text(span.attrs.get(key))
            if value is not None:
                observed[key].add(value)
    elif span.name == RAG_ANSWER:
        score = span.attrs.get("min_score")
        if isinstance(score, int | float) and not isinstance(score, bool):
            observed["min_score"].add(repr(float(score)))


def _code(value: object, missing: str = UNKNOWN) -> str:
    """`value` when it has migration 0006's code shape; `missing` when absent, `unknown` when not
    a code (a value outside the shape is never printed)."""
    if value is None:
        return missing
    return value if isinstance(value, str) and CODE.match(value) else UNKNOWN


def _optional_code(value: object) -> str | None:
    return None if value is None else _code(value)


OPAQUE: Final = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
"""A closed code with `:` or `.` (`red_flag:emergency`, `agent-step.1`): the attribute shapes O1
allows for `decided_by` and versions."""


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) and OPAQUE.match(value) else UNKNOWN


def opaque(value: object, missing: str) -> str:
    """A label read from a column with no CHECK on its shape (`llm_calls`' operation, alias,
    catalog version and model, 0002; zara 3), printed only in `OPAQUE`'s shape: `missing` when
    absent, `unknown` when not that shape (a `|`, a newline or a sentence never reaches a file)."""
    found = _optional_text(value)
    return missing if found is None else found


def _count(attrs: Mapping[str, object], key: str) -> int:
    value = attrs.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _status(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None
