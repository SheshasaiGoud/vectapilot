"""Migration 0016: `business_switches` and the owner's switch commands in `owner_audit` (M10 PR 10;
ADR 0021 D17 (a)).

Without a database: its statements, that its lists are the code's and 0015's, and that the app
role is granted SELECT and nothing else. With `RUN_INTEGRATION=1` (`make up`, migrations at head):
the downgrade and upgrade round-trip to the same catalog with a switch row and a switch command's
audit row present; the app role reads only its own business's row and writes none; the owner
writes under the business's setting; the audit CHECK takes the four commands and 0015's again
after a downgrade.
"""

from pathlib import Path
from typing import Final, get_args

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from tests.conftest import integration
from tests.test_migrations import (
    MIGRATION_0020,
    VERSIONS,
    RecordingOp,
    as_app,
    catalog_rows,
    load_migration,
    new_business,
    new_business_as_owner,
    owner_rolled_back,
    privileged_roles_of,
    refused_sqlstate,
)
from vectapilot_api.db import APP_ROLE, PURGE_ROLE
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.guards.switches import SwitchName, SwitchValue
from vectapilot_api.owner.audit import AuditCommand

MIGRATION_0016: Final = VERSIONS / "0016_business_switches.py"
TABLE: Final = ("business_switches",)
SWITCH_AS_OWNER: Final = text(
    "INSERT INTO business_switches (business_id, paid_calls, tool_writes)"
    " VALUES (:b, :paid, :writes)"
)
AUDIT_AS_OWNER: Final = text(
    "INSERT INTO owner_audit (business_id, actor, command, outcome) VALUES (:b, 'local', :c, 'ok')"
)


def test_migration_0016_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded = load_migration(MIGRATION_0016)
    recorder = RecordingOp()
    monkeypatch.setattr(loaded, "op", recorder)

    loaded.upgrade()
    loaded.downgrade()

    assert recorder.executed == [*loaded.UPGRADE, *loaded.DOWNGRADE]
    assert (loaded.revision, loaded.down_revision) == ("0016", "0015")
    assert SCHEMA_HISTORY[SCHEMA_HISTORY.index("0016") - 1] == "0015"  # in the image, in order
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*loaded.UPGRADE, *loaded.DOWNGRADE):  # no ":name" turns into a bind
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0016s_lists_are_the_codes_and_0015s() -> None:
    loaded = load_migration(MIGRATION_0016)
    earlier = load_migration(Path(VERSIONS / "0015_owner_audit.py"))

    assert get_args(SwitchName) == loaded.SWITCHES
    assert get_args(SwitchValue) == loaded.VALUES
    # Ledger N10: 0020 appends its two hold commands after 0016's (tests/test_migration_0020.py).
    assert get_args(AuditCommand)[: len(loaded.COMMANDS)] == loaded.COMMANDS
    assert loaded.COMMANDS_0015 == earlier.COMMANDS
    assert loaded.APP_ROLE == APP_ROLE
    restored = f"CHECK (command IN ({loaded._one_of(earlier.COMMANDS)}))"
    assert loaded.DOWNGRADE[-1].endswith(restored)
    assert loaded.UPGRADE[-1].endswith(f"CHECK (command IN ({loaded._one_of(loaded.COMMANDS)}))")


def test_migration_0016_grants_the_app_role_select_only_and_forces_rls() -> None:
    loaded = load_migration(MIGRATION_0016)

    grants = [s for s in loaded.UPGRADE if s.startswith(("GRANT", "REVOKE"))]
    assert grants == [
        "REVOKE ALL ON business_switches FROM PUBLIC",
        f"GRANT SELECT ON business_switches TO {APP_ROLE}",
    ]
    assert "ALTER TABLE business_switches FORCE ROW LEVEL SECURITY" in loaded.UPGRADE
    create = loaded.UPGRADE[0]
    assert "business_id text PRIMARY KEY REFERENCES businesses (business_id)" in create
    assert create.index("business_id") < create.index("paid_calls") < create.index("tool_writes")
    for word in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert not any(word in grant for grant in grants), word


@integration
@pytest.mark.anyio
async def test_migration_0016_downgrades_and_upgrades_to_the_same_schema() -> None:
    # M10 N10: 0020 adds two columns to this table and two commands to the CHECK, so it goes
    # down first and comes back last, as alembic would step through both.
    loaded, latest = load_migration(MIGRATION_0016), load_migration(MIGRATION_0020)
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await connection.execute(
            SWITCH_AS_OWNER, {"b": business, "paid": "disabled", "writes": "enabled"}
        )
        await connection.execute(AUDIT_AS_OWNER, {"b": business, "c": "paid-calls-disable"})
        before = await catalog_rows(connection, TABLE)
        audit_before = await catalog_rows(connection, ("owner_audit",))
        for statement in (*latest.DOWNGRADE, *loaded.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        gone = await connection.scalar(text("SELECT to_regclass('business_switches')"))
        left = await connection.scalar(
            text("SELECT count(*) FROM owner_audit WHERE business_id = :b"), {"b": business}
        )
        refused = await refused_sqlstate(
            connection, AUDIT_AS_OWNER, {"b": business, "c": "tool-writes-disable"}
        )
        trigger = await connection.scalar(
            text("SELECT tgenabled FROM pg_trigger WHERE tgname = 'owner_audit_append_only'")
        )
        for statement in (*loaded.UPGRADE, *latest.UPGRADE):
            await connection.execute(text(statement))
        after = await catalog_rows(connection, TABLE)
        audit_after = await catalog_rows(connection, ("owner_audit",))

    assert before["tables"] == [("business_switches", True, True)]  # RLS enabled and forced
    assert before["table_grants"] == [("business_switches", "SELECT")]
    assert gone is None and left == 0
    assert refused == "23514"  # 0015's CHECK again: a switch command is refused
    assert trigger == b"A"  # re-enabled ALWAYS, as 0015 left it ("char" arrives as bytes)
    assert after == before and audit_after == audit_before


@integration
@pytest.mark.anyio
async def test_the_app_role_reads_only_its_own_row_and_writes_none() -> None:
    read = text("SELECT business_id, paid_calls, tool_writes FROM business_switches")
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        b = await new_business(connection)
        for business, paid in ((a, "enabled"), (b, "disabled")):
            await connection.execute(SWITCH_AS_OWNER, {"b": business, "paid": paid, "writes": paid})
        granted = await privileged_roles_of(connection, TABLE)
        await as_app(connection, a)
        seen = [tuple(row) for row in (await connection.execute(read)).all()]
        refusals = {
            sql: await refused_sqlstate(connection, text(sql), {"b": a})
            for sql in (
                "UPDATE business_switches SET paid_calls = 'disabled' WHERE business_id = :b",
                "DELETE FROM business_switches WHERE business_id = :b",
                "INSERT INTO business_switches (business_id) VALUES (:b)",
            )
        }
        other = await new_business_as_owner(connection)
        hidden = await connection.scalar(
            text("SELECT count(*) FROM business_switches WHERE business_id = :b"), {"b": other}
        )

    # M10 N10: 0020 grants the purge role three columns (the hold), never a write.
    assert granted == {"business_switches": {APP_ROLE, PURGE_ROLE}}
    assert seen == [(a, "enabled", "enabled")]  # never b's row (its canary value: disabled)
    assert set(refusals.values()) == {"42501"}, refusals
    assert hidden == 0


@integration
@pytest.mark.anyio
async def test_the_checks_refuse_another_value_and_an_unregistered_business() -> None:
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        bad_value = await refused_sqlstate(
            connection, SWITCH_AS_OWNER, {"b": business, "paid": "off", "writes": "enabled"}
        )
        unregistered = await refused_sqlstate(
            connection,
            SWITCH_AS_OWNER,
            {"b": "mig-not-registered", "paid": "enabled", "writes": "enabled"},
        )
        await connection.execute(
            text("INSERT INTO business_switches (business_id) VALUES (:b)"), {"b": business}
        )
        defaults = (
            await connection.execute(
                text(
                    "SELECT paid_calls, tool_writes FROM business_switches WHERE business_id = :b"
                ),
                {"b": business},
            )
        ).one()
        for command in ("paid-calls-enable", "paid-calls-disable", "tool-writes-enable"):
            await connection.execute(AUDIT_AS_OWNER, {"b": business, "c": command})

    assert (bad_value, unregistered) == ("23514", "23503")
    assert tuple(defaults) == ("enabled", "enabled")
