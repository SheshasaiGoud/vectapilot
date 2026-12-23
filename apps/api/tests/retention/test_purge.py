"""The scheduled purge without a database (M10 PR 11; D13 (a)): the closed list against migration
0017, the hand-off blank against migration 0018 and the owner's purge (E3b), the checks before any
DELETE or UPDATE, one transaction per business, the M11 hold and the targets from configuration.
Against Postgres, under the real role: tests/canary/test_leakage.py, tests/test_migration_0017.py
and tests/test_migration_0018.py."""

import importlib.util
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final, cast

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.retention.helpers import corpus_copy, retention_copy, retention_file
from vectapilot_api.db import PURGE_ROLE
from vectapilot_api.extraction import purge as extraction_purge
from vectapilot_api.retention import purge as purge_module
from vectapilot_api.retention.config import (
    INCOMPLETE,
    PURGE_NEEDS_CORPUS,
    PURGE_NEEDS_FOLDER,
    RetentionConfigError,
)
from vectapilot_api.retention.hold import READ_HOLD
from vectapilot_api.retention.purge import (
    BLANK_STATEMENTS,
    BLANKED_TABLES,
    CASCADED,
    COUNTED_TABLES,
    HANDOFFS,
    NEVER_PURGED,
    PURGE_REFUSED,
    PURGE_ROLE_STATEMENTS,
    PURGE_ROLE_TABLES,
    ROLE_FACTS,
    ROLE_REFUSED,
    ROLE_STATEMENTS,
    ROLE_UNREACHABLE,
    TIMEOUTS_REFUSED,
    BusinessResult,
    Hold,
    Outcome,
    PurgeRefused,
    PurgeRoleRefused,
    PurgeTarget,
    check_role_once,
    purge_business,
    purge_businesses,
    purge_targets,
)
from vectapilot_api.staff import purge as staff_purge
from vectapilot_api.trace import purge as trace_purge

pytestmark = pytest.mark.anyio

API: Final = Path(__file__).resolve().parents[2]
MIGRATION_0017: Final = API / "migrations" / "versions" / "0017_purge_role.py"
MIGRATION_0018: Final = API / "migrations" / "versions" / "0018_purge_blanks_handoff_text.py"
MIGRATION_0019: Final = API / "migrations" / "versions" / "0019_handoff_client_group.py"


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migration_0017() -> ModuleType:
    return load(MIGRATION_0017)


def migration_0018() -> ModuleType:
    return load(MIGRATION_0018)


def migration_0019() -> ModuleType:
    return load(MIGRATION_0019)


def role_row(**changes: Any) -> SimpleNamespace:
    return SimpleNamespace(
        **(
            {
                "name": PURGE_ROLE,
                "rolsuper": False,
                "rolbypassrls": False,
                "member_of_privileged": False,
                "member_of_any": False,
                "owns_relations": False,
                "statement_timeout": "60s",
                "idle_timeout": "30s",
            }
            | changes
        )
    )


@dataclass
class Result:
    rowcount: int = 0
    row: SimpleNamespace | None = None

    def one_or_none(self) -> SimpleNamespace | None:
        return self.row


NOW: Final = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def hold_row(days: float | None) -> SimpleNamespace | None:
    """The database hold's row (migration 0020): open `days` ago, or closed (0); None: no row."""
    if days is None:
        return None
    if days == 0:
        return SimpleNamespace(m11_hold="closed", m11_hold_since=None, checked_at=NOW)
    return SimpleNamespace(
        m11_hold="open", m11_hold_since=NOW - timedelta(days=days), checked_at=NOW
    )


@dataclass
class ScriptedConnection:
    """Answers the business setting, the role facts, the database hold (ledger N10) and each
    DELETE or UPDATE with a row count."""

    business: str | None
    role: SimpleNamespace | None = field(default_factory=role_row)
    counts: Mapping[str, int] = field(default_factory=dict)
    fail_on: str | None = None
    hold: SimpleNamespace | None = None
    hold_fails: bool = False
    sent: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def scalar(self, statement: Any) -> str | None:
        self.sent.append(("current_business", {}))
        return self.business

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Result:
        if statement is ROLE_FACTS:
            self.sent.append(("role_facts", {}))
            return Result(row=self.role)
        if statement is READ_HOLD:
            self.sent.append(("hold", dict(params or {})))
            if self.hold_fails:  # a database before 0020: no such column
                error = OperationalError("SELECT m11_hold ...", {}, Exception("no column"))
                error.orig.sqlstate = "42703"  # type: ignore[union-attr]
                raise error
            return Result(row=self.hold)
        table = next(t for t, s in ROLE_STATEMENTS if s is statement)
        self.sent.append((table, dict(params or {})))
        if table == self.fail_on:
            raise OperationalError("DELETE ...", {}, Exception("boom"))
        return Result(rowcount=self.counts.get(table, 0))


def connection(scripted: ScriptedConnection) -> AsyncConnection:
    return cast(AsyncConnection, scripted)


# ── The closed list ──────────────────────────────────────────────────────────────────────────


def test_the_closed_list_is_migration_0017s_and_reuses_the_owners_statements() -> None:
    module = migration_0017()

    assert PURGE_ROLE_TABLES == module.PURGED_TABLES
    assert set(module.SELECT_COLUMNS) == set(module.PURGED_TABLES)
    assert module.PURGE_ROLE == PURGE_ROLE
    # The very statements the owner's purges send (reused, never copied).
    assert PURGE_ROLE_STATEMENTS[:-1] == trace_purge.PURGE_STATEMENTS
    assert PURGE_ROLE_STATEMENTS[-1] == ("extractions", extraction_purge.PURGE)


def test_the_list_never_names_an_append_only_table_hand_offs_or_a_cascaded_one() -> None:
    module, blank = migration_0017(), migration_0018()
    granted = " ".join((*module.GRANTS, *blank.GRANTS))

    assert {"tool_audit", "owner_audit", "business_switches"} == NEVER_PURGED
    assert not set(COUNTED_TABLES) & (NEVER_PURGED | set(CASCADED))
    for table in (*NEVER_PURGED, *CASCADED):
        assert f" {table} " not in f"{granted} ", table
    # E3b: hand-offs are blanked, never deleted: not on the DELETE list, no DELETE granted.
    assert BLANKED_TABLES == (HANDOFFS,) and HANDOFFS not in PURGE_ROLE_TABLES
    assert not [g for g in blank.GRANTS if "DELETE" in g.split()]


# ── E3b: the hand-off blank (migration 0018, the owner's semantics) ──────────────────────────


def test_the_blank_runs_last_and_is_counted_beside_the_deletes() -> None:
    assert (*PURGE_ROLE_STATEMENTS, *BLANK_STATEMENTS) == ROLE_STATEMENTS
    assert BLANK_STATEMENTS == ((HANDOFFS, staff_purge.PURGE_ROLE_HANDOFFS),)  # reused, not copied
    assert (*PURGE_ROLE_TABLES, HANDOFFS) == COUNTED_TABLES


def test_the_blank_nulls_exactly_the_owners_columns_and_migration_0018s() -> None:
    # M10 N5: and 0019's network key, with the text (Q-N5-3 (a)).
    blank, key = migration_0018(), migration_0019()
    sql = staff_purge.PURGE_ROLE_HANDOFFS.text
    head, where = sql.split(" WHERE ")
    owner_head, owner_where = staff_purge.PURGE_HANDOFFS.text.split(" WHERE ")

    assert blank.PURGE_ROLE == PURGE_ROLE == key.PURGE_ROLE
    assert (*blank.BLANKED_COLUMNS, key.COLUMN) == staff_purge.BLANKED_COLUMNS
    assert blank.TEXT_COLUMNS == staff_purge.TEXT_COLUMNS
    assert (*staff_purge.TEXT_COLUMNS, "replied_at", "client_group") == staff_purge.BLANKED_COLUMNS
    # The same SET as the owner's statement, every blanked column to NULL and nothing else.
    assert head == owner_head
    assert head == "UPDATE handoffs SET " + ", ".join(  # noqa: S608
        f"{column} = NULL" for column in staff_purge.BLANKED_COLUMNS
    )
    # The owner's WHERE without its filter (text or key held), which the role's policy carries
    # instead (0019's `USING`).
    assert where == "business_id = :business_id AND expires_at < now()"
    assert owner_where == f"{where} AND {key.HOLDS}"


def test_the_blanks_where_reads_only_columns_migration_0018_lets_the_role_select() -> None:
    # An UPDATE whose WHERE reads a column needs SELECT on it: the role may read the key and the
    # expiry only, so the statement must name no text column after its SET.
    blank = migration_0018()
    where = staff_purge.PURGE_ROLE_HANDOFFS.text.split(" WHERE ")[1]
    named = {word for word in where.replace("(", " ").split() if word.isidentifier()}

    assert named - {"AND", "now"} <= set(blank.SELECT_COLUMNS)
    assert not named & set(staff_purge.BLANKED_COLUMNS)  # N5: the key is never read either
    assert set(blank.SELECT_COLUMNS) == {"business_id", "id", "expires_at"}


def test_every_statement_names_its_business_and_only_expired_rows() -> None:
    for table, statement in PURGE_ROLE_STATEMENTS:
        sql = statement.text
        assert sql.split()[:3] == ["DELETE", "FROM", table], table
        assert "business_id = :business_id" in sql, table
        assert "expires_at < now()" in sql, table


def test_the_migrations_select_grants_cover_what_each_statement_reads() -> None:
    # A DELETE with a WHERE needs SELECT on the columns it reads: every column a statement names
    # (`business_id`, `expires_at`, the rating's turn key) is granted, and no value column.
    module = migration_0017()
    for table, statement in PURGE_ROLE_STATEMENTS:
        named = {
            column
            for column in ("business_id", "expires_at", "session_id", "trace_id")
            if column in statement.text
        }
        assert named <= set(module.SELECT_COLUMNS[table]), table
    assert set(module.SELECT_COLUMNS["widget_turns"]) == {
        "business_id",
        "session_id",
        "trace_id",
        "expires_at",
    }


# ── One business: the checks before any DELETE ───────────────────────────────────────────────


async def test_a_business_is_purged_table_by_table_with_its_own_id() -> None:
    counts = {table: n for n, table in enumerate(COUNTED_TABLES, start=1)}
    scripted = ScriptedConnection("paws-and-co", counts=counts)

    purged = await purge_business(connection(scripted), "paws-and-co", timeouts=True)

    assert not isinstance(purged, Hold)
    assert dict(purged) == counts  # the hand-offs blanked counted too, under their own name
    assert [name for name, _ in scripted.sent] == [
        "current_business",
        "role_facts",
        "hold",  # N10: the database hold, before any statement
        *PURGE_ROLE_TABLES,
        HANDOFFS,  # E3b: last, in the same transaction
    ]
    assert all(params == {"business_id": "paws-and-co"} for _, params in scripted.sent[2:])


@pytest.mark.parametrize("business", [None, "", "sunrise-clinic"])
async def test_another_businesss_transaction_is_refused_before_anything_else(
    business: str | None,
) -> None:
    scripted = ScriptedConnection(business)

    with pytest.raises(PurgeRefused) as refused:
        await purge_business(connection(scripted), "paws-and-co", timeouts=False)

    assert str(refused.value) == PURGE_REFUSED
    assert [name for name, _ in scripted.sent] == ["current_business"]


@pytest.mark.parametrize(
    "role",
    [
        None,
        role_row(name="vectapilot"),
        role_row(name="vectapilot_app"),
        role_row(rolsuper=True),
        role_row(rolbypassrls=True),
        role_row(member_of_privileged=True),
        role_row(owns_relations=True),
        role_row(member_of_any=True),  # zara S3: e.g. pg_read_all_data
    ],
    ids=[
        "no-role",
        "owner",
        "app",
        "superuser",
        "bypassrls",
        "member",
        "owner-of-tables",
        "member-of-any-role",
    ],
)
async def test_any_role_but_the_narrow_purge_role_is_refused_before_a_delete(
    role: SimpleNamespace | None,
) -> None:
    scripted = ScriptedConnection("paws-and-co", role=role)

    with pytest.raises(PurgeRoleRefused) as refused:
        await purge_business(connection(scripted), "paws-and-co", timeouts=False)

    assert str(refused.value) == ROLE_REFUSED
    assert [name for name, _ in scripted.sent] == ["current_business", "role_facts"]  # no UPDATE


@pytest.mark.parametrize(
    "bounds", [{"statement_timeout": "0"}, {"idle_timeout": "0"}], ids=["statement", "idle"]
)
async def test_a_deployed_purge_needs_the_roles_provisioned_bounds(bounds: dict[str, str]) -> None:
    unbounded = ScriptedConnection("paws-and-co", role=role_row(**bounds))

    with pytest.raises(PurgeRoleRefused) as refused:
        await purge_business(connection(unbounded), "paws-and-co", timeouts=True)
    # Local, test and ci leave the role unbounded (`UNLIMITED_ROLE_ENVIRONMENTS`).
    local = ScriptedConnection("paws-and-co", role=role_row(**bounds))
    await purge_business(connection(local), "paws-and-co", timeouts=False)

    assert str(refused.value) == TIMEOUTS_REFUSED
    assert [name for name, _ in unbounded.sent] == ["current_business", "role_facts"]


# ── Every business: one transaction each ─────────────────────────────────────────────────────


@dataclass
class Transactions:
    """Per business, a scripted connection; records commits and rollbacks."""

    connections: dict[str, ScriptedConnection]
    ended: list[tuple[str, str]] = field(default_factory=list)

    @asynccontextmanager
    async def __call__(self, business_id: str) -> AsyncIterator[AsyncConnection]:
        try:
            yield connection(self.connections[business_id])
        except BaseException:
            self.ended.append((business_id, "rollback"))
            raise
        self.ended.append((business_id, "commit"))


def two(**connections: ScriptedConnection) -> Transactions:
    return Transactions(dict(connections))


async def test_each_business_commits_alone_and_a_file_held_one_sends_nothing_but_its_reads() -> (
    None
):
    # Ledger N10 changed this on purpose: a business its file holds is opened now, to read its
    # database hold for the report (which source held it), and nothing else is sent.
    transactions = two(
        **{
            "paws-and-co": ScriptedConnection("paws-and-co", counts={"trace_spans": 2}),
            "sunrise-clinic": ScriptedConnection("sunrise-clinic"),
        }
    )
    targets = (PurgeTarget("paws-and-co"), PurgeTarget("sunrise-clinic", held=True))

    results = await purge_businesses(transactions, targets, dry_run=False, timeouts=False)

    assert [(r.business_id, r.outcome) for r in results] == [
        ("paws-and-co", Outcome.PURGED),
        ("sunrise-clinic", Outcome.HELD),
    ]
    assert results[0].counts is not None and results[0].counts["trace_spans"] == 2
    assert results[1] == BusinessResult(
        "sunrise-clinic", Outcome.HELD, hold=Hold(database_days=None, file=True)
    )
    assert transactions.ended == [("paws-and-co", "commit"), ("sunrise-clinic", "commit")]
    sent = [name for name, _ in transactions.connections["sunrise-clinic"].sent]
    assert sent == ["current_business", "role_facts", "hold"]  # no DELETE, no UPDATE


@pytest.mark.parametrize(
    ("file_held", "row", "expected"),
    [
        (False, hold_row(3), Hold(database_days=3, file=False)),
        (True, hold_row(3), Hold(database_days=3, file=True)),
        (True, hold_row(0), Hold(database_days=None, file=True)),
        (True, None, Hold(database_days=None, file=True)),
        (False, hold_row(0.5), Hold(database_days=0, file=False)),
        (False, hold_row(45), Hold(database_days=45, file=False)),
    ],
    ids=["database", "both", "file-closed-row", "file-no-row", "database-today", "database-old"],
)
async def test_held_if_the_file_or_the_database_says_so_and_nothing_is_sent(
    file_held: bool, row: SimpleNamespace | None, expected: Hold
) -> None:
    scripted = ScriptedConnection("paws-and-co", hold=row, counts={"llm_calls": 9})

    for dry_run in (False, True):
        scripted.sent.clear()
        [result] = await purge_businesses(
            two(**{"paws-and-co": scripted}),
            (PurgeTarget("paws-and-co", held=file_held),),
            dry_run=dry_run,
            timeouts=False,
        )
        assert result == BusinessResult("paws-and-co", Outcome.HELD, hold=expected), dry_run
        assert [name for name, _ in scripted.sent] == ["current_business", "role_facts", "hold"]
    assert expected.file_only is (expected.database_days is None)


@pytest.mark.parametrize("row", [None, hold_row(0)], ids=["no-row", "closed"])
async def test_no_row_or_a_closed_hold_purges_as_before(row: SimpleNamespace | None) -> None:
    scripted = ScriptedConnection("paws-and-co", hold=row, counts={"llm_calls": 9})

    [result] = await purge_businesses(
        two(**{"paws-and-co": scripted}),
        (PurgeTarget("paws-and-co"),),
        dry_run=False,
        timeouts=False,
    )

    assert result.outcome is Outcome.PURGED and result.counts is not None
    assert result.counts["llm_calls"] == 9


@pytest.mark.parametrize("file_held", [False, True], ids=["unheld", "file-held"])
async def test_a_database_without_the_hold_columns_fails_closed_never_purged(
    file_held: bool,
) -> None:
    # A database before 0020 (the read names columns it does not have): failed, rolled back.
    scripted = ScriptedConnection("paws-and-co", hold_fails=True, counts={"llm_calls": 9})
    transactions = two(**{"paws-and-co": scripted})

    [result] = await purge_businesses(
        transactions,
        (PurgeTarget("paws-and-co", held=file_held),),
        dry_run=False,
        timeouts=False,
    )

    assert (result.outcome, result.failure) == (Outcome.FAILED, "OperationalError (SQLSTATE 42703)")
    assert [name for name, _ in scripted.sent] == ["current_business", "role_facts", "hold"]
    assert transactions.ended == [("paws-and-co", "rollback")]


async def test_a_dry_run_sends_the_same_statements_and_rolls_each_back() -> None:
    transactions = two(
        **{"paws-and-co": ScriptedConnection("paws-and-co", counts={"llm_calls": 4})}
    )

    [result] = await purge_businesses(
        transactions, (PurgeTarget("paws-and-co"),), dry_run=True, timeouts=False
    )

    assert result.outcome is Outcome.DRY_RUN
    assert result.counts is not None and result.counts["llm_calls"] == 4
    assert transactions.ended == [("paws-and-co", "rollback")]
    sent = [name for name, _ in transactions.connections["paws-and-co"].sent]
    assert sent[2] == "hold"  # N10: the database hold first
    assert sent[3:] == list(COUNTED_TABLES)  # the hand-off blank too, rolled back with the rest


async def test_a_failed_blank_rolls_back_the_businesss_deletes_with_it() -> None:
    transactions = two(
        **{
            "paws-and-co": ScriptedConnection(
                "paws-and-co", fail_on=HANDOFFS, counts={"llm_calls": 3}
            )
        }
    )

    [failed] = await purge_businesses(
        transactions, (PurgeTarget("paws-and-co"),), dry_run=False, timeouts=False
    )

    assert (failed.outcome, failed.counts) == (Outcome.FAILED, None)
    assert transactions.ended == [("paws-and-co", "rollback")]  # one transaction: deletes undone


async def test_a_failed_business_rolls_back_alone_and_names_its_error_class_only() -> None:
    transactions = two(
        **{
            "paws-and-co": ScriptedConnection("paws-and-co", fail_on="widget_turns"),
            "sunrise-clinic": ScriptedConnection("sunrise-clinic", counts={"extractions": 1}),
        }
    )
    targets = (PurgeTarget("paws-and-co"), PurgeTarget("sunrise-clinic"))

    failed, purged = await purge_businesses(transactions, targets, dry_run=False, timeouts=False)

    assert (failed.outcome, failed.failure, failed.counts) == (
        Outcome.FAILED,
        "OperationalError",
        None,
    )
    assert "boom" not in repr(failed)
    assert purged.outcome is Outcome.PURGED
    assert transactions.ended == [("paws-and-co", "rollback"), ("sunrise-clinic", "commit")]


async def test_a_wrong_role_stops_the_whole_run() -> None:
    transactions = two(
        **{
            "paws-and-co": ScriptedConnection("paws-and-co", role=role_row(rolsuper=True)),
            "sunrise-clinic": ScriptedConnection("sunrise-clinic"),
        }
    )
    targets = (PurgeTarget("paws-and-co"), PurgeTarget("sunrise-clinic"))

    with pytest.raises(PurgeRoleRefused):
        await purge_businesses(transactions, targets, dry_run=False, timeouts=False)

    assert transactions.ended == [("paws-and-co", "rollback")]
    assert transactions.connections["sunrise-clinic"].sent == []


def test_a_failure_detail_carries_the_sqlstate_and_never_the_text() -> None:
    error = OperationalError("DELETE ...", {}, Exception("secret row value"))
    error.orig.sqlstate = "57014"  # type: ignore[union-attr]

    assert purge_module.failure_detail(error) == "OperationalError (SQLSTATE 57014)"


# ── The businesses from configuration, and the M11 hold ──────────────────────────────────────


def test_the_targets_are_the_corpus_businesses_each_held_by_its_own_file(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(
        tmp_path / "r",
        {
            "paws-and-co": retention_file("paws-and-co"),
            "sunrise-clinic": retention_file("sunrise-clinic", m11_window_open=True),
        },
    )

    assert purge_targets(corpus, folder) == (
        PurgeTarget("paws-and-co", held=False),
        PurgeTarget("sunrise-clinic", held=True),
    )


def test_a_missing_business_file_refuses_the_purge_everywhere(tmp_path: Path) -> None:
    # zara S1: the hold fails closed. Even locally, a business without its file could be in an
    # open M11 window nobody can see, so the purge refuses instead of purging it (flipped from
    # PR 11's first version, which purged it with the defaults).
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(
        tmp_path / "r", {"paws-and-co": retention_file("paws-and-co", m11_window_open=True)}
    )

    with pytest.raises(RetentionConfigError) as refused:
        purge_targets(corpus, folder)

    assert str(refused.value) == INCOMPLETE.format(count=1)


def test_a_missing_folder_or_corpus_refuses_the_purge_everywhere(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(tmp_path / "r")

    with pytest.raises(RetentionConfigError) as no_folder:
        purge_targets(corpus, None)
    with pytest.raises(RetentionConfigError) as no_corpus:
        purge_targets(None, folder)

    assert str(no_folder.value) == PURGE_NEEDS_FOLDER
    assert str(no_corpus.value) == PURGE_NEEDS_CORPUS
    assert len(purge_targets(corpus, folder)) == 2  # positive control: the sample is complete


# ── One connection, one role check, before any business (zara N4) ────────────────────────────


def connector(scripted: ScriptedConnection | BaseException) -> Any:
    @asynccontextmanager
    async def connect() -> AsyncIterator[AsyncConnection]:
        if isinstance(scripted, BaseException):
            raise scripted
        yield connection(scripted)

    return connect


async def test_the_role_is_checked_once_on_its_own_connection() -> None:
    scripted = ScriptedConnection("")

    await check_role_once(connector(scripted), timeouts=True)

    assert [name for name, _ in scripted.sent] == ["role_facts"]  # no DELETE, no business


async def test_a_role_that_cannot_log_in_is_one_refusal_naming_its_class_only() -> None:
    error = OperationalError("connect", {}, Exception("password for vectapilot_purge: secret"))
    error.orig.sqlstate = "28000"  # type: ignore[union-attr]  # invalid_authorization

    with pytest.raises(PurgeRoleRefused) as refused:
        await check_role_once(connector(error), timeouts=False)

    assert str(refused.value) == ROLE_UNREACHABLE.format(detail="OperationalError (SQLSTATE 28000)")
    assert "secret" not in str(refused.value)
    assert refused.value.__context__ is None


async def test_a_refused_role_is_refused_by_the_one_check() -> None:
    with pytest.raises(PurgeRoleRefused) as refused:
        await check_role_once(
            connector(ScriptedConnection("", role=role_row(member_of_any=True))), timeouts=False
        )

    assert str(refused.value) == ROLE_REFUSED
