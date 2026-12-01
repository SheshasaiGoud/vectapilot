"""What a trace is made of (M9 PR 1; O1, P1, ADR 0020 decisions 1-2): closed names and statuses, the
typed attribute allow-list, and the shapes the middleware hands to a sink.

**The allow-list (O1).** A span's attributes are only the keys of `SpanAttrs`, each with a typed
value: route templates, HTTP methods and statuses, closed codes, flags, counts, scores, ids and an
exception's class name. The model forbids any other key and is strict (no coercion: `"5"` is not a
count, `1` is not a flag), so an unknown key or a text-shaped value fails in tests. At runtime
`checked_attrs` validates one key at a time and drops (and counts) a key that fails, never raising
into a route and never formatting the validation error: `str()` or `repr()` of one would quote the
rejected value (zara Z2). Adding a key is a change to O1, reviewed by zara.

**Codes (zara, review of PR 1).** Each closed key takes only the members of the enums it is
filled from, as a `Literal` here (`TurnKind`, `ReasonCode`, ...): a code-shaped word from outside
them (`overdose`) fails like text does. The `Literal`s are copies, not imports (their modules pull
in the agent, the guards and the tools); tests/trace/test_types.py compares each with its sources
both ways, so a new member fails a test until it is added here (a change to O1, zara reviews).
`outcome` alone is checked by shape, migration 0006's `CODE` pattern (`^[a-z][a-z0-9_]{1,39}$`):
a tool call's outcome is a free `str` (leo 5), and a value outside the shape is dropped and
counted.

**Never** (O1's list, pinned by the never-record canary): message, reply, prompt, chunk, citation
or guidance text; tool arguments; tokens or any hash of one; bodies, cookies, headers but our trace
id, query strings, raw paths, IPs, User-Agent; `customer_ref`; staff ids, names and links;
exception messages, tracebacks and frame locals; vectors; hashes of text. Chunk and source ids are
not attributes either (zara Z5).
"""

import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import Annotated, Final, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from vectapilot_api.gateway.types import BusinessId


class SpanName(StrEnum):
    """Every span's name (P1): the root, the edge spans PR 3 adds, and one per record kind."""

    HTTP_REQUEST = "http.request"
    SESSION_LOOKUP = "session.lookup"
    TURN = "turn"
    ROUTER = "router"
    ANSWER = "answer"
    LOOP = "loop"
    PROPOSAL_STORE = "proposal.store"
    TURN_STORE = "turn.store"
    CONFIRM = "confirm"
    LLM_CALL = "llm_call"
    EMBEDDING_CALL = "embedding_call"
    RAG_ANSWER = "rag_answer"
    AGENT_TURN = "agent_turn"
    GUARD = "guard"
    TOOL_CALL = "tool_call"
    EXTRACTION = "extraction"


class RecordKind(StrEnum):
    """The metadata records the API already writes (Facts, "Records"), each a span name too. PR 2's
    sink appends them to the request's buffer; `llm_call` and `embedding_call` become rows."""

    LLM_CALL = "llm_call"
    EMBEDDING_CALL = "embedding_call"
    RAG_ANSWER = "rag_answer"
    AGENT_TURN = "agent_turn"
    GUARD = "guard"
    TOOL_CALL = "tool_call"
    EXTRACTION = "extraction"


class SpanStatus(StrEnum):
    """How a span ended (O1). A wrapper maps the service's `propagate` types to `refused`, never
    `error` (O4, leo 7); a cancel is `cancelled`, a `TimeoutError` `timeout`."""

    OK = "ok"
    HANDOFF = "handoff"
    ERROR = "error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    REFUSED = "refused"


class TraceDrop(StrEnum):
    """Why something was dropped (O3): fixed codes, counted, never text."""

    ATTR_REJECTED = "attr_rejected"
    """An attribute outside the allow-list, or a value of the wrong type or shape."""
    SPAN_REJECTED = "span_rejected"
    """A span whose name is not a `SpanName` (it is not recorded)."""
    SPAN_ERROR = "span_error"
    """`span()`'s own failure (the span is lost, the code inside it runs unchanged)."""
    BUFFER_FULL = "buffer_full"
    """A span or record past the request's cap (`trace_buffer_cap`)."""
    LATE_APPEND = "late_append"
    """A span or record after the buffer was handed on (a task that outlived its request)."""
    BUSINESS_MISMATCH = "business_mismatch"
    """The request named two businesses (its session and a record, or two records): every row of
    the request is dropped (zara Z7)."""
    TRACE_MISMATCH = "trace_mismatch"
    """A record names another trace id than the response: every row of the request is dropped."""
    MIDDLEWARE_ERROR = "middleware_error"
    """`TraceRoot`'s own failure (the response is untouched; that request is not traced)."""
    SINK_ERROR = "sink_error"
    """The sink raised (the response is already sent)."""
    ORPHANED = "orphaned"
    """A span or record whose parent span was lost (it ended after the hand-off, or its finish
    failed): kept, and re-parented to the root (noah, review of PR 1)."""


class Untraced(StrEnum):
    """Why a request stored no rows (O7), counted per route template."""

    NO_TRACE_ID = "no_trace_id"
    """No valid `X-Trace-Id` on the response (a 401, a 404, the docs pages, a probe-like route)."""
    NO_BUSINESS = "no_business"
    """No verified business: no session, and no record naming one."""
    APP_ERROR = "app_error"
    """An exception escaped the app before a response started (the 500 comes from outside
    `TraceRoot`): told apart from a refusal (noah, review of PR 1)."""


UNMATCHED: Final = "unmatched"
"""The route label of a request no route matched (O7): never `scope["path"]`."""
TRACE_ID_LENGTH: Final = 32
ZERO_TRACE_ID: Final = "0" * TRACE_ID_LENGTH
_HEX: Final = frozenset("0123456789abcdef")

Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
"""Migration 0006's `CODE` shape: `outcome` only (module docstring)."""

TurnKind = Literal["reply", "confirmation_required", "handoff", "answer"]
"""`/v1/agent`'s four response kinds (`agent.responses.AgentResponse`, migration 0009's `KINDS`)."""
ToolKindCode = Literal["read", "write"]
"""`tools.types.ToolKind`."""
KindCode = Literal[TurnKind, ToolKindCode]
"""`kind`: a turn's response kind or a tool call's kind."""
HandoffReasonCode = Literal[
    "customer_asked",
    "safety",
    "other",
    "step_cap",
    "tool_failure",
    "invalid_model_output",
    "model_unavailable",
    "turn_timeout",
    "safety_floor_off",
    "agent_error",
    "proposal_not_stored",
    "not_configured",
    "routed",
    "router_failed",
    "guard_error",
    "guard_output",
    "budget",
    "guards_not_configured",
    "not_covered_language",
]
"""`agent.responses.HandoffReason`: a hand-off turn's reason."""
CheckCode = Literal[
    "clean",
    "red_flag",
    "not_covered_language",
    "limits",
    "budget",
    "injection",
    "mask",
    "output",
    "document",
]
"""`guards.types.Check`: a guard's step (a reason, and the keys of `durations_ms`)."""
AbstainReasonCode = Literal[
    "no_hits",
    "below_threshold",
    "model_dont_know",
    "empty_answer",
    "no_citation",
    "citation_unverified",
]
"""`answer.types.AbstainReason`: why an answer abstained."""
ReasonCode = Literal[HandoffReasonCode, CheckCode, AbstainReasonCode]
PriorityCode = Literal["urgent", "high", "normal"]
"""`intents.policy.Priority`."""
IntentCode = Literal[
    "emergency",
    "professional_judgement",
    "complaint",
    "refund_or_payment",
    "human_request",
    "action_request",
    "question",
    "out_of_scope",
]
"""`intents.taxonomy.Intent`."""
GuardDecidedByCode = Literal[
    "none",
    "red_flag:emergency",
    "red_flag:professional_judgement",
    "not_covered_language",
    "limit",
    "budget",
    "limits_unavailable",
    "injection:message",
    "injection:chunk",
    "injection:tool_result",
    "injection:ticket_text",
    "injection:document",
    "output:success_claim",
    "output:medical_advice",
    "output:diagnosis",
    "output:abuse",
    "output:pii",
    "output:boundary",
    "output:ungrounded_digits",
    "input_cap",
    "guard_error",
    "guards_not_configured",
]
"""`guards.types.DecidedBy`: the rule that decided a guard's action."""
RouterDecidedByCode = Literal["safety_floor", "classifier", "llm", "classifier_kept", "fail_closed"]
"""`intents.decide.DecidedBy`: the router step that decided."""
DecidedByCode = Literal[GuardDecidedByCode, RouterDecidedByCode]
GuardActionCode = Literal[
    "pass", "drop", "withhold", "read_only", "handoff", "limit", "unavailable"
]
"""`guards.types.GuardAction`."""
ToolNameCode = Literal["book", "check_slots", "create_ticket", "order_status", "reschedule"]
"""`tools.config.ToolName`."""
PhaseCode = Literal["run", "propose", "confirm"]
"""`tools.executor.AuditPhase`: a tool call's phase."""

RouteTemplate = Annotated[
    str, StringConstraints(pattern=r"^(?:unmatched|/[A-Za-z0-9_./{}:~-]{0,127})$")
]
"""A matched route's template (`/v1/widget/actions/{action_id}/confirm`), or `unmatched`."""
ClassName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")]
"""An exception's class name (`GuardRecord.error_type`'s shape): never its message."""
HttpMethod = Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"]
Count = Annotated[int, Field(ge=0, le=1_000_000)]
Score = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
Millis = Annotated[float, Field(ge=0.0, le=86_400_000.0, allow_inf_nan=False)]
Hex64 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class SpanAttrs(BaseModel):
    """The attribute allow-list (O1; module docstring). Every key optional; `None` is "not set".

    `action_id` and `router_artifact` are checked by shape only: a `sessions.id`, a staff id or
    staff session id has `action_id`'s shape, and any SHA-256 (of a token, of message text) has
    `router_artifact`'s. O1 forbids each, so PR 3's wrappers set `action_id` only from
    `PendingAction.id` or the confirm result and `router_artifact` only from the loaded
    artifact's own sha256 (compared, anything else dropped), and PR 3's canary checks that no
    token hash, staff id or staff session id appears under any key (zara, review of PR 1)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    # The root (`http.request`).
    route: RouteTemplate | None = None
    method: HttpMethod | None = None
    http_status: Annotated[int, Field(ge=100, le=599)] | None = None
    # Any span that ended with an exception.
    error_type: ClassName | None = None
    # Closed codes: a turn's kind, reason, priority and intent; the router's `decided_by`; an
    # answer's or a tool call's outcome; a guard's action; a tool call's tool and phase.
    kind: KindCode | None = None
    reason: ReasonCode | None = None
    priority: PriorityCode | None = None
    intent: IntentCode | None = None
    outcome: Code | None = None
    decided_by: DecidedByCode | None = None
    action: GuardActionCode | None = None
    phase: PhaseCode | None = None
    tool: ToolNameCode | None = None
    # Flags.
    model_called: bool | None = None
    audited: bool | None = None
    # The answer span's counts and scores (never chunk or source ids: zara Z5, ananya B1).
    hits: Count | None = None
    evidence: Count | None = None
    cited: Count | None = None
    top_score: Score | None = None
    min_score: Score | None = None
    # Ids that are not credentials.
    action_id: UUID | None = None
    router_artifact: Hex64 | None = None
    # A guard's stage durations, by check code (never its findings: zara Z5).
    durations_ms: Annotated[dict[CheckCode, Millis], Field(max_length=16)] | None = None
    # The root only: what this request's trace lost before its hand-off (noah, review of PR 1),
    # left out when nothing was: spans and records past the cap or that failed, and spans still
    # open at the hand-off. A trace without either is complete.
    spans_dropped: Count | None = None
    records_dropped: Count | None = None


ATTR_KEYS: Final = frozenset(SpanAttrs.model_fields)


def checked_attrs(raw: Mapping[str, object]) -> tuple[dict[str, object], int]:
    """The keys of `raw` that pass the allow-list, as JSON-ready values, and how many were dropped.

    One key at a time, so one bad value costs only itself. Never raises, never formats a
    validation error (module docstring). A `None` value is "not set": neither kept nor counted."""
    kept: dict[str, object] = {}
    rejected = 0
    for key, value in raw.items():
        if value is None:
            continue
        if key not in ATTR_KEYS:
            rejected += 1
            continue
        plain = value.value if isinstance(value, Enum) else value
        try:
            one = SpanAttrs.model_validate({key: plain})
        except Exception:  # a ValidationError (never formatted), or a value that broke validation
            rejected += 1
            continue
        kept.update(one.model_dump(mode="json", exclude_none=True))
    return kept, rejected


def valid_trace_id(value: object) -> str | None:
    """`value` when it is a W3C trace id (32 lowercase hex digits, not all zeros), else None."""
    if (
        isinstance(value, str)
        and len(value) == TRACE_ID_LENGTH
        and set(value) <= _HEX
        and value != ZERO_TRACE_ID
    ):
        return value
    return None


def new_span_id() -> str:
    """A W3C span id: 16 lowercase hex digits, never all zeros."""
    while (span_id := secrets.token_hex(8)) == "0" * 16:  # 1 in 2**64; the rule is absolute
        continue
    return span_id


class TraceClock(Protocol):
    """The clock seam: monotonic seconds for every duration, the wall clock for `started_at` only
    (ordering and retention, O1, O8)."""

    def monotonic(self) -> float: ...

    def wall(self) -> datetime: ...


class SystemClock:
    """`time.perf_counter` (monotonic) and the UTC wall clock."""

    def monotonic(self) -> float:
        return time.perf_counter()

    def wall(self) -> datetime:
        return datetime.now(UTC)


SYSTEM_CLOCK: Final = SystemClock()


@dataclass(frozen=True, slots=True)
class Span:
    """One finished span (O1's columns but the trace's own: `business_id`, `trace_id` and
    `session_id` are the `FinishedTrace`'s). `start_offset_ms` and `duration_ms` are monotonic,
    from the root's start; `started_at` is the wall clock, for ordering and retention only."""

    span_id: str
    parent_span_id: str | None
    name: SpanName
    started_at: datetime
    start_offset_ms: float
    duration_ms: float
    status: SpanStatus
    attrs: Mapping[str, object]
    seq: int = 0
    """The order it reached the buffer, shared with the records (the root is 0): ties of
    `start_offset_ms` are ordered by it (noah, review of PR 1)."""


@dataclass(frozen=True, slots=True)
class RecordEntry:
    """A record the request emitted (PR 2's sink appends them after its gate and re-validation, O5):
    its kind, the span open when it was emitted (O8: records land under the innermost open span)
    and the offset it was emitted at. `fields` is the record as its log line carries it."""

    kind: RecordKind
    parent_span_id: str
    emitted_offset_ms: float
    fields: Mapping[str, object]
    seq: int = 0
    """Emission order, shared with the spans: PR 2 orders by `(emitted_offset_ms, seq)`."""


@dataclass(frozen=True, slots=True)
class FinishedTrace:
    """One request, as the middleware hands it to the sink: its verified business, its trace id
    (the response's `X-Trace-Id`), the customer session (widget routes only, `sessions.id`, never a
    token or its hash), the root span first, then the other spans and the records."""

    business_id: BusinessId
    trace_id: str
    session_id: UUID | None
    spans: tuple[Span, ...]
    records: tuple[RecordEntry, ...]

    @property
    def root(self) -> Span:
        return self.spans[0]


TraceSink = Callable[[FinishedTrace], None]
"""Takes one finished trace. Called in the request's task after the response's last byte, so it
must not block: PR 2's sink puts it on a bounded queue (`put_nowait`) and returns."""


def discard(trace: FinishedTrace) -> None:
    """The no-op sink: `trace_store = "off"` (P2), and `"on"` until PR 2 brings the store."""
