"""The trace store: spans, embedding costs and stored drops, `llm_calls` filled, and an expiry for
everything M8 and M9 keep without text (ADR 0020, M9 PR 2; D1 (a), D3 (a), D4 (a), O1, O2, O10,
O12, P6).

Additive: three new tables, new columns, CHECKs, indexes and policies on three existing ones, and
one narrowed grant.

- `trace_spans`: one row per span of a traced request (O1's columns): its ids (the trace id is the
  response's `X-Trace-Id`, a span id 16 hex digits, never all zeros), its closed name and status,
  `seq` (the order it reached the request's buffer), its start (the wall clock, for ordering and
  retention only) and its monotonic offset and duration from the root, whether that start is
  derived (`approximate`: a record's span, emitted time minus its duration, O8), the customer
  session on a widget root (`sessions.id`, never a token or its hash), and `attrs`, a JSON object
  held to the code's allow-list (`trace.types.SpanAttrs`) by keys **and** by value shapes (zara 2,
  review of PR 2): every key is an allowed one; every string value is an id or a code (letters,
  digits and `_./{}:~-`, 1-128 characters: no space, so no sentence); no value is an array, and
  the only object is `durations_ms`, whose keys are check codes and whose values are numbers of
  milliseconds; the whole object is at most `ATTRS_MAX_BYTES`. One root per trace (a partial
  unique index). No text column: no message, prompt, chunk, token, header, path, exception
  message or hash of text has a column here to hold it, and `attrs` cannot hold one either.
- `embedding_calls`: one row per embedding call (`EmbeddingCallRecord`'s fields, a test compares
  them) with its cost, priced at write time in `numeric` from the embeddings catalog by the
  answering model (O10, ananya B4): `cost_usd`, `cost_complete` (false too when the call may have
  been billed more than it reports: noah F1), and the list price per million tokens with the day
  it was checked, both or neither. A row without a trace id is a KB ingest or reindex call
  (decided 2026-12-01, (b)): business-level, with no span, labelled "header seam, unverified
  business" by PR 4's report; the CHECK allows no other.
- `trace_drops` (noah F2 (c), review of PR 2 [proposal, needs shesha: or amend ADR 0020 §6]): what
  a business lost that only the log would otherwise know (`trace.types.StoredDrop`): a closed
  `reason`, a `count` (requests, or for `records_dropped` records) and the first and last time it
  was counted (the window PR 4 compares with its own). The writer stores them for the business in
  its next transaction; PR 4 reads them under RLS and marks that business's totals lower bounds.
- `llm_calls` (migration 0002, written by nothing until now) gets its retention, an index for the
  trace join and one for the purge, and [proposal, leo] CHECKs on its trace id's shape and its
  closed outcome, as `embedding_calls` has; its columns stay `CallRecord`'s fields plus the
  retention (ananya C1).
- `widget_turns` and `turn_feedback` (migration 0009) get an expiry [D4 (a), a deviation from M8's
  "do not expire in M8": less data kept; open question 10 is noah's]. A rating is hidden with its
  turn too (the 0007 pattern: one expiry, never two that could disagree).

**Retention (D4 (a)).** Each table has `retention_days` (1-90) and `expires_at`, a STORED
generated column, `created_at` plus the retention, in UTC so a day is always 24 hours (0007's
`date_add`). The database clock sets `created_at`: the app role may not insert it (grants below),
so a row can never be inserted already expired, nor expire more than 90 days from now (the app
chooses `retention_days`, 1-90, on the tables it writes; leo 5). The column defaults are D4's
placeholders (spans 14 days, everything else 90), not measurements; `trace.rows` writes the same
numbers per business (a test compares them), and a turn or a rating takes the default (the widget
store names none). A restrictive `hidden_at_expiry` SELECT policy for the app role, AND-ed with
`business_isolation`, hides an expired row; the owner's purge (`python -m vectapilot_api.trace
purge`, by hand, P4) deletes it.

**Isolation, as 0006-0011 (O2, S12 of M8).** The new tables have a non-null `business_id` leading
every key and index, RLS ENABLED and FORCED, and the one `business_isolation` policy. A span's
session is a composite foreign key that pairs the business. `embedding_calls`' and
`trace_drops`' ids are uuids the database draws.

**Grants, least privilege (S12; leo reviews).** `trace_spans`, `embedding_calls`, `trace_drops`:
`SELECT`, and `INSERT` on named columns only (never an id, `created_at` or `expires_at`); no
`UPDATE`, `DELETE` or `TRUNCATE`. `llm_calls` [proposal]: its table-wide `INSERT` (0002) is
narrowed to the same named columns, `CallRecord`'s fields and the retention, so the database's
clock decides its expiry too. `widget_turns` and `turn_feedback` keep 0009's grants: the app never
sets a retention there.

**Checks mirror the code** (written out: migrations are frozen in time; tests/test_migrations.py
compares them with `vectapilot_api.trace` and the gateway's enums): span names (P1), statuses
(O1), attribute keys (O1), check codes, call outcomes (`gateway.types.CallOutcome`), input types,
the KB operations, the stored drop reasons, the retention range, the duration bound. Each list
CHECK is named, so a test reads it back from the database at head. **Frozen once merged (noah
F4):** a new span name, status, attribute key, check code, outcome, input type or drop reason
needs a NEW migration that drops and re-adds the named CHECK, never an edit here: a database
already at 0012 would keep the old CHECK, and every batch carrying the new value would be refused.

**The downgrade** undoes it all, the new tables dropped (their rows go with them): tested only
inside a rolled-back transaction (`tests/test_migrations.py`), never run on a database whose rows
matter.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-07
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
CURRENT_BUSINESS: Final = "nullif(current_setting('app.business_id', true), '')"

NEW_TABLES: Final = ("trace_spans", "embedding_calls", "trace_drops")
EXPIRING_TABLES: Final = ("llm_calls", "widget_turns", "turn_feedback")
"""Existing tables that get a retention, an expiry and the expiry policy."""

# ── Frozen at 0012 (noah F4): a change to any list below is a NEW migration that drops and re-adds
# its named CHECK. Never edit these once 0012 is merged (module docstring). ──────────────────────

TRACE_ID: Final = "^[0-9a-f]{32}$"
SPAN_ID: Final = "^[0-9a-f]{16}$"
ZERO_TRACE_ID: Final = "0" * 32
ZERO_SPAN_ID: Final = "0" * 16
SLUG: Final = "^[a-z0-9]+(-[a-z0-9]+)*$"
"""`gateway.types.SLUG_PATTERN` with a plain group: `(?:` would read as a bind in `text()`."""
SLUG_MAX: Final = 64
OPAQUE_ID: Final = "^[A-Za-z0-9._:-]{1,128}$"
"""`gateway.types._OPAQUE_ID_RE`: a model id's shape."""
SPAN_NAMES: Final = (
    "http.request",
    "session.lookup",
    "turn",
    "router",
    "answer",
    "loop",
    "proposal.store",
    "turn.store",
    "confirm",
    "llm_call",
    "embedding_call",
    "rag_answer",
    "agent_turn",
    "guard",
    "tool_call",
    "extraction",
)
"""`trace.types.SpanName` (P1), in its order."""
ROOT: Final = "http.request"
STATUSES: Final = ("ok", "handoff", "error", "timeout", "cancelled", "refused")
"""`trace.types.SpanStatus` (O1)."""
ATTR_KEYS: Final = (
    "route",
    "method",
    "http_status",
    "error_type",
    "kind",
    "reason",
    "priority",
    "intent",
    "outcome",
    "decided_by",
    "action",
    "phase",
    "tool",
    "model_called",
    "audited",
    "hits",
    "evidence",
    "cited",
    "top_score",
    "min_score",
    "action_id",
    "router_artifact",
    "durations_ms",
    "spans_dropped",
    "records_dropped",
    "prompt_version",
    "routing",
    "router_timeout",
    "steps",
    "operation",
    "alias",
    "input_type",
    "model_requested",
    "model_answered",
    "catalog_version",
)
"""`trace.types.SpanAttrs`' keys (O1): `attrs` may hold no other."""
CHECK_CODES: Final = (
    "clean",
    "red_flag",
    "not_covered_language",
    "limits",
    "budget",
    "injection",
    "mask",
    "output",
    "document",
)
"""`trace.types.CheckCode`: the only keys of `attrs.durations_ms`."""
ATTR_STRING: Final = "^[A-Za-z0-9_./{}:~-]{1,128}$"
"""Every string value `SpanAttrs` allows has this shape (route templates, codes, class names, ids,
prompt versions, model ids): no space, so no sentence of text (zara 2)."""
ATTRS_MAX_BYTES: Final = 4096
"""`attrs` as text, at most: above the largest `SpanAttrs` (every key at its longest, a test)."""
CALL_OUTCOMES: Final = (
    "ok",
    "refusal",
    "truncated",
    "validation_failed",
    "transient_exhausted",
    "deadline_exceeded",
    "cancelled",
    "spend_limit",
    "billing",
    "auth_failed",
    "invalid_request",
    "provider_error",
    "internal_error",
)
"""`gateway.types.CallOutcome`, in its order."""
INPUT_TYPES: Final = ("document", "query")
"""`embeddings.base.InputType`."""
KB_OPERATIONS: Final = ("kb-ingest", "kb-reindex")
"""`kb.service`'s two operations without a trace id (decided 2026-12-01, (b))."""
DROP_REASONS: Final = (
    "queue_full",
    "writer_not_running",
    "write_failed",
    "write_timeout",
    "records_dropped",
)
"""`trace.types.StoredDrop`, in its order."""
RETENTION_DAYS: Final = (1, 90)
"""D4 (a): `trace.rows.RETENTION_DAYS`."""
SPAN_RETENTION_DAYS: Final = 14
CALL_RETENTION_DAYS: Final = 90
TURN_RETENTION_DAYS: Final = 90
"""D4 (a)'s placeholders as column defaults (`trace.rows`' numbers, a test compares them)."""
MAX_DURATION_MS: Final = 86_400_000
"""One day: `trace.rows.MAX_DURATION_MS` (`SpanAttrs`' `Millis` bound)."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


EXPIRES_AT: Final = "date_add(created_at, make_interval(days => retention_days), 'UTC')"
RETENTION_RANGE: Final = " AND ".join(map(str, RETENTION_DAYS))


def _retention(days: int) -> str:
    return (
        f"retention_days integer NOT NULL DEFAULT {days}"
        f" CHECK (retention_days BETWEEN {RETENTION_RANGE})"
    )


EXPIRY_COLUMN: Final = f"expires_at timestamptz NOT NULL GENERATED ALWAYS AS ({EXPIRES_AT}) STORED"

# `attrs`, held to `SpanAttrs` (module docstring). Plain concatenation, not f-strings: the regex
# and JSON hold braces. `jsonb - text[]` removes the listed keys: whatever is left is a key outside
# the list. The JSON path runs in strict mode, on an object only (the CASE), so it never raises.
ATTRS_OBJECT_CHECK: Final = (
    "jsonb_typeof(attrs) = 'object' AND octet_length(attrs::text) <= " + str(ATTRS_MAX_BYTES)
)
ATTRS_KEYS_CHECK: Final = "(attrs - ARRAY[" + _one_of(ATTR_KEYS) + "]) = '{}'::jsonb"
ATTRS_VALUES_CHECK: Final = (
    "CASE WHEN jsonb_typeof(attrs) <> 'object' THEN false"
    " ELSE NOT jsonb_path_exists(attrs - 'durations_ms', 'strict $.* ? (@.type() == \"object\""
    ' || @.type() == "array" || (@.type() == "string" && !(@ like_regex "'
    + ATTR_STRING
    + "\")))') END"
)
ATTRS_DURATIONS_CHECK: Final = (
    "CASE WHEN (attrs -> 'durations_ms') IS NULL THEN true"
    " WHEN jsonb_typeof(attrs -> 'durations_ms') <> 'object' THEN false"
    " ELSE ((attrs -> 'durations_ms') - ARRAY[" + _one_of(CHECK_CODES) + "]) = '{}'::jsonb"
    " AND NOT jsonb_path_exists(attrs -> 'durations_ms', 'strict $.* ? (@.type() != \"number\""
    " || @ < 0 || @ > " + str(MAX_DURATION_MS) + ")') END"
)
LIST_CHECKS: Final = {
    "trace_spans_name": SPAN_NAMES,
    "trace_spans_status": STATUSES,
    "trace_spans_attrs_keys": ATTR_KEYS,
    "trace_spans_attrs_durations": CHECK_CODES,
    "embedding_calls_outcome": CALL_OUTCOMES,
    "embedding_calls_input_type": INPUT_TYPES,
    "trace_drops_reason": DROP_REASONS,
    "llm_calls_outcome": CALL_OUTCOMES,
}
"""Each named CHECK that holds a list, and its list (the first `ARRAY[...]` in its definition): a
test reads them back from the database at head and compares them with the code (noah F4)."""

# One statement per op.execute: asyncpg sends each through the extended protocol, which takes one.
CREATE_TABLES: Final = (
    f"""
    CREATE TABLE trace_spans (
        business_id text NOT NULL REFERENCES businesses (business_id),
        trace_id text NOT NULL CHECK (trace_id ~ '{TRACE_ID}' AND trace_id <> '{ZERO_TRACE_ID}'),
        span_id text NOT NULL CHECK (span_id ~ '{SPAN_ID}' AND span_id <> '{ZERO_SPAN_ID}'),
        parent_span_id text CHECK (parent_span_id ~ '{SPAN_ID}'),
        name text NOT NULL CONSTRAINT trace_spans_name CHECK (name IN ({_one_of(SPAN_NAMES)})),
        seq integer NOT NULL CHECK (seq >= 0),
        session_id uuid,
        started_at timestamptz NOT NULL,
        start_offset_ms double precision NOT NULL
            CHECK (start_offset_ms BETWEEN 0 AND {MAX_DURATION_MS}),
        duration_ms double precision NOT NULL CHECK (duration_ms BETWEEN 0 AND {MAX_DURATION_MS}),
        approximate boolean NOT NULL DEFAULT false,
        status text NOT NULL CONSTRAINT trace_spans_status CHECK (status IN ({_one_of(STATUSES)})),
        attrs jsonb NOT NULL DEFAULT '{{}}',
        {_retention(SPAN_RETENTION_DAYS)},
        created_at timestamptz NOT NULL DEFAULT now(),
        {EXPIRY_COLUMN},
        PRIMARY KEY (business_id, trace_id, span_id),
        FOREIGN KEY (business_id, session_id) REFERENCES sessions (business_id, id),
        CONSTRAINT trace_spans_attrs_object CHECK ({ATTRS_OBJECT_CHECK}),
        CONSTRAINT trace_spans_attrs_keys CHECK ({ATTRS_KEYS_CHECK}),
        CONSTRAINT trace_spans_attrs_values CHECK ({ATTRS_VALUES_CHECK}),
        CONSTRAINT trace_spans_attrs_durations CHECK ({ATTRS_DURATIONS_CHECK}),
        CHECK ((name = '{ROOT}') = (parent_span_id IS NULL)),
        CHECK (parent_span_id IS NULL OR parent_span_id <> span_id),
        CHECK (session_id IS NULL OR parent_span_id IS NULL),
        CHECK (name = '{ROOT}' OR seq > 0)
    )
    """,
    # One root per trace; `business_id` first (ADR 0009: uniqueness ignores RLS).
    "CREATE UNIQUE INDEX trace_spans_one_root ON trace_spans (business_id, trace_id)"
    " WHERE parent_span_id IS NULL",
    # PR 4's windows, cost per conversation (the root's session) and the purge, per business.
    # Only roots are read by start time (PR 4 and PR 6), so the window index holds roots alone
    # (noah's PR 4 review, diego 6).
    "CREATE INDEX trace_spans_business_started ON trace_spans (business_id, started_at)"
    " WHERE parent_span_id IS NULL",
    "CREATE INDEX trace_spans_business_session ON trace_spans (business_id, session_id)"
    " WHERE session_id IS NOT NULL",
    "CREATE INDEX trace_spans_business_expires ON trace_spans (business_id, expires_at)",
    f"""
    CREATE TABLE embedding_calls (
        business_id text NOT NULL REFERENCES businesses (business_id),
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        operation text NOT NULL
            CHECK (operation ~ '{SLUG}' AND length(operation) <= {SLUG_MAX}),
        input_type text NOT NULL
            CONSTRAINT embedding_calls_input_type CHECK (input_type IN ({_one_of(INPUT_TYPES)})),
        model_requested text NOT NULL CHECK (model_requested ~ '{OPAQUE_ID}'),
        model_answered text CHECK (model_answered ~ '{OPAQUE_ID}'),
        outcome text NOT NULL
            CONSTRAINT embedding_calls_outcome CHECK (outcome IN ({_one_of(CALL_OUTCOMES)})),
        inputs integer NOT NULL CHECK (inputs >= 0),
        token_estimate bigint NOT NULL CHECK (token_estimate >= 0),
        reported_tokens bigint CHECK (reported_tokens >= 0),
        attempts integer NOT NULL CHECK (attempts >= 0),
        retries integer NOT NULL CHECK (retries >= 0),
        latency_ms double precision NOT NULL CHECK (latency_ms >= 0),
        trace_id text CHECK (trace_id ~ '{TRACE_ID}' AND trace_id <> '{ZERO_TRACE_ID}'),
        cost_usd numeric NOT NULL CHECK (cost_usd >= 0),
        cost_complete boolean NOT NULL,
        usd_per_million_tokens numeric CHECK (usd_per_million_tokens >= 0),
        price_checked date,
        {_retention(CALL_RETENTION_DAYS)},
        created_at timestamptz NOT NULL DEFAULT now(),
        {EXPIRY_COLUMN},
        PRIMARY KEY (business_id, id),
        CHECK ((usd_per_million_tokens IS NULL) = (price_checked IS NULL)),
        CHECK (reported_tokens IS NOT NULL OR cost_usd = 0),
        CHECK (trace_id IS NOT NULL OR operation IN ({_one_of(KB_OPERATIONS)}))
    )
    """,
    # The trace join, PR 4's windows and the purge, per business.
    "CREATE INDEX embedding_calls_business_trace ON embedding_calls (business_id, trace_id)",
    "CREATE INDEX embedding_calls_business_created ON embedding_calls (business_id, created_at)",
    "CREATE INDEX embedding_calls_business_expires ON embedding_calls (business_id, expires_at)",
    f"""
    CREATE TABLE trace_drops (
        business_id text NOT NULL REFERENCES businesses (business_id),
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        reason text NOT NULL
            CONSTRAINT trace_drops_reason CHECK (reason IN ({_one_of(DROP_REASONS)})),
        count integer NOT NULL CHECK (count > 0),
        first_at timestamptz NOT NULL,
        last_at timestamptz NOT NULL,
        {_retention(CALL_RETENTION_DAYS)},
        created_at timestamptz NOT NULL DEFAULT now(),
        {EXPIRY_COLUMN},
        PRIMARY KEY (business_id, id),
        CHECK (first_at <= last_at)
    )
    """,
    # PR 4's windows (a drop's last time) and the purge, per business.
    "CREATE INDEX trace_drops_business_last ON trace_drops (business_id, last_at)",
    "CREATE INDEX trace_drops_business_expires ON trace_drops (business_id, expires_at)",
)

ALTER_TABLES: Final = (
    f"ALTER TABLE llm_calls ADD COLUMN {_retention(CALL_RETENTION_DAYS)}",
    f"ALTER TABLE llm_calls ADD COLUMN {EXPIRY_COLUMN}",
    # [proposal] leo (review of PR 2): the shapes `embedding_calls` holds, on the table that is
    # still empty (`CallRecord` is re-validated before every insert: defence in depth).
    f"ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_trace_id"
    f" CHECK (trace_id ~ '{TRACE_ID}' AND trace_id <> '{ZERO_TRACE_ID}')",
    f"ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_outcome"
    f" CHECK (outcome IN ({_one_of(CALL_OUTCOMES)}))",
    "CREATE INDEX llm_calls_business_trace ON llm_calls (business_id, trace_id)",
    "CREATE INDEX llm_calls_business_expires ON llm_calls (business_id, expires_at)",
    f"ALTER TABLE widget_turns ADD COLUMN {_retention(TURN_RETENTION_DAYS)}",
    f"ALTER TABLE widget_turns ADD COLUMN {EXPIRY_COLUMN}",
    "CREATE INDEX widget_turns_business_expires ON widget_turns (business_id, expires_at)",
    # PR 4's report filters (diego 2, PR 4 review): turns by write time, confirm audit rows and
    # confirmed actions by trace id, each led by `business_id`.
    "CREATE INDEX widget_turns_business_created ON widget_turns (business_id, created_at)",
    "CREATE INDEX tool_audit_business_confirm_trace ON tool_audit (business_id, trace_id)"
    " WHERE phase = 'confirm'",
    "CREATE INDEX pending_actions_business_confirm_trace"
    " ON pending_actions (business_id, confirm_trace_id) WHERE confirm_trace_id IS NOT NULL",
    f"ALTER TABLE turn_feedback ADD COLUMN {_retention(TURN_RETENTION_DAYS)}",
    f"ALTER TABLE turn_feedback ADD COLUMN {EXPIRY_COLUMN}",
    "CREATE INDEX turn_feedback_business_expires ON turn_feedback (business_id, expires_at)",
)

# Column lists, not whole tables: the app role never chooses an id, `created_at` or (generated)
# `expires_at` (the writer's statements, `trace.writer`, name exactly these: a test compares).
SPAN_INSERT_COLUMNS: Final = (
    "business_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "seq",
    "session_id",
    "started_at",
    "start_offset_ms",
    "duration_ms",
    "approximate",
    "status",
    "attrs",
    "retention_days",
)
EMBEDDING_INSERT_COLUMNS: Final = (
    "business_id",
    "operation",
    "input_type",
    "model_requested",
    "model_answered",
    "outcome",
    "inputs",
    "token_estimate",
    "reported_tokens",
    "attempts",
    "retries",
    "latency_ms",
    "trace_id",
    "cost_usd",
    "cost_complete",
    "usd_per_million_tokens",
    "price_checked",
    "retention_days",
)
DROP_INSERT_COLUMNS: Final = (
    "business_id",
    "reason",
    "count",
    "first_at",
    "last_at",
    "retention_days",
)
LLM_INSERT_COLUMNS: Final = (
    "record_version",
    "business_id",
    "alias",
    "model_requested",
    "model_answered",
    "catalog_version",
    "inference_geo",
    "outcome",
    "stop_reason",
    "attempts",
    "retries",
    "repairs",
    "attempt_timeouts",
    "first_try_valid",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_5m_tokens",
    "cache_write_1h_tokens",
    "cost_usd",
    "cost_complete",
    "cache_hit",
    "latency_ms",
    "request_ids",
    "trace_id",
    "operation",
    "retention_days",
)
"""`CallRecord`'s fields plus the retention: 0002's columns but `id` and `created_at`."""


def _columns(columns: Sequence[str]) -> str:
    return ", ".join(columns)


GRANTS: Final = (
    f"GRANT SELECT ON {', '.join(NEW_TABLES)} TO {APP_ROLE}",
    f"GRANT INSERT ({_columns(SPAN_INSERT_COLUMNS)}) ON trace_spans TO {APP_ROLE}",
    f"GRANT INSERT ({_columns(EMBEDDING_INSERT_COLUMNS)}) ON embedding_calls TO {APP_ROLE}",
    f"GRANT INSERT ({_columns(DROP_INSERT_COLUMNS)}) ON trace_drops TO {APP_ROLE}",
    # [proposal] 0002's table-wide INSERT on `llm_calls`, narrowed (module docstring).
    f"REVOKE INSERT ON llm_calls FROM {APP_ROLE}",
    f"GRANT INSERT ({_columns(LLM_INSERT_COLUMNS)}) ON llm_calls TO {APP_ROLE}",
)

EXPIRY_POLICY: Final = "hidden_at_expiry"
"""A RESTRICTIVE `SELECT` policy for the app role, AND-ed with `business_isolation` (D4 (a))."""
TURN_NOT_EXPIRED: Final = (
    "EXISTS (SELECT 1 FROM widget_turns t WHERE t.business_id = turn_feedback.business_id"
    " AND t.session_id = turn_feedback.session_id AND t.trace_id = turn_feedback.trace_id"
    " AND t.expires_at > now())"
)
"""A rating is visible only while its turn is (module docstring)."""
EXPIRY_POLICIES: Final = (
    *(
        f"CREATE POLICY {EXPIRY_POLICY} ON {table} AS RESTRICTIVE FOR SELECT TO {APP_ROLE}"
        " USING (expires_at > now())"
        for table in (*NEW_TABLES, "llm_calls", "widget_turns")
    ),
    f"CREATE POLICY {EXPIRY_POLICY} ON turn_feedback AS RESTRICTIVE FOR SELECT TO {APP_ROLE}"
    f" USING (expires_at > now() AND {TURN_NOT_EXPIRED})",
)


def row_security(table: str) -> tuple[str, ...]:
    """0002's three statements for one table: RLS on, forced, and the one business policy."""
    return (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY business_isolation ON {table}"
        f" USING (business_id = {CURRENT_BUSINESS})"
        f" WITH CHECK (business_id = {CURRENT_BUSINESS})",
    )


UPGRADE: Final = (
    *CREATE_TABLES,
    *(statement for table in NEW_TABLES for statement in row_security(table)),
    *ALTER_TABLES,
    *EXPIRY_POLICIES,
    *GRANTS,
)
DOWNGRADE: Final = (
    f"REVOKE INSERT ON llm_calls FROM {APP_ROLE}",
    f"GRANT INSERT ON llm_calls TO {APP_ROLE}",
    *(f"DROP POLICY {EXPIRY_POLICY} ON {table}" for table in reversed(EXPIRING_TABLES)),
    "DROP INDEX turn_feedback_business_expires",
    "ALTER TABLE turn_feedback DROP COLUMN expires_at",
    "ALTER TABLE turn_feedback DROP COLUMN retention_days",
    "DROP INDEX pending_actions_business_confirm_trace",
    "DROP INDEX tool_audit_business_confirm_trace",
    "DROP INDEX widget_turns_business_created",
    "DROP INDEX widget_turns_business_expires",
    "ALTER TABLE widget_turns DROP COLUMN expires_at",
    "ALTER TABLE widget_turns DROP COLUMN retention_days",
    "DROP INDEX llm_calls_business_expires",
    "DROP INDEX llm_calls_business_trace",
    "ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_outcome",
    "ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_trace_id",
    "ALTER TABLE llm_calls DROP COLUMN expires_at",
    "ALTER TABLE llm_calls DROP COLUMN retention_days",
    f"DROP TABLE {', '.join(reversed(NEW_TABLES))}",
)
"""The upgrade undone, in reverse (module docstring)."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
