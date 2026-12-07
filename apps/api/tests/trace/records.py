"""Sample records and traces for M9 PR 2's tests: each of the seven records as its log line carries
it (the shapes `gateway`, `embeddings.runner`, `answer.service`, `agent.service`, `guards.types`,
`tools.executor` / `actions.audit` and `extraction.service` write), and a finished trace holding
them. Synthetic ids only.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from vectapilot_api.embeddings.runner import EmbeddingCallRecord
from vectapilot_api.gateway.types import CallRecord
from vectapilot_api.trace.types import (
    BusinessRecords,
    FinishedTrace,
    RecordEntry,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
)

BUSINESS: Final = "paws-and-co"
OTHER: Final = "sunrise-clinic"
TRACE_ID: Final = "4bf92f3577b34da6a3ce929d0e0e4736"
ROOT_ID: Final = "00f067aa0ba902b7"
TURN_ID: Final = "b7ad6b7169203331"
SESSION: Final = UUID("5e551011-0000-4000-8000-0000000000a1")
ACTION: Final = UUID("ac710000-0000-4000-8000-0000000000c1")
STARTED: Final = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
ROUTER_SHA: Final = "a" * 64
GUIDANCE: Final = "Call the clinic on +91 00000 20777 now."
"""Configured guidance text: a guard record carries it, a span never may (O1)."""


def llm_call(business: str = BUSINESS, trace_id: str | None = TRACE_ID) -> dict[str, object]:
    record = CallRecord(
        business_id=business,
        alias="large",
        model_requested="claude-model-1",
        model_answered="claude-model-1",
        catalog_version="2026-10-21",
        inference_geo="global",
        outcome="ok",
        stop_reason="end_turn",
        attempts=1,
        retries=0,
        repairs=0,
        attempt_timeouts=0,
        input_tokens=1200,
        output_tokens=80,
        cache_read_tokens=0,
        cache_write_5m_tokens=0,
        cache_write_1h_tokens=0,
        cost_usd="0.0042",
        cost_complete=True,
        cache_hit=False,
        latency_ms=812.5,
        request_ids=("req_011CTest",),
        trace_id=trace_id,
        operation="rag-answer",
    )
    return record.model_dump(mode="json")


def embedding_call(
    business: str = BUSINESS,
    trace_id: str | None = TRACE_ID,
    *,
    operation: str = "rag-search",
    reported: int | None = 120_000,
    answered: str | None = "voyage-4",
    requested: str = "voyage-4",
    latency_ms: float = 40.0,
    outcome: str | None = None,
    attempts: int = 1,
) -> dict[str, object]:
    """One embedding call's record; `outcome` defaults to `ok` with reported tokens and
    `transient_exhausted` without, `retries` is `attempts - 1` (as the runner writes it)."""
    record = EmbeddingCallRecord(
        business_id=business,
        operation=operation,
        input_type="query",
        model_requested=requested,
        model_answered=answered,
        outcome=outcome or ("ok" if reported is not None else "transient_exhausted"),
        inputs=1,
        token_estimate=130_000,
        reported_tokens=reported,
        attempts=attempts,
        retries=max(attempts - 1, 0),
        latency_ms=latency_ms,
        trace_id=trace_id,
    )
    return record.model_dump(mode="json")


def rag_answer(trace_id: str = TRACE_ID) -> dict[str, object]:
    return {
        "record_version": 1,
        "business_id": BUSINESS,
        "trace_id": trace_id,
        "prompt_version": "rag-answer.1",
        "outcome": "answered",
        "reason": None,
        "error": None,
        "hits": 4,
        "evidence": 2,
        "cited": 1,
        "top_score": 0.82,
        "min_score": 0.3,
        "model_called": True,
        "latency_ms": 900.0,
    }


def agent_turn(trace_id: str = TRACE_ID, kind: str = "confirmation_required") -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": trace_id,
        "prompt_version": "agent-step.1",
        "routing": "on",
        "kind": kind,
        "reason": "safety_floor_off" if kind == "handoff" else None,
        "priority": "urgent" if kind == "handoff" else None,
        "intent": "action_request",
        "decided_by": "classifier",
        "router_artifact": ROUTER_SHA,
        "router_timeout": False,
        "tool": "book" if kind == "confirmation_required" else None,
        "action_id": str(ACTION) if kind == "confirmation_required" else None,
        "steps": 2,
        "error": "RuntimeError" if kind == "error" else None,
        "latency_ms": 1500.0,
    }


def guard(trace_id: str = TRACE_ID, action: str = "handoff") -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": trace_id,
        "route": "widget_messages",
        "rules_version": "b" * 64,
        "action": action,
        "decided_by": "red_flag:emergency",
        "priority": "urgent",
        "guidance": [GUIDANCE],
        "checks": ["clean", "red_flag"],
        "findings": {"red_flag": 1},
        "invisible": 2,
        "error_type": None,
        "reserved_micro_usd": 1200,
        "settled_micro_usd": 900,
        "budget_refused": 0,
        "withheld_action_id": None,
        "durations_ms": {"clean": 0.5, "red_flag": 1.25},
    }


def tool_call(trace_id: str = TRACE_ID) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "tool": "book",
        "kind": "write",
        "phase": "propose",
        "outcome": "proposed",
        "duration_ms": 12.0,
        "trace_id": trace_id,
        "action_id": str(ACTION),
        "audited": True,
    }


def extraction(trace_id: str = TRACE_ID) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": trace_id,
        "kind": "pet_intake",
        "template_version": 1,
        "prompt_version": "extract-fields.1",
        "rules_version": "extraction-rules.1",
        "status": "needs_review",
        "refused": None,
        "failure": None,
        "error": None,
        "pages": 1,
        "image_pages": 0,
        "fields": 3,
        "by_status": {"review": 1, "accepted": 2},
        "by_level": {"high": 2, "medium": 1},
        "by_reason": {"always_review": 1},
        "routing_invariant": 0,
        "withheld": 0,
        "unverified": 0,
        "signal_errors": 0,
        "signal_error_types": [],
        "duration_ms": 300.0,
    }


SAMPLES: Final[dict[RecordKind, Callable[[], dict[str, object]]]] = {
    RecordKind.LLM_CALL: llm_call,
    RecordKind.EMBEDDING_CALL: embedding_call,
    RecordKind.RAG_ANSWER: rag_answer,
    RecordKind.AGENT_TURN: agent_turn,
    RecordKind.GUARD: guard,
    RecordKind.TOOL_CALL: tool_call,
    RecordKind.EXTRACTION: extraction,
}


def entry(
    kind: RecordKind,
    fields: dict[str, object] | None = None,
    *,
    emitted_ms: float = 2_000.0,
    seq: int = 2,
    parent: str = TURN_ID,
) -> RecordEntry:
    return RecordEntry(
        kind=kind,
        parent_span_id=parent,
        emitted_offset_ms=emitted_ms,
        fields=SAMPLES[kind]() if fields is None else fields,
        seq=seq,
    )


def root(status: SpanStatus = SpanStatus.OK) -> Span:
    return Span(
        span_id=ROOT_ID,
        parent_span_id=None,
        name=SpanName.HTTP_REQUEST,
        started_at=STARTED,
        start_offset_ms=0.0,
        duration_ms=2_500.0,
        status=status,
        attrs={"route": "/v1/widget/messages", "method": "POST", "http_status": 200},
    )


def turn_span() -> Span:
    return Span(
        span_id=TURN_ID,
        parent_span_id=ROOT_ID,
        name=SpanName.TURN,
        started_at=STARTED,
        start_offset_ms=5.0,
        duration_ms=2_400.0,
        status=SpanStatus.HANDOFF,
        attrs={"kind": "handoff"},
        seq=1,
    )


def finished(
    *records: RecordEntry, business: str = BUSINESS, session: UUID | None = SESSION
) -> FinishedTrace:
    return FinishedTrace(business, TRACE_ID, session, (root(), turn_span()), tuple(records))


def kb_records(business: str = BUSINESS, n: int = 2, dropped: int = 0) -> BusinessRecords:
    records = tuple(
        RecordEntry(
            kind=RecordKind.EMBEDDING_CALL,
            parent_span_id=ROOT_ID,
            emitted_offset_ms=10.0 * (i + 1),
            fields=embedding_call(business, None, operation="kb-ingest", answered="voyage-4"),
            seq=i + 1,
        )
        for i in range(n)
    )
    return BusinessRecords(business, records, records_dropped=dropped)
