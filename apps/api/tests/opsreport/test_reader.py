"""The ops report's reader (M9 PR 4, `opsreport.reader`; O2, zara Z6): unit, no database.

What runs against Postgres (RLS on the new tables, the expiry policy, the role check on a real
connection, the red proofs per statement, the window's edges, the cap and the transaction's
settings: zara 1, diego 1-3) is PR 4's merge gate, test_reader_db.py, and the canary suite's
"ops report reader". Here, every statement is read for its business clause and its columns, the
red proofs' cases are pinned to the statements (diego 4: no database needed), only the reader
calls its role-unchecked half (zara F2), and the row parsing runs on planted rows shaped as
0012's columns (`reader.COLUMNS`, compared with 0012 by test_pr2_alignment.py).
"""

import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import UUID

import pytest
from sqlalchemy import TextClause

from tests.opsreport.fixtures import BUSINESS, T0, WINDOW, session, span_id, trace_id
from tests.opsreport.red_proofs import (
    CLAUSE,
    FIELDS,
    OUTER_CLAUSES,
    RED_CASES,
    ROOTS_MARK,
    ROOTS_SUBQUERIES,
    red_case_id,
    statement_text,
    without_clause,
)
from vectapilot_api import opsreport
from vectapilot_api.db import Database, InvalidBusinessId
from vectapilot_api.opsreport import reader
from vectapilot_api.opsreport.reader import (
    COLUMNS,
    CONFIRM_AUDITS,
    CONFIRMED_TRACES,
    DEFAULT_ROW_CAP,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    DROPS,
    EMBEDDING_CALLS,
    LLM_CALLS,
    SPANS,
    STATEMENT_TIMEOUT,
    STATEMENTS,
    TURNS,
    WINDOW_ROOTS,
    RowCapExceeded,
    confirmed_trace_row,
    drop_row,
    embedding_call_row,
    llm_call_row,
    read_report_rows,
    read_rows_in_transaction,
    span_row,
)
from vectapilot_api.opsreport.rows import ConfirmedTraceRow, ReportWindow, RowShapeError

BUSINESS_CLAUSE = "business_id = :business_id"
SCOPED_FROM = re.compile(r" FROM [a-z_]+ WHERE business_id = :business_id\b")
"""A FROM whose WHERE starts with the business clause: the clause sits in that query, not in a
comment or another query (zara 1's failure scenario)."""
NEVER_READ = (
    "arguments",
    "customer_ref",
    "token_sha256",
    "confirm_token_sha256",
    "message",
    "guidance",
    "reply",
    "summary",
    "display_name",
)
WRITING = re.compile(
    r"\b(insert|update|delete|merge|set|alter|truncate|grant|copy|call|do)\b", re.IGNORECASE
)


def flat(statement: TextClause) -> str:
    return " ".join(statement.text.split())


@pytest.mark.parametrize("statement", STATEMENTS, ids=lambda s: flat(s).split(" FROM ")[1][:20])
def test_every_select_names_the_business_itself(statement: TextClause) -> None:
    sql = flat(statement)

    # One clause per FROM: the outer query and each subquery (RLS plus its own clause, O2), each
    # the first condition of that FROM's own WHERE, and no comment that could hold a stray one.
    assert sql.count(" FROM ") == sql.count(BUSINESS_CLAUSE) == len(SCOPED_FROM.findall(sql)) >= 1
    assert "--" not in sql and "/*" not in sql


@pytest.mark.parametrize("statement", STATEMENTS, ids=lambda s: flat(s).split(" FROM ")[1][:20])
def test_every_statement_is_one_read_only_select_with_a_limit(statement: TextClause) -> None:
    sql = flat(statement)

    assert sql.startswith("SELECT ")
    assert ";" not in sql and not WRITING.search(sql)
    assert sql.endswith("LIMIT :row_limit")


@pytest.mark.parametrize("statement", STATEMENTS, ids=lambda s: flat(s).split(" FROM ")[1][:20])
def test_no_statement_reads_text_tokens_or_arguments(statement: TextClause) -> None:
    words = set(re.findall(r"[a-z_0-9]+", flat(statement).lower()))

    assert words.isdisjoint(NEVER_READ)


def test_the_window_is_the_roots_start() -> None:
    assert "parent_span_id IS NULL AND started_at >= :since AND started_at < :until" in flat(SPANS)
    roots = " ".join(WINDOW_ROOTS.split())
    for statement in (SPANS, LLM_CALLS, EMBEDDING_CALLS, TURNS, CONFIRM_AUDITS, CONFIRMED_TRACES):
        assert roots in flat(statement)


@pytest.mark.parametrize(
    ("statement", "table"),
    [(LLM_CALLS, "llm_calls"), (EMBEDDING_CALLS, "embedding_calls"), (TURNS, "widget_turns")],
)
def test_rows_are_read_by_their_creation_time_then_by_the_windows_traces_once_each(
    statement: TextClause, table: str
) -> None:
    # noah F3: the per-business lines count rows created in the window, even past span retention.
    # diego 1: two arms, each on its own index; the second leaves out what the first returned.
    head = f"SELECT {', '.join(COLUMNS[table])} FROM {table}"  # noqa: S608 (constants)
    created = "created_at >= :since AND created_at < :until"
    roots = " ".join(WINDOW_ROOTS.split())

    assert flat(statement) == (
        f"{head} WHERE business_id = :business_id AND {created}"
        f" UNION ALL {head} WHERE business_id = :business_id AND trace_id IN ( {roots} )"
        f" AND NOT ({created}) LIMIT :row_limit"
    )


def test_the_statement_timeout_lasts_this_transaction_only() -> None:
    # diego 3: `set_config(..., true)` is `SET LOCAL`; with false it would outlive the transaction
    # on a pooled connection, a timeout for the app role that D19 (b) decided against.
    assert flat(STATEMENT_TIMEOUT) == (
        "SELECT set_config('statement_timeout', :statement_timeout, true)"
    )


def test_drops_are_read_when_they_overlap_the_window() -> None:
    assert "AND last_at >= :since AND first_at < :until" in flat(DROPS)


@pytest.mark.parametrize(
    ("statement", "table"),
    [
        (SPANS, "trace_spans"),
        (LLM_CALLS, "llm_calls"),
        (EMBEDDING_CALLS, "embedding_calls"),
        (TURNS, "widget_turns"),
        (CONFIRM_AUDITS, "tool_audit"),
        (DROPS, "trace_drops"),
    ],
)
def test_each_select_reads_exactly_its_tables_listed_columns(
    statement: TextClause, table: str
) -> None:
    head = flat(statement).split(" WHERE ")[0]

    assert head == f"SELECT {', '.join(COLUMNS[table])} FROM {table}"  # noqa: S608 (constants)


def test_every_statement_reads_a_table_that_columns_lists_or_the_confirm_column() -> None:
    assert len(STATEMENTS) == len(COLUMNS) + 1  # pending_actions: a literal (reader's docstring)
    assert flat(CONFIRMED_TRACES).startswith(
        "SELECT business_id, confirm_trace_id AS trace_id FROM pending_actions WHERE"
    )


class FakeConnection:
    """Answers each statement with planted rows; records what it was sent."""

    def __init__(self, answers: Mapping[TextClause, Sequence[Mapping[str, object]]]) -> None:
        self.answers = answers
        self.sent: list[tuple[TextClause, dict[str, object]]] = []

    async def execute(self, statement: TextClause, params: dict[str, object]) -> Any:
        self.sent.append((statement, params))
        rows = list(self.answers.get(statement, []))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))


def span_mapping(**changes: object) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": trace_id(1),
        "span_id": span_id(100),
        "parent_span_id": None,
        "name": "http.request",
        "session_id": session(1),
        "started_at": T0,
        "duration_ms": 12.5,
        "status": "ok",
        "attrs": '{"route": "/v1/widget/messages", "http_status": 200}',
        "seq": 0,
        "start_offset_ms": 0.0,
        "approximate": False,
    } | changes


def llm_mapping(**changes: object) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": trace_id(1),
        "operation": "rag-answer",
        "alias": "large",
        "model_answered": "model-large",
        "catalog_version": "catalog-1",
        "cost_usd": Decimal("0.01"),
        "cost_complete": True,
        "cache_hit": False,
        "created_at": T0,
    } | changes


def embedding_mapping(**changes: object) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "trace_id": None,
        "operation": "kb-ingest",
        "model_answered": None,
        "outcome": "deadline_exceeded",
        "token_estimate": 120,
        "reported_tokens": None,
        "attempts": 2,
        "retries": 1,
        "cost_usd": Decimal(0),
        "cost_complete": False,
        "usd_per_million_tokens": Decimal("0.06"),
        "created_at": T0,
    } | changes


def drop_mapping(**changes: object) -> dict[str, object]:
    return {
        "business_id": BUSINESS,
        "reason": "write_failed",
        "count": 2,
        "first_at": T0,
        "last_at": T0,
    } | changes


@pytest.mark.anyio
async def test_read_rows_sends_every_statement_once_and_parses_each_table() -> None:
    connection = FakeConnection(
        {
            SPANS: [span_mapping()],
            LLM_CALLS: [llm_mapping()],
            EMBEDDING_CALLS: [embedding_mapping()],
            TURNS: [
                {
                    "business_id": BUSINESS,
                    "session_id": str(session(1)),
                    "trace_id": trace_id(1),
                    "kind": "handoff",
                    "reason": "guard_error",
                    "answer_outcome": None,
                    "channel": "web",
                    "ui_language": "en",
                }
            ],
            CONFIRM_AUDITS: [
                {"business_id": BUSINESS, "trace_id": trace_id(2), "outcome": "executed"}
            ],
            CONFIRMED_TRACES: [{"business_id": BUSINESS, "trace_id": trace_id(2)}],
            DROPS: [drop_mapping()],
        }
    )

    rows = await read(connection, row_cap=10, statement_timeout_ms=1500)

    assert [statement for statement, _ in connection.sent] == [STATEMENT_TIMEOUT, *STATEMENTS]
    # The limit first, as a string (`set_config` takes text), for this transaction only (diego 3).
    assert connection.sent[0][1] == {"statement_timeout": "1500"}
    assert {tuple(sorted(params.items())) for _, params in connection.sent[1:]} == {
        (
            ("business_id", BUSINESS),
            ("row_limit", 11),
            ("since", WINDOW.since),
            ("until", WINDOW.until),
        )
    }
    (span,) = rows.spans
    assert span.attrs == {"route": "/v1/widget/messages", "http_status": 200}
    assert (span.session_id, span.duration_ms) == (session(1), 12.5)
    assert rows.llm_calls[0].cost_usd == Decimal("0.01")
    (embedding,) = rows.embedding_calls
    assert (embedding.reported_tokens, embedding.attempts, embedding.retries) == (None, 2, 1)
    assert (embedding.usd_per_million_tokens, embedding.outcome) == (
        Decimal("0.06"),
        "deadline_exceeded",
    )
    assert embedding.maybe_billed and embedding.billable_attempts == 2
    assert rows.llm_calls[0].created_at == T0
    assert (span.seq, span.start_offset_ms, span.approximate) == (0, 0.0, False)
    assert [(d.reason, d.count) for d in rows.drops] == [("write_failed", 2)]
    assert rows.turns[0].session_id == session(1)
    assert rows.confirm_audits[0].outcome == "executed"
    assert rows.confirmed_traces == (ConfirmedTraceRow(BUSINESS, trace_id(2)),)


@pytest.mark.anyio
async def test_without_cost_no_cost_row_is_selected() -> None:
    # zara 4, D20 (a): PR 6's route reads no cost row at all, so none can reach a business admin.
    connection = FakeConnection(
        {LLM_CALLS: [llm_mapping()], EMBEDDING_CALLS: [embedding_mapping()]}
    )

    rows = await read(connection, include_cost=False)

    sent = [statement for statement, _ in connection.sent]
    assert sent == [STATEMENT_TIMEOUT, SPANS, TURNS, CONFIRM_AUDITS, CONFIRMED_TRACES, DROPS]
    assert (rows.llm_calls, rows.embedding_calls) == ((), ())


async def read(
    connection: FakeConnection,
    *,
    include_cost: bool = True,
    row_cap: int = DEFAULT_ROW_CAP,
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
) -> Any:
    return await read_rows_in_transaction(
        cast(Any, connection),
        BUSINESS,
        WINDOW,
        include_cost=include_cost,
        row_cap=row_cap,
        statement_timeout_ms=statement_timeout_ms,
    )


@pytest.mark.anyio
async def test_more_rows_than_the_cap_refuse_the_report_never_cut_it() -> None:
    connection = FakeConnection({SPANS: [span_mapping()] * 3})

    with pytest.raises(RowCapExceeded, match="trace_spans: more than 2 rows"):
        await read(connection, row_cap=2)


@pytest.mark.anyio
async def test_exactly_the_cap_is_read_in_full() -> None:
    # The boundary of the test above (mutation pass M20: `>=` refused a table at its cap; M19:
    # asking for the cap, not one more, would cut silently and never see the excess).
    connection = FakeConnection({SPANS: [span_mapping()] * 2})

    rows = await read(connection, row_cap=2)

    assert len(rows.spans) == 2
    assert {params["row_limit"] for _, params in connection.sent[1:]} == {3}


@pytest.mark.anyio
@pytest.mark.parametrize("value", [0, -1, True, 1.5])
@pytest.mark.parametrize("name", ["row_cap", "statement_timeout_ms"])
async def test_the_cap_and_the_timeout_must_be_positive_ints(name: str, value: Any) -> None:
    connection = FakeConnection({})

    with pytest.raises(ValueError, match=name):
        await read(connection, **{name: value})

    assert connection.sent == []  # refused before anything is sent


class FakeDatabase:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.opened: list[tuple[str, bool]] = []

    @asynccontextmanager
    async def business_transaction(
        self, business_id: str, *, snapshot: bool = False
    ) -> AsyncIterator[FakeConnection]:
        self.opened.append((business_id, snapshot))
        yield self.connection


@pytest.mark.anyio
async def test_the_report_reads_in_one_snapshot_of_one_business() -> None:
    database = FakeDatabase(FakeConnection({}))

    rows = await read_report_rows(
        cast(Database, database), BUSINESS, WINDOW, include_cost=True, row_cap=5
    )

    assert database.opened == [(BUSINESS, True)]
    assert rows.spans == ()
    # The defaults: the CLI's statement limit, then all seven reads with the CLI's cap.
    sent = database.connection.sent
    assert sent[0][1] == {"statement_timeout": str(DEFAULT_STATEMENT_TIMEOUT_MS)}
    assert [statement for statement, _ in sent[1:]] == list(STATEMENTS)
    assert {params["row_limit"] for _, params in sent[1:]} == {6}


@pytest.mark.anyio
async def test_the_report_reads_with_the_defaults_and_without_cost_when_asked() -> None:
    database = FakeDatabase(FakeConnection({}))

    await read_report_rows(cast(Database, database), BUSINESS, WINDOW, include_cost=False)

    sent = database.connection.sent
    assert LLM_CALLS not in [statement for statement, _ in sent]
    assert {params["row_limit"] for _, params in sent[1:]} == {DEFAULT_ROW_CAP + 1}


@pytest.mark.anyio
async def test_an_invalid_business_id_is_refused_before_the_database() -> None:
    database = FakeDatabase(FakeConnection({}))

    with pytest.raises(InvalidBusinessId):
        await read_report_rows(
            cast(Database, database), "Not A Business", WINDOW, include_cost=True
        )

    assert database.opened == []


class AsyncpgLikeUuid(UUID):
    """asyncpg returns its own UUID subclass."""


def test_parsers_accept_the_drivers_types() -> None:
    span = span_row(span_mapping(attrs={"route": "unmatched"}, session_id=AsyncpgLikeUuid(int=5)))

    assert span.attrs == {"route": "unmatched"}
    assert type(span.session_id) is UUID and span.session_id == session(5)
    assert span_row(span_mapping(attrs=None, session_id=None)).attrs == {}
    assert span_row(span_mapping(duration_ms=3)).duration_ms == 3.0


@pytest.mark.parametrize(
    ("changes", "column", "shape"),
    [
        ({"trace_id": ""}, "trace_id", "a non-empty string"),
        ({"session_id": "not-a-uuid"}, "session_id", "a uuid"),
        ({"session_id": 7}, "session_id", "a uuid"),
        ({"started_at": datetime(2026, 12, 1)}, "started_at", "a timezone-aware timestamp"),
        ({"duration_ms": -1.0}, "duration_ms", "a finite duration"),
        ({"duration_ms": True}, "duration_ms", "a finite duration"),
        ({"attrs": "{not json"}, "attrs", "a JSON object"),
        ({"attrs": "[1, 2]"}, "attrs", "a JSON object"),
        ({"seq": -1}, "seq", "a count"),
        ({"seq": None}, "seq", "a count"),
        ({"start_offset_ms": "1"}, "start_offset_ms", "a finite duration"),
        ({"approximate": 0}, "approximate", "a boolean"),
    ],
)
def test_a_span_of_an_unexpected_shape_names_the_column_never_the_value(
    changes: dict[str, object], column: str, shape: str
) -> None:
    with pytest.raises(RowShapeError, match=f"trace_spans.{column}: not {shape}") as raised:
        span_row(span_mapping(**changes))

    (planted,) = changes.values()
    assert repr(planted) not in str(raised.value)


@pytest.mark.parametrize(
    ("changes", "column"),
    [
        ({"cost_usd": 0.01}, "cost_usd"),  # a float is never money
        ({"cost_usd": Decimal("-1")}, "cost_usd"),
        ({"cost_usd": Decimal("Infinity")}, "cost_usd"),
        ({"cost_complete": 1}, "cost_complete"),
        ({"alias": None}, "alias"),
        ({"created_at": datetime(2026, 12, 1)}, "created_at"),
    ],
)
def test_an_llm_row_of_an_unexpected_shape_is_refused(
    changes: dict[str, object], column: str
) -> None:
    with pytest.raises(RowShapeError, match=f"llm_calls.{column}"):
        llm_call_row(llm_mapping(**changes))


@pytest.mark.parametrize(
    ("changes", "column"),
    [
        ({"token_estimate": -1}, "token_estimate"),
        ({"reported_tokens": True}, "reported_tokens"),
        ({"usd_per_million_tokens": 0.06}, "usd_per_million_tokens"),
        ({"outcome": ""}, "outcome"),
        ({"attempts": -1}, "attempts"),
        ({"retries": 1.0}, "retries"),
        ({"created_at": "2026-12-01"}, "created_at"),
    ],
)
def test_an_embedding_row_of_an_unexpected_shape_is_refused(
    changes: dict[str, object], column: str
) -> None:
    with pytest.raises(RowShapeError, match=f"embedding_calls.{column}"):
        embedding_call_row(embedding_mapping(**changes))


def test_a_missing_column_is_named() -> None:
    mapping = llm_mapping()
    del mapping["cache_hit"]

    with pytest.raises(RowShapeError, match=r"llm_calls\.cache_hit: missing"):
        llm_call_row(mapping)


def test_a_window_needs_aware_ends_in_order() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ReportWindow(since=datetime(2026, 12, 1), until=T0)
    with pytest.raises(ValueError, match="end after it starts"):
        ReportWindow(since=T0, until=T0)


def test_a_renamed_column_is_refused_by_its_new_name() -> None:
    # 0012 names the price `usd_per_million_tokens` (noah F5): the old name is never read.
    mapping = embedding_mapping()
    mapping["price_per_mtok"] = mapping.pop("usd_per_million_tokens")

    with pytest.raises(RowShapeError, match=r"embedding_calls\.usd_per_million_tokens: missing"):
        embedding_call_row(mapping)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"count": 0}, "trace_drops.count: not a count >= 1"),
        ({"count": True}, "trace_drops.count: not a count >= 0"),
        ({"first_at": datetime(2026, 12, 1)}, "trace_drops.first_at: not a timezone-aware"),
        ({"last_at": T0.replace(year=2025)}, "trace_drops.last_at: not at or after first_at"),
        ({"reason": None}, "trace_drops.reason: not a non-empty string"),
    ],
)
def test_a_drop_of_an_unexpected_shape_is_refused(changes: dict[str, object], message: str) -> None:
    with pytest.raises(RowShapeError, match=message):
        drop_row(drop_mapping(**changes))


def test_a_drop_parses() -> None:
    parsed = drop_row(drop_mapping(last_at=T0.replace(hour=10)))

    assert (parsed.reason, parsed.count, parsed.last_at.hour) == ("write_failed", 2, 10)


@pytest.mark.parametrize("changes", [{"business_id": ""}, {"trace_id": None}])
def test_a_confirmed_trace_of_an_unexpected_shape_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(RowShapeError, match=r"pending_actions\.(business_id|trace_id): not"):
        confirmed_trace_row({"business_id": BUSINESS, "trace_id": trace_id(1)} | changes)


# ── The red proofs' cases (test_reader_db.py (d)), pinned without a database (diego 4) ───────


def test_the_red_proofs_cover_every_statement_and_every_clause() -> None:
    names = {name: getattr(reader, name) for name in FIELDS}

    assert tuple(names.values()) == STATEMENTS
    for name in FIELDS:
        sql = statement_text(name)
        assert sql.count(WINDOW_ROOTS) == ROOTS_SUBQUERIES[name], name
        masked = sql.replace(WINDOW_ROOTS, ROOTS_MARK)
        assert len(CLAUSE.findall(masked)) == OUTER_CLAUSES[name], name
        assert sql.count(BUSINESS_CLAUSE) == OUTER_CLAUSES[name] + ROOTS_SUBQUERIES[name], name
    assert len(RED_CASES) == len({red_case_id(*case) for case in RED_CASES}) == 16


@pytest.mark.parametrize(("name", "which"), RED_CASES, ids=[red_case_id(*c) for c in RED_CASES])
def test_each_red_proof_removes_exactly_the_clauses_it_names(name: str, which: int | None) -> None:
    sql = statement_text(name)
    broken = without_clause(sql, which)

    left = broken.count(BUSINESS_CLAUSE)
    assert left == (0 if which is None else sql.count(BUSINESS_CLAUSE) - 1)
    # One outer clause gone leaves the window's roots intact; "every" takes the subquery's too.
    roots = broken.count(WINDOW_ROOTS)
    assert roots == (sql.count(WINDOW_ROOTS) if which is not None else 0)


SRC: Final = Path(opsreport.__file__).parents[1]
"""`src/vectapilot_api/`."""


def test_only_the_reader_calls_its_role_unchecked_half() -> None:
    # zara F2: `read_rows_in_transaction` checks no role, so production code reads through
    # `read_report_rows`, which refuses a role that skips RLS. Only the tests call it otherwise.
    callers = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if "read_rows_in_transaction" in path.read_text(encoding="utf-8")
    )

    assert callers == ["opsreport/reader.py"]
