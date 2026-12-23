"""Migration 0020: the M11 hold in the database, binding every image's scheduled purge (ledger N10,
decided by shesha 2026-12-22, Q-N10-1 to Q-N10-6 as recommended; zara B3).

Without a database: its statements, that its values are the code's (`retention.hold`,
`retention.purge`, `owner.audit`, `owner.m11hold`) and 0016's, that the SQLSTATE's class is no
PostgreSQL class, that the trigger function is SECURITY INVOKER with a pinned search path and a
nested IF, that it grants the purge role three columns and nothing else, the R4 line, and that the
downgrade undoes it in order and restores 0016's CHECK. The previous release's statements
(`PREVIOUS_RELEASE_STATEMENTS`) are written out as at 8638bc1, the commit before 0020.

With `RUN_INTEGRATION=1` (`make up`, migrations at head), each test in one transaction that is
rolled back:
1. **old code under the new database** (the key test): the previous release's statements, as the
   purge role in a held business's transaction, are each refused with `VP011` and the owner's rows
   are unchanged; then through the purge's real loop with a stand-in for the previous release's
   `purge_business` (no hold read): the held business `failed` with `VP011`, the other purged, and
   the command exits 1;
2. **completeness**: every table the purge role may DELETE from or UPDATE carries the trigger,
   enabled ALWAYS, BEFORE STATEMENT on DELETE and UPDATE, and no other table does; each one fires
   for a held business; red with a grant on an unguarded table;
3. **red proof of the fence**: with the trigger disabled, the previous statements delete and blank
   a held business's expired rows;
4. **only the purge role, only its business**: the app role's claim and resolve and the owner's
   statements run on a held business; the purge role purges an unheld business, reads only its own
   business's row and three columns of it, and writes none; with the hold closed the previous
   statements run as at 0019 (R4); the app role cannot change the hold;
5. **the new code**: `purge_businesses` with the real `purge_business` reports the database hold
   with its age and sends nothing; on a database without the columns (0020 downgraded) it fails
   closed;
6. **0020 itself**: the CHECKs; the round trip to the same catalog, 0016's CHECK in between.
"""

import io
import secrets
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, get_args

import pytest
from pydantic import Secret
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.conftest import integration
from tests.retention.helpers import corpus_copy, retention_copy
from tests.retention.test_cli import PURGE_URL
from tests.test_migration_0017 import plant_extractions, purge_catalog, sqlstate_of
from tests.test_migration_0018 import plant
from tests.test_migrations import (
    SET_BUSINESS,
    STAFF,
    VERSIONS,
    RecordingOp,
    as_app,
    catalog_rows,
    load_migration,
    new_business,
    owner_rolled_back,
    refused_sqlstate,
)
from vectapilot_api.db import APP_ROLE, PURGE_ROLE
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.extraction import purge as extraction_purge
from vectapilot_api.owner.audit import AuditCommand
from vectapilot_api.owner.m11hold import CLOSE_HOLD, OPEN_HOLD
from vectapilot_api.owner.m11hold import COMMANDS as HOLD_COMMANDS
from vectapilot_api.retention import cli as retention_cli
from vectapilot_api.retention import hold as retention_hold
from vectapilot_api.retention import purge as retention_purge
from vectapilot_api.staff import handoffs as staff_handoffs
from vectapilot_api.staff import purge as staff_purge
from vectapilot_api.trace import purge as trace_purge

MIGRATION_0020: Final = VERSIONS / "0020_m11_hold.py"
MIGRATION_0016: Final = VERSIONS / "0016_business_switches.py"


def migration_0020() -> Any:
    return load_migration(MIGRATION_0020)


PREVIOUS_RELEASE_STATEMENTS: Final = (
    (
        "trace_spans",
        "DELETE FROM trace_spans WHERE business_id = :business_id AND expires_at < now()",
    ),
    ("llm_calls", "DELETE FROM llm_calls WHERE business_id = :business_id AND expires_at < now()"),
    (
        "embedding_calls",
        "DELETE FROM embedding_calls WHERE business_id = :business_id AND expires_at < now()",
    ),
    (
        "trace_drops",
        "DELETE FROM trace_drops WHERE business_id = :business_id AND expires_at < now()",
    ),
    (
        "turn_feedback",
        "DELETE FROM turn_feedback f WHERE f.business_id = :business_id"
        " AND (f.expires_at < now() OR EXISTS (SELECT 1 FROM widget_turns t"
        " WHERE t.business_id = f.business_id AND t.session_id = f.session_id"
        " AND t.trace_id = f.trace_id AND t.expires_at < now()))",
    ),
    (
        "widget_turns",
        "DELETE FROM widget_turns WHERE business_id = :business_id AND expires_at < now()",
    ),
    (
        "extractions",
        "DELETE FROM extractions WHERE business_id = :business_id AND expires_at < now()",
    ),
    (
        "handoffs",
        "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
        " replied_at = NULL, client_group = NULL"
        " WHERE business_id = :business_id AND expires_at < now()",
    ),
)
"""The scheduled purge's statements as at 8638bc1 (`retention.purge.ROLE_STATEMENTS` then),
written out: R4 is about the release that does not know the hold, so this copy stays frozen even
if the code's statements change later."""

POSTGRES_CLASSES: Final = frozenset(
    {
        *("00", "01", "02", "03", "08", "09", "0A", "0B", "0F", "0L", "0P", "0Z"),
        *("20", "21", "22", "23", "24", "25", "26", "27", "28", "2B", "2D", "2F"),
        *("34", "38", "39", "3B", "3D", "3F", "40", "42", "44", "53", "54", "55"),
        *("57", "58", "72", "F0", "HV", "P0", "XX"),
    }
)
"""Every SQLSTATE class PostgreSQL 18 defines (Appendix A, "PostgreSQL Error Codes")."""

# ── Without a database ───────────────────────────────────────────────────────────────────────


def test_migration_0020_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0020()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0020", "0019")
    assert SCHEMA_HISTORY[-2:] == ("0019", "0020")  # in the image, in order, the head
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):  # no ":name" turns into a bind
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement), statement


def test_migration_0020s_values_are_the_codes_and_0016s() -> None:
    module, earlier = migration_0020(), load_migration(MIGRATION_0016)

    assert module.PURGE_ROLE == PURGE_ROLE
    assert module.GUARDED_TABLES == retention_purge.COUNTED_TABLES
    assert set(module.GUARDED_TABLES).isdisjoint(retention_purge.NEVER_PURGED)
    assert module.SQLSTATE == retention_hold.HOLD_SQLSTATE == "VP011"
    assert (module.FUNCTION, module.TRIGGER) == (retention_hold.FUNCTION, retention_hold.TRIGGER)
    assert get_args(retention_hold.HoldState) == module.STATES
    assert module.DEFAULT == retention_hold.CLOSED
    assert module.COMMANDS_0016 == earlier.COMMANDS
    assert get_args(AuditCommand) == module.COMMANDS
    assert tuple(HOLD_COMMANDS.values()) == module.HOLD_COMMANDS
    assert ("business_id", *retention_hold.HOLD_COLUMNS) == module.PURGE_COLUMNS
    assert module.TABLE == earlier.TABLE == "business_switches"


def test_the_previous_releases_statements_are_todays() -> None:
    # The written-out copy is 8638bc1's; today's code still sends the same (a change there is
    # fine, but then this copy must stay as it is: it is what an older image sends).
    today = tuple((table, statement.text) for table, statement in retention_purge.ROLE_STATEMENTS)
    assert today == PREVIOUS_RELEASE_STATEMENTS
    assert PREVIOUS_RELEASE_STATEMENTS[-1][1] == staff_purge.PURGE_ROLE_HANDOFFS.text
    assert PREVIOUS_RELEASE_STATEMENTS[-2][1] == extraction_purge.PURGE.text
    assert len(trace_purge.PURGE_STATEMENTS) == 6


def test_the_sqlstate_is_five_characters_of_a_class_postgres_does_not_use() -> None:
    state = migration_0020().SQLSTATE
    assert len(state) == 5 and state.isalnum() and state.upper() == state
    assert state[:2] not in POSTGRES_CLASSES and state != "00000"


def test_the_function_binds_only_the_purge_role_as_the_invoker() -> None:
    module = migration_0020()
    function = " ".join(module.CREATE_FUNCTION.split())

    assert "SECURITY INVOKER" in function and "SECURITY DEFINER" not in function
    assert "SET search_path = pg_catalog, public" in function
    # A nested IF, never an AND: no role but the purge role ever runs the read.
    nested = (
        "IF current_user = 'vectapilot_purge' THEN"
        " IF EXISTS (SELECT 1 FROM public.business_switches"
    )
    assert nested in function and PURGE_ROLE in nested
    assert "s.business_id = nullif(current_setting('app.business_id', true), '')" in function
    assert "s.m11_hold = 'open'" in function
    assert f"RAISE EXCEPTION USING ERRCODE = 'VP011', MESSAGE = '{module.REFUSAL}'" in function
    assert "RETURN NULL" in function
    assert "%" not in module.REFUSAL and "'" not in module.REFUSAL  # fixed text, no value
    assert f"REVOKE ALL ON FUNCTION {module.FUNCTION}() FROM PUBLIC" in module.UPGRADE


def test_the_after_check_binds_only_the_purge_role_on_its_rows_and_its_business() -> None:
    # zara B1 on N10: rows of another business than the one set at the statement's end, or that
    # business held, refuse the statement; nested under the purge role, as the BEFORE check.
    module = migration_0020()
    function = " ".join(module.CREATE_ROW_CHECK.split())
    current = "nullif(current_setting('app.business_id', true), '')"

    assert "SECURITY INVOKER" in function and "SECURITY DEFINER" not in function
    assert "SET search_path = pg_catalog, public" in function
    assert function.index("IF current_user = 'vectapilot_purge' THEN IF EXISTS") > 0
    assert f"FROM gone g WHERE g.business_id IS DISTINCT FROM {current})" in function
    hold_read = (
        "OR EXISTS (SELECT 1 FROM public.business_switches s WHERE s.business_id = "  # noqa: S608
        + current
        + " AND s.m11_hold = 'open')"
    )
    assert hold_read in function
    assert f"ERRCODE = 'VP011', MESSAGE = '{module.ROW_REFUSAL}'" in function
    assert "%" not in module.ROW_REFUSAL and "'" not in module.ROW_REFUSAL
    assert f"REVOKE ALL ON FUNCTION {module.ROW_FUNCTION}() FROM PUBLIC" in module.UPGRADE


def test_every_guarded_table_gets_a_before_statement_trigger_enabled_always() -> None:
    module = migration_0020()
    assert len(module.TRIGGERS) == 2 * len(module.GUARDED_TABLES)
    for index, table in enumerate(module.GUARDED_TABLES):
        create, enable = module.TRIGGERS[2 * index : 2 * index + 2]
        assert create == (
            f"CREATE TRIGGER m11_hold_refuses_purge BEFORE DELETE OR UPDATE ON {table}"
            " FOR EACH STATEMENT EXECUTE FUNCTION m11_hold_refuses_purge()"
        )
        assert enable == f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER m11_hold_refuses_purge"


def test_every_guarded_table_gets_an_after_delete_and_an_after_update_check() -> None:
    module = migration_0020()
    assert len(module.ROW_TRIGGERS) == 4 * len(module.GUARDED_TABLES)
    for index, table in enumerate(module.GUARDED_TABLES):
        statements = module.ROW_TRIGGERS[4 * index : 4 * index + 4]
        assert statements == (
            f"CREATE TRIGGER m11_hold_checks_deleted AFTER DELETE ON {table}"
            " REFERENCING OLD TABLE AS gone FOR EACH STATEMENT"
            " EXECUTE FUNCTION m11_hold_checks_rows()",
            f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER m11_hold_checks_deleted",
            f"CREATE TRIGGER m11_hold_checks_updated AFTER UPDATE ON {table}"
            " REFERENCING OLD TABLE AS gone FOR EACH STATEMENT"
            " EXECUTE FUNCTION m11_hold_checks_rows()",
            f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER m11_hold_checks_updated",
        )


def test_it_grants_the_purge_role_three_columns_and_the_app_role_nothing() -> None:
    module = migration_0020()
    grants = [s for s in module.UPGRADE if s.startswith(("GRANT", "REVOKE"))]

    assert grants == [
        "REVOKE ALL ON FUNCTION m11_hold_refuses_purge() FROM PUBLIC",
        "REVOKE ALL ON FUNCTION m11_hold_checks_rows() FROM PUBLIC",
        "GRANT SELECT (business_id, m11_hold, m11_hold_since) ON business_switches"
        f" TO {PURGE_ROLE}",
    ]
    assert not [s for s in module.UPGRADE if APP_ROLE in s]
    for word in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "ALL"):
        assert word not in grants[-1].split(), word


def test_the_columns_a_check_ties_and_a_bounded_lock() -> None:
    # zara S1 on N10: the 2 s bound holds for every lock of the upgrade (no reset to the
    # default), and `business_switches` is altered last, then granted, so its ACCESS EXCLUSIVE
    # lock blocks the confirm's and the budget's reads only from there to the commit.
    module = migration_0020()
    assert module.UPGRADE[0] == module.LOCK_TIMEOUT == "SET LOCAL lock_timeout = '2s'"
    assert module.UPGRADE[-2:] == (module.ADD_COLUMNS, *module.PURGE_GRANTS)
    assert not [s for s in module.UPGRADE if "lock_timeout" in s and s != module.LOCK_TIMEOUT]
    assert not hasattr(module, "LOCK_TIMEOUT_DEFAULT")
    altered = [s for s in module.UPGRADE if s.startswith("ALTER TABLE business_switches")]
    assert altered == [module.ADD_COLUMNS]
    assert "ADD COLUMN m11_hold text NOT NULL DEFAULT 'closed'" in module.ADD_COLUMNS
    assert "CHECK (m11_hold IN ('open', 'closed'))" in module.ADD_COLUMNS
    assert "ADD COLUMN m11_hold_since timestamptz," in module.ADD_COLUMNS
    assert "CHECK ((m11_hold = 'open') = (m11_hold_since IS NOT NULL))" in module.ADD_COLUMNS


def test_the_downgrade_undoes_it_in_order_and_restores_0016s_check() -> None:
    module, earlier = migration_0020(), load_migration(MIGRATION_0016)
    downgrade = module.DOWNGRADE

    triggers = 3 * len(module.GUARDED_TABLES)
    assert downgrade[:triggers] == tuple(
        f"DROP TRIGGER {trigger} ON {t}"
        for t in reversed(module.GUARDED_TABLES)
        for trigger in (
            "m11_hold_checks_updated",
            "m11_hold_checks_deleted",
            "m11_hold_refuses_purge",
        )
    )
    rest = downgrade[triggers:]
    assert rest[:2] == (
        "DROP FUNCTION m11_hold_checks_rows()",
        "DROP FUNCTION m11_hold_refuses_purge()",
    )
    rest = rest[1:]
    assert rest[1].startswith("REVOKE SELECT (business_id, m11_hold, m11_hold_since)")
    assert rest[2:5] == (
        "ALTER TABLE owner_audit DISABLE TRIGGER owner_audit_append_only",
        "DELETE FROM owner_audit WHERE command IN ('m11-hold-open', 'm11-hold-close')",
        "ALTER TABLE owner_audit ENABLE ALWAYS TRIGGER owner_audit_append_only",
    )
    assert rest[6] == earlier.UPGRADE[-1]  # 0016's own CHECK, exactly
    assert (
        rest[-1] == "ALTER TABLE business_switches DROP COLUMN m11_hold_since, DROP COLUMN m11_hold"
    )


def test_the_r4_line_states_the_one_intended_difference() -> None:
    doc = " ".join((migration_0020().__doc__ or "").split())
    assert "Safe with the previous release: yes, with one intended difference" in doc
    assert "the previous release's purge fails for that business" in doc
    assert "Expand-only" in doc


# ── With a database ──────────────────────────────────────────────────────────────────────────

SNAPSHOT_TABLES: Final = (*retention_purge.COUNTED_TABLES, *retention_purge.CASCADED)


async def owners_rows(connection: AsyncConnection, business: str) -> dict[str, list[str]]:
    """Every row of `business` in every table the purge could change (and the cascaded ones), as
    the owner: compared before and after, so "unchanged" covers counts and contents."""
    found: dict[str, list[str]] = {}
    for table in SNAPSHOT_TABLES:
        rows = await connection.execute(
            text(f"SELECT row_to_json(t)::text FROM {table} AS t WHERE business_id = :b"),  # noqa: S608
            {"b": business},
        )
        found[table] = sorted(row[0] for row in rows)
    return found


async def planted(connection: AsyncConnection) -> str:
    """A business with an expired and a live extraction (each with a field and a decision) and
    E3b's hand-offs (expired ones holding text), as the owner."""
    business = await new_business(connection)
    await plant_extractions(connection, business)
    await plant(connection, business)
    return business


async def open_hold(connection: AsyncConnection, business: str) -> None:
    await connection.execute(OPEN_HOLD, {"business_id": business})


async def as_purge(connection: AsyncConnection, business: str) -> None:
    await connection.execute(SET_BUSINESS, {"b": business})
    await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")


async def previous_statements(connection: AsyncConnection, business: str) -> dict[str, object]:
    """Each previous-release statement's SQLSTATE in a savepoint, or its row count."""
    outcomes: dict[str, object] = {}
    for table, sql in PREVIOUS_RELEASE_STATEMENTS:
        try:
            async with connection.begin_nested():
                result = await connection.execute(text(sql), {"business_id": business})
        except Exception as refused:  # DBAPIError: the SQLSTATE says which
            outcomes[table] = getattr(getattr(refused, "orig", None), "sqlstate", None)
        else:
            outcomes[table] = result.rowcount
    return outcomes


@integration
@pytest.mark.anyio
async def test_old_code_under_the_new_database_is_refused_for_a_held_business() -> None:
    async with owner_rolled_back() as connection:
        a = await planted(connection)
        await open_hold(connection, a)
        before = await owners_rows(connection, a)
        await as_purge(connection, a)
        outcomes = await previous_statements(connection, a)
        await connection.exec_driver_sql("RESET ROLE")
        after = await owners_rows(connection, a)

    assert outcomes == dict.fromkeys(dict(PREVIOUS_RELEASE_STATEMENTS), "VP011")
    assert before["extractions"] and before["handoffs"]  # positive control: rows to lose
    assert after == before


def purge_role_savepoints(connection: AsyncConnection) -> retention_purge.Transactions:
    """A business's "transaction" as a savepoint of the rolled-back connection, set to it and
    entered as the purge role (both undone with the savepoint on an error; reset on success)."""

    @asynccontextmanager
    async def open_(business_id: str) -> AsyncIterator[AsyncConnection]:
        async with connection.begin_nested():
            await as_purge(connection, business_id)
            yield connection
        await connection.exec_driver_sql("RESET ROLE")

    return open_


async def previous_purge_business(
    connection: AsyncConnection, business_id: str, *, timeouts: bool, file_held: bool = False
) -> Mapping[str, int]:
    """8638bc1's `purge_business`: its checks, then its statements, and no hold read."""
    if await connection.scalar(text("SELECT current_setting('app.business_id', true)")) != (
        business_id
    ):
        raise retention_purge.PurgeRefused(retention_purge.PURGE_REFUSED)
    await retention_purge.require_purge_role(connection, timeouts=timeouts)
    purged: dict[str, int] = {}
    for table, sql in PREVIOUS_RELEASE_STATEMENTS:
        result = await connection.execute(text(sql), {"business_id": business_id})
        purged[table] = int(result.rowcount)
    return purged


@integration
@pytest.mark.anyio
async def test_old_code_through_the_real_loop_fails_the_held_business_and_purges_the_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(retention_purge, "purge_business", previous_purge_business)
    async with owner_rolled_back() as connection:
        a, b = await planted(connection), await planted(connection)
        await open_hold(connection, a)
        a_before, b_before = await owners_rows(connection, a), await owners_rows(connection, b)
        results = await retention_purge.purge_businesses(
            purge_role_savepoints(connection),
            (retention_purge.PurgeTarget(a), retention_purge.PurgeTarget(b)),
            dry_run=False,
            timeouts=False,
        )
        a_after, b_after = await owners_rows(connection, a), await owners_rows(connection, b)

    held, other = results
    assert (held.business_id, held.outcome, held.counts) == (
        a,
        retention_purge.Outcome.FAILED,
        None,
    )
    assert held.failure is not None and held.failure.endswith("(SQLSTATE VP011)")
    # The class name is [to verify] until the first integration run confirms it (zara N1).
    assert held.failure == "DBAPIError (SQLSTATE VP011)"
    assert (other.business_id, other.outcome) == (b, retention_purge.Outcome.PURGED)
    assert other.counts is not None and other.counts["extractions"] == 1
    assert a_after == a_before  # nothing deleted, nothing blanked
    assert b_after != b_before  # positive control: the other business was purged

    # The command's exit for those results: 1, the line naming the class and SQLSTATE only.
    out, err = io.StringIO(), io.StringIO()
    values: dict[str, Any] = {
        "environment": "test",
        "purge_database_url": Secret(PURGE_URL),
        "corpus_dir": corpus_copy(tmp_path / "corpus"),
        "retention_config_dir": retention_copy(tmp_path / "retention"),
    }
    settings = retention_cli.PurgeJobSettings.model_construct(**values)
    code = retention_cli.main(
        ["purge"], settings=lambda: settings, run=lambda *_: results, out=out, err=err
    )
    assert code == 1
    assert f"{a}: failed, rolled back: DBAPIError (SQLSTATE VP011)" in out.getvalue().splitlines()


GUARDS: Final = text(
    """
    SELECT c.relname::text AS name,
           has_table_privilege(:role, c.oid, 'DELETE') AS deletes,
           has_table_privilege(:role, c.oid, 'UPDATE')
               OR has_any_column_privilege(:role, c.oid, 'UPDATE') AS updates,
           has_table_privilege(:role, c.oid, 'TRUNCATE') AS truncates,
           (SELECT count(*) FROM pg_catalog.pg_trigger t
            WHERE t.tgrelid = c.oid AND t.tgenabled = 'A'
              AND ((t.tgname = :before AND t.tgtype = 26 AND t.tgoldtable IS NULL
                    AND t.tgfoid = to_regprocedure(:before_function))
                OR (t.tgname = :deleted AND t.tgtype = 8 AND t.tgoldtable = :transition
                    AND t.tgfoid = to_regprocedure(:row_function))
                OR (t.tgname = :updated AND t.tgtype = 16 AND t.tgoldtable = :transition
                    AND t.tgfoid = to_regprocedure(:row_function)))) AS guards,
           EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t
                   WHERE t.tgrelid = c.oid AND t.tgname IN (:before, :deleted, :updated)) AS named
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE NOT starts_with(n.nspname, 'pg_') AND n.nspname <> 'information_schema'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    """
)
"""Every relation, with what the purge role may do to it (effective privileges: PUBLIC and
memberships count, table-wide or on any column), and how many of 0020's three triggers guard it,
each enabled ALWAYS ('A') on its own function: the BEFORE (2) STATEMENT check on DELETE (8) and
UPDATE (16), `tgtype` 26; the AFTER STATEMENT DELETE (8) and UPDATE (16) checks, each with the
`gone` transition table (zara B1). A table is guarded when all three are there."""
GUARD_PARAMS: Final = {
    "role": PURGE_ROLE,
    "before": retention_hold.TRIGGER,
    "before_function": f"{retention_hold.FUNCTION}()",
    "deleted": "m11_hold_checks_deleted",
    "updated": "m11_hold_checks_updated",
    "row_function": "m11_hold_checks_rows()",
    "transition": "gone",
}
DEFINERS: Final = text(
    "SELECT p.oid::regprocedure::text FROM pg_catalog.pg_proc p"
    " WHERE p.prosecdef AND has_function_privilege(:role, p.oid, 'EXECUTE') ORDER BY 1"
)
"""Every SECURITY DEFINER function the purge role may execute, in any schema (zara N2): one would
run as its owner, whom no trigger binds."""


@dataclass(frozen=True)
class Guards:
    writes: set[str]
    deletes: set[str]
    updates: set[str]
    truncates: set[str]
    guarded: set[str]
    named: set[str]
    relations: int


async def guard_sets(connection: AsyncConnection) -> Guards:
    rows = (await connection.execute(GUARDS, GUARD_PARAMS)).all()
    return Guards(
        writes={r.name for r in rows if r.deletes or r.updates or r.truncates},
        deletes={r.name for r in rows if r.deletes},
        updates={r.name for r in rows if r.updates},
        truncates={r.name for r in rows if r.truncates},
        guarded={r.name for r in rows if r.guards == 3},
        named={r.name for r in rows if r.named},
        relations=len(rows),
    )


def zero_row_write(table: str, event: str) -> str:
    """A statement the purge role may send on `table` that touches no row: statement triggers
    still fire (once per statement)."""
    if event == "UPDATE":
        assert table == "handoffs", table  # the purge role's one UPDATE grant (0018, 0019)
        return "UPDATE handoffs SET reply = NULL WHERE false"
    return f"DELETE FROM {table} WHERE false"  # noqa: S608


@integration
@pytest.mark.anyio
async def test_every_table_the_purge_role_can_change_has_the_three_triggers_and_each_fires() -> (
    None
):
    module = migration_0020()
    async with owner_rolled_back() as connection:
        found = await guard_sets(connection)
        definers = (await connection.execute(DEFINERS, {"role": PURGE_ROLE})).scalars().all()
        events = [
            *((table, "DELETE") for table in sorted(found.deletes)),
            *((table, "UPDATE") for table in sorted(found.updates)),
        ]
        a, b = await new_business(connection), await new_business(connection)
        await open_hold(connection, a)
        fired: dict[tuple[str, str], object] = {}
        quiet: dict[tuple[str, str], object] = {}
        after: dict[tuple[str, str], object] = {}
        await as_purge(connection, a)
        for table, event in events:
            fired[(table, event)] = await sqlstate_of(
                connection, text(zero_row_write(table, event))
            )
        await connection.exec_driver_sql("RESET ROLE")
        await as_purge(connection, b)
        for table, event in events:
            quiet[(table, event)] = await sqlstate_of(
                connection, text(zero_row_write(table, event))
            )
        await connection.exec_driver_sql("RESET ROLE")
        # Red proof: a later grant without the triggers is caught by the same enumeration.
        async with connection.begin_nested() as granted:
            await connection.exec_driver_sql(f"GRANT DELETE ON sessions TO {PURGE_ROLE}")
            widened = await guard_sets(connection)
            await granted.rollback()
        # The AFTER checks fire on their own: with every BEFORE trigger disabled, a held
        # business's zero-row statement is still refused, now by the AFTER check's hold read.
        for table in module.GUARDED_TABLES:
            await connection.exec_driver_sql(
                f"ALTER TABLE {table} DISABLE TRIGGER {module.TRIGGER}"
            )
        await as_purge(connection, a)
        for table, event in events:
            after[(table, event)] = await sqlstate_of(
                connection, text(zero_row_write(table, event))
            )
        await connection.exec_driver_sql("RESET ROLE")

    assert found.relations > len(found.writes)  # positive control: every relation enumerated
    assert found.writes == found.guarded == found.named == set(retention_purge.COUNTED_TABLES)
    assert found.deletes == set(retention_purge.COUNTED_TABLES) - {"handoffs"}
    assert found.updates == {"handoffs"}
    assert found.truncates == set()  # no trigger here fires on TRUNCATE: never grant it
    assert definers == []  # zara N2: nothing runs as its owner for the purge role
    assert fired == dict.fromkeys(events, "VP011")  # each one fires for a held business
    assert quiet == dict.fromkeys(events, None)  # and not for an unheld one
    assert after == dict.fromkeys(events, "VP011")  # the AFTER checks, alone
    assert widened.writes - widened.guarded == {"sessions"}


@integration
@pytest.mark.anyio
async def test_red_proof_a_truncate_grant_is_caught() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(f"GRANT TRUNCATE ON llm_calls TO {PURGE_ROLE}")
        found = await guard_sets(connection)

    assert found.truncates == {"llm_calls"}


EXPIRED_CALL: Final = text(
    "INSERT INTO llm_calls (business_id, record_version, alias, catalog_version, outcome,"
    " attempts, retries, repairs, attempt_timeouts, input_tokens, output_tokens,"
    " cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, cost_usd,"
    " cost_complete, cache_hit, latency_ms, trace_id, operation, created_at)"
    " VALUES (:b, 1, 'small', 'n10', 'ok', 1, 0, 0, 0, 1, 1, 0, 0, 0, 0, true, false, 1,"
    " :t, 'answer', now() - interval '91 days')"
)
ATTACKS: Final = {
    "delete, switched in USING": (
        "llm_calls",
        "DELETE FROM llm_calls USING (SELECT set_config('app.business_id', :held, true) AS f) x"
        " WHERE x.f IS NOT NULL",
    ),
    "delete, switched in RETURNING": (
        "llm_calls",
        "DELETE FROM llm_calls RETURNING set_config('app.business_id', :held, true)",
    ),
    "update, switched in FROM": (
        "handoffs",
        "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
        " replied_at = NULL FROM (SELECT set_config('app.business_id', :held, true) AS f) x"
        " WHERE x.f IS NOT NULL",
    ),
    "update, switched in RETURNING": (
        "handoffs",
        "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
        " replied_at = NULL RETURNING set_config('app.business_id', :held, true)",
    ),
    "delete, toggled in RETURNING": (
        "llm_calls",
        "DELETE FROM llm_calls RETURNING set_config('app.business_id', CASE"
        " WHEN current_setting('app.business_id') = :unheld THEN :held ELSE :unheld END, true)",
    ),
}
"""zara B1 on N10: statements that set `app.business_id` to the held business mid-way, starting in
an unheld business's transaction, so the BEFORE check reads the unheld one while row-level
security re-reads the setting per row. The last toggles after every row it returns: in heap order
(the unheld business's two calls, then the held one's) it deletes one call of each and ends in
the unheld business, so a hold read at the end alone would pass: the AFTER check's other half
(rows of another business than the one set at the end) refuses it."""
REFUSED_BY_PRIVILEGE: Final = ("update, switched in FROM",)
"""Measured 2026-12-23: an UPDATE of `handoffs` joined to another relation is refused to the purge
role with 42501 even with the AFTER checks disabled (its grants on `handoffs` are column grants
only), so that shape never runs; the RETURNING form is the working UPDATE attack."""
WORKING: Final = [name for name in ATTACKS if name not in REFUSED_BY_PRIVILEGE]


async def attack(
    connection: AsyncConnection, name: str, *, held: str, unheld: str, after_checks: bool
) -> tuple[object, dict[str, list[str]], dict[str, list[str]]]:
    """`ATTACKS[name]` as the purge role in `unheld`'s transaction (a savepoint), sequential
    scans forced (the attacker's own session settings: an index scan computes its key once);
    with `after_checks` False the table's two AFTER triggers are disabled first (the red proof).
    Returns the SQLSTATE or None, and the owner's view of both businesses after it."""
    table, sql = ATTACKS[name]
    async with connection.begin_nested() as outer:
        if not after_checks:
            for trigger in ("m11_hold_checks_deleted", "m11_hold_checks_updated"):
                await connection.exec_driver_sql(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
        for setting in ("enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"):
            await connection.exec_driver_sql(f"SET LOCAL {setting} = off")
        await as_purge(connection, unheld)
        names = {"held": held, "unheld": unheld}
        bound = text(sql).bindparams(**{k: v for k, v in names.items() if f":{k}" in sql})
        state = await sqlstate_of(connection, bound)
        await connection.exec_driver_sql("RESET ROLE")
        await connection.execute(SET_BUSINESS, {"b": unheld})
        held_rows, unheld_rows = (
            await owners_rows(connection, held),
            await owners_rows(connection, unheld),
        )
        await outer.rollback()
    return state, held_rows, unheld_rows


async def two_planted(connection: AsyncConnection) -> tuple[str, str]:
    """The unheld business planted first, then the held one (A held, B not): in heap order the
    held business's rows come after the unheld one's, so every plan reaches them after a switch.
    Two expired calls each besides `planted`'s rows."""
    unheld = await planted(connection)
    held = await planted(connection)
    for business in (unheld, held):
        for _ in range(2):
            await connection.execute(EXPIRED_CALL, {"b": business, "t": secrets.token_hex(16)})
    await open_hold(connection, held)
    return held, unheld


@integration
@pytest.mark.anyio
@pytest.mark.parametrize("name", WORKING)
async def test_a_switch_mid_statement_is_refused_and_changes_nothing(name: str) -> None:
    async with owner_rolled_back() as connection:
        held, unheld = await two_planted(connection)
        held_before, unheld_before = (
            await owners_rows(connection, held),
            await owners_rows(connection, unheld),
        )
        state, held_after, unheld_after = await attack(
            connection, name, held=held, unheld=unheld, after_checks=True
        )

    assert state == "VP011"
    assert (held_after, unheld_after) == (held_before, unheld_before)


@integration
@pytest.mark.anyio
@pytest.mark.parametrize("name", WORKING)
async def test_red_proof_without_the_after_checks_a_switch_reaches_the_held_business(
    name: str,
) -> None:
    # The BEFORE check alone, as c3ccc75 built it: the attack runs and the held business's rows
    # are deleted or blanked. This is the gap zara's B1 named, shown here so the test above
    # cannot pass for another reason.
    table, _ = ATTACKS[name]
    async with owner_rolled_back() as connection:
        held, unheld = await two_planted(connection)
        held_before = await owners_rows(connection, held)
        state, held_after, _ = await attack(
            connection, name, held=held, unheld=unheld, after_checks=False
        )

    assert state is None
    assert held_after[table] != held_before[table]


@integration
@pytest.mark.anyio
async def test_red_proof_without_the_trigger_the_previous_statements_purge_a_held_business() -> (
    None
):
    module = migration_0020()
    async with owner_rolled_back() as connection:
        a = await planted(connection)
        await open_hold(connection, a)
        before = await owners_rows(connection, a)
        for table in module.GUARDED_TABLES:  # all three: the AFTER checks refuse it too (B1)
            for trigger in (module.TRIGGER, module.DELETED_TRIGGER, module.UPDATED_TRIGGER):
                await connection.exec_driver_sql(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
        await as_purge(connection, a)
        unguarded = await previous_statements(connection, a)
        await connection.exec_driver_sql("RESET ROLE")
        after = await owners_rows(connection, a)

    assert unguarded["extractions"] == 1 and unguarded["handoffs"] == 2  # the fence was the trigger
    assert after != before


@integration
@pytest.mark.anyio
async def test_the_hold_binds_only_the_purge_role_and_only_its_own_business() -> None:
    async with owner_rolled_back() as connection:
        a, b = await planted(connection), await planted(connection)
        await open_hold(connection, a)
        # The owner is never bound (a fence against mistakes, not against the owner).
        owner_deleted = await sqlstate_of(
            connection,
            text(f"DELETE FROM llm_calls WHERE business_id = '{a}'"),  # noqa: S608
        )
        # The app role's claim and resolve on a held business's live hand-off.
        live = await connection.scalar(
            text(
                "SELECT id FROM handoffs WHERE business_id = :b AND expires_at > now()"
                " AND status = 'open' LIMIT 1"
            ),
            {"b": a},
        )
        staff = await connection.scalar(STAFF, {"b": a})
        count = await connection.scalar(
            text("SELECT count FROM handoffs WHERE id = :i"), {"i": live}
        )
        await as_app(connection, a)
        mine = {"business_id": a, "handoff_id": live, "staff_id": staff}
        claimed = (await connection.execute(staff_handoffs.CLAIM, mine)).one_or_none()
        resolved = (
            await connection.execute(
                staff_handoffs.RESOLVE,
                mine | {"label": "needed", "reply": None, "seen_count": count},
            )
        ).one_or_none()
        await connection.exec_driver_sql("RESET ROLE")
        # The purge role in b's transaction purges b, and sees only b's switch row.
        await as_purge(connection, b)
        b_outcomes = await previous_statements(connection, b)
        seen = (await connection.execute(text("SELECT business_id FROM business_switches"))).all()
        await connection.exec_driver_sql("RESET ROLE")

    assert owner_deleted is None
    assert claimed is not None and resolved is not None  # the app role's writes ran on held a
    assert set(b_outcomes.values()) <= {0, 1, 2} and b_outcomes["extractions"] == 1
    assert seen == []  # b has no switch row, and a's is not visible from b's transaction


@integration
@pytest.mark.anyio
async def test_the_purge_role_reads_three_columns_of_its_own_row_and_writes_none() -> None:
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        for business in (a, b):
            await open_hold(connection, business)
        await as_purge(connection, a)
        rows = (
            await connection.execute(
                text(
                    "SELECT business_id, m11_hold, m11_hold_since IS NOT NULL"
                    " FROM business_switches"
                )
            )
        ).all()
        refused = {
            name: await refused_sqlstate(connection, text(sql), {"b": a})
            for name, sql in {
                "read a switch": "SELECT paid_calls FROM business_switches",
                "read the time": "SELECT updated_at FROM business_switches",
                "close": "UPDATE business_switches SET m11_hold = 'closed', m11_hold_since = NULL",
                "delete": "DELETE FROM business_switches WHERE business_id = :b",
                "insert": "INSERT INTO business_switches (business_id) VALUES (:b)",
            }.items()
        }

    assert [tuple(row) for row in rows] == [(a, "open", True)]  # only its own business's row
    assert refused == dict.fromkeys(refused, "42501")


@integration
@pytest.mark.anyio
async def test_the_app_role_reads_its_hold_and_can_never_change_it() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await open_hold(connection, a)
        await as_app(connection, a)
        state = await connection.scalar(text("SELECT m11_hold FROM business_switches"))
        refused = {
            name: await refused_sqlstate(connection, text(sql), {"b": a})
            for name, sql in {
                "close": "UPDATE business_switches SET m11_hold = 'closed', m11_hold_since = NULL"
                " WHERE business_id = :b",
                "delete": "DELETE FROM business_switches WHERE business_id = :b",
                "insert": "INSERT INTO business_switches (business_id, m11_hold, m11_hold_since)"
                " VALUES (:b, 'open', now())",
            }.items()
        }

    assert state == "open"  # the table-wide SELECT it had covers the columns (canary reads)
    assert refused == dict.fromkeys(refused, "42501")


@integration
@pytest.mark.anyio
async def test_r4_with_the_hold_closed_the_previous_statements_run_as_at_0019() -> None:
    async with owner_rolled_back() as connection:
        a = await planted(connection)
        await open_hold(connection, a)
        await connection.execute(CLOSE_HOLD, {"business_id": a})
        await as_purge(connection, a)
        closed = await previous_statements(connection, a)
        await connection.exec_driver_sql("RESET ROLE")
        b = await planted(connection)  # no switch row at all
        await as_purge(connection, b)
        no_row = await previous_statements(connection, b)

    for outcomes in (closed, no_row):
        assert outcomes["extractions"] == 1 and outcomes["handoffs"] == 2, outcomes
        assert all(isinstance(value, int) for value in outcomes.values()), outcomes


@integration
@pytest.mark.anyio
async def test_the_new_code_reports_the_database_hold_and_sends_nothing() -> None:
    async with owner_rolled_back() as connection:
        a, b = await planted(connection), await planted(connection)
        await open_hold(connection, a)
        await connection.execute(
            text(
                "UPDATE business_switches SET m11_hold_since = now() - interval '3 days 2 hours'"
                " WHERE business_id = :b"
            ),
            {"b": a},
        )
        a_before = await owners_rows(connection, a)
        results = await retention_purge.purge_businesses(
            purge_role_savepoints(connection),
            (retention_purge.PurgeTarget(a), retention_purge.PurgeTarget(b, held=True)),
            dry_run=False,
            timeouts=False,
        )
        a_after = await owners_rows(connection, a)

    assert [(r.business_id, r.outcome, r.hold) for r in results] == [
        (a, retention_purge.Outcome.HELD, retention_purge.Hold(database_days=3, file=False)),
        (b, retention_purge.Outcome.HELD, retention_purge.Hold(database_days=None, file=True)),
    ]
    assert a_after == a_before


@integration
@pytest.mark.anyio
async def test_the_new_code_fails_closed_on_a_database_without_the_hold_columns() -> None:
    module = migration_0020()
    async with owner_rolled_back() as connection:
        a = await planted(connection)
        for statement in module.DOWNGRADE:  # the database as at 0019
            await connection.execute(text(statement))
        before = await owners_rows(connection, a)
        [result] = await retention_purge.purge_businesses(
            purge_role_savepoints(connection),
            (retention_purge.PurgeTarget(a),),
            dry_run=False,
            timeouts=False,
        )
        after = await owners_rows(connection, a)

    assert (result.outcome, result.counts) == (retention_purge.Outcome.FAILED, None)
    assert result.failure is not None and result.failure.endswith(
        ("(SQLSTATE 42703)", "(SQLSTATE 42501)")
    )
    assert after == before  # never purged


@integration
@pytest.mark.anyio
async def test_the_checks_tie_the_state_and_its_time() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        insert = text(
            "INSERT INTO business_switches (business_id, m11_hold, m11_hold_since)"
            " VALUES (:b, :state, CASE WHEN :since THEN now() END)"
        )
        refused = {
            name: await refused_sqlstate(connection, insert, {"b": a, **values})
            for name, values in {
                "open without a time": {"state": "open", "since": False},
                "closed with a time": {"state": "closed", "since": True},
                "another state": {"state": "paused", "since": False},
            }.items()
        }
        await connection.execute(
            text("INSERT INTO business_switches (business_id) VALUES (:b)"), {"b": a}
        )
        default = (
            await connection.execute(
                text(
                    "SELECT m11_hold, m11_hold_since FROM business_switches WHERE business_id = :b"
                ),
                {"b": a},
            )
        ).one()

    assert refused == dict.fromkeys(refused, "23514")
    assert tuple(default) == ("closed", None)


async def schema_0020(connection: AsyncConnection) -> dict[str, list[tuple[object, ...]]]:
    triggers = await connection.execute(
        text(
            "SELECT tgrelid::regclass::text, tgname::text, tgenabled::text, tgtype,"
            " tgoldtable::text FROM pg_catalog.pg_trigger WHERE starts_with(tgname, 'm11_hold_')"
            " ORDER BY 1, 2"
        )
    )
    function = await connection.execute(
        text(
            "SELECT proname::text, prosecdef, proconfig::text[] FROM pg_catalog.pg_proc"
            " WHERE starts_with(proname, 'm11_hold_') ORDER BY 1"
        )
    )
    return {
        **await catalog_rows(connection, ("business_switches", "owner_audit")),
        **await purge_catalog(connection),
        "triggers": [tuple(row) for row in triggers],
        "function": [tuple(row) for row in function],
    }


AUDIT_AS_OWNER: Final = text(
    "INSERT INTO owner_audit (business_id, actor, command, outcome) VALUES (:b, 'local', :c, 'ok')"
)


@integration
@pytest.mark.anyio
async def test_migration_0020_downgrades_and_upgrades_to_the_same_catalog() -> None:
    module = migration_0020()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await connection.execute(AUDIT_AS_OWNER, {"b": a, "c": "m11-hold-open"})
        before = await schema_0020(connection)
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))
        between = await schema_0020(connection)
        left = await connection.scalar(
            text("SELECT count(*) FROM owner_audit WHERE business_id = :b"), {"b": a}
        )
        refused = await refused_sqlstate(
            connection, AUDIT_AS_OWNER, {"b": a, "c": "m11-hold-close"}
        )
        switch_command = await sqlstate_of(
            connection,
            AUDIT_AS_OWNER.bindparams(b=a, c="paid-calls-enable"),
        )
        audit_trigger = await connection.scalar(
            text("SELECT tgenabled FROM pg_trigger WHERE tgname = 'owner_audit_append_only'")
        )
        for statement in module.UPGRADE:
            await connection.execute(text(statement))
        after = await schema_0020(connection)

    assert len(before["triggers"]) == 3 * len(module.GUARDED_TABLES)  # positive control: at head
    assert {row[2] for row in before["triggers"]} == {"A"}
    assert {row[1:] for row in before["triggers"]} == {
        (module.TRIGGER, "A", 26, None),
        (module.DELETED_TRIGGER, "A", 8, "gone"),
        (module.UPDATED_TRIGGER, "A", 16, "gone"),
    }
    assert before["function"] == [
        (module.ROW_FUNCTION, False, ["search_path=pg_catalog, public"]),
        (module.FUNCTION, False, ["search_path=pg_catalog, public"]),
    ]
    assert between["triggers"] == [] and between["function"] == []
    assert not [row for row in between["columns"] if str(row[1]).startswith("m11_hold")]
    assert not [
        row for row in between["columns"] if row[0] == "business_switches" and row[1] == "m11_hold"
    ]
    assert ("business_switches", "m11_hold", "SELECT") not in set(between["columns"])
    assert left == 0  # the hold commands' rows deleted with 0016's CHECK restored
    assert refused == "23514" and switch_command is None  # 0016's list: a switch yes, a hold no
    assert audit_trigger == b"A"  # re-enabled ALWAYS
    assert after == before


@integration
@pytest.mark.anyio
@pytest.mark.parametrize("name", REFUSED_BY_PRIVILEGE)
@pytest.mark.parametrize("after_checks", [True, False])
async def test_an_update_joined_to_a_switch_is_refused_by_privilege_alone(
    name: str, after_checks: bool
) -> None:
    async with owner_rolled_back() as connection:
        held, unheld = await two_planted(connection)
        held_before = await owners_rows(connection, held)
        state, held_after, _ = await attack(
            connection, name, held=held, unheld=unheld, after_checks=after_checks
        )

    assert state == "42501"
    assert held_after == held_before
