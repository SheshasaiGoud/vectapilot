"""Migration 0014: SELECT on `alembic_version` for the app role (M10 PR 7; D9 (a), R4).

Without a database: its statements, one grant and nothing else. With `RUN_INTEGRATION=1`
(migrations at head): the grant is exactly SELECT, its downgrade and upgrade round-trip, and the
app role still cannot change the revision.
"""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.conftest import integration
from tests.test_migrations import (
    RecordingOp,
    load_migration,
    owner_rolled_back,
    refused_sqlstate,
)
from vectapilot_api.db import APP_ROLE

MIGRATION_0014 = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "0014_app_reads_schema_revision.py"
)
INSUFFICIENT_PRIVILEGE = "42501"


def test_migration_0014_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_migration(MIGRATION_0014)
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0014", "0013")
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0014_grants_select_on_the_version_table_only() -> None:
    module = load_migration(MIGRATION_0014)

    assert module.APP_ROLE == APP_ROLE
    assert module.VERSION_TABLE == "alembic_version"
    # Written out in the migration (S608); built from its names here, word by word.
    grant = ["GRANT", "SELECT", "ON", module.VERSION_TABLE, "TO", APP_ROLE]
    revoke = ["REVOKE", "SELECT", "ON", module.VERSION_TABLE, "FROM", APP_ROLE]
    assert [statement.split() for statement in module.UPGRADE] == [grant]
    assert [statement.split() for statement in module.DOWNGRADE] == [revoke]


APP_PRIVILEGES = text(
    "SELECT privilege_type::text FROM information_schema.role_table_grants"
    " WHERE grantee = :role AND table_name = 'alembic_version' ORDER BY 1"
)


async def app_privileges(connection: AsyncConnection) -> list[str]:
    return list((await connection.execute(APP_PRIVILEGES, {"role": APP_ROLE})).scalars())


@integration
@pytest.mark.anyio
async def test_migration_0014_downgrades_and_upgrades_to_the_same_grant() -> None:
    module = load_migration(MIGRATION_0014)
    async with owner_rolled_back() as connection:
        assert await app_privileges(connection) == ["SELECT"]
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))
        assert await app_privileges(connection) == []
        for statement in module.UPGRADE:
            await connection.execute(text(statement))
        assert await app_privileges(connection) == ["SELECT"]


@integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE alembic_version SET version_num = version_num",
        "DELETE FROM alembic_version",
        "INSERT INTO alembic_version (version_num) VALUES ('9999')",
        "TRUNCATE alembic_version",
    ],
)
async def test_the_app_role_still_cannot_change_the_revision(statement: str) -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        assert await refused_sqlstate(connection, text(statement), {}) == INSUFFICIENT_PRIVILEGE
