"""Cost per conversation and per business (M9 PR 4; D5, D12 (a), D20 (a), O10; kenji 2, 4, 5). Pure.

In the owner CLI only (D20 (a): the admin page shows no cost). Money is `Decimal` throughout.

- **Per conversation** (D5 (a): one widget session). Each session's numbers are H1's
  (`conversation.conversation_costs`); this module only summarises them: mean, median and max of
  the total (LLM plus embedding, question 3) and of LLM only; the share under §6's $0.02 with a
  Wilson interval; the same over sessions with at least one answered turn (D5 add-on); the
  session hand-off share beside it (k of n, by reason), which needs no H1. While H1 is a stub the
  section says "pending H1" and the business-level lines below are still given. H1's results are
  checked to be one per session (else `ReportInputError`: nothing is reported).
- **"Under $0.02" is never a guess.** A session counts as under only when its total is not a lower
  bound, has no unpriced maybe-billed row, and stays under with its upper-bound line added. Stored
  drops overlapping the window are printed beside it (`drops_overlapping`): the report cannot tell
  which session a lost request belonged to.
- **Per business:** totals over every cost row **created** in the window (noah F3: by the row's own
  `created_at`, so a window past the 14-day span retention still totals the 90-day call rows; KB
  included), how many of them name no trace of the window (diego 5: in flight at its start, its
  spans expired, or dropped), cost by operation and alias (D12 (a); labels printed only in a
  code's shape, zara 3), the KB line (ananya C2; "header seam, unverified business", PR 2
  decided (b)), `rag-answer` calls and cost by the turn's intent with "k of n rag-routed turns
  reached the model", and the router: `route-intent` (LLM fallback) and `agent-route` (query
  embedding) cost, the fallback rate, and the double query embedding (a turn that embedded its
  text for the router and again for the search) as a named, measured item (kenji 2, 4).
- **Bounds** (O10, amended by PR 2's review, noah F1): a cost-incomplete row, an incomplete trace
  or a stored drop (`trace_drops`, noah F2 (c)) overlapping the window makes a total a lower bound
  ("k of n"); a maybe-billed embedding row (`EmbeddingCallRow.maybe_billed`) adds
  `embedding_usd(billable_attempts x token_estimate, usd_per_million_tokens)` to the upper-bound
  line, never to the total.
"""

import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from vectapilot_api.agent.routing import ROUTE_OPERATION
from vectapilot_api.evalrun.budget import embedding_usd
from vectapilot_api.evalrun.intervals import wilson_interval
from vectapilot_api.intents.fallback import ROUTER_OPERATION
from vectapilot_api.opsreport.conversation import ConversationCost, SessionRequest
from vectapilot_api.opsreport.rows import (
    KB_OPERATIONS,
    RAG_ANSWER_OPERATION,
    EmbeddingCallRow,
    LlmCallRow,
    ReportRows,
    ReportWindow,
)
from vectapilot_api.opsreport.traffic import (
    NONE,
    UNKNOWN,
    ReportInputError,
    Traffic,
    Turn,
    opaque,
)
from vectapilot_api.retrieval.search import SEARCH_OPERATION

TARGET_USD: Final = Decimal("0.02")
"""Business-context §6: cost per conversation < $0.02."""
MEAN_USD_QUANTUM: Final = Decimal("1E-10")
"""A mean is rounded half to even to this (as M1's summary); every sum stays exact."""
FALLBACK_DECIDED_BY: Final = frozenset({"llm", "classifier_kept", "fail_closed"})
"""The router steps that called the `route-intent` fallback (`intents.decide.DecidedBy`)."""
UNDER_RULE: Final = (
    "a session counts as under the target only if its total is not a lower bound, it has no"
    " unpriced maybe-billed row, and it stays under with its upper-bound line added"
)
KB_LABEL: Final = "header seam, unverified business (PR 2, decided (b)); never in cost per session"

CostsFn = Callable[
    [Sequence[SessionRequest], Sequence[LlmCallRow], Sequence[EmbeddingCallRow]],
    tuple[ConversationCost, ...],
]
"""H1's shape (`conversation.conversation_costs`)."""


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Share(_Closed):
    """k of n with its 95 % Wilson interval (none for n = 0)."""

    k: int
    n: int
    low: float | None
    high: float | None


def share(k: int, n: int) -> Share:
    if n == 0:
        return Share(k=0, n=0, low=None, high=None)
    interval = wilson_interval(k, n)
    return Share(k=k, n=n, low=interval.low, high=interval.high)


class MoneyStats(_Closed):
    mean_usd: Decimal
    median_usd: Decimal
    max_usd: Decimal


class CostView(_Closed):
    """One population of sessions (all, or those with an answered turn)."""

    sessions: int
    total: MoneyStats
    llm_only: MoneyStats
    under_target: Share
    lower_bound_sessions: int
    upper_bound_usd: Decimal
    maybe_billed_rows: int
    unpriced_rows: int


class ConversationSection(_Closed):
    status: Literal["computed", "pending_h1", "no_sessions"]
    target_usd: Decimal
    under_rule: str
    all_sessions: CostView | None
    answered_sessions: CostView | None
    """Sessions with at least one answered turn (D5 add-on, kenji 5)."""
    handoff_share: Share
    """Sessions with at least one hand-off turn (k of n sessions with a request in the window),
    printed beside the cost (D5 add-on)."""
    handoff_sessions_by_reason: dict[str, int]
    confirms: int
    refusals: int
    cache_hits: int
    drops_overlapping: int
    """`trace_drops` rows overlapping the window: a lost request may have been any session's, so
    with any, every session's total may be short."""


class Bound(_Closed):
    """The upper-bound line: maybe-billed embedding rows, never inside a total (ananya B4, noah
    F1)."""

    maybe_billed_rows: int
    upper_bound_usd: Decimal
    unpriced_rows: int


class OperationLine(_Closed):
    source: Literal["llm", "embedding"]
    operation: str
    alias: str
    """The LLM alias, or the embedding model that answered (`unknown` when none did)."""
    calls: int
    usd: Decimal
    cost_incomplete: int
    cache_hits: int
    bound: Bound


class Totals(_Closed):
    llm_usd: Decimal
    embedding_usd: Decimal
    total_usd: Decimal
    rows: int
    """Cost rows created in the window (noah F3)."""
    cost_incomplete: int
    incomplete_traces: int
    drops_overlapping: int
    """`trace_drops` rows overlapping the window (noah F2 (c))."""
    lower_bound: bool
    bound: Bound


class KbLine(_Closed):
    label: str
    calls: int
    usd: Decimal
    cost_incomplete: int
    bound: Bound


class IntentLine(_Closed):
    intent: str
    turns: int
    calls: int
    usd: Decimal
    cost_incomplete: int


class RouterCost(_Closed):
    routed_turns: int
    """Turns with a router decision (`agent_router = on`)."""
    fallback: Share
    """Routed turns whose decision called the `route-intent` fallback (k of n). Never compared
    with M4's offline rate as the same quantity (kenji 4)."""
    route_intent_calls: int
    route_intent_usd: Decimal
    agent_route_calls: int
    agent_route_usd: Decimal
    double_embedded: Share
    """Routed answer turns whose trace embedded the text for the router and again for the
    search (k of n): the named, measured double query embedding."""
    double_embedding_usd: Decimal
    """The router's embedding cost on those turns: what reusing one embedding could save."""


class CostSection(_Closed):
    conversations: ConversationSection
    totals: Totals
    by_operation: tuple[OperationLine, ...]
    kb: KbLine
    rows_outside_sessions: int
    """Cost rows created in the window whose stored trace is no widget request of a session (a
    `/v1/agent` or `/v1/answer` request through the header seam): in the totals, never in cost per
    session."""
    rows_without_window_trace: int
    """Cost rows created in the window with a trace id that names none of the window's traces (diego
    5): in flight at the window's start (its root started before it), its spans expired, or the
    trace was dropped. In the totals, never in cost per session (noah F3)."""
    rag_by_intent: tuple[IntentLine, ...]
    rag_reached_model: Share
    """Answer turns whose `rag_answer` called the model (k of n rag-routed turns, kenji 2)."""
    router: RouterCost


def session_requests(traffic: Traffic) -> tuple[SessionRequest, ...]:
    """H1's input: every turn and confirm request with a session, in trace order."""
    requests = [
        SessionRequest(
            session_id=turn.session_id,
            trace_id=turn.trace_id,
            kind="turn",
            handoff_reason=turn.reason if turn.kind == "handoff" else None,
            trace_complete=turn.complete,
        )
        for turn in traffic.turns
        if turn.session_id is not None
    ]
    requests += [
        SessionRequest(
            session_id=confirm.session_id,
            trace_id=confirm.trace_id,
            kind="confirm",
            handoff_reason=None,
            trace_complete=confirm.complete,
        )
        for confirm in traffic.confirms
        if confirm.session_id is not None
    ]
    return tuple(sorted(requests, key=lambda request: request.trace_id))


def cost_section(
    rows: ReportRows, traffic: Traffic, costs: CostsFn, window: ReportWindow
) -> CostSection:
    requests = session_requests(traffic)
    session_traces = {request.trace_id for request in requests}
    stored_traces = {span.trace_id for span in rows.spans}
    incomplete = traffic.traces - traffic.complete_traces
    llm_in = [row for row in rows.llm_calls if window.holds(row.created_at)]
    embedding_in = [row for row in rows.embedding_calls if window.holds(row.created_at)]
    traces_in = [*_traces(llm_in), *_traces(embedding_in)]
    return CostSection(
        conversations=_conversations(rows, traffic, requests, costs),
        totals=_totals(llm_in, embedding_in, incomplete, len(rows.drops)),
        by_operation=_by_operation(llm_in, embedding_in),
        kb=_kb(embedding_in),
        rows_outside_sessions=sum(
            trace is not None and trace in stored_traces and trace not in session_traces
            for trace in traces_in
        ),
        rows_without_window_trace=sum(
            trace is not None and trace not in stored_traces for trace in traces_in
        ),
        rag_by_intent=_rag_by_intent(rows.llm_calls, traffic.turns),
        rag_reached_model=share(
            sum(turn.model_called is True for turn in traffic.turns),
            sum(turn.model_called is not None for turn in traffic.turns),
        ),
        router=_router(rows, traffic.turns),
    )


def _traces(rows: Iterable[LlmCallRow | EmbeddingCallRow]) -> list[str | None]:
    return [row.trace_id for row in rows]


# ── Per conversation ─────────────────────────────────────────────────────────────────────────


def _conversations(
    rows: ReportRows, traffic: Traffic, requests: Sequence[SessionRequest], costs: CostsFn
) -> ConversationSection:
    sessions = {request.session_id for request in requests}
    by_session: dict[object, list[Turn]] = defaultdict(list)
    for turn in traffic.turns:
        if turn.session_id is not None:
            by_session[turn.session_id].append(turn)
    handoff_reasons: Counter[str] = Counter()
    for turns in by_session.values():
        handoff_reasons.update({turn.reason or UNKNOWN for turn in turns if turn.kind == "handoff"})
    with_handoff = sum(any(t.kind == "handoff" for t in turns) for turns in by_session.values())
    handoff_share = share(with_handoff, len(sessions))  # the same sessions as the cost
    by_reason = dict(sorted(handoff_reasons.items()))

    def section(
        status: Literal["computed", "pending_h1", "no_sessions"],
        results: Sequence[ConversationCost] = (),
        answered: frozenset[object] = frozenset(),
    ) -> ConversationSection:
        return ConversationSection(
            status=status,
            target_usd=TARGET_USD,
            under_rule=UNDER_RULE,
            all_sessions=_view(results),
            answered_sessions=_view([r for r in results if r.session_id in answered]),
            handoff_share=handoff_share,
            handoff_sessions_by_reason=by_reason,
            confirms=sum(result.confirms for result in results),
            refusals=sum(result.refusals for result in results),
            cache_hits=sum(result.cache_hits for result in results),
            drops_overlapping=len(rows.drops),
        )

    if not requests:
        return section("no_sessions")
    try:
        results = costs(requests, rows.llm_calls, rows.embedding_calls)
    except NotImplementedError:
        return section("pending_h1")
    if sorted(str(r.session_id) for r in results) != sorted(str(s) for s in sessions):
        raise ReportInputError("conversation_costs: not one result per session; nothing reported")
    answered = frozenset(
        session for session, turns in by_session.items() if any(t.answered for t in turns)
    )
    return section("computed", results, answered)


def _view(results: Sequence[ConversationCost]) -> CostView | None:
    if not results:
        return None
    return CostView(
        sessions=len(results),
        total=_stats([result.total_usd for result in results]),
        llm_only=_stats([result.llm_usd for result in results]),
        under_target=share(sum(_surely_under(result) for result in results), len(results)),
        lower_bound_sessions=sum(result.is_lower_bound for result in results),
        upper_bound_usd=sum((result.upper_bound_usd for result in results), Decimal(0)),
        maybe_billed_rows=sum(result.maybe_billed_rows for result in results),
        unpriced_rows=sum(result.unpriced_rows for result in results),
    )


def _surely_under(result: ConversationCost) -> bool:
    return (
        not result.is_lower_bound
        and result.unpriced_rows == 0
        and result.total_usd + result.upper_bound_usd < TARGET_USD
    )


def _stats(values: Sequence[Decimal]) -> MoneyStats:
    mean = (sum(values, Decimal(0)) / len(values)).quantize(MEAN_USD_QUANTUM, ROUND_HALF_EVEN)
    return MoneyStats(mean_usd=mean, median_usd=statistics.median(values), max_usd=max(values))


# ── Per business ─────────────────────────────────────────────────────────────────────────────


def row_bound(row: EmbeddingCallRow) -> Decimal | None:
    """What a maybe-billed row may have cost beyond `cost_usd` (noah F1): its billable attempts at
    its token bound, at its stored price; None without a price. $0 for any other row."""
    if not row.maybe_billed:
        return Decimal(0)
    if row.usd_per_million_tokens is None:
        return None
    return embedding_usd(row.billable_attempts * row.token_estimate, row.usd_per_million_tokens)


def _bound(rows: Iterable[EmbeddingCallRow]) -> Bound:
    maybe_billed = [row for row in rows if row.maybe_billed]
    bounds = [row_bound(row) for row in maybe_billed]
    return Bound(
        maybe_billed_rows=len(maybe_billed),
        upper_bound_usd=sum((bound for bound in bounds if bound is not None), Decimal(0)),
        unpriced_rows=sum(bound is None for bound in bounds),
    )


def _totals(
    llm_calls: Sequence[LlmCallRow],
    embedding_calls: Sequence[EmbeddingCallRow],
    incomplete: int,
    drops: int,
) -> Totals:
    llm = sum((row.cost_usd for row in llm_calls), Decimal(0))
    embedding = sum((row.cost_usd for row in embedding_calls), Decimal(0))
    cost_incomplete = sum(not row.cost_complete for row in llm_calls) + sum(
        not row.cost_complete for row in embedding_calls
    )
    return Totals(
        llm_usd=llm,
        embedding_usd=embedding,
        total_usd=llm + embedding,
        rows=len(llm_calls) + len(embedding_calls),
        cost_incomplete=cost_incomplete,
        incomplete_traces=incomplete,
        drops_overlapping=drops,
        lower_bound=cost_incomplete > 0 or incomplete > 0 or drops > 0,
        bound=_bound(embedding_calls),
    )


def _by_operation(
    llm_calls: Sequence[LlmCallRow], embedding_calls: Sequence[EmbeddingCallRow]
) -> tuple[OperationLine, ...]:
    llm_groups: dict[tuple[str, str], list[LlmCallRow]] = defaultdict(list)
    for llm_row in llm_calls:
        llm_groups[opaque(llm_row.operation, NONE), opaque(llm_row.alias, UNKNOWN)].append(llm_row)
    embedding_groups: dict[tuple[str, str], list[EmbeddingCallRow]] = defaultdict(list)
    for embedding_row in embedding_calls:
        key = (
            opaque(embedding_row.operation, UNKNOWN),
            opaque(embedding_row.model_answered, UNKNOWN),
        )
        embedding_groups[key].append(embedding_row)
    no_bound = Bound(maybe_billed_rows=0, upper_bound_usd=Decimal(0), unpriced_rows=0)
    lines = [
        OperationLine(
            source="llm",
            operation=operation,
            alias=alias,
            calls=len(group),
            usd=sum((row.cost_usd for row in group), Decimal(0)),
            cost_incomplete=sum(not row.cost_complete for row in group),
            cache_hits=sum(row.cache_hit for row in group),
            bound=no_bound,
        )
        for (operation, alias), group in sorted(llm_groups.items())
    ]
    lines += [
        OperationLine(
            source="embedding",
            operation=operation,
            alias=model,
            calls=len(group),
            usd=sum((row.cost_usd for row in group), Decimal(0)),
            cost_incomplete=sum(not row.cost_complete for row in group),
            cache_hits=0,
            bound=_bound(group),
        )
        for (operation, model), group in sorted(embedding_groups.items())
    ]
    return tuple(lines)


def _kb(embedding_calls: Sequence[EmbeddingCallRow]) -> KbLine:
    kb = [row for row in embedding_calls if row.trace_id is None and row.operation in KB_OPERATIONS]
    return KbLine(
        label=KB_LABEL,
        calls=len(kb),
        usd=sum((row.cost_usd for row in kb), Decimal(0)),
        cost_incomplete=sum(not row.cost_complete for row in kb),
        bound=_bound(kb),
    )


def _rag_by_intent(
    llm_calls: Sequence[LlmCallRow], turns: Sequence[Turn]
) -> tuple[IntentLine, ...]:
    """`rag-answer` calls and cost by the turn's intent (D12 (a), kenji 2): `none` while the router
    is off (no intent is decided)."""
    intent_of = {turn.trace_id: turn.intent or NONE for turn in turns if turn.kind == "answer"}
    turns_by_intent = Counter(intent_of.values())
    calls: dict[str, list[LlmCallRow]] = defaultdict(list)
    for row in llm_calls:
        trace = row.trace_id
        if row.operation == RAG_ANSWER_OPERATION and trace is not None and trace in intent_of:
            calls[intent_of[trace]].append(row)
    return tuple(
        IntentLine(
            intent=intent,
            turns=turns_by_intent[intent],
            calls=len(calls[intent]),
            usd=sum((row.cost_usd for row in calls[intent]), Decimal(0)),
            cost_incomplete=sum(not row.cost_complete for row in calls[intent]),
        )
        for intent in sorted(turns_by_intent)
    )


def _router(rows: ReportRows, turns: Sequence[Turn]) -> RouterCost:
    routed = [turn for turn in turns if turn.decided_by is not None]
    route_intent = [row for row in rows.llm_calls if row.operation == ROUTER_OPERATION]
    agent_route = [row for row in rows.embedding_calls if row.operation == ROUTE_OPERATION]
    searched = {row.trace_id for row in rows.embedding_calls if row.operation == SEARCH_OPERATION}
    routed_answers = {turn.trace_id for turn in routed if turn.kind == "answer"}
    doubled = routed_answers & searched & {row.trace_id for row in agent_route}
    return RouterCost(
        routed_turns=len(routed),
        fallback=share(sum(turn.decided_by in FALLBACK_DECIDED_BY for turn in routed), len(routed)),
        route_intent_calls=len(route_intent),
        route_intent_usd=sum((row.cost_usd for row in route_intent), Decimal(0)),
        agent_route_calls=len(agent_route),
        agent_route_usd=sum((row.cost_usd for row in agent_route), Decimal(0)),
        double_embedded=share(len(doubled), len(routed_answers)),
        double_embedding_usd=sum(
            (row.cost_usd for row in agent_route if row.trace_id in doubled), Decimal(0)
        ),
    )
