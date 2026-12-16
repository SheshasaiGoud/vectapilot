"""The canary entry for `owner_audit` (M10 PR 8, migration 0015). Integration only.

`owner_audit` is a business table with no grant to the app role at all, so the suite's app-role
reads (`catalog.business_tables`) leave it out (`catalog.OWNER_ONLY_TABLES`) and this file is its
entry instead. The catalog checks in `test_leakage.py` (RLS enabled and forced, exactly the
business policy, `business_id`-first keys, foreign keys) still cover it through
`all_business_tables`. Here:

- it is found, with RLS forced and its primary key `(business_id, id)`;
- the app role holds no privilege on it, and a read as the app role is refused (42501);
- the owner-only set is exactly the business tables the app role cannot read, so a table that
  loses its app grant, or a new one created without one, fails here instead of vanishing from the
  leak reads;
- isolation under a deployed owner (NOSUPERUSER, NOBYPASSRLS, CREATEROLE: a scratch role in a
  rolled-back transaction): set to A, it reads only A's rows and cannot write B's; the red proof
  drops FORCE and the same read returns B's canary.

As the rest of the suite: the owner (VECTAPILOT_MIGRATION_DATABASE_URL) is the bootstrap superuser
locally and in CI, which RLS skips; it plants rows and changes things only inside transactions it
rolls back.
"""

import secrets
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.catalog import (
    OWNER_ONLY_TABLES,
    all_business_tables,
    load_key_indexes,
    load_relations,
)
from tests.canary.checks import new_canary
from tests.conftest import integration
from tests.owner.audit_db import become_scratch_owner, set_business
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import APP_ROLE

pytestmark = [integration, pytest.mark.anyio]

PRIVILEGES: Final = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
PLANT: Final = text(
    "INSERT INTO owner_audit (business_id, actor, command, outcome)"
    " VALUES (:b, :actor, 'staff-add', 'ok')"
)
READ: Final = text(
    "SELECT business_id, actor FROM owner_audit WHERE business_id IN (:a, :b) ORDER BY business_id"
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        str(MigrationSettings().migration_database_url.get_secret_value()), poolclass=NullPool
    )
    yield engine
    await engine.dispose()


async def test_the_catalog_finds_owner_audit_with_forced_rls_and_a_business_first_key(
    owner: AsyncEngine,
) -> None:
    async with owner.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}
        keys = [k for k in await load_key_indexes(connection) if k.table == "owner_audit"]

    audit = relations["owner_audit"]
    assert (audit.kind, audit.rls_enabled, audit.rls_forced) == ("r", True, True)
    assert [(k.primary, k.columns) for k in keys] == [(True, ("business_id", "id"))]


async def test_the_app_role_holds_no_privilege_and_its_read_is_refused(
    owner: AsyncEngine,
) -> None:
    async with owner.connect() as connection:
        held = {
            privilege: await connection.scalar(
                text("SELECT has_table_privilege(:role, 'owner_audit', :p)"),
                {"role": APP_ROLE, "p": privilege},
            )
            for privilege in PRIVILEGES
        }
    assert held == dict.fromkeys(PRIVILEGES, False)

    app = create_async_engine(str(Settings().database_url.get_secret_value()), poolclass=NullPool)
    try:
        with pytest.raises(DBAPIError) as refused:
            async with app.connect() as connection:
                await connection.execute(text("SELECT count(*) FROM owner_audit"))
    finally:
        await app.dispose()
    assert getattr(refused.value.orig, "sqlstate", None) == "42501"


async def test_the_owner_only_set_is_exactly_the_tables_the_app_role_cannot_read(
    owner: AsyncEngine,
) -> None:
    async with owner.connect() as connection:
        unreadable = {
            table
            for table in await all_business_tables(connection)
            if not await connection.scalar(
                text("SELECT has_table_privilege(:role, CAST(:t AS regclass), 'SELECT')"),
                {"role": APP_ROLE, "t": table},
            )
        }
    assert unreadable == OWNER_ONLY_TABLES


async def plant_two(connection: AsyncConnection) -> tuple[tuple[str, str], tuple[str, str]]:
    """Two businesses' rows, each actor a canary, planted as the bootstrap owner (RLS skipped)."""
    # A canary without its prefix is 16 lowercase letters: a valid actor label.
    a = (f"canary-a-{secrets.token_hex(4)}", new_canary().removeprefix("canary-"))
    b = (f"canary-b-{secrets.token_hex(4)}", new_canary().removeprefix("canary-"))
    for business, actor in (a, b):
        await connection.execute(PLANT, {"b": business, "actor": actor})
    return a, b


async def read_as_scratch_owner(
    connection: AsyncConnection, a: str, b: str
) -> list[tuple[str, str]]:
    await become_scratch_owner(connection, ["owner_audit"])
    await set_business(connection, a)
    return [tuple(row) for row in (await connection.execute(READ, {"a": a, "b": b})).all()]


async def test_a_deployed_owner_set_to_a_reads_and_writes_only_a(owner: AsyncEngine) -> None:
    async with owner.connect() as connection:
        try:
            await connection.begin()
            (a, a_actor), (b, b_actor) = await plant_two(connection)
            seen = await read_as_scratch_owner(connection, a, b)
            with pytest.raises(DBAPIError) as refused:
                async with connection.begin_nested():
                    await connection.execute(PLANT, {"b": b, "actor": "test-suite"})
            # And the trigger binds the deployed owner too (it owns the table here).
            with pytest.raises(DBAPIError) as fenced:
                async with connection.begin_nested():
                    await connection.execute(
                        text("DELETE FROM owner_audit WHERE business_id = :b"), {"b": a}
                    )
        finally:
            await connection.rollback()

    assert seen == [(a, a_actor)]  # the positive control: A's row is there
    assert b_actor not in repr(seen)
    assert getattr(refused.value.orig, "sqlstate", None) == "42501"  # WITH CHECK
    assert getattr(fenced.value.orig, "sqlstate", None) == "P0001"


async def test_red_proof_without_force_the_deployed_owner_reads_b(owner: AsyncEngine) -> None:
    async with owner.connect() as connection:
        try:
            await connection.begin()
            (a, a_actor), (b, b_actor) = await plant_two(connection)
            await connection.exec_driver_sql("ALTER TABLE owner_audit NO FORCE ROW LEVEL SECURITY")
            seen = await read_as_scratch_owner(connection, a, b)
        finally:
            await connection.rollback()

    assert seen == [(a, a_actor), (b, b_actor)]  # the owner skips RLS once it is not forced
