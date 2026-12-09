"""Fixture rows for the ops report (M9 PR 4), shaped by PR 2's migration 0012 (`opsreport.rows`;
every column name here is one `reader.COLUMNS` reads, compared with 0012 by test_pr2_alignment.py).

Every value is synthetic and made up to exercise a rule: no number here is a measurement. Ids are
built from small integers, so a test can search a rendered report for every id it planted.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from vectapilot_api.opsreport.conversation import ConversationCost, SessionRequest
from vectapilot_api.opsreport.interval import LatencyInterval
from vectapilot_api.opsreport.rows import (
    ROOT_SPAN,
    WIDGET_CONFIRM_ROUTE,
    WIDGET_MESSAGES_ROUTE,
    ConfirmAuditRow,
    ConfirmedTraceRow,
    DropRow,
    EmbeddingCallRow,
    LlmCallRow,
    ReportRows,
    ReportWindow,
    SpanRow,
    TurnRow,
)

BUSINESS: Final = "sunrise-clinic"
OTHER_BUSINESS: Final = "paws-and-co"
T0: Final = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
WINDOW: Final = ReportWindow(since=T0 - timedelta(hours=1), until=T0 + timedelta(days=1))


def trace_id(n: int) -> str:
    return f"{n:032x}"


def span_id(n: int) -> str:
    return f"{n:016x}"


def session(n: int) -> UUID:
    return UUID(int=n)


@dataclass(frozen=True)
class Built:
    """One request's stored rows."""

    trace: str
    spans: tuple[SpanRow, ...]
    row: TurnRow | None = None


def root(
    n: int,
    *,
    ms: float,
    route: str = WIDGET_MESSAGES_ROUTE,
    session_n: int | None = None,
    http_status: int = 200,
    status: str = "ok",
    lost_spans: int = 0,
    lost_records: int = 0,
    business: str = BUSINESS,
) -> SpanRow:
    attrs: dict[str, object] = {"route": route, "method": "POST", "http_status": http_status}
    if lost_spans:
        attrs["spans_dropped"] = lost_spans
    if lost_records:
        attrs["records_dropped"] = lost_records
    return SpanRow(
        business_id=business,
        trace_id=trace_id(n),
        span_id=span_id(n * 100),
        parent_span_id=None,
        name=ROOT_SPAN,
        session_id=None if session_n is None else session(session_n),
        started_at=T0 + timedelta(seconds=n),
        duration_ms=ms,
        status=status,
        attrs=attrs,
        seq=0,
    )


def child(
    n: int,
    k: int,
    name: str,
    attrs: dict[str, object],
    *,
    business: str = BUSINESS,
    status: str = "ok",
) -> SpanRow:
    """A record's span (`approximate`, as PR 2 stores them), `k`-th to reach the buffer. Its wall
    clock runs backwards with `k` on purpose: the report orders spans by `seq`, never by it."""
    return SpanRow(
        business_id=business,
        trace_id=trace_id(n),
        span_id=span_id(n * 100 + k),
        parent_span_id=span_id(n * 100),
        name=name,
        session_id=None,
        started_at=T0 + timedelta(seconds=n, milliseconds=100 - k),
        duration_ms=1.0,
        status=status,
        attrs=attrs,
        seq=k,
        start_offset_ms=float(100 - k),
        approximate=True,
    )


def turn(
    n: int,
    *,
    session_n: int,
    ms: float,
    kind: str = "handoff",
    reason: str | None = "guard_error",
    outcome: str | None = None,
    abstain: str | None = None,
    model_called: bool | None = None,
    decided_by: str | None = None,
    intent: str | None = None,
    routing: str | None = None,
    router_timeout: bool = False,
    with_row: bool = True,
    with_agent: bool = True,
    http_status: int = 200,
    lost_records: int = 0,
    channel: str = "web",
    ui_language: str = "en",
    business: str = BUSINESS,
) -> Built:
    """A widget turn: its root, an `agent_turn` span (unless `with_agent` is False), a
    `rag_answer` span for an answer, and its `widget_turns` row (unless `with_row` is False)."""
    spans = [
        root(
            n,
            ms=ms,
            session_n=session_n,
            http_status=http_status,
            lost_records=lost_records,
            business=business,
        )
    ]
    if with_agent:
        agent: dict[str, object] = {
            "kind": kind,
            "reason": reason,
            "router_timeout": router_timeout,
        }
        for key, value in (
            ("decided_by", decided_by),
            ("intent", intent),
            ("routing", routing),
            ("prompt_version", "agent-step.1"),
        ):
            if value is not None:
                agent[key] = value
        spans.append(child(n, 1, "agent_turn", agent, business=business))
    if kind == "answer":
        answer: dict[str, object] = {"outcome": outcome, "min_score": 0.3}
        if abstain is not None:
            answer["reason"] = abstain
        if model_called is not None:
            answer["model_called"] = model_called
        spans.append(child(n, 2, "rag_answer", answer, business=business))
    row = (
        TurnRow(
            business_id=business,
            session_id=session(session_n),
            trace_id=trace_id(n),
            kind=kind,
            reason=reason if kind == "handoff" else None,
            answer_outcome=(outcome if outcome in ("answered", "dont_know", "handoff") else None)
            if kind == "answer"
            else None,
            channel=channel,
            ui_language=ui_language,
        )
        if with_row and http_status != 429
        else None
    )
    return Built(trace=trace_id(n), spans=tuple(spans), row=row)


def confirm(
    n: int,
    *,
    session_n: int,
    ms: float,
    outcome: str | None = "executed",
    http_status: int = 200,
) -> Built:
    spans = [
        root(n, ms=ms, route=WIDGET_CONFIRM_ROUTE, session_n=session_n, http_status=http_status)
    ]
    if outcome is not None:
        spans.append(
            child(n, 1, "tool_call", {"phase": "confirm", "outcome": outcome, "tool": "book"})
        )
    return Built(trace=trace_id(n), spans=tuple(spans))


def llm(
    trace: str | None,
    usd: str,
    *,
    operation: str | None = "rag-answer",
    alias: str = "large",
    complete: bool = True,
    cache_hit: bool = False,
    model: str | None = "model-large",
    business: str = BUSINESS,
    created_at: datetime = T0,
) -> LlmCallRow:
    return LlmCallRow(
        business_id=business,
        trace_id=trace,
        operation=operation,
        alias=alias,
        model_answered=model,
        catalog_version="catalog-1",
        cost_usd=Decimal(usd),
        cost_complete=complete,
        cache_hit=cache_hit,
        created_at=created_at,
    )


def emb(
    trace: str | None,
    usd: str,
    *,
    operation: str = "kb-search",
    reported: int | None = 10,
    estimate: int = 20,
    price: str | None = "0.06",
    complete: bool | None = None,
    model: str | None = "voyage-4",
    outcome: str | None = None,
    attempts: int = 1,
    retries: int = 0,
    business: str = BUSINESS,
    created_at: datetime = T0,
) -> EmbeddingCallRow:
    """An `embedding_calls` row. Unless given: the outcome is `ok` when tokens were reported and
    `deadline_exceeded` (maybe billed) when not, and `cost_complete` is what PR 2's writer stores
    (`price is not None and not maybe billed`)."""
    row = EmbeddingCallRow(
        business_id=business,
        trace_id=trace,
        operation=operation,
        model_answered=model if reported is not None else None,
        outcome=outcome or ("ok" if reported is not None else "deadline_exceeded"),
        token_estimate=estimate,
        reported_tokens=reported,
        attempts=attempts,
        retries=retries,
        cost_usd=Decimal(usd),
        cost_complete=True,
        usd_per_million_tokens=None if price is None else Decimal(price),
        created_at=created_at,
    )
    writer = price is not None and not row.maybe_billed
    return replace(row, cost_complete=writer if complete is None else complete)


def drop(
    reason: str = "queue_full",
    count: int = 1,
    *,
    business: str = BUSINESS,
    first_at: datetime = T0,
    last_at: datetime = T0,
) -> DropRow:
    """A `trace_drops` row (0012)."""
    return DropRow(
        business_id=business, reason=reason, count=count, first_at=first_at, last_at=last_at
    )


@dataclass(frozen=True)
class Planted:
    """Extra rows beside the requests' spans and turn rows."""

    llm_calls: tuple[LlmCallRow, ...] = ()
    embedding_calls: tuple[EmbeddingCallRow, ...] = ()
    turns: tuple[TurnRow, ...] = ()
    audits: tuple[ConfirmAuditRow, ...] = ()
    confirmed: tuple[ConfirmedTraceRow, ...] = ()
    drops: tuple[DropRow, ...] = ()


def rows_of(built: Iterable[Built], planted: Planted | None = None) -> ReportRows:
    extra = planted or Planted()
    requests = list(built)
    return ReportRows(
        spans=tuple(span for request in requests for span in request.spans),
        llm_calls=extra.llm_calls,
        embedding_calls=extra.embedding_calls,
        turns=tuple(r.row for r in requests if r.row is not None) + extra.turns,
        confirm_audits=extra.audits,
        confirmed_traces=extra.confirmed,
        drops=extra.drops,
    )


def audit(trace: str, outcome: str = "executed", business: str = BUSINESS) -> ConfirmAuditRow:
    return ConfirmAuditRow(business_id=business, trace_id=trace, outcome=outcome)


def confirmed(trace: str, business: str = BUSINESS) -> ConfirmedTraceRow:
    """A `pending_actions` row naming `trace` as its confirm's (only its business and trace)."""
    return ConfirmedTraceRow(business_id=business, trace_id=trace)


def pending_costs(
    requests: Sequence[SessionRequest],
    llm_calls: Sequence[LlmCallRow],
    embedding_calls: Sequence[EmbeddingCallRow],
) -> tuple[ConversationCost, ...]:
    """A stand-in for H1 while it is a stub, so the team's tests never run (or wait for) the real
    one: they keep passing, unchanged, when H1 lands."""
    raise NotImplementedError("stand-in: H1 pending")


def pending_interval(sessions: Sequence[Sequence[float]]) -> LatencyInterval | None:
    """A stand-in that raises as H2's stub did (H2 is written since 2026-12-08): it keeps the
    report's "pending H2" seam tested, and the team's tests independent of the bootstrap."""
    raise NotImplementedError("stand-in: H2 pending")
