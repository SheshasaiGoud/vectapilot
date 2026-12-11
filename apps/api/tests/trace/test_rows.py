"""M9 PR 2: from a finished request to the rows the writer stores (O1, O5, O8, O10, D3 (a), D4 (a),
leo 6, ananya B4). Pure: no database.
"""

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import pytest

from tests.trace.records import (
    ACTION,
    BUSINESS,
    GUIDANCE,
    OTHER,
    ROOT_ID,
    ROUTER_SHA,
    SAMPLES,
    SESSION,
    STARTED,
    TRACE_ID,
    TURN_ID,
    agent_turn,
    embedding_call,
    entry,
    finished,
    kb_records,
    llm_call,
)
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.runner import EmbeddingCallRecord
from vectapilot_api.evalrun import budget
from vectapilot_api.gateway.types import CallOutcome, CallRecord
from vectapilot_api.kb.service import INGEST_OPERATION, REINDEX_OPERATION
from vectapilot_api.trace import rows
from vectapilot_api.trace.rows import (
    DEFAULT_RETENTION,
    DURATION_FIELDS,
    MAYBE_BILLED_OUTCOMES,
    RECORD_FIELDS,
    DropKey,
    Lost,
    Price,
    Retention,
    TraceRows,
    catalog_prices,
    default_retention,
    drop_rows,
    embedding_cost,
    maybe_billed,
    record_attrs,
    record_duration,
    record_status,
    trace_rows,
)
from vectapilot_api.trace.types import (
    ATTR_KEYS,
    KB_OPERATIONS,
    BusinessRecords,
    RecordKind,
    SpanName,
    SpanStatus,
    StoredDrop,
    UntracedError,
)

PRICES: Final = catalog_prices(load_embedding_catalog())
VOYAGE: Final = Price(Decimal("0.06"), date(2026, 10, 21))


def rows_of(*records: Any, session: Any = SESSION) -> TraceRows:
    return trace_rows(
        finished(*records, session=session), retention=DEFAULT_RETENTION, prices=PRICES
    )


def attrs_of(row: Mapping[str, object]) -> dict[str, Any]:
    """A span row's attributes, as stored (a JSON object's text)."""
    text = row["attrs"]
    assert isinstance(text, str)
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def record_span(result: TraceRows, name: str) -> dict[str, Any]:
    [span] = [s for s in result.spans if s["name"] == name]
    return span


# ── The table: one duration field and one span name per record kind (leo 6) ──────────────────


def test_every_record_kind_has_one_duration_field_and_one_field_list() -> None:
    assert set(DURATION_FIELDS) == set(RecordKind) == set(RECORD_FIELDS)
    assert dict(DURATION_FIELDS) == {
        RecordKind.LLM_CALL: "latency_ms",
        RecordKind.EMBEDDING_CALL: "latency_ms",
        RecordKind.RAG_ANSWER: "latency_ms",
        RecordKind.AGENT_TURN: "latency_ms",
        RecordKind.GUARD: "durations_ms",
        RecordKind.TOOL_CALL: "duration_ms",
        RecordKind.EXTRACTION: "duration_ms",
    }


@pytest.mark.parametrize("kind", list(RecordKind))
def test_each_record_becomes_one_approximate_child_span_of_its_kind(kind: RecordKind) -> None:
    fields = SAMPLES[kind]()
    duration = record_duration(kind, fields)
    assert duration is not None

    result = rows_of(entry(kind, fields, emitted_ms=2_000.0, seq=7))

    span = record_span(result, SpanName(kind.value).value)
    assert span["parent_span_id"] == TURN_ID  # under the span open when it was emitted (O8)
    assert span["duration_ms"] == duration
    assert span["start_offset_ms"] == round(2_000.0 - duration, 3)  # emitted minus duration
    assert span["started_at"] == STARTED + timedelta(milliseconds=span["start_offset_ms"])
    assert span["approximate"] is True and span["seq"] == 7
    assert span["session_id"] is None  # the root's alone
    assert set(json.loads(span["attrs"])) <= ATTR_KEYS
    assert (result.records_rejected, result.attrs_rejected) == (0, 0)


def test_the_guard_span_lasts_its_stages_and_keeps_four_keys_only() -> None:
    result = rows_of(entry(RecordKind.GUARD))

    span = record_span(result, "guard")
    assert span["duration_ms"] == 1.75  # 0.5 + 1.25
    assert json.loads(span["attrs"]) == {
        "action": "handoff",
        "decided_by": "red_flag:emergency",
        "durations_ms": {"clean": 0.5, "red_flag": 1.25},
    }
    # zara Z5: never findings, invisible, guidance, a priority or an amount.
    assert GUIDANCE not in span["attrs"] and "findings" not in span["attrs"]


def test_a_record_emitted_before_its_duration_starts_at_the_root() -> None:
    result = rows_of(entry(RecordKind.RAG_ANSWER, emitted_ms=100.0))  # lasted 900 ms

    assert record_span(result, "rag_answer")["start_offset_ms"] == 0.0


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        (RecordKind.LLM_CALL, {"latency_ms": None}),
        (RecordKind.RAG_ANSWER, {"latency_ms": -1.0}),
        (RecordKind.RAG_ANSWER, {"latency_ms": float("nan")}),
        (RecordKind.RAG_ANSWER, {"latency_ms": True}),
        (RecordKind.RAG_ANSWER, {"latency_ms": "900"}),
        (RecordKind.TOOL_CALL, {"duration_ms": 86_400_001.0}),
        (RecordKind.GUARD, {"durations_ms": {"clean": -1.0}}),
        (RecordKind.GUARD, {"durations_ms": [1.0]}),
        (RecordKind.GUARD, {"durations_ms": {"clean": 86_400_000.0, "red_flag": 1.0}}),
        (RecordKind.TOOL_CALL, {"business_id": OTHER}),
    ],
)
def test_a_record_without_a_usable_duration_or_of_another_business_is_dropped_whole(
    kind: RecordKind, change: dict[str, object]
) -> None:
    result = rows_of(entry(kind, SAMPLES[kind]() | change))

    assert result.records_rejected == 1
    assert [s["name"] for s in result.spans] == ["http.request", "turn"]
    assert result.llm_calls == () and result.embedding_calls == ()
    # noah F2 (b): the root says the trace lost a record, so it is never counted complete.
    assert attrs_of(result.spans[0])["records_dropped"] == 1
    assert result.records_lost == 0  # a traced request's losses are on its root, not stored apart


def test_a_record_refused_here_adds_to_what_the_root_already_lost() -> None:
    bad = entry(RecordKind.TOOL_CALL, SAMPLES[RecordKind.TOOL_CALL]() | {"duration_ms": None})
    trace = finished(bad, bad)
    lost_before = replace(trace.root, attrs={**trace.root.attrs, "records_dropped": 2})

    result = trace_rows(
        replace(trace, spans=(lost_before, *trace.spans[1:])),
        retention=DEFAULT_RETENTION,
        prices=PRICES,
    )

    assert result.records_rejected == 2
    assert attrs_of(result.spans[0])["records_dropped"] == 4
    assert result.spans[0]["span_id"] == ROOT_ID and result.spans[1]["name"] == "turn"


def test_a_trace_that_lost_nothing_here_keeps_its_root_as_it_was() -> None:
    result = rows_of(entry(RecordKind.TOOL_CALL))

    assert "records_dropped" not in attrs_of(result.spans[0])


# ── Statuses and attributes: closed fields only (O1, zara Z5) ─────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "change", "status"),
    [
        (RecordKind.LLM_CALL, {}, SpanStatus.OK),
        (RecordKind.LLM_CALL, {"outcome": "cancelled"}, SpanStatus.CANCELLED),
        (RecordKind.LLM_CALL, {"outcome": "deadline_exceeded"}, SpanStatus.TIMEOUT),
        (RecordKind.EMBEDDING_CALL, {"outcome": "transient_exhausted"}, SpanStatus.ERROR),
        (RecordKind.RAG_ANSWER, {}, SpanStatus.OK),
        (RecordKind.RAG_ANSWER, {"outcome": "handoff"}, SpanStatus.HANDOFF),
        (RecordKind.RAG_ANSWER, {"outcome": "error"}, SpanStatus.ERROR),
        (RecordKind.AGENT_TURN, {}, SpanStatus.OK),
        (RecordKind.AGENT_TURN, {"kind": "handoff"}, SpanStatus.HANDOFF),
        (RecordKind.AGENT_TURN, {"kind": "error"}, SpanStatus.ERROR),
        (RecordKind.GUARD, {}, SpanStatus.HANDOFF),
        (RecordKind.GUARD, {"action": "pass"}, SpanStatus.OK),
        (RecordKind.GUARD, {"action": "limit"}, SpanStatus.REFUSED),
        (RecordKind.GUARD, {"action": "unavailable"}, SpanStatus.REFUSED),
        (RecordKind.GUARD, {"error_type": "RuntimeError"}, SpanStatus.ERROR),
        (RecordKind.TOOL_CALL, {"outcome": "slot_unavailable"}, SpanStatus.OK),
        (RecordKind.EXTRACTION, {}, SpanStatus.OK),
        (RecordKind.EXTRACTION, {"error": "TimeoutError"}, SpanStatus.ERROR),
    ],
)
def test_a_records_status_comes_from_its_closed_fields(
    kind: RecordKind, change: dict[str, object], status: SpanStatus
) -> None:
    assert record_status(kind, SAMPLES[kind]() | change) is status


def test_an_agent_turns_span_keeps_its_codes_and_its_action_id_as_a_uuid() -> None:
    attrs = record_attrs(RecordKind.AGENT_TURN, agent_turn())

    assert attrs["action_id"] == ACTION and attrs["router_artifact"] == ROUTER_SHA
    result = rows_of(entry(RecordKind.AGENT_TURN))
    assert json.loads(record_span(result, "agent_turn")["attrs"]) == {
        "prompt_version": "agent-step.1",
        "routing": "on",
        "kind": "confirmation_required",
        "intent": "action_request",
        "decided_by": "classifier",
        "router_artifact": ROUTER_SHA,
        "router_timeout": False,
        "tool": "book",
        "action_id": str(ACTION),
        "steps": 2,
    }


def test_an_agent_turn_of_kind_error_keeps_its_class_name_and_no_kind() -> None:
    result = rows_of(entry(RecordKind.AGENT_TURN, agent_turn(kind="error")))

    span = record_span(result, "agent_turn")
    attrs = json.loads(span["attrs"])
    assert "kind" not in attrs and attrs["error_type"] == "RuntimeError"
    assert span["status"] == "error" and result.attrs_rejected == 0


def test_an_extractions_kind_and_counts_never_reach_its_span() -> None:
    attrs = record_attrs(RecordKind.EXTRACTION, SAMPLES[RecordKind.EXTRACTION]())

    assert attrs == {
        "prompt_version": "extract-fields.1",
        "outcome": "needs_review",
        "error_type": None,
    }


def test_a_value_outside_the_allow_list_is_dropped_and_counted_and_the_span_kept() -> None:
    text = "call me on +91 00000 20777"
    fields = agent_turn() | {"intent": "overdose", "error": text, "action_id": "not-a-uuid"}

    result = rows_of(entry(RecordKind.AGENT_TURN, fields))

    span = record_span(result, "agent_turn")
    assert result.attrs_rejected == 3
    assert text not in span["attrs"] and "overdose" not in span["attrs"]


def test_no_record_field_outside_the_allow_list_is_ever_picked() -> None:
    picked = {key for keys in RECORD_FIELDS.values() for key in keys}
    assert picked <= ATTR_KEYS
    for never in ("findings", "invisible", "guidance", "rules_version", "checks", "by_reason"):
        assert never not in picked, never


# ── Spans of the trace itself ────────────────────────────────────────────────────────────────


def test_the_spans_keep_their_ids_offsets_and_attributes_and_the_root_its_session() -> None:
    result = rows_of()

    root, turn = result.spans
    assert root == {
        "business_id": BUSINESS,
        "trace_id": TRACE_ID,
        "span_id": ROOT_ID,
        "parent_span_id": None,
        "name": "http.request",
        "seq": 0,
        "session_id": SESSION,
        "started_at": STARTED,
        "start_offset_ms": 0.0,
        "duration_ms": 2_500.0,
        "approximate": False,
        "status": "ok",
        "attrs": '{"http_status":200,"method":"POST","route":"/v1/widget/messages"}',
        "retention_days": 14,
    }
    assert (turn["parent_span_id"], turn["session_id"], turn["seq"]) == (ROOT_ID, None, 1)
    assert rows_of(session=None).spans[0]["session_id"] is None


def test_records_are_ordered_by_their_emission_then_their_seq() -> None:
    late = entry(RecordKind.RAG_ANSWER, emitted_ms=3_000.0, seq=3)
    tie_b = entry(RecordKind.TOOL_CALL, emitted_ms=1_000.0, seq=5)
    tie_a = entry(RecordKind.GUARD, emitted_ms=1_000.0, seq=4)

    result = rows_of(late, tie_b, tie_a)

    assert [s["name"] for s in result.spans[2:]] == ["guard", "tool_call", "rag_answer"]


# ── Rows: llm_calls and embedding_calls (D3 (a), O10) ────────────────────────────────────────


def test_an_llm_call_is_a_span_and_a_row_of_call_records_fields() -> None:
    result = rows_of(entry(RecordKind.LLM_CALL))

    [row] = result.llm_calls
    assert set(row) == set(CallRecord.model_fields) | {"retention_days"}
    assert row["cost_usd"] == Decimal("0.0042") and isinstance(row["cost_usd"], Decimal)
    assert row["request_ids"] == ["req_011CTest"] and row["retention_days"] == 90
    assert json.loads(record_span(result, "llm_call")["attrs"]) == {
        "operation": "rag-answer",
        "alias": "large",
        "model_requested": "claude-model-1",
        "model_answered": "claude-model-1",
        "catalog_version": "2026-10-21",
        "outcome": "ok",
    }


def test_an_embedding_call_is_a_span_and_a_row_priced_by_the_answering_model() -> None:
    result = rows_of(entry(RecordKind.EMBEDDING_CALL))

    [row] = result.embedding_calls
    assert set(row) == set(EmbeddingCallRecord.model_fields) | {
        "cost_usd",
        "cost_complete",
        "usd_per_million_tokens",
        "price_checked",
        "retention_days",
    }
    # 120,000 tokens at voyage-4's $0.06 per million, the catalog's checked day.
    assert row["cost_usd"] == Decimal("0.0072") and row["cost_complete"] is True
    assert (row["usd_per_million_tokens"], row["price_checked"]) == (
        VOYAGE.usd_per_million_tokens,
        VOYAGE.checked,
    )


def test_embedding_cost_is_evalruns_own_formula_never_a_copy() -> None:
    assert vars(rows)["embedding_usd"] is budget.embedding_usd


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, (Decimal("0.0072"), True, VOYAGE)),
        (
            {"answered": "voyage-4-lite"},
            (Decimal("0.0024"), True, Price(Decimal("0.02"), VOYAGE.checked)),
        ),
        # The answering model unknown to the catalog: a lower bound.
        ({"answered": "voyage-9"}, (Decimal(0), False, None)),
        ({"answered": None}, (Decimal(0), False, None)),
        # No response after an attempt that may have been billed (noah F1): $0 known, but not
        # complete; the requested model's price kept for PR 4's upper-bound line.
        ({"reported": None, "answered": None}, (Decimal(0), False, VOYAGE)),
        (
            {"reported": None, "answered": None, "outcome": "deadline_exceeded", "attempts": 3},
            (Decimal(0), False, VOYAGE),
        ),
        ({"reported": None, "answered": None, "requested": "voyage-9"}, (Decimal(0), False, None)),
        # Refused outright, one attempt: never billed, so $0 and complete.
        (
            {"reported": None, "answered": None, "outcome": "auth_failed"},
            (Decimal(0), True, VOYAGE),
        ),
        (
            {"reported": None, "answered": None, "outcome": "invalid_request", "attempts": 0},
            (Decimal(0), True, VOYAGE),
        ),
        # An answer after two retried attempts: what it reports, but the retries may have been
        # billed too.
        ({"attempts": 3}, (Decimal("0.0072"), False, VOYAGE)),
        # The fake costs nothing, and that is known.
        (
            {"answered": "fake-embedding-1024", "requested": "fake-embedding-1024"},
            (Decimal(0), True, Price(Decimal(0), VOYAGE.checked)),
        ),
    ],
)
def test_embedding_cost_follows_o10(
    change: dict[str, Any], expected: tuple[Decimal, bool, Price | None]
) -> None:
    record = EmbeddingCallRecord.model_validate(embedding_call(**change))

    cost = embedding_cost(record, PRICES)

    want_cost, want_complete, want_price = expected
    assert cost == {
        "cost_usd": want_cost,
        "cost_complete": want_complete,
        "usd_per_million_tokens": None if want_price is None else want_price.usd_per_million_tokens,
        "price_checked": None if want_price is None else want_price.checked,
    }
    assert isinstance(cost["cost_usd"], Decimal)


def test_the_maybe_billed_outcomes_are_the_gateways_no_response_rule() -> None:
    # gateway.py's `_Tally`: a timed-out attempt, a cancel and a failure without a status leave a
    # call cost-incomplete; evalrun keeps such an attempt's reservation (noah F1).
    assert frozenset(MAYBE_BILLED_OUTCOMES) == {
        CallOutcome.DEADLINE_EXCEEDED,
        CallOutcome.CANCELLED,
        CallOutcome.TRANSIENT_EXHAUSTED,
        CallOutcome.PROVIDER_ERROR,
        CallOutcome.INTERNAL_ERROR,
    }


@pytest.mark.parametrize("outcome", [o for o in CallOutcome if o is not CallOutcome.OK])
def test_a_call_with_no_response_is_maybe_billed_only_by_those_outcomes(
    outcome: CallOutcome,
) -> None:
    def record(attempts: int) -> EmbeddingCallRecord:
        fields = embedding_call(reported=None, answered=None, outcome=outcome, attempts=attempts)
        return EmbeddingCallRecord.model_validate(fields)

    assert maybe_billed(record(1)) is (outcome in MAYBE_BILLED_OUTCOMES)
    assert maybe_billed(record(0)) is False  # no attempt: nothing sent
    assert maybe_billed(record(2)) is True  # a retried attempt: whatever the end
    assert embedding_cost(record(1), PRICES)["cost_complete"] is not maybe_billed(record(1))


def test_a_call_record_that_fails_revalidation_is_dropped_whole() -> None:
    bad = llm_call() | {"cost_usd": 0.1}  # a float: CallRecord refuses it

    result = rows_of(entry(RecordKind.LLM_CALL, bad))

    assert result.records_rejected == 1 and result.llm_calls == ()
    assert [s["name"] for s in result.spans] == ["http.request", "turn"]


# ── KB ingest and reindex: business-level rows, no span (decided 2026-12-01, (b)) ────────────


def test_the_kb_operations_are_kb_services() -> None:
    assert frozenset({INGEST_OPERATION, REINDEX_OPERATION}) == KB_OPERATIONS


def test_kb_records_become_embedding_rows_without_a_trace_id_or_a_span() -> None:
    result = trace_rows(kb_records(n=2), retention=DEFAULT_RETENTION, prices=PRICES)

    assert result.spans == () and result.llm_calls == ()
    assert [(r["operation"], r["trace_id"], r["business_id"]) for r in result.embedding_calls] == [
        ("kb-ingest", None, BUSINESS)
    ] * 2
    assert result.records_lost == 0


def test_a_kb_requests_lost_records_are_its_records_lost() -> None:
    # noah F2 (c): no root carries them, so the writer stores them for the business.
    [one] = kb_records(n=1).records
    refused = entry(
        RecordKind.EMBEDDING_CALL, embedding_call(trace_id=None, operation="rag-search")
    )
    item = BusinessRecords(BUSINESS, (one, refused), records_dropped=2)

    result = trace_rows(item, retention=DEFAULT_RETENTION, prices=PRICES)

    assert (len(result.embedding_calls), result.records_rejected, result.records_lost) == (1, 1, 3)


@pytest.mark.parametrize(
    "fields",
    [
        embedding_call(trace_id=None, operation="rag-search"),  # not a KB operation
        embedding_call(trace_id=TRACE_ID, operation="kb-ingest"),  # it has a trace
        embedding_call(OTHER, None, operation="kb-ingest"),  # another business
        {"operation": "kb-ingest", "trace_id": None},  # not a record: it fails re-validation
    ],
)
def test_anything_else_handed_on_as_business_level_is_dropped(fields: dict[str, object]) -> None:
    [one] = kb_records(n=1).records
    item = BusinessRecords(BUSINESS, (one, entry(RecordKind.EMBEDDING_CALL, fields)))

    result = trace_rows(item, retention=DEFAULT_RETENTION, prices=PRICES)

    assert len(result.embedding_calls) == 1 and result.records_rejected == 1


def test_a_business_level_record_of_another_kind_is_dropped() -> None:
    fields = embedding_call(trace_id=None, operation="kb-ingest")
    item = BusinessRecords(BUSINESS, (entry(RecordKind.LLM_CALL, fields),))

    result = trace_rows(item, retention=DEFAULT_RETENTION, prices=PRICES)

    assert (result.records_rejected, result.embedding_calls) == (1, ())


# ── Retention (D4 (a)) and prices ───────────────────────────────────────────────────────────


def test_retention_defaults_are_d4s_placeholders_and_each_row_carries_its_own() -> None:
    assert default_retention(BUSINESS) == DEFAULT_RETENTION == Retention(spans=14, calls=90)
    custom = Retention(spans=3, calls=30)

    result = trace_rows(
        finished(entry(RecordKind.LLM_CALL), entry(RecordKind.EMBEDDING_CALL)),
        retention=custom,
        prices=PRICES,
    )

    assert {s["retention_days"] for s in result.spans} == {3}
    assert [r["retention_days"] for r in (*result.llm_calls, *result.embedding_calls)] == [30, 30]


@pytest.mark.parametrize("days", [0, 91, 1.5, True])
def test_a_retention_outside_1_to_90_whole_days_is_refused(days: Any) -> None:
    with pytest.raises(ValueError, match="1 to 90"):
        Retention(spans=days)
    with pytest.raises(ValueError, match="1 to 90"):
        Retention(calls=days)


def test_catalog_prices_are_the_catalogs_with_the_checked_day() -> None:
    catalog = load_embedding_catalog()
    assert PRICES("voyage-4") == Price(
        catalog.price("voyage-4"), catalog.models["voyage-4"].price_checked
    )
    assert PRICES("voyage-9") is None


def test_rows_of_two_businesses_never_merge() -> None:
    a = TraceRows(BUSINESS, spans=({"x": 1},), records_rejected=1, records_lost=1)
    b = TraceRows(BUSINESS, llm_calls=({"y": 2},), attrs_rejected=2, drops=({"z": 3},))

    merged = a.plus(b)

    assert (merged.count, merged.records_rejected, merged.attrs_rejected) == (3, 1, 2)
    assert (merged.records_lost, merged.drops) == (1, ({"z": 3},))
    with pytest.raises(ValueError, match="one business"):
        a.plus(TraceRows(OTHER))


# ── Drops: what a business lost, stored for it (noah F2 (c)) ─────────────────────────────────

T1: Final = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
T2: Final = T1 + timedelta(minutes=5)


def test_lost_counts_add_and_keep_the_widest_window() -> None:
    assert Lost(2, T2, T2).plus(Lost(3, T1, T1)) == Lost(5, T1, T2)
    assert Lost(1, T1, T2).plus(Lost(1, T1, T1)) == Lost(2, T1, T2)


def test_drop_rows_are_one_per_reason_in_order_with_the_businesss_retention() -> None:
    lost = {
        DropKey(StoredDrop.RECORDS_DROPPED): Lost(4, T1, T2),
        DropKey(StoredDrop.QUEUE_FULL): Lost(1, T2, T2),
    }

    made = drop_rows(BUSINESS, lost, retention=Retention(calls=30))

    assert made == (
        {
            "business_id": BUSINESS,
            "reason": "queue_full",
            "count": 1,
            "first_at": T2,
            "last_at": T2,
            "retention_days": 30,
            "error_type": None,
        },
        {
            "business_id": BUSINESS,
            "reason": "records_dropped",
            "count": 4,
            "first_at": T1,
            "last_at": T2,
            "retention_days": 30,
            "error_type": None,
        },
    )
    assert drop_rows(BUSINESS, {}, retention=DEFAULT_RETENTION) == ()


def test_app_errors_are_one_row_per_class_name_after_the_other_reasons() -> None:
    # M10 PR 12: a class name and a count (O1); a name that was not class-shaped is None, sorted
    # first among its reason's rows (never compared with a name: None and str do not order).
    lost = {
        DropKey(StoredDrop.APP_ERROR, "ValueError"): Lost(1, T2, T2),
        DropKey(StoredDrop.APP_ERROR, None): Lost(2, T1, T1),
        DropKey(StoredDrop.APP_ERROR, "KeyError"): Lost(3, T1, T2),
        DropKey(StoredDrop.WRITE_FAILED): Lost(1, T1, T1),
    }

    made = drop_rows(BUSINESS, lost, retention=DEFAULT_RETENTION)

    assert [(row["reason"], row["error_type"], row["count"]) for row in made] == [
        ("app_error", None, 2),
        ("app_error", "KeyError", 3),
        ("app_error", "ValueError", 1),
        ("write_failed", None, 1),
    ]
    assert {row["retention_days"] for row in made} == {DEFAULT_RETENTION.calls}


def test_an_untraced_error_has_no_row_of_its_own() -> None:
    # M10 PR 12: the writer counts it as its business's pending drop; `trace_rows` never makes
    # it a span, a call or a drop row.
    made = trace_rows(
        UntracedError(BUSINESS, "RuntimeError"), retention=DEFAULT_RETENTION, prices=PRICES
    )

    assert made == TraceRows(BUSINESS)
    assert made.count == 0
