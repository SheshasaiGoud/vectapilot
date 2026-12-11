"""The ops report (M9 PR 4; D5-D8, D20, O9, O10, O15; zara Z12): one business, one window, as a
typed model, `summary.md` and `summary.json` (the `measure/summary.py` pattern). Pure: rows in,
bytes out, no clock; the same input gives the same bytes.

`build_report` is the one aggregation, shared by the CLI and PR 6's route. The route passes no
interval (D8: the bootstrap stays in the CLI) and no cost function (D20 (a): no cost for a
business's admin), so it gets the traffic and latency sections only, and its header names no
model and no catalog version (zara 4: those come from the cost rows, which the route never reads).

**Never in a report file** (zara Z12): session ids, trace ids, span ids, action ids, any text. Only
aggregates, closed codes, route templates and versions. A test renders a fixture and searches
both files for every id it holds.

**Per design tag** (kenji 5, a PR 9 gate): with the convoeval driver's join (`join`, CLI only),
the report adds a latency table per scenario design tag (`tags.tag_section`), and `tag_file` is
the aggregate committed in a live run folder: the header's commit and configuration, the labels
that apply to it (`TAG_FILE_LABELS`), the window's trace completeness and that table, never an
id (`identifiers` lists every id the rows and the join hold, and the CLI refuses to write a file
holding one).
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from vectapilot_api.evalrun.intervals import DEFAULT_CONFIDENCE
from vectapilot_api.opsreport.cost import (
    Bound,
    CostSection,
    CostsFn,
    CostView,
    MoneyStats,
    Share,
    cost_section,
    share,
)
from vectapilot_api.opsreport.interval import BOOTSTRAP_RESAMPLES, BOOTSTRAP_SEED
from vectapilot_api.opsreport.latency import (
    IntervalFn,
    LatencyCell,
    LatencySection,
    latency_section,
)
from vectapilot_api.opsreport.rows import DROP_UNITS, ReportRows, ReportWindow
from vectapilot_api.opsreport.tags import FOUND_AS, TagJoin, TagSection, tag_section
from vectapilot_api.opsreport.traffic import (
    UNKNOWN,
    KindSource,
    Traffic,
    collect_traffic,
    opaque,
)

SYNTHETIC_LABEL: Final = (
    "synthetic: the pilot businesses are fictional (business-context §6); every number here"
    " describes synthetic traffic"
)
SERVER_SIDE_LABEL: Final = (
    "server-side latency (D6 (a)): from the request received to the final message handed to the"
    " ASGI server; it includes the session lookup, the turn store write and serialization, and"
    " excludes the client's network and rendering"
)
API_ONLY_LABEL: Final = "API traffic only: the MCP server's calls are not traced (O7, leo 12)"
P95_LABEL: Final = "p95 only at n >= 20 turns per cell; below that, n, min, median and max"
BOUNDS_LABEL: Final = (
    "a total over a cost-incomplete row, an incomplete trace or a stored drop is a lower bound"
    " (k of n); embedding rows that may have been billed more than they report (retried, or no"
    " response after an attempt that may have been billed) are an upper-bound line beside a"
    " total, never in it"
)
DROPS_LABEL: Final = (
    "what the trace writer lost for this business, and its requests ended by an error before a"
    " response (server cancellations included; `app_error`), are stored (`trace_drops`) and"
    " counted here when they overlap the window; a loss or an error whose business could not be"
    " told is only in the API's log (`trace_dropped`, `trace_untraced`), so it is never counted"
    " here"
)
WINDOW_LABEL: Final = (
    "traffic, latency and cost per conversation count traces whose root started in the window (a"
    " session's turns outside it are not); spans are kept 14 days by default (D4 (a)), so a window"
    " reaching past that counts only what is left. Per-business cost lines count call rows by"
    " their own creation time (kept 90 days: the database's clock when the trace writer's"
    " transaction starts, while traces go by the app's start time, so at the window's edges a"
    " session's cost can exceed the business total), and say how many name none of the window's"
    " traces (in flight at its start, expired or dropped)"
)
AT_LEAST_TEXT: Final = " (at least: > 5 % timed out)"
"""Beside a p95, and its interval, of a cell where more than 5 % of turns timed out (O9)."""
NO_TARGET_LABEL: Final = "No target is claimed as met; the M9 note compares with §6."
INTERVAL_LABEL: Final = (
    "the interval is a nominal 95 % seeded percentile bootstrap that resamples sessions (D8 (a));"
    " it undercovers at small n, where n is the cell's sessions, not its turns (with few sessions"
    " it is close to the range of their own p95s); a zero-width one is called degenerate, not a"
    " 95 % interval; and beside a p95 marked at least, both ends are lower bounds too"
)
KIND_SOURCE_LABELS: Final[Mapping[KindSource, str]] = {
    "row": "the `widget_turns` row",
    "turn": "the route's `turn` span",
    "agent_turn": "the `agent_turn` record",
    "none": "no source (kind `unknown`)",
}
"""Every `traffic.KindSource`, in the order a turn's kind is looked for (a test pins both)."""
TAGS_LABEL: Final = (
    "latency per scenario design tag: each sent turn's trace id, as the API returned it, joined to"
    " the window's stored traces (the driver's git-ignored `trace-join.jsonl`); a joined trace that"
    " is none of them is `not found` (outside the window, expired, purged or never stored), never"
    " guessed; `talk_to_person` turns are the hand-off button's requests (another route, no cell);"
    " `confirm` turns are confirm requests; no cost per tag (cost is per session, H1)"
)
LABELS: Final = (
    SYNTHETIC_LABEL,
    SERVER_SIDE_LABEL,
    API_ONLY_LABEL,
    P95_LABEL,
    BOUNDS_LABEL,
    DROPS_LABEL,
    WINDOW_LABEL,
    NO_TARGET_LABEL,
)


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReportContext(_Closed):
    """What the caller knows that the rows do not: the report's code and the configuration as the
    report process reads it (the server does not record its settings in rows)."""

    report_commit: str | None = None
    uncommitted_changes: bool | None = None
    configuration: dict[str, str] = {}


class Header(_Closed):
    business_id: str
    since: AwareDatetime
    until: AwareDatetime
    labels: tuple[str, ...]
    report_commit: str | None
    uncommitted_changes: bool | None
    configuration: dict[str, str]
    """As the report process reads it (`VECTAPILOT_*`); `rag_min_score` is provisional."""
    observed: dict[str, tuple[str, ...]]
    """As the rows state it: prompt versions, routing, `min_score`; with cost (the CLI only, zara 4)
    also the catalog versions and the models that answered, each in a code's shape (zara 3)."""
    bootstrap: dict[str, str] | None
    """Seed, resamples and confidence of the latency interval (CLI only, D8)."""


class Count(_Closed):
    """One labelled count, for maps whose key is a pair."""

    key: tuple[str, str]
    count: int


class TrafficCounts(_Closed):
    turns: int
    """Turns served (429s are counted apart)."""
    sessions: int
    confirms: int
    rate_limited_turns: int
    rate_limited_confirms: int
    other_routes: dict[str, int]
    traces: int
    complete_traces: Share
    """Traces whose root has neither `spans_dropped` nor `records_dropped` (k of n)."""
    spans_dropped: int
    records_dropped: int
    malformed_traces: int
    root_statuses: dict[str, int]
    """`error` (an app error after the response started) is counted apart from `refused`."""
    turns_by_kind: dict[str, int]
    kind_source: dict[str, int]
    """Where each turn's kind and reason came from, tried in this order: `row` (its `widget_turns`
    row), `turn` (the widget route's inline `turn` span, PR 3: any turn whose row was not stored,
    and the only source for a guard's hand-off and for an outer-bound timeout's reason),
    `agent_turn`, or `none` (`KIND_SOURCE_LABELS`)."""
    handoffs_by_reason: dict[str, int]
    timeouts: int
    """Turns whose reason is `turn_timeout` or whose `turn` span the outer bound ended (status
    `timeout` without `error_type`; a stray `TimeoutError` is never counted here)."""
    agent_turns: tuple[Count, ...]
    """`agent_turn` records by (kind, reason), every route."""
    router_timeouts: int
    tool_calls: tuple[Count, ...]
    """`tool_call` records by (phase, outcome) (leo 6)."""
    turns_without_row: Share
    """Turns served without a `widget_turns` row (k of n): M8's lower bound made visible."""
    rows_without_trace: int
    """`widget_turns` rows whose trace is none of the window's (k of `turn_rows`; diego 5: in flight
    at the window's start, expired or dropped)."""
    turn_rows: int
    """`widget_turns` rows read: created in the window, or of its traces (`Traffic.turn_rows`)."""
    confirms_without_audit: Share
    """Confirm requests without a `tool_audit` confirm row (k of n, leo 8)."""
    confirms_without_confirmed_action: Share
    drops: dict[str, int]
    """Stored drops overlapping the window, by reason (`rows.DROP_UNITS` gives each unit)."""


class OpsReport(_Closed):
    header: Header
    traffic: TrafficCounts
    latency: LatencySection
    cost: CostSection | None
    """The owner CLI only (D20 (a))."""
    design_tags: TagSection | None = None
    """With the driver's join only (CLI, kenji 5)."""


def build_report(
    rows: ReportRows,
    *,
    business_id: str,
    window: ReportWindow,
    context: ReportContext,
    interval: IntervalFn | None = None,
    costs: CostsFn | None = None,
    join: TagJoin | None = None,
) -> OpsReport:
    """The report (module docstring). `interval` is H2 (CLI only), `costs` is H1 (CLI only),
    `join` the driver's trace join (CLI only)."""
    traffic = collect_traffic(rows, business_id)
    observed = dict(traffic.observed)
    if costs is not None:
        models = [row.model_answered for row in rows.llm_calls] + [
            row.model_answered for row in rows.embedding_calls
        ]
        observed["catalog_versions"] = _labels(row.catalog_version for row in rows.llm_calls)
        observed["models_answered"] = _labels(model for model in models if model is not None)
    return OpsReport(
        header=Header(
            business_id=business_id,
            since=window.since,
            until=window.until,
            labels=(
                *LABELS,
                *((INTERVAL_LABEL,) if interval is not None else ()),
                *((TAGS_LABEL,) if join is not None else ()),
            ),
            report_commit=context.report_commit,
            uncommitted_changes=context.uncommitted_changes,
            configuration=dict(sorted(context.configuration.items())),
            observed=dict(sorted(observed.items())),
            bootstrap=None
            if interval is None
            else {
                "seed": str(BOOTSTRAP_SEED),
                "resamples": str(BOOTSTRAP_RESAMPLES),
                "confidence": str(DEFAULT_CONFIDENCE),
            },
        ),
        traffic=_traffic_counts(traffic),
        latency=latency_section(traffic, interval),
        cost=None if costs is None else cost_section(rows, traffic, costs, window),
        design_tags=None
        if join is None
        else tag_section(join, traffic, frozenset(s.trace_id for s in rows.spans), interval),
    )


def identifiers(rows: ReportRows, join: TagJoin | None = None) -> frozenset[str]:
    """Every id the rows and the join hold, in each form a file could show it (a session id with
    and without dashes): none may reach a committed file (zara Z12; the CLI's last check)."""
    found: set[str] = set()
    for span in rows.spans:
        found.update((span.trace_id, span.span_id))
        if span.parent_span_id is not None:
            found.add(span.parent_span_id)
        if span.session_id is not None:
            found.update((str(span.session_id), span.session_id.hex))
    for row in rows.turns:
        found.update((row.trace_id, str(row.session_id), row.session_id.hex))
    calls = [row.trace_id for row in rows.llm_calls]
    calls += [row.trace_id for row in rows.embedding_calls]
    found.update(trace for trace in calls if trace is not None)
    found.update(row.trace_id for row in rows.confirm_audits)
    found.update(row.trace_id for row in rows.confirmed_traces)
    if join is not None:
        found.update(trace.trace_id for trace in join.traces)
    return frozenset(found)


def _traffic_counts(traffic: Traffic) -> TrafficCounts:
    turns = traffic.turns
    confirms = traffic.confirms
    return TrafficCounts(
        turns=len(turns),
        sessions=len({turn.session_id for turn in turns if turn.session_id is not None}),
        confirms=len(confirms),
        rate_limited_turns=traffic.rate_limited_turns,
        rate_limited_confirms=traffic.rate_limited_confirms,
        other_routes=dict(traffic.other_routes),
        traces=traffic.traces,
        complete_traces=share(traffic.complete_traces, traffic.traces),
        spans_dropped=traffic.spans_dropped,
        records_dropped=traffic.records_dropped,
        malformed_traces=traffic.malformed_traces,
        root_statuses=dict(traffic.root_statuses),
        turns_by_kind=_counted(turn.kind for turn in turns),
        kind_source=_counted(turn.kind_from for turn in turns),
        handoffs_by_reason=_counted(
            turn.reason or "unknown" for turn in turns if turn.kind == "handoff"
        ),
        timeouts=sum(turn.timed_out for turn in turns),
        agent_turns=_pairs(traffic.agent_turns),
        router_timeouts=traffic.router_timeouts,
        tool_calls=_pairs(traffic.tool_calls),
        turns_without_row=share(sum(not turn.has_row for turn in turns), len(turns)),
        rows_without_trace=traffic.rows_without_trace,
        turn_rows=traffic.turn_rows,
        confirms_without_audit=share(sum(not c.audited for c in confirms), len(confirms)),
        confirms_without_confirmed_action=share(
            sum(not c.action_confirmed for c in confirms), len(confirms)
        ),
        drops=dict(traffic.drops),
    )


def _labels(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({opaque(value, UNKNOWN) for value in values}))


def _counted(values: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _pairs(counts: Mapping[tuple[str, str], int]) -> tuple[Count, ...]:
    return tuple(Count(key=key, count=count) for key, count in sorted(counts.items()))


# ── Rendering ────────────────────────────────────────────────────────────────────────────────


def render_json(report: OpsReport) -> str:
    """`summary.json`: the model as JSON (Decimals as strings, never floats)."""
    return report.model_dump_json(indent=2) + "\n"


def render_markdown(report: OpsReport) -> str:
    """`summary.md`: the same numbers, each with its n."""
    parts = [
        _md_header(report),
        _md_traffic(report.traffic),
        _md_latency(report.latency),
    ]
    if report.design_tags is not None:
        parts.append(_md_tags(report.design_tags))
    if report.cost is not None:
        parts.append(_md_cost(report.cost))
    return "\n".join(parts)


def _usd(value: Decimal) -> str:
    """A dollar amount as fixed-point text (never scientific)."""
    return "$" + ("0" if value.is_zero() else format(value.normalize(), "f"))


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f} ms"


def _share(value: Share) -> str:
    if value.n == 0 or value.low is None or value.high is None:
        return f"{value.k} of {value.n}"
    return f"{value.k} of {value.n} (95 % Wilson {value.low:.1%} to {value.high:.1%})"


def _table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def _map(values: Mapping[str, object]) -> str:
    return ", ".join(f"{key} {value}" for key, value in values.items()) or "none"


def _md_header(report: OpsReport) -> str:
    header = report.header
    lines = [
        f"# Ops report: {header.business_id}",
        "",
        f"Window: {header.since.isoformat()} to {header.until.isoformat()} (end excluded).",
        "",
        *[f"- {label}" for label in header.labels],
        "",
        f"Report code: {header.report_commit or 'unknown'}"
        + (" (with uncommitted changes)" if header.uncommitted_changes else ""),
        "",
        "Configuration (as the report process reads it; `rag_min_score` is provisional): "
        + _map(header.configuration),
        "",
        "Observed in the rows: "
        + (
            "; ".join(
                f"{key} {', '.join(values) or 'none'}" for key, values in header.observed.items()
            )
            or "nothing"
        ),
        "",
    ]
    if header.bootstrap is not None:
        lines += [f"Bootstrap: {_map(header.bootstrap)}.", ""]
    return "\n".join(lines)


def _md_traffic(traffic: TrafficCounts) -> str:
    rows = [
        ("Turns served", f"{traffic.turns} ({traffic.sessions} sessions)"),
        ("Turns by kind", _map(traffic.turns_by_kind)),
        (
            "Where each turn's kind came from (first found: "
            + "; ".join(f"`{source}` {label}" for source, label in KIND_SOURCE_LABELS.items())
            + ")",
            _map(traffic.kind_source),
        ),
        ("Hand-off turns by reason", _map(traffic.handoffs_by_reason)),
        (
            "Timed-out turns (`turn_timeout`, or a `turn` span the bound ended: `timeout`, no"
            " `error_type`)",
            str(traffic.timeouts),
        ),
        ("Router timeouts (`agent_turn`)", str(traffic.router_timeouts)),
        ("Turns without a `widget_turns` row", _share(traffic.turns_without_row)),
        (
            "`widget_turns` rows naming none of the window's traces"
            " (in flight at its start, expired or dropped), of those read"
            " (created in the window or of its traces)",
            f"{traffic.rows_without_trace} of {traffic.turn_rows}",
        ),
        (
            "Rate-limited (429): turns / confirms, never served",
            f"{traffic.rate_limited_turns} / {traffic.rate_limited_confirms}",
        ),
        ("Confirm requests", str(traffic.confirms)),
        ("Confirms without a `tool_audit` confirm row", _share(traffic.confirms_without_audit)),
        (
            "Confirms without a confirmed pending action",
            _share(traffic.confirms_without_confirmed_action),
        ),
        ("Other routes", _map(traffic.other_routes)),
        ("Traces complete", _share(traffic.complete_traces)),
        (
            "Spans / records dropped inside traces",
            f"{traffic.spans_dropped} / {traffic.records_dropped}",
        ),
        ("Stored drops overlapping the window", _drops_text(traffic.drops)),
        ("Malformed traces (not one root)", str(traffic.malformed_traces)),
        ("Root statuses", _map(traffic.root_statuses)),
        ("`agent_turn` by kind / reason", _counts(traffic.agent_turns)),
        ("`tool_call` by phase / outcome", _counts(traffic.tool_calls)),
    ]
    return "## Traffic\n\n" + _table(("What", "Count"), rows)


def _drops_text(drops: Mapping[str, int]) -> str:
    return (
        ", ".join(
            f"{reason} {n} {DROP_UNITS.get(reason, 'unknown units')}" for reason, n in drops.items()
        )
        or "none"
    )


def _counts(counts: Sequence[Count]) -> str:
    return ", ".join(f"{c.key[0]}/{c.key[1]} {c.count}" for c in counts) or "none"


def _interval_text(cell: LatencyCell) -> str:
    """A censored cell's resampled p95s are censored too: its interval says "at least" as its p95
    does (only a cell with a p95 can be censored, so only these two statuses can say it)."""
    interval = cell.interval
    at_least = AT_LEAST_TEXT if cell.p95_at_least_bound else ""
    if interval.status == "computed":
        return f"{_ms(interval.low_ms)} to {_ms(interval.high_ms)}{at_least}"
    if interval.status == "degenerate":
        return f"degenerate (zero width){at_least}"
    return {
        "below_min_n": "none (n < 20)",
        "pending_h2": "pending H2",
        "not_requested": "—",
    }[interval.status]


def _cell_rows(cells: Sequence[LatencyCell], unit: str = "turns") -> list[tuple[str, ...]]:
    return [
        (
            f"{cell.dimension}: {cell.value}",
            f"{cell.turns} {unit}, {cell.sessions} sessions",
            _ms(cell.latency.min_ms),
            _ms(cell.latency.median_ms),
            _ms(cell.latency.max_ms),
            (_ms(cell.latency.p95_ms) if cell.latency.p95_ms is not None else "none (n < 20)")
            + (AT_LEAST_TEXT if cell.p95_at_least_bound else ""),
            _interval_text(cell),
            str(cell.timeouts),
        )
        for cell in cells
    ]


CELL_HEAD: Final = ("Cell", "n", "min", "median", "max", "p95", "p95 interval", "timeouts")


def _md_latency(latency: LatencySection) -> str:
    judged = latency.judged
    lines = [
        "## Latency per turn (server-side)",
        "",
        _table(CELL_HEAD, _cell_rows(latency.cells)),
        "D7 (c), the worse decides: all turns "
        f"{_ms(judged.all_turns_p95_ms)}, answered turns {_ms(judged.answered_turns_p95_ms)},"
        f" judged {_ms(judged.judged_p95_ms)}"
        + (AT_LEAST_TEXT if judged.at_least else "")
        + " (none unless both have n >= 20).",
        "",
        f"Beside the cells: {latency.rate_limited} rate-limited (429),"
        f" {latency.turns_without_session} without a session, router fail-closed hand-offs by"
        f" reason: {_map(latency.fail_closed_by_reason)}.",
        "",
        "### Confirm requests (not turns; no model call)",
        "",
        _table(CELL_HEAD, _cell_rows(latency.confirm_cells, "requests"))
        if latency.confirm_cells
        else "none\n",
    ]
    return "\n".join(lines)


TAG_HEAD: Final = (
    "Design tag",
    "joined",
    "found: turn / confirm / other route / not found",
    "n",
    "min",
    "median",
    "max",
    "p95",
    "p95 interval",
    "timeouts",
    "kinds observed (server)",
)


def _md_tags(section: TagSection) -> str:
    rows = []
    for line in section.tags:
        cell = line.cell
        found = " / ".join(str(line.found[key]) for key in FOUND_AS)
        if cell is None:
            stats: tuple[str, ...] = ("none found", "—", "—", "—", "—", "—", "—")
        else:
            (_, n, low, median, high, p95, interval, timeouts) = _cell_rows((cell,), "requests")[0]
            stats = (n, low, median, high, p95, interval, timeouts)
        rows.append((line.tag, str(line.joined), found, *stats, _map(line.kinds)))
    found_all = ", ".join(f"{key} {section.found[key]}" for key in FOUND_AS)
    return "\n".join(
        [
            "## Latency per scenario design tag (the driver's trace join)",
            "",
            f"Joined turns: {section.joined} ({found_all}). A request of a tag is a widget turn"
            " or a confirm request; p95 only at n >= 20 per tag. No cost per tag.",
            "",
            _table(TAG_HEAD, rows),
        ]
    )


def _stats_text(stats: MoneyStats) -> str:
    return (
        f"mean {_usd(stats.mean_usd)}, median {_usd(stats.median_usd)}, max {_usd(stats.max_usd)}"
    )


def _view_rows(name: str, view: CostView | None) -> list[tuple[str, str]]:
    if view is None:
        return [(name, "no sessions")]
    return [
        (f"{name}: sessions", str(view.sessions)),
        (f"{name}: total (LLM + embedding)", _stats_text(view.total)),
        (f"{name}: LLM only", _stats_text(view.llm_only)),
        (f"{name}: under the target", _share(view.under_target)),
        (f"{name}: lower-bound sessions", f"{view.lower_bound_sessions} of {view.sessions}"),
        (
            f"{name}: upper-bound line",
            f"+ up to {_usd(view.upper_bound_usd)}, {view.maybe_billed_rows} rows"
            f" ({view.unpriced_rows} unpriced)",
        ),
    ]


def _bound_text(bound: Bound) -> str:
    return (
        f"+ up to {_usd(bound.upper_bound_usd)}, {bound.maybe_billed_rows} rows"
        f" ({bound.unpriced_rows} unpriced)"
    )


def _md_cost(cost: CostSection) -> str:
    conv = cost.conversations
    status = {
        "computed": "computed (H1)",
        "pending_h1": "pending H1 (`conversation_costs` is not written yet)",
        "no_sessions": "no sessions in the window",
    }[conv.status]
    conversation_rows = [
        ("Status", status),
        ("Target", f"< {_usd(conv.target_usd)} per session; {conv.under_rule}"),
        ("Sessions with a hand-off (beside the cost)", _share(conv.handoff_share)),
        ("Hand-off sessions by reason", _map(conv.handoff_sessions_by_reason)),
        *_view_rows("All sessions", conv.all_sessions),
        *_view_rows("Sessions with an answered turn", conv.answered_sessions),
        (
            "Confirms / budget refusals / cache hits ($0, counted)",
            f"{conv.confirms} / {conv.refusals} / {conv.cache_hits}",
        ),
        (
            "Stored drops overlapping the window (any session may be short)",
            str(conv.drops_overlapping),
        ),
    ]
    totals = cost.totals
    total_rows = [
        ("LLM", _usd(totals.llm_usd)),
        ("Embedding", _usd(totals.embedding_usd)),
        ("Total" + (" (lower bound)" if totals.lower_bound else ""), _usd(totals.total_usd)),
        (
            "Cost-incomplete rows (created in the window)",
            f"{totals.cost_incomplete} of {totals.rows}",
        ),
        ("Incomplete traces", str(totals.incomplete_traces)),
        ("Stored drops overlapping the window", str(totals.drops_overlapping)),
        ("Upper-bound line", _bound_text(totals.bound)),
        ("KB ingest and reindex", f"{_usd(cost.kb.usd)}, {cost.kb.calls} calls ({cost.kb.label})"),
        ("Rows outside a session (header-seam routes)", str(cost.rows_outside_sessions)),
        (
            "Rows naming none of the window's traces (in flight at its start, expired or dropped)",
            str(cost.rows_without_window_trace),
        ),
    ]
    operations = [
        (
            line.source,
            line.operation,
            line.alias,
            str(line.calls),
            _usd(line.usd),
            str(line.cost_incomplete),
            str(line.cache_hits),
            _bound_text(line.bound) if line.source == "embedding" else "—",
        )
        for line in cost.by_operation
    ]
    intents = [
        (line.intent, str(line.turns), str(line.calls), _usd(line.usd), str(line.cost_incomplete))
        for line in cost.rag_by_intent
    ]
    router = cost.router
    router_rows = [
        ("Routed turns", str(router.routed_turns)),
        ("Fallback rate (`route-intent` called)", _share(router.fallback)),
        ("`route-intent`", f"{router.route_intent_calls} calls, {_usd(router.route_intent_usd)}"),
        ("`agent-route`", f"{router.agent_route_calls} calls, {_usd(router.agent_route_usd)}"),
        ("Double query embedding", _share(router.double_embedded)),
        ("Double query embedding cost", _usd(router.double_embedding_usd)),
    ]
    return "\n".join(
        [
            "## Cost per conversation (owner CLI only)",
            "",
            _table(("What", "Value"), conversation_rows),
            "## Cost per business",
            "",
            _table(("What", "Value"), total_rows),
            "### By operation and alias",
            "",
            _table(
                (
                    "Source",
                    "Operation",
                    "Alias or model",
                    "Calls",
                    "Cost",
                    "Incomplete",
                    "Cache hits",
                    "Upper bound",
                ),
                operations,
            ),
            "### `rag-answer` by the turn's intent",
            "",
            f"Rag-routed turns that reached the model: {_share(cost.rag_reached_model)}.",
            "",
            _table(("Intent", "Answer turns", "Calls", "Cost", "Incomplete"), intents),
            "### Router",
            "",
            _table(("What", "Value"), router_rows),
        ]
    )


# ── The per-tag aggregate committed in a live run folder (kenji 5) ───────────────────────────

TAG_FILE_MD: Final = "tag-latency.md"
TAG_FILE_JSON: Final = "tag-latency.json"


TAG_FILE_LABELS: Final = (
    SYNTHETIC_LABEL,
    SERVER_SIDE_LABEL,
    API_ONLY_LABEL,
    P95_LABEL,
    DROPS_LABEL,
    NO_TARGET_LABEL,
    INTERVAL_LABEL,
    TAGS_LABEL,
)
"""The labels the aggregate keeps, of those its report has (diego 1): none about cost or bounds
on totals (it holds no cost), `INTERVAL_LABEL` only when the report asked for an interval, and
`DROPS_LABEL` because the aggregate counts the window's drops (`TraceCompleteness`)."""
COMPLETENESS_NOTE: Final = (
    "Trace completeness in the window (all its traces, not only the joined ones). A turn whose"
    " root span was lost is `not found`, and a drop cannot be tied to a tag: with any drop here,"
    " a tag's numbers may miss turns."
)


class TraceCompleteness(_Closed):
    """The window's trace completeness, as the report's traffic counts it (diego 1): a committed
    per-tag p95 never stands without the drops that may have thinned it."""

    traces: int
    complete_traces: Share
    spans_dropped: int
    records_dropped: int
    malformed_traces: int
    drops: dict[str, int]
    """Stored drops overlapping the window, by reason (`rows.DROP_UNITS` gives each unit)."""


class TagLatencyFile(_Closed):
    """`tag-latency.json`: what a run folder keeps of the ops report (aggregates only)."""

    synthetic: Literal[True] = True
    business_id: str
    since: AwareDatetime
    until: AwareDatetime
    labels: tuple[str, ...]
    report_commit: str | None
    uncommitted_changes: bool | None
    configuration: dict[str, str]
    bootstrap: dict[str, str] | None
    completeness: TraceCompleteness
    design_tags: TagSection


def tag_file(report: OpsReport) -> TagLatencyFile:
    """The aggregate of a report built with a join (`ValueError` without one)."""
    if report.design_tags is None:
        raise ValueError("the report was built without a join")
    header = report.header
    traffic = report.traffic
    return TagLatencyFile(
        business_id=header.business_id,
        since=header.since,
        until=header.until,
        labels=tuple(label for label in header.labels if label in TAG_FILE_LABELS),
        report_commit=header.report_commit,
        uncommitted_changes=header.uncommitted_changes,
        configuration=header.configuration,
        bootstrap=header.bootstrap,
        completeness=TraceCompleteness(
            traces=traffic.traces,
            complete_traces=traffic.complete_traces,
            spans_dropped=traffic.spans_dropped,
            records_dropped=traffic.records_dropped,
            malformed_traces=traffic.malformed_traces,
            drops=traffic.drops,
        ),
        design_tags=report.design_tags,
    )


def render_tag_json(aggregate: TagLatencyFile) -> str:
    return aggregate.model_dump_json(indent=2) + "\n"


def render_tag_markdown(aggregate: TagLatencyFile) -> str:
    lines = [
        f"# Latency per design tag: {aggregate.business_id} (synthetic)",
        "",
        f"Window: {aggregate.since.isoformat()} to {aggregate.until.isoformat()} (end excluded).",
        "",
        *[f"- {label}" for label in aggregate.labels],
        "",
        f"Report code: {aggregate.report_commit or 'unknown'}"
        + (" (with uncommitted changes)" if aggregate.uncommitted_changes else ""),
        "",
        "Configuration (as the report process reads it; `rag_min_score` is provisional): "
        + _map(aggregate.configuration),
        "",
    ]
    if aggregate.bootstrap is not None:
        lines += [f"Bootstrap: {_map(aggregate.bootstrap)}.", ""]
    complete = aggregate.completeness
    rows = [
        ("Traces complete", _share(complete.complete_traces)),
        (
            "Spans / records dropped inside traces",
            f"{complete.spans_dropped} / {complete.records_dropped}",
        ),
        ("Stored drops overlapping the window", _drops_text(complete.drops)),
        ("Malformed traces (not one root)", str(complete.malformed_traces)),
    ]
    lines += [COMPLETENESS_NOTE, "", _table(("What", "Count"), rows)]
    return "\n".join(lines) + "\n" + _md_tags(aggregate.design_tags)
