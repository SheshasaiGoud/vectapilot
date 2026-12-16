"""From what the middleware hands on to the rows the writer stores (M9 PR 2; O1, O5, O8, O10,
D3 (a), D4 (a), leo 6, ananya B4). Pure: no I/O, no clock but the trace's own.

**Spans (O1).** Every span of a `FinishedTrace` becomes a `trace_spans` row as it is: its ids,
name, status, offsets, `seq` and its attributes (already through the allow-list). The customer
session (`sessions.id`, widget routes only) is stored on the root row alone [proposal]: cost per
conversation reads it there, and a span's session is its root's.

**Records (O5, O8, leo 6).** Each record becomes a child span named after its kind, under the span
that was open when it was emitted, with one duration field per kind (`DURATION_FIELDS`, a test per
kind) and a start derived from it (emitted minus duration, at least 0), marked `approximate` and
never used for timing. Its attributes come from closed fields of the record only (`record_attrs`),
through the allow-list again: a value outside it is dropped and counted, the span kept. A record
whose duration is missing, negative, not finite or not a number is dropped whole and counted
(`record_rejected`), and added to the root's `records_dropped` (noah F2), so a trace that lost a
record here is never counted complete. The guard's span keeps `action`, `decided_by`,
`durations_ms` and `error_type` only (zara Z5), its duration the sum of its stages (approximate,
as every record's).

**Rows (D3 (a)).** `llm_call` and `embedding_call` are also rows: `llm_calls` holds `CallRecord`'s
fields as the record has them (O5, ananya C1), `embedding_calls` `EmbeddingCallRecord`'s plus its
cost, priced here, at write time, in `Decimal` (O10, ananya B4):
- `reported_tokens` known and the **answering** model priced in the embeddings catalog:
  `cost_usd = embedding_usd(reported_tokens, price)`, `evalrun/budget.py`'s own formula (reused,
  not moved: M3's window), so M9 and M2/M3 costs agree; `cost_complete` true unless it may have
  been billed more (below). The free allowance is never applied.
- `reported_tokens` known but the answering model unknown or not priced: `cost_usd` 0,
  `cost_complete` false (a lower bound).
- No `reported_tokens` (the call got no response): `cost_usd` 0, the requested model's price
  stored.
- **Maybe billed** (noah F1, review of PR 2): a call whose earlier attempts were retried
  (`retries > 0`), or that got no response after at least one attempt that timed out, was
  cancelled or failed without a status the gateway can trust (`MAYBE_BILLED_OUTCOMES`: the
  gateway's own rule, `gateway.py`'s `_Tally`, marks such an LLM call cost-incomplete, and
  `evalrun/budget.py` keeps each failed attempt's whole reservation), is `cost_complete` false
  whatever its price: `cost_usd` holds only what is known. A call refused outright (`auth_failed`,
  `invalid_request`, a spend or billing refusal, one attempt) was not billed, so it stays
  complete at $0 when its model is priced.
`cost_complete` is therefore `price is not None and not maybe billed`. PR 4 puts the maybe-billed
rows beside the total as "+ up to $X, k rows, upper bound", never inside it:
`embedding_usd(billable attempts * token_estimate, the stored price)`, the billable attempts being
`attempts` when nothing was reported and `retries` otherwise (`attempts` and `retries` are
columns). The price per million tokens and the day it was checked are stored with the row
whenever one was used (both, or neither).

**Drops (noah F2, review of PR 2).** What a business lost that it would otherwise never see under
RLS is stored for it in `trace_drops` (`drop_rows`): per `StoredDrop` reason, a count and the
first and last time it was counted (`Lost`); the writer keeps the counts and writes them in that
business's next transaction. A KB request's lost records (`BusinessRecords.records_dropped`, and
any refused here) are its `records_lost`, stored the same way. Since M10 PR 12 (D28 (a)) an app
error that left no trace (`UntracedError`) is one too: `app_error`, one row per class name
(`DropKey`), the class name in `error_type` (O1: a class name and a count, never a message); every
other reason's `error_type` is None (migration 0013's CHECK). It has no row of its own: the writer
counts it as the business's pending drop.

**Retention (D4 (a)).** Each row carries its business's retention in days (`Retention`): spans 14,
calls and drops 90 by default. Placeholders, not measurements; the migration's column defaults are
the same numbers (a test compares them). Per business through `RetentionFor`: since M10 PR 11
`create_app` builds one from each business's retention file (`retention.config`), the defaults for
a business without one, and hands the same function to the writer and the metrics route.
"""

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final, NamedTuple
from uuid import UUID

from vectapilot_api.embeddings.catalog import EmbeddingCatalog
from vectapilot_api.embeddings.runner import EmbeddingCallRecord
from vectapilot_api.evalrun.budget import embedding_usd
from vectapilot_api.gateway.types import CallOutcome, CallRecord
from vectapilot_api.trace.types import (
    KB_OPERATIONS,
    BusinessRecords,
    FinishedTrace,
    RecordEntry,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
    StoredDrop,
    Traced,
    UntracedError,
    checked_attrs,
    new_span_id,
)

RETENTION_DAYS: Final = (1, 90)
"""D4 (a): per-business retention is 1-90 days (the migration's CHECK)."""
SPAN_RETENTION_DAYS: Final = 14
CALL_RETENTION_DAYS: Final = 90
TURN_RETENTION_DAYS: Final = 90
"""D4 (a)'s placeholders: spans 14 days; `llm_calls`, `embedding_calls`, `widget_turns` and
`turn_feedback` 90. The turns' is the migration's column default only (the widget store sets
none)."""
MAX_DURATION_MS: Final = 86_400_000.0
"""One day: `SpanAttrs`' `Millis` bound and the migration's CHECK."""


@dataclass(frozen=True, slots=True)
class Retention:
    """One business's retention, in days, for each kind of row the writer stores."""

    spans: int = SPAN_RETENTION_DAYS
    calls: int = CALL_RETENTION_DAYS

    def __post_init__(self) -> None:
        low, high = RETENTION_DAYS
        for days in (self.spans, self.calls):
            if type(days) is not int or not low <= days <= high:
                raise ValueError("retention days must be whole days from 1 to 90")


DEFAULT_RETENTION: Final = Retention()
RetentionFor = Callable[[str], Retention]
"""A business's retention by its id."""


def default_retention(business_id: str) -> Retention:
    """D4 (a)'s defaults, for every business (module docstring)."""
    return DEFAULT_RETENTION


@dataclass(frozen=True, slots=True)
class Price:
    """An embedding model's list price per million tokens, and the day it was checked."""

    usd_per_million_tokens: Decimal
    checked: date


Prices = Callable[[str], Price | None]
"""A model's price by its id, None when the catalog has none."""


def catalog_prices(catalog: EmbeddingCatalog) -> Prices:
    """`catalog`'s prices: `EmbeddingCatalog.price`'s number, with the entry's checked day."""

    def price(model: str) -> Price | None:
        entry = catalog.models.get(model)
        if entry is None:
            return None
        return Price(entry.usd_per_million_tokens, entry.price_checked)

    return price


Row = dict[str, object]


@dataclass(frozen=True, slots=True)
class TraceRows:
    """One business's rows, ready for the store, and what could not become a row."""

    business_id: str
    spans: tuple[Row, ...] = ()
    llm_calls: tuple[Row, ...] = ()
    embedding_calls: tuple[Row, ...] = ()
    records_rejected: int = 0
    """Records dropped whole (counted `record_rejected`)."""
    attrs_rejected: int = 0
    """Record attributes dropped by the allow-list (counted `attr_rejected`)."""
    records_lost: int = 0
    """Records lost by requests without a root span (KB: before the hand-off or refused here),
    which the writer stores for the business (`StoredDrop.RECORDS_DROPPED`)."""
    drops: tuple[Row, ...] = ()
    """`trace_drops` rows: the writer adds the business's pending drops at write time."""

    @property
    def count(self) -> int:
        return len(self.spans) + len(self.llm_calls) + len(self.embedding_calls) + len(self.drops)

    def plus(self, other: "TraceRows") -> "TraceRows":
        """These rows and `other`'s (the same business)."""
        if other.business_id != self.business_id:
            raise ValueError("rows of one business only")
        return TraceRows(
            self.business_id,
            self.spans + other.spans,
            self.llm_calls + other.llm_calls,
            self.embedding_calls + other.embedding_calls,
            self.records_rejected + other.records_rejected,
            self.attrs_rejected + other.attrs_rejected,
            self.records_lost + other.records_lost,
            self.drops + other.drops,
        )


@dataclass(frozen=True, slots=True)
class Lost:
    """How many of one kind of drop a business had (`StoredDrop`'s unit), and the wall-clock times
    the first and the last of them were counted: the window PR 4 compares with its own."""

    count: int
    first_at: datetime
    last_at: datetime

    def plus(self, other: "Lost") -> "Lost":
        return Lost(
            self.count + other.count,
            min(self.first_at, other.first_at),
            max(self.last_at, other.last_at),
        )


class DropKey(NamedTuple):
    """What one `trace_drops` row counts: its reason and, for `app_error` alone, the exception's
    class name (None for every other reason, and for an `app_error` whose name was not
    class-shaped; migration 0013's CHECKs). M10 PR 12."""

    reason: StoredDrop
    error_type: str | None = None


def _drop_order(item: tuple[DropKey, Lost]) -> tuple[str, str]:
    key, _ = item
    return key.reason.value, key.error_type or ""


def drop_rows(
    business_id: str, lost: Mapping[DropKey, Lost], *, retention: Retention
) -> tuple[Row, ...]:
    """One `trace_drops` row per reason (and class name) with a count, in the reasons' order
    (module docstring)."""
    return tuple(
        {
            "business_id": business_id,
            "reason": key.reason.value,
            "count": item.count,
            "first_at": item.first_at,
            "last_at": item.last_at,
            "retention_days": retention.calls,
            "error_type": key.error_type,
        }
        for key, item in sorted(lost.items(), key=_drop_order)
    )


# ── Records: durations, statuses, attributes ─────────────────────────────────────────────────

DURATION_FIELDS: Final[Mapping[RecordKind, str]] = {
    RecordKind.LLM_CALL: "latency_ms",
    RecordKind.EMBEDDING_CALL: "latency_ms",
    RecordKind.RAG_ANSWER: "latency_ms",
    RecordKind.AGENT_TURN: "latency_ms",
    RecordKind.GUARD: "durations_ms",
    RecordKind.TOOL_CALL: "duration_ms",
    RecordKind.EXTRACTION: "duration_ms",
}
"""Each record kind's one duration field (leo 6). The guard's is a dict of its stages, summed."""

_CALL_STATUS: Final[Mapping[object, SpanStatus]] = {
    "ok": SpanStatus.OK,
    "cancelled": SpanStatus.CANCELLED,
    "deadline_exceeded": SpanStatus.TIMEOUT,
}
"""A call's `CallOutcome` as a status; every other outcome is `error`."""
_GUARD_REFUSALS: Final = frozenset({"limit", "unavailable"})


def _millis(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or not 0 <= value <= MAX_DURATION_MS:
        return None
    return float(value)


def record_duration(kind: RecordKind, fields: Mapping[str, object]) -> float | None:
    """The record's duration in milliseconds from its one field, or None if it has none usable."""
    value = fields.get(DURATION_FIELDS[kind])
    if kind is not RecordKind.GUARD:
        return _millis(value)
    if not isinstance(value, Mapping):
        return None
    stages = [_millis(ms) for ms in value.values()]
    if any(ms is None for ms in stages):
        return None
    return _millis(sum(ms for ms in stages if ms is not None))


def record_status(kind: RecordKind, fields: Mapping[str, object]) -> SpanStatus:
    """How the record's span ended, from its closed fields only."""
    match kind:
        case RecordKind.LLM_CALL | RecordKind.EMBEDDING_CALL:
            return _CALL_STATUS.get(fields.get("outcome"), SpanStatus.ERROR)
        case RecordKind.RAG_ANSWER:
            outcome = fields.get("outcome")
            if outcome == "error":
                return SpanStatus.ERROR
            return SpanStatus.HANDOFF if outcome == "handoff" else SpanStatus.OK
        case RecordKind.AGENT_TURN:
            turn = fields.get("kind")
            if turn == "error":
                return SpanStatus.ERROR
            return SpanStatus.HANDOFF if turn == "handoff" else SpanStatus.OK
        case RecordKind.GUARD:
            if fields.get("error_type") is not None:
                return SpanStatus.ERROR
            action = fields.get("action")
            if action == "handoff":
                return SpanStatus.HANDOFF
            return SpanStatus.REFUSED if action in _GUARD_REFUSALS else SpanStatus.OK
        case RecordKind.EXTRACTION:
            return SpanStatus.ERROR if fields.get("error") is not None else SpanStatus.OK
        case _:  # TOOL_CALL: its outcome is a free code (leo 5), its status is not read
            return SpanStatus.OK


def _uuid(value: object) -> object:
    """An action id as the allow-list takes it (a `UUID`); anything else as it is, to be refused."""
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            return value
    return value


RECORD_FIELDS: Final[Mapping[RecordKind, tuple[str, ...]]] = {
    RecordKind.LLM_CALL: (
        "operation",
        "alias",
        "model_requested",
        "model_answered",
        "catalog_version",
        "outcome",
    ),
    RecordKind.EMBEDDING_CALL: (
        "operation",
        "input_type",
        "model_requested",
        "model_answered",
        "outcome",
    ),
    RecordKind.RAG_ANSWER: (
        "prompt_version",
        "outcome",
        "reason",
        "model_called",
        "hits",
        "evidence",
        "cited",
        "top_score",
        "min_score",
    ),
    RecordKind.AGENT_TURN: (
        "prompt_version",
        "routing",
        "kind",
        "reason",
        "priority",
        "intent",
        "decided_by",
        "router_artifact",
        "router_timeout",
        "tool",
        "action_id",
        "steps",
    ),
    RecordKind.GUARD: ("action", "decided_by", "durations_ms", "error_type"),
    RecordKind.TOOL_CALL: ("tool", "kind", "phase", "outcome", "audited", "action_id"),
    RecordKind.EXTRACTION: ("prompt_version",),
}
"""Each record's fields a span keeps, under the same name (O1, zara Z5): closed fields only. Never
`guard.findings`, `guard.invisible`, `guidance`, `rules_version`, `withheld_action_id`, any
`*_micro_usd`, an extraction's `kind`, counts or reasons, or anything a record may add later."""
RENAMED_FIELDS: Final[Mapping[RecordKind, Mapping[str, str]]] = {
    RecordKind.RAG_ANSWER: {"error": "error_type"},
    RecordKind.AGENT_TURN: {"error": "error_type"},
    RecordKind.EXTRACTION: {"status": "outcome", "error": "error_type"},
}
"""Record fields a span keeps under the allow-list's name for them: a class name is `error_type`,
an extraction's status (`complete`, `needs_review`) its `outcome`."""


def record_attrs(kind: RecordKind, fields: Mapping[str, object]) -> dict[str, object]:
    """The record's span attributes before the allow-list (`RECORD_FIELDS`, `RENAMED_FIELDS`). An
    `agent_turn` of kind `error` keeps no `kind` (its span's status says it); an action id is
    offered as a `UUID`, the allow-list's type."""
    attrs = {key: fields.get(key) for key in RECORD_FIELDS[kind]}
    attrs |= {attr: fields.get(field) for field, attr in RENAMED_FIELDS.get(kind, {}).items()}
    if kind is RecordKind.AGENT_TURN and attrs["kind"] == "error":
        attrs["kind"] = None
    if "action_id" in attrs:
        attrs["action_id"] = _uuid(attrs["action_id"])
    return attrs


# ── Rows ─────────────────────────────────────────────────────────────────────────────────────


def _attrs_json(attrs: Mapping[str, object]) -> str:
    return json.dumps(dict(attrs), sort_keys=True, separators=(",", ":"))


def _span_row(
    trace: FinishedTrace, span: Span, *, retention: Retention, approximate: bool = False
) -> Row:
    return {
        "business_id": trace.business_id,
        "trace_id": trace.trace_id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "name": span.name.value,
        "seq": span.seq,
        "session_id": trace.session_id if span.parent_span_id is None else None,
        "started_at": span.started_at,
        "start_offset_ms": span.start_offset_ms,
        "duration_ms": span.duration_ms,
        "approximate": approximate,
        "status": span.status.value,
        "attrs": _attrs_json(span.attrs),
        "retention_days": retention.spans,
    }


def llm_call_row(fields: Mapping[str, object], *, retention: Retention) -> Row:
    """`CallRecord`'s fields as the record has them, `cost_usd` a `Decimal` (ValueError if the
    record does not validate)."""
    record = CallRecord.model_validate(fields)
    return record.model_dump(mode="json") | {
        "cost_usd": record.cost_usd,
        "retention_days": retention.calls,
    }


MAYBE_BILLED_OUTCOMES: Final = frozenset(
    {
        CallOutcome.DEADLINE_EXCEEDED,
        CallOutcome.CANCELLED,
        CallOutcome.TRANSIENT_EXHAUSTED,
        CallOutcome.PROVIDER_ERROR,
        CallOutcome.INTERNAL_ERROR,
    }
)
"""A call with no response that ended so may have been billed: an attempt timed out, was
cancelled, or failed without a status the gateway trusts (noah F1; `gateway.py`'s `_Tally`)."""


def maybe_billed(record: EmbeddingCallRecord) -> bool:
    """Whether the call may have cost more than `cost_usd` says (module docstring): an earlier
    attempt was retried, or no response came after an attempt that may have been billed."""
    if record.retries > 0:
        return True
    return (
        record.reported_tokens is None
        and record.attempts > 0
        and record.outcome in MAYBE_BILLED_OUTCOMES
    )


def embedding_cost(record: EmbeddingCallRecord, prices: Prices) -> Row:
    """`cost_usd`, `cost_complete`, `usd_per_million_tokens` and `price_checked` (module
    docstring)."""
    if record.reported_tokens is None:
        price = prices(record.model_requested)
        cost = Decimal(0)
    else:
        price = None if record.model_answered is None else prices(record.model_answered)
        cost = (
            Decimal(0)
            if price is None
            else embedding_usd(record.reported_tokens, price.usd_per_million_tokens)
        )
    return {
        "cost_usd": cost,
        "cost_complete": price is not None and not maybe_billed(record),
        "usd_per_million_tokens": None if price is None else price.usd_per_million_tokens,
        "price_checked": None if price is None else price.checked,
    }


def embedding_call_row(
    fields: Mapping[str, object], *, retention: Retention, prices: Prices
) -> Row:
    """`EmbeddingCallRecord`'s fields as the record has them, plus its cost (ValueError if the
    record does not validate)."""
    record = EmbeddingCallRecord.model_validate(fields)
    return (
        record.model_dump(mode="json")
        | embedding_cost(record, prices)
        | {"retention_days": retention.calls}
    )


def _record_rows(
    trace: FinishedTrace, entry: RecordEntry, *, retention: Retention, prices: Prices
) -> tuple[Row, Row | None, Row | None, int]:
    """(span row, llm row, embedding row, attributes dropped) of one record; ValueError when the
    record cannot become rows."""
    if entry.fields.get("business_id") != trace.business_id:
        raise ValueError("a record of another business")  # the middleware drops such a trace
    duration = record_duration(entry.kind, entry.fields)
    if duration is None:
        raise ValueError("a record without a usable duration")
    llm = embedding = None
    if entry.kind is RecordKind.LLM_CALL:
        llm = llm_call_row(entry.fields, retention=retention)
    elif entry.kind is RecordKind.EMBEDDING_CALL:
        embedding = embedding_call_row(entry.fields, retention=retention, prices=prices)
    attrs, rejected = checked_attrs(record_attrs(entry.kind, entry.fields))
    start = max(0.0, round(entry.emitted_offset_ms - duration, 3))
    span = Span(
        span_id=new_span_id(),
        parent_span_id=entry.parent_span_id,
        name=SpanName(entry.kind.value),
        started_at=trace.root.started_at + timedelta(milliseconds=start),
        start_offset_ms=start,
        duration_ms=duration,
        status=record_status(entry.kind, entry.fields),
        attrs=attrs,
        seq=entry.seq,
    )
    return _span_row(trace, span, retention=retention, approximate=True), llm, embedding, rejected


def _with_lost_records(root: Span, lost: int) -> Span:
    """`root` with `lost` more records in its `records_dropped` (module docstring)."""
    before = root.attrs.get("records_dropped")
    total = (before if type(before) is int else 0) + lost
    kept, _ = checked_attrs({"records_dropped": total})
    return replace(root, attrs={**root.attrs, **kept})


def _finished_rows(trace: FinishedTrace, *, retention: Retention, prices: Prices) -> TraceRows:
    record_spans: list[Row] = []
    llm_calls: list[Row] = []
    embedding_calls: list[Row] = []
    records_rejected = attrs_rejected = 0
    for entry in sorted(trace.records, key=lambda e: (e.emitted_offset_ms, e.seq)):
        try:
            span, llm, embedding, rejected = _record_rows(
                trace, entry, retention=retention, prices=prices
            )
        except Exception:  # a ValidationError or ValueError: never formatted
            records_rejected += 1
            continue
        record_spans.append(span)
        llm_calls += [llm] if llm is not None else []
        embedding_calls += [embedding] if embedding is not None else []
        attrs_rejected += rejected
    root, *others = trace.spans
    if records_rejected:
        root = _with_lost_records(root, records_rejected)
    spans = [_span_row(trace, span, retention=retention) for span in (root, *others)]
    spans += record_spans
    return TraceRows(
        trace.business_id,
        tuple(spans),
        tuple(llm_calls),
        tuple(embedding_calls),
        records_rejected,
        attrs_rejected,
    )


def _business_rows(item: BusinessRecords, *, retention: Retention, prices: Prices) -> TraceRows:
    rows: list[Row] = []
    rejected = 0
    for entry in item.records:
        try:
            row = embedding_call_row(entry.fields, retention=retention, prices=prices)
        except Exception:  # a ValidationError: never formatted
            rejected += 1
            continue
        valid = (
            entry.kind is RecordKind.EMBEDDING_CALL
            and row["trace_id"] is None
            and row["operation"] in KB_OPERATIONS
            and row["business_id"] == item.business_id
        )
        if valid:
            rows.append(row)
        else:
            rejected += 1
    return TraceRows(
        item.business_id,
        embedding_calls=tuple(rows),
        records_rejected=rejected,
        records_lost=item.records_dropped + rejected,
    )


def trace_rows(item: Traced, *, retention: Retention, prices: Prices) -> TraceRows:
    """Every row of one request (module docstring). An untraced app error has none: the writer
    counts it as its business's pending drop (`app_error`)."""
    if isinstance(item, FinishedTrace):
        return _finished_rows(item, retention=retention, prices=prices)
    if isinstance(item, UntracedError):
        return TraceRows(item.business_id)
    return _business_rows(item, retention=retention, prices=prices)
