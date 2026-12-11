"""The rows the ops report reads (M9 PR 4; D5-D8, O2, O9, O10), as typed shapes: with `reader.py`,
the one seam to PR 2's migration 0012 (`m9/trace-store`).

**Aligned with PR 2's migration 0012** (review round 1, 2026-12-07), which is not on `main` yet:
`trace_spans` (O1's columns, `seq` and `start_offset_ms` included), `embedding_calls`
(`EmbeddingCallRecord`'s fields plus `cost_usd`, `cost_complete`, `usd_per_million_tokens` and
`price_checked`), `trace_drops` (what the writer lost per business, noah F2 (c)), `llm_calls`
(migration 0002, with 0012's retention), `widget_turns` (0009), `tool_audit` and `pending_actions`
(0006). PR 4 imports none of PR 2's code: the names below mirror it, and
`tests/opsreport/test_pr2_alignment.py` compares them with 0012 and with `vectapilot_api.trace`
once both are on `main` (skipped until then, with the reason). Each shape holds only the columns
the report uses; the aggregation reads nothing else.

**What is never read** (O1, zara Z12): message, reply or guidance text, tool arguments,
`customer_ref`, token hashes, staff ids. `pending_actions` gives the confirm trace id only.
Session and trace ids are read to join rows and never reach a report file.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from vectapilot_api.answer.service import ANSWER_OPERATION
from vectapilot_api.kb.service import INGEST_OPERATION, REINDEX_OPERATION

WIDGET_MESSAGES_ROUTE: Final = "/v1/widget/messages"
"""The root's `route` attribute of a widget turn (`widget/messages.py`): one turn served."""
WIDGET_CONFIRM_ROUTE: Final = "/v1/widget/actions/{action_id}/confirm"
"""The root's `route` attribute of a widget confirm request (`widget/confirm.py`): not a turn
(leo 8), its own cell."""
ROOT_SPAN: Final = "http.request"
"""`trace.types.SpanName.HTTP_REQUEST`: the one root of a stored trace."""
KB_OPERATIONS: Final = frozenset({INGEST_OPERATION, REINDEX_OPERATION})
"""Embedding calls with no session (PR 2, decided (b)): the business-level KB line (ananya C2)."""
RAG_ANSWER_OPERATION: Final = ANSWER_OPERATION
SPAN_RETENTION_DAYS: Final = 14
"""D4 (a)'s default span retention (0012's column default, `trace.rows.SPAN_RETENTION_DAYS`): a
placeholder, not a measurement. Call rows and drops are kept 90 days."""

# ── Mirrors of PR 2's code (compared once both are on main: test_pr2_alignment.py) ──────────────

MAYBE_BILLED_OUTCOMES: Final = frozenset(
    {"deadline_exceeded", "cancelled", "transient_exhausted", "provider_error", "internal_error"}
)
"""`trace.rows.MAYBE_BILLED_OUTCOMES` (noah F1): an embedding call with no response that ended so
may have been billed (the gateway's own rule)."""
DROP_UNITS: Final[Mapping[str, str]] = {
    "queue_full": "requests",
    "writer_not_running": "requests",
    "write_failed": "requests",
    "write_timeout": "requests",
    "records_dropped": "records",
    "app_error": "requests",
}
"""`trace.types.STORED_DROP_UNITS`: each stored drop reason (`trace_drops_reason`: 0012's, and
0013's `app_error`, M10 PR 12) and what its `count` counts."""


class RowShapeError(ValueError):
    """A row does not have the shape PR 4 assumes. The message names the table and the column,
    never a value."""


@dataclass(frozen=True, slots=True)
class SpanRow:
    """`trace_spans` (O1): one span of one request. The root is `http.request` with no parent; the
    records PR 2 turns into child spans (`agent_turn`, `rag_answer`, `tool_call`, ...) carry their
    allowed attributes in `attrs`."""

    business_id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    session_id: UUID | None
    """`sessions.id` on a widget request's spans (PR 3), never a token or its hash."""
    started_at: datetime
    """Wall clock, for the window only: never a duration."""
    duration_ms: float
    status: str
    attrs: Mapping[str, object] = field(default_factory=dict)
    seq: int = 0
    """The order the span reached its request's buffer (the root's is 0): the report's span order
    within a trace."""
    start_offset_ms: float = 0.0
    """Monotonic milliseconds from the root's start."""
    approximate: bool = False
    """A record's span: its start is derived (emitted minus duration, O8), never used for timing."""


@dataclass(frozen=True, slots=True)
class LlmCallRow:
    """`llm_calls` (migration 0002; `CallRecord`'s fields): the columns cost needs."""

    business_id: str
    trace_id: str | None
    operation: str | None
    alias: str
    model_answered: str | None
    catalog_version: str
    cost_usd: Decimal
    cost_complete: bool
    cache_hit: bool
    created_at: datetime
    """The database's clock at insert: per-business cost lines take a row by it (noah F3)."""


@dataclass(frozen=True, slots=True)
class EmbeddingCallRow:
    """`embedding_calls` (0012): `EmbeddingCallRecord`'s fields cost needs, plus the cost the writer
    priced at write time (O10: by the answering model, `evalrun/budget.py`'s formula) and the price
    per million tokens it used (`usd_per_million_tokens`; the requested model's when no response
    came, None when the catalog had none).

    **Maybe billed** (noah F1, PR 2's review): a call whose earlier attempts were retried, or that
    got no response after an attempt that may have been billed, is `cost_complete` false whatever
    its price, and its `cost_usd` holds only what is known. Such a row goes on the upper-bound line
    as `embedding_usd(billable_attempts x token_estimate, usd_per_million_tokens)`, never into a
    total (ananya B4)."""

    business_id: str
    trace_id: str | None
    operation: str
    model_answered: str | None
    outcome: str
    token_estimate: int
    reported_tokens: int | None
    attempts: int
    retries: int
    cost_usd: Decimal
    cost_complete: bool
    usd_per_million_tokens: Decimal | None
    created_at: datetime

    @property
    def maybe_billed(self) -> bool:
        """`trace.rows.maybe_billed`, from the stored columns: an earlier attempt was retried, or
        no response came after an attempt whose outcome may have been billed."""
        if self.retries > 0:
            return True
        return (
            self.reported_tokens is None
            and self.attempts > 0
            and self.outcome in MAYBE_BILLED_OUTCOMES
        )

    @property
    def billable_attempts(self) -> int:
        """The attempts that may have been billed beyond `cost_usd`: every attempt when nothing
        was reported, otherwise the retried ones (the reported attempt is in `cost_usd`)."""
        return self.attempts if self.reported_tokens is None else self.retries


@dataclass(frozen=True, slots=True)
class TurnRow:
    """`widget_turns` (migration 0009): M8's row per stored widget turn, a lower bound of the turns
    served (a failed store writes none)."""

    business_id: str
    session_id: UUID
    trace_id: str
    kind: str
    reason: str | None
    answer_outcome: str | None
    channel: str
    ui_language: str


@dataclass(frozen=True, slots=True)
class ConfirmAuditRow:
    """`tool_audit` with `phase = confirm` (migration 0006): the confirm's audit row."""

    business_id: str
    trace_id: str
    outcome: str


@dataclass(frozen=True, slots=True)
class ConfirmedTraceRow:
    """`pending_actions.confirm_trace_id` (migration 0006) with its business: a confirmed action's
    confirm request. The business is read so it can be checked again, as every other table's
    (zara 2); nothing else of the action is read."""

    business_id: str
    trace_id: str


@dataclass(frozen=True, slots=True)
class DropRow:
    """`trace_drops` (0012, noah F2 (c)): what the trace writer lost for this business, and since
    0013 its requests ended by an error before a response (`app_error`, M10 PR 12), stored in
    the writer's next transaction. `count` is in `DROP_UNITS[reason]`; `first_at` and `last_at`
    are when the first and the last of them were counted. A drop that overlaps the window makes
    every total of the business a lower bound (the report cannot tell which session it hit)."""

    business_id: str
    reason: str
    count: int
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True, slots=True)
class ReportRows:
    """Everything one report reads, for one business and one window, in one snapshot."""

    spans: tuple[SpanRow, ...] = ()
    llm_calls: tuple[LlmCallRow, ...] = ()
    embedding_calls: tuple[EmbeddingCallRow, ...] = ()
    turns: tuple[TurnRow, ...] = ()
    """`widget_turns` rows whose trace is in the window, or created in it."""
    confirm_audits: tuple[ConfirmAuditRow, ...] = ()
    confirmed_traces: tuple[ConfirmedTraceRow, ...] = ()
    """The window's trace ids a `pending_actions` row names as its confirm's (read-only)."""
    drops: tuple[DropRow, ...] = ()
    """`trace_drops` rows whose `[first_at, last_at]` overlaps the window."""


@dataclass(frozen=True, slots=True)
class ReportWindow:
    """`[since, until)`: traces whose root started in it, and, for the per-business cost lines,
    call rows created in it (noah F3: spans expire after 14 days, call rows after 90). Both ends
    are timezone-aware."""

    since: datetime
    until: datetime

    def __post_init__(self) -> None:
        if self.since.tzinfo is None or self.until.tzinfo is None:
            raise ValueError("the window's ends must be timezone-aware")
        if not self.since < self.until:
            raise ValueError("the window must end after it starts")

    def holds(self, moment: datetime) -> bool:
        """Whether `moment` is in `[since, until)`."""
        return self.since <= moment < self.until
