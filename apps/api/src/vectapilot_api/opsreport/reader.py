"""The ops report's one reader (M9 PR 4; O2, zara Z6): the app role, under RLS, one business, one
snapshot. Shared by the CLI and PR 6's metrics route, so there is never a second implementation and
the route never imports an owner path (sofia 2).

- **The app role only.** `read_report_rows` goes through `Database.business_transaction`, which
  checks first that the connection's role cannot skip RLS (ADR 0009): run as the owner, it refuses.
  Expired rows are hidden by PR 2's restrictive policy, exactly as for the API.
- **RLS plus its own clause.** Every statement also names `business_id = :business_id`, inside its
  subqueries too (the `extraction/purge.py` pattern; a unit test checks that each FROM is followed
  by it, and that no statement holds a comment).
- **One snapshot** (`snapshot=True`: REPEATABLE READ READ ONLY): the spans, the cost rows and the
  turn rows agree with each other, and nothing here can write.
- **A row cap, never a silent cut** (P10): each statement asks for one row more than the cap; past
  it, `RowCapExceeded` (narrow the window). A truncated read would bias every number.
- **A bounded read** (diego 3): `statement_timeout` is set for this transaction only
  (`set_config(..., true)`, as `tools/executor.py`), so D19 (b) (no timeout for the app role) is
  untouched; the CLI adds an `asyncio.timeout` backstop. Both values are configuration
  [proposal], not measurements.
- **No cost rows unless asked** (zara 4, D20 (a)): `include_cost` is keyword-only with no default;
  PR 6's route passes False and never selects `llm_calls` or `embedding_calls`.
- **Only the columns `rows.py` names**: never text, arguments, `customer_ref` or a token hash
  (`pending_actions` gives its business and `confirm_trace_id` only, a read the write boundary test
  allows).

**Aligned with PR 2's migration 0012** (rows.py): `COLUMNS` lists every column read, by table;
`tests/opsreport/test_pr2_alignment.py` compares it with the merged 0012 (no skip).
- **One public read** (zara F2): `read_report_rows` checks the role first. Its inner half,
  `read_rows_in_transaction`, checks no role: only this module calls it in `src/` (a unit test
  fences that), and the tests call it on the owner's connection on purpose, where RLS cannot help
  (`tests/opsreport/test_reader_db.py`'s red proofs, the canary suite's "ops report reader").
- **Windows past span retention** (noah F3): spans are kept 14 days by default, call rows 90. Cost
  and turn rows are read when created in the window **or** when their trace is one of the window's,
  and each cost row carries its `created_at`: the per-business lines count the first kind, cost per
  conversation and per turn join the second.
- **Two arms, `UNION ALL`** (diego 1, measured with EXPLAIN on Postgres 18): `created OR trace_id
  IN (subquery)` keeps the subquery a filter run on every row, so Postgres reads the business's
  whole history; one arm per index reads only the window. The second arm leaves out what the first
  returned (`NOT (created in the window)`; `created_at` is NOT NULL), so each row is read once.
  Never plain `UNION`: no id is selected, and two $0 cache hits written in one batch are equal rows
  that it would merge into one.
- **Rows come back in no order** (no ORDER BY): the report sorts everything it prints, and a test
  feeds every table reversed and expects the same bytes (diego 7).
- **For PR 6** (diego 4): parsing and `build_report` are synchronous CPU work. The CLI has nothing
  else to serve; the route runs them in `asyncio.to_thread`, or keeps its cap small and measured.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import RowMapping, TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.db import Database, parse_business_id
from vectapilot_api.opsreport.rows import (
    ConfirmAuditRow,
    ConfirmedTraceRow,
    DropRow,
    EmbeddingCallRow,
    LlmCallRow,
    ReportRows,
    ReportWindow,
    RowShapeError,
    SpanRow,
    TurnRow,
)

Row = Mapping[Any, Any]
"""One result row as SQLAlchemy's `RowMapping` gives it (a test passes a plain dict)."""

DEFAULT_ROW_CAP: Final = 50_000
"""Rows per table for the CLI [proposal; configuration, not a measurement; lowered from 200 000 by
diego 4: seven tables loaded in full at that cap are heavy on this machine]. PR 6's route sets its
own, smaller cap."""
DEFAULT_STATEMENT_TIMEOUT_MS: Final = 30_000
"""Each statement's server-side limit for the CLI [proposal; configuration, not a measurement]
(diego 3). PR 6's route passes its own, smaller one."""

WINDOW_ROOTS: Final = """
          SELECT trace_id FROM trace_spans
          WHERE business_id = :business_id AND parent_span_id IS NULL
            AND started_at >= :since AND started_at < :until"""
"""The window's traces: this business's roots that started in `[since, until)`."""

COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "trace_spans": (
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
    ),
    "llm_calls": (
        "business_id",
        "trace_id",
        "operation",
        "alias",
        "model_answered",
        "catalog_version",
        "cost_usd",
        "cost_complete",
        "cache_hit",
        "created_at",
    ),
    "embedding_calls": (
        "business_id",
        "trace_id",
        "operation",
        "model_answered",
        "outcome",
        "token_estimate",
        "reported_tokens",
        "attempts",
        "retries",
        "cost_usd",
        "cost_complete",
        "usd_per_million_tokens",
        "created_at",
    ),
    "widget_turns": (
        "business_id",
        "session_id",
        "trace_id",
        "kind",
        "reason",
        "answer_outcome",
        "channel",
        "ui_language",
    ),
    "tool_audit": ("business_id", "trace_id", "outcome"),
    "trace_drops": ("business_id", "reason", "count", "first_at", "last_at"),
}
"""Every column each statement reads, by table: the one list a test compares with 0012 (the SELECT
lists below are built from it). `pending_actions`' two columns stay a literal statement below: the
write boundary test reads every string that names a confirm column as one whole SELECT."""


def _select(table: str) -> str:
    return f"SELECT {', '.join(COLUMNS[table])}\n    FROM {table}"  # noqa: S608 (constants only)


def _created_or_traced(table: str) -> TextClause:
    """A table's rows created in the window, then, apart, those of the window's traces created
    outside it (module docstring, diego 1): two arms, each on its own index, read once each."""
    return text(
        f"""
    {_select(table)}
    WHERE business_id = :business_id
      AND created_at >= :since AND created_at < :until
    UNION ALL
    {_select(table)}
    WHERE business_id = :business_id
      AND trace_id IN ({WINDOW_ROOTS}
      )
      AND NOT (created_at >= :since AND created_at < :until)
    LIMIT :row_limit
    """
    )


STATEMENT_TIMEOUT: Final = text("SELECT set_config('statement_timeout', :statement_timeout, true)")
"""`SET LOCAL statement_timeout` as a function (`SET` takes no bind parameter): it ends with the
transaction, so a pooled connection keeps none (diego 3)."""
SPANS: Final = text(
    f"""
    {_select("trace_spans")}
    WHERE business_id = :business_id
      AND trace_id IN ({WINDOW_ROOTS}
      )
    LIMIT :row_limit
    """
)
# Cost rows (noah F3): those created in the window (the per-business lines) and those of the
# window's traces (cost per conversation and per turn), whichever their `created_at`.
LLM_CALLS: Final = _created_or_traced("llm_calls")
EMBEDDING_CALLS: Final = _created_or_traced("embedding_calls")
TURNS: Final = _created_or_traced("widget_turns")
CONFIRM_AUDITS: Final = text(
    f"""
    {_select("tool_audit")}
    WHERE business_id = :business_id AND phase = 'confirm'
      AND trace_id IN ({WINDOW_ROOTS}
      )
    LIMIT :row_limit
    """
)
CONFIRMED_TRACES: Final = text(
    """
    SELECT business_id, confirm_trace_id AS trace_id
    FROM pending_actions
    WHERE business_id = :business_id
      AND confirm_trace_id IN (
          SELECT trace_id FROM trace_spans
          WHERE business_id = :business_id AND parent_span_id IS NULL
            AND started_at >= :since AND started_at < :until
      )
    LIMIT :row_limit
    """
)
"""A literal, not built from `WINDOW_ROOTS` (`COLUMNS`' docstring); a test checks its subquery is
`WINDOW_ROOTS`. Its `business_id` is checked again in Python, as every other table's (zara 2)."""
DROPS: Final = text(
    f"""
    {_select("trace_drops")}
    WHERE business_id = :business_id AND last_at >= :since AND first_at < :until
    LIMIT :row_limit
    """
)
"""Drops whose `[first_at, last_at]` overlaps the window (noah F2 (c))."""
STATEMENTS: Final = (
    SPANS,
    LLM_CALLS,
    EMBEDDING_CALLS,
    TURNS,
    CONFIRM_AUDITS,
    CONFIRMED_TRACES,
    DROPS,
)
"""Every read this module sends, in order (a unit test reads each one); `STATEMENT_TIMEOUT` goes
first, and without `include_cost` the two cost statements are not sent."""


class RowCapExceeded(Exception):
    """A table held more rows in the window than the cap: nothing is reported (narrow the window).
    The message names the table and the cap, never a value."""


def _positive(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive int")
    return value


async def read_report_rows(
    database: Database,
    business_id: str,
    window: ReportWindow,
    *,
    include_cost: bool,
    row_cap: int = DEFAULT_ROW_CAP,
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
) -> ReportRows:
    """Every row of `business_id` the report needs for `window`, in one read-only snapshot as the
    app role (module docstring). Without `include_cost`, no cost row is selected."""
    valid = parse_business_id(business_id)
    async with database.business_transaction(valid, snapshot=True) as connection:
        return await read_rows_in_transaction(
            connection,
            valid,
            window,
            include_cost=include_cost,
            row_cap=row_cap,
            statement_timeout_ms=statement_timeout_ms,
        )


async def read_rows_in_transaction(
    connection: AsyncConnection,
    business_id: str,
    window: ReportWindow,
    *,
    include_cost: bool,
    row_cap: int,
    statement_timeout_ms: int,
) -> ReportRows:
    """The timeout, then the reads, on a connection whose transaction already set `business_id`.
    No role check here: production code calls `read_report_rows` (module docstring, zara F2)."""
    _positive(row_cap, "row_cap")
    _positive(statement_timeout_ms, "statement_timeout_ms")
    await connection.execute(STATEMENT_TIMEOUT, {"statement_timeout": str(statement_timeout_ms)})
    params: dict[str, object] = {
        "business_id": business_id,
        "since": window.since,
        "until": window.until,
        "row_limit": row_cap + 1,
    }

    async def rows(table: str, statement: TextClause) -> Sequence[RowMapping]:
        result = (await connection.execute(statement, params)).mappings().all()
        if len(result) > row_cap:
            raise RowCapExceeded(f"{table}: more than {row_cap} rows in the window")
        return result

    spans = await rows("trace_spans", SPANS)
    llm_calls = await rows("llm_calls", LLM_CALLS) if include_cost else ()
    embedding_calls = await rows("embedding_calls", EMBEDDING_CALLS) if include_cost else ()
    turns = await rows("widget_turns", TURNS)
    audits = await rows("tool_audit", CONFIRM_AUDITS)
    confirmed = await rows("pending_actions", CONFIRMED_TRACES)
    drops = await rows("trace_drops", DROPS)
    return ReportRows(
        spans=tuple(span_row(row) for row in spans),
        llm_calls=tuple(llm_call_row(row) for row in llm_calls),
        embedding_calls=tuple(embedding_call_row(row) for row in embedding_calls),
        turns=tuple(turn_row(row) for row in turns),
        confirm_audits=tuple(confirm_audit_row(row) for row in audits),
        confirmed_traces=tuple(confirmed_trace_row(row) for row in confirmed),
        drops=tuple(drop_row(row) for row in drops),
    )


# ── Parsers: a column's type is checked, its value never printed ─────────────────────────────


def span_row(row: Row) -> SpanRow:
    table = "trace_spans"
    return SpanRow(
        business_id=_text(row, table, "business_id"),
        trace_id=_text(row, table, "trace_id"),
        span_id=_text(row, table, "span_id"),
        parent_span_id=_optional(row, table, "parent_span_id", _text),
        name=_text(row, table, "name"),
        session_id=_optional(row, table, "session_id", _uuid),
        started_at=_aware(row, table, "started_at"),
        duration_ms=_millis(row, table, "duration_ms"),
        status=_text(row, table, "status"),
        attrs=_attrs(row, table, "attrs"),
        seq=_count(row, table, "seq"),
        start_offset_ms=_millis(row, table, "start_offset_ms"),
        approximate=_flag(row, table, "approximate"),
    )


def llm_call_row(row: Row) -> LlmCallRow:
    table = "llm_calls"
    return LlmCallRow(
        business_id=_text(row, table, "business_id"),
        trace_id=_optional(row, table, "trace_id", _text),
        operation=_optional(row, table, "operation", _text),
        alias=_text(row, table, "alias"),
        model_answered=_optional(row, table, "model_answered", _text),
        catalog_version=_text(row, table, "catalog_version"),
        cost_usd=_usd(row, table, "cost_usd"),
        cost_complete=_flag(row, table, "cost_complete"),
        cache_hit=_flag(row, table, "cache_hit"),
        created_at=_aware(row, table, "created_at"),
    )


def embedding_call_row(row: Row) -> EmbeddingCallRow:
    table = "embedding_calls"
    return EmbeddingCallRow(
        business_id=_text(row, table, "business_id"),
        trace_id=_optional(row, table, "trace_id", _text),
        operation=_text(row, table, "operation"),
        model_answered=_optional(row, table, "model_answered", _text),
        outcome=_text(row, table, "outcome"),
        token_estimate=_count(row, table, "token_estimate"),
        reported_tokens=_optional(row, table, "reported_tokens", _count),
        attempts=_count(row, table, "attempts"),
        retries=_count(row, table, "retries"),
        cost_usd=_usd(row, table, "cost_usd"),
        cost_complete=_flag(row, table, "cost_complete"),
        usd_per_million_tokens=_optional(row, table, "usd_per_million_tokens", _usd),
        created_at=_aware(row, table, "created_at"),
    )


def turn_row(row: Row) -> TurnRow:
    table = "widget_turns"
    return TurnRow(
        business_id=_text(row, table, "business_id"),
        session_id=_uuid(row, table, "session_id"),
        trace_id=_text(row, table, "trace_id"),
        kind=_text(row, table, "kind"),
        reason=_optional(row, table, "reason", _text),
        answer_outcome=_optional(row, table, "answer_outcome", _text),
        channel=_text(row, table, "channel"),
        ui_language=_text(row, table, "ui_language"),
    )


def confirm_audit_row(row: Row) -> ConfirmAuditRow:
    table = "tool_audit"
    return ConfirmAuditRow(
        business_id=_text(row, table, "business_id"),
        trace_id=_text(row, table, "trace_id"),
        outcome=_text(row, table, "outcome"),
    )


def confirmed_trace_row(row: Row) -> ConfirmedTraceRow:
    table = "pending_actions"
    return ConfirmedTraceRow(
        business_id=_text(row, table, "business_id"),
        trace_id=_text(row, table, "trace_id"),
    )


def drop_row(row: Row) -> DropRow:
    table = "trace_drops"
    count = _count(row, table, "count")
    first_at = _aware(row, table, "first_at")
    last_at = _aware(row, table, "last_at")
    if count < 1:
        raise _bad(table, "count", "a count >= 1")
    if last_at < first_at:
        raise _bad(table, "last_at", "at or after first_at")
    return DropRow(
        business_id=_text(row, table, "business_id"),
        reason=_text(row, table, "reason"),
        count=count,
        first_at=first_at,
        last_at=last_at,
    )


def _value(row: Row, table: str, column: str) -> object:
    if column not in row:
        raise RowShapeError(f"{table}.{column}: missing")
    value: object = row[column]
    return value


def _bad(table: str, column: str, shape: str) -> RowShapeError:
    return RowShapeError(f"{table}.{column}: not {shape}")


def _optional[T](
    row: Row,
    table: str,
    column: str,
    parse: Callable[[Row, str, str], T],
) -> T | None:
    return None if _value(row, table, column) is None else parse(row, table, column)


def _text(row: Row, table: str, column: str) -> str:
    value = _value(row, table, column)
    if not isinstance(value, str) or not value:
        raise _bad(table, column, "a non-empty string")
    return value


def _uuid(row: Row, table: str, column: str) -> UUID:
    value = _value(row, table, column)
    if isinstance(value, UUID):  # asyncpg's own UUID type is a subclass
        return UUID(int=value.int)
    if not isinstance(value, str):
        raise _bad(table, column, "a uuid")
    try:
        return UUID(value)
    except ValueError:
        raise _bad(table, column, "a uuid") from None


def _aware(row: Row, table: str, column: str) -> datetime:
    value = _value(row, table, column)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise _bad(table, column, "a timezone-aware timestamp")
    return value


def _millis(row: Row, table: str, column: str) -> float:
    value = _value(row, table, column)
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 1e12:
        raise _bad(table, column, "a finite duration >= 0")
    return float(value)


def _count(row: Row, table: str, column: str) -> int:
    value = _value(row, table, column)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _bad(table, column, "a count >= 0")
    return value


def _usd(row: Row, table: str, column: str) -> Decimal:
    value = _value(row, table, column)
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise _bad(table, column, "a finite Decimal >= 0 (never a float)")
    return value


def _flag(row: Row, table: str, column: str) -> bool:
    value = _value(row, table, column)
    if not isinstance(value, bool):
        raise _bad(table, column, "a boolean")
    return value


def _attrs(row: Row, table: str, column: str) -> Mapping[str, object]:
    """jsonb arrives as text through `text()` (asyncpg's default codec), or as a dict."""
    value = _value(row, table, column)
    if value is None:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise _bad(table, column, "a JSON object") from None
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise _bad(table, column, "a JSON object")
    return dict(value)
