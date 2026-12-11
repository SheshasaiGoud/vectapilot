"""PR 4's mirror of PR 2 (M9 PR 4; noah F3, F5, PR 2's review): the report reads PR 2's tables
without importing PR 2's code, so its names are written out here and in `opsreport.rows` /
`opsreport.reader` / `opsreport.traffic`. This module compares them with the real thing.

- **Against migration 0012** (`test_the_reader_reads_only_columns_migration_0012_has`): every
  column `reader.COLUMNS` reads exists in 0012 (an insert column, or one the database fills:
  `id`, `created_at`, `expires_at`), and the report's closed lists are 0012's (drop reasons, call
  outcomes, span names, statuses, attribute keys, KB operations, the span retention default). The
  drop reasons are 0013's since M10 PR 12 (`app_error`, a re-added CHECK: 0012 is never edited).
- **Against PR 2's code** (`test_the_mirrors_match_pr2s_code`): `MAYBE_BILLED_OUTCOMES`, the
  maybe-billed rule on a grid of rows, the drop units, the retention, `agent_turn`'s missing
  kind on an error, and the `turn` span's name and `timeout` status (PR 3's reading, 2026-12-07).

**Both run** since PR 2 merged (#101, 0012 and `vectapilot_api.trace.rows` on main): a drift fails
here before any report reads a wrong column. They no longer skip when either is missing (a moved
file would otherwise pass in silence). The red proofs below run the same comparisons on a faithful
stand-in and on each kind of drift.
"""

import importlib
import importlib.util
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Final

import pytest

from vectapilot_api.opsreport.reader import COLUMNS
from vectapilot_api.opsreport.rows import (
    DROP_UNITS,
    KB_OPERATIONS,
    MAYBE_BILLED_OUTCOMES,
    ROOT_SPAN,
    SPAN_RETENTION_DAYS,
    EmbeddingCallRow,
)
from vectapilot_api.opsreport.traffic import (
    AGENT_TURN,
    ATTRS_READ,
    ERROR_KIND,
    RAG_ANSWER,
    TIMEOUT_STATUS,
    TOOL_CALL,
    TURN_SPAN,
)
from vectapilot_api.trace import rows as trace_rows
from vectapilot_api.trace import types as trace_types

API_ROOT: Final = Path(__file__).resolve().parents[2]
MIGRATION_0012: Final = API_ROOT / "migrations" / "versions" / "0012_trace_store.py"
MIGRATION_0013: Final = API_ROOT / "migrations" / "versions" / "0013_untraced_app_errors.py"
"""M10 PR 12: re-adds `trace_drops_reason` with `app_error`, and lets the app insert `error_type`
(a column PR 4 does not read)."""
FILLED_BY_THE_DATABASE: Final = frozenset({"id", "created_at", "expires_at"})
"""Columns the app role never inserts (0012's grants): read, never in an insert list."""
PR2_TABLES: Final = ("trace_spans", "embedding_calls", "trace_drops", "llm_calls")
"""The tables 0012 creates or whose insert grant it lists: `widget_turns`, `tool_audit` and
`pending_actions` are merged migrations' (0006, 0009), checked by the unit tests already."""
CALL_OUTCOMES: Final = frozenset(
    {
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
    }
)
"""`gateway.types.CallOutcome` (on main): the grid's outcomes."""


def load_migration(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def insert_columns(migration: ModuleType) -> Mapping[str, tuple[str, ...]]:
    return {
        "trace_spans": tuple(migration.SPAN_INSERT_COLUMNS),
        "embedding_calls": tuple(migration.EMBEDDING_INSERT_COLUMNS),
        "trace_drops": tuple(migration.DROP_INSERT_COLUMNS),
        "llm_calls": tuple(migration.LLM_INSERT_COLUMNS),
    }


def migration_differences(migration: ModuleType) -> list[str]:
    """What PR 4 reads or mirrors that `migration` (0012) does not have, one line each."""
    found: list[str] = []
    for table, columns in insert_columns(migration).items():
        unknown = sorted(set(COLUMNS[table]) - set(columns) - FILLED_BY_THE_DATABASE)
        found += [f"{table}.{column}: read by PR 4, not in 0012" for column in unknown]
    if tuple(DROP_UNITS) != tuple(migration.DROP_REASONS):
        found.append("trace_drops.reason: PR 4's DROP_UNITS differ from 0012's DROP_REASONS")
    if not set(migration.CALL_OUTCOMES) >= MAYBE_BILLED_OUTCOMES:
        found.append("embedding_calls.outcome: a maybe-billed outcome 0012 does not allow")
    if SPAN_RETENTION_DAYS != migration.SPAN_RETENTION_DAYS:
        found.append("trace_spans.retention_days: PR 4's default differs from 0012's")
    if ROOT_SPAN != migration.ROOT:
        found.append("trace_spans.name: PR 4's root differs from 0012's")
    if not {AGENT_TURN, RAG_ANSWER, TOOL_CALL, TURN_SPAN} <= set(migration.SPAN_NAMES):
        found.append("trace_spans.name: a span PR 4 reads that 0012 does not allow")
    if ERROR_KIND not in migration.STATUSES:
        found.append("trace_spans.status: PR 4's error status is not 0012's")
    if TIMEOUT_STATUS not in migration.STATUSES:
        found.append("trace_spans.status: PR 4's timeout status is not 0012's")
    unknown_keys = sorted(ATTRS_READ - set(migration.ATTR_KEYS))
    found += [f"trace_spans.attrs.{key}: read by PR 4, not in 0012" for key in unknown_keys]
    if set(migration.KB_OPERATIONS) != KB_OPERATIONS:
        found.append("embedding_calls.operation: PR 4's KB operations differ from 0012's")
    return found


def grid() -> list[EmbeddingCallRow]:
    """Every outcome, with and without reported tokens, over 0-3 attempts and 0-2 retries."""
    return [
        EmbeddingCallRow(
            business_id="sunrise-clinic",
            trace_id=None,
            operation="kb-ingest",
            model_answered=None,
            outcome=outcome,
            token_estimate=10,
            reported_tokens=reported,
            attempts=attempts,
            retries=retries,
            cost_usd=Decimal(0),
            cost_complete=False,
            usd_per_million_tokens=None,
            created_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        for outcome in sorted(CALL_OUTCOMES)
        for reported in (None, 7)
        for attempts in range(4)
        for retries in range(max(attempts, 1))
    ]


def code_differences(trace_rows: ModuleType, trace_types: ModuleType) -> list[str]:
    """What PR 4 mirrors that PR 2's `trace.rows` and `trace.types` say otherwise, one line each."""
    found: list[str] = []
    if {str(o) for o in trace_rows.MAYBE_BILLED_OUTCOMES} != MAYBE_BILLED_OUTCOMES:
        found.append("MAYBE_BILLED_OUTCOMES differs from trace.rows")
    for row in grid():
        record = SimpleNamespace(
            outcome=row.outcome,
            reported_tokens=row.reported_tokens,
            attempts=row.attempts,
            retries=row.retries,
        )
        if row.maybe_billed != trace_rows.maybe_billed(record):
            found.append(f"maybe_billed differs from trace.rows for outcome {row.outcome}")
            break
    units = {str(reason): unit for reason, unit in trace_types.STORED_DROP_UNITS.items()}
    if dict(DROP_UNITS) != units:
        found.append("DROP_UNITS differ from trace.types.STORED_DROP_UNITS")
    if SPAN_RETENTION_DAYS != trace_rows.SPAN_RETENTION_DAYS:
        found.append("SPAN_RETENTION_DAYS differs from trace.rows")
    names = (str(trace_types.SpanName.TURN), str(trace_types.SpanStatus.TIMEOUT))
    if names != (TURN_SPAN, TIMEOUT_STATUS):
        found.append("TURN_SPAN or TIMEOUT_STATUS differs from trace.types")
    error_turn = trace_rows.record_attrs(trace_types.RecordKind.AGENT_TURN, {"kind": ERROR_KIND})
    if error_turn.get("kind") is not None:
        found.append("an error agent_turn keeps its kind in trace.rows: traffic's rule is wrong")
    return found


def trace_store_at_head() -> ModuleType:
    """0012 as the database holds it at head: its drop reasons and insert columns are 0013's."""
    module, later = load_migration(MIGRATION_0012), load_migration(MIGRATION_0013)
    setattr(module, "DROP_REASONS", later.DROP_REASONS)  # noqa: B010 (mypy: a ModuleType)
    columns = (*module.DROP_INSERT_COLUMNS, *later.DROP_INSERT_COLUMNS)
    setattr(module, "DROP_INSERT_COLUMNS", columns)  # noqa: B010
    return module


def test_the_reader_reads_only_columns_migration_0012_has() -> None:
    assert migration_differences(trace_store_at_head()) == []


def test_0012s_own_drop_reasons_lack_only_0013s_app_error() -> None:
    # M10 PR 12: the head's list is 0012's plus `app_error`, in that order (0012 never edited).
    earlier, later = load_migration(MIGRATION_0012), load_migration(MIGRATION_0013)

    assert later.PREVIOUS_DROP_REASONS == earlier.DROP_REASONS
    assert (*earlier.DROP_REASONS, "app_error") == later.DROP_REASONS
    assert "trace_drops.reason" in " ".join(migration_differences(earlier))


def test_the_mirrors_match_pr2s_code() -> None:
    assert code_differences(trace_rows, trace_types) == []


# ── Red proofs: the comparisons see drift (they run now, on stand-ins) ──────────────────────────


def faithful_migration(**changes: object) -> ModuleType:
    """A stand-in 0012 that says exactly what PR 4 mirrors (but `changes`)."""
    module = ModuleType("stand_in_0012")
    inserts = {
        table: tuple(c for c in COLUMNS[table] if c not in FILLED_BY_THE_DATABASE)
        for table in PR2_TABLES
    }
    values: dict[str, object] = {
        "SPAN_INSERT_COLUMNS": inserts["trace_spans"],
        "EMBEDDING_INSERT_COLUMNS": inserts["embedding_calls"],
        "DROP_INSERT_COLUMNS": inserts["trace_drops"],
        "LLM_INSERT_COLUMNS": inserts["llm_calls"],
        "DROP_REASONS": tuple(DROP_UNITS),
        "CALL_OUTCOMES": tuple(sorted(CALL_OUTCOMES)),
        "SPAN_RETENTION_DAYS": SPAN_RETENTION_DAYS,
        "ROOT": ROOT_SPAN,
        "SPAN_NAMES": (ROOT_SPAN, TURN_SPAN, AGENT_TURN, RAG_ANSWER, TOOL_CALL),
        "STATUSES": ("ok", ERROR_KIND, TIMEOUT_STATUS),
        "ATTR_KEYS": tuple(sorted(ATTRS_READ)),
        "KB_OPERATIONS": tuple(sorted(KB_OPERATIONS)),
    } | changes
    for name, value in values.items():
        setattr(module, name, value)
    return module


def without(values: tuple[str, ...], dropped: str) -> tuple[str, ...]:
    return tuple(value for value in values if value != dropped)


def test_a_faithful_migration_shows_no_difference() -> None:
    assert migration_differences(faithful_migration()) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            {
                "EMBEDDING_INSERT_COLUMNS": tuple(
                    "price_per_mtok" if c == "usd_per_million_tokens" else c
                    for c in COLUMNS["embedding_calls"]
                    if c != "created_at"
                )
            },
            "embedding_calls.usd_per_million_tokens: read by PR 4, not in 0012",
        ),
        (
            {"SPAN_INSERT_COLUMNS": without(COLUMNS["trace_spans"], "seq")},
            "trace_spans.seq: read by PR 4, not in 0012",
        ),
        (
            {"DROP_REASONS": (*DROP_UNITS, "disk_full")},
            "trace_drops.reason: PR 4's DROP_UNITS differ from 0012's DROP_REASONS",
        ),
        (
            {"CALL_OUTCOMES": without(tuple(sorted(CALL_OUTCOMES)), "cancelled")},
            "embedding_calls.outcome: a maybe-billed outcome 0012 does not allow",
        ),
        (
            {"SPAN_RETENTION_DAYS": 7},
            "trace_spans.retention_days: PR 4's default differs from 0012's",
        ),
        ({"ROOT": "request"}, "trace_spans.name: PR 4's root differs from 0012's"),
        (
            {"SPAN_NAMES": (ROOT_SPAN, TURN_SPAN, AGENT_TURN, TOOL_CALL)},
            "trace_spans.name: a span PR 4 reads that 0012 does not allow",
        ),
        (
            {"SPAN_NAMES": (ROOT_SPAN, AGENT_TURN, RAG_ANSWER, TOOL_CALL)},
            "trace_spans.name: a span PR 4 reads that 0012 does not allow",
        ),
        (
            {"STATUSES": ("ok", TIMEOUT_STATUS)},
            "trace_spans.status: PR 4's error status is not 0012's",
        ),
        (
            {"STATUSES": ("ok", ERROR_KIND)},
            "trace_spans.status: PR 4's timeout status is not 0012's",
        ),
        (
            {"ATTR_KEYS": without(tuple(sorted(ATTRS_READ)), "routing")},
            "trace_spans.attrs.routing: read by PR 4, not in 0012",
        ),
        (
            {"KB_OPERATIONS": ("kb-ingest",)},
            "embedding_calls.operation: PR 4's KB operations differ from 0012's",
        ),
    ],
)
def test_each_kind_of_drift_from_0012_is_named(changes: dict[str, object], expected: str) -> None:
    assert migration_differences(faithful_migration(**changes)) == [expected]


class Kind:
    AGENT_TURN = "agent_turn"


class Status:
    TIMEOUT = "timeout"


def faithful_code(**changes: object) -> tuple[ModuleType, ModuleType]:
    """Stand-ins for PR 2's `trace.rows` and `trace.types` that agree with PR 4 (but `changes`)."""
    rows = ModuleType("stand_in_trace_rows")
    types = ModuleType("stand_in_trace_types")
    outcomes = changes.get("outcomes", MAYBE_BILLED_OUTCOMES)
    assert isinstance(outcomes, frozenset)

    def maybe_billed(record: SimpleNamespace) -> bool:
        if record.retries > 0:
            return True
        return record.reported_tokens is None and record.attempts > 0 and record.outcome in outcomes

    def record_attrs(kind: str, fields: Mapping[str, object]) -> dict[str, object]:
        attrs = dict(fields)
        if changes.get("keeps_error_kind") is not True and attrs.get("kind") == ERROR_KIND:
            attrs["kind"] = None
        return attrs

    rows.MAYBE_BILLED_OUTCOMES = changes.get("listed", outcomes)  # type: ignore[attr-defined]
    rows.maybe_billed = maybe_billed  # type: ignore[attr-defined]
    rows.SPAN_RETENTION_DAYS = changes.get("retention", SPAN_RETENTION_DAYS)  # type: ignore[attr-defined]
    rows.record_attrs = record_attrs  # type: ignore[attr-defined]
    types.STORED_DROP_UNITS = changes.get("units", DROP_UNITS)  # type: ignore[attr-defined]
    types.RecordKind = Kind  # type: ignore[attr-defined]
    types.SpanName = SimpleNamespace(TURN=changes.get("turn", TURN_SPAN))  # type: ignore[attr-defined]
    types.SpanStatus = Status  # type: ignore[attr-defined]
    return rows, types


def test_faithful_code_shows_no_difference() -> None:
    assert code_differences(*faithful_code()) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            {"outcomes": MAYBE_BILLED_OUTCOMES | {"auth_failed"}},
            [
                "MAYBE_BILLED_OUTCOMES differs from trace.rows",
                "maybe_billed differs from trace.rows for outcome auth_failed",
            ],
        ),
        (
            # The list agrees but the rule does not (PR 2 changed `maybe_billed`, not the list).
            {"outcomes": MAYBE_BILLED_OUTCOMES - {"cancelled"}, "listed": MAYBE_BILLED_OUTCOMES},
            ["maybe_billed differs from trace.rows for outcome cancelled"],
        ),
        (
            {"units": {**DROP_UNITS, "records_dropped": "requests"}},
            ["DROP_UNITS differ from trace.types.STORED_DROP_UNITS"],
        ),
        ({"retention": 30}, ["SPAN_RETENTION_DAYS differs from trace.rows"]),
        ({"turn": "widget_turn"}, ["TURN_SPAN or TIMEOUT_STATUS differs from trace.types"]),
        (
            {"keeps_error_kind": True},
            ["an error agent_turn keeps its kind in trace.rows: traffic's rule is wrong"],
        ),
    ],
)
def test_each_kind_of_drift_from_pr2s_code_is_named(
    changes: dict[str, object], expected: list[str]
) -> None:
    assert code_differences(*faithful_code(**changes)) == expected


def test_the_grid_covers_every_maybe_billed_branch() -> None:
    rows = grid()

    assert {row.maybe_billed for row in rows} == {True, False}
    assert any(r.maybe_billed and r.retries == 0 and r.reported_tokens is None for r in rows)
    assert any(r.maybe_billed and r.retries > 0 and r.reported_tokens is not None for r in rows)
    assert any(not r.maybe_billed and r.reported_tokens is None and r.attempts > 0 for r in rows)
