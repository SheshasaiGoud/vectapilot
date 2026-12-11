"""M10 PR 5's red proof against real Postgres (integration; ADR 0021 decision 3, ananya B1): a
`local` process pointed at a database marked `staging` refuses before any write.

Isolated from the shared database: each test creates its own scratch database (the owner URL's
server, a random name), marks it as provisioning does, and drops it after (`WITH (FORCE)`), so
no other test, and no developer's `make up` database, ever sees a marker. Provisioning's own
write is tested on a throwaway role, never `vectapilot_app` (its password is the suite's).
"""

import io
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

import pytest
from sqlalchemy import make_url, pool, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.conftest import integration
from tests.tools.helpers import SANDBOX_DIR
from vectapilot_api import db_provision
from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import (
    DEPLOYMENT_MISMATCH,
    DeploymentMismatch,
    create_api_engine,
    create_command_engine,
    require_marked_for,
)
from vectapilot_api.db_provision import MARKED_FOR_ANOTHER, ProvisionError, provision_database
from vectapilot_api.tools.cli import ToolsCliSettings, main, run_reset

pytestmark = [integration, pytest.mark.anyio]


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


@dataclass(frozen=True)
class Scratch:
    name: str
    url: str


async def autocommit(url: str) -> AsyncEngine:
    return create_async_engine(url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")


@pytest.fixture
async def scratch() -> AsyncIterator[Scratch]:
    """An empty database of its own on the owner's server, unmarked; dropped afterwards."""
    name = f"vp_marker_{secrets.token_hex(4)}"
    url = make_url(owner_url()).set(database=name).render_as_string(hide_password=False)
    admin = await autocommit(owner_url())
    try:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        yield Scratch(name, url)
    finally:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.dispose()


async def mark(database: Scratch, environment: str) -> None:
    """What provisioning writes (`db_provision`), as the owner."""
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(
                f"ALTER DATABASE \"{database.name}\" SET vectapilot.deployment = '{environment}'"
            )
    finally:
        await engine.dispose()


async def public_tables(database: Scratch) -> int:
    """Read without any check: how many tables the scratch database holds."""
    engine = await autocommit(database.url)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname = 'public'")
            )
            return int(result.scalar_one())
    finally:
        await engine.dispose()


async def marker_of(database: Scratch) -> str | None:
    engine = await autocommit(database.url)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT current_setting('vectapilot.deployment', true)")
            )
            value: str | None = result.scalar_one()
            return value
    finally:
        await engine.dispose()


# ── The red proof ────────────────────────────────────────────────────────────────────────────


async def test_a_local_owner_command_refuses_a_staging_database_before_any_write(
    scratch: Scratch,
) -> None:
    await mark(scratch, "staging")
    err = io.StringIO()

    # The sandbox reset is allowed on staging (SANDBOX_RESET_ENVIRONMENTS), but this shell says
    # `local`: the real reset runs against the marked database and must stop at the marker. Its
    # first write would have failed with a missing table instead (an empty database), so the
    # refusal's own text proves that no statement of the reset ran.
    code = main(
        ["sandbox", "reset", "--business", "paws-and-co"],
        settings=lambda: ToolsCliSettings.model_validate(
            {"environment": "local", "tools_config_dir": SANDBOX_DIR}
        ),
        url=lambda: scratch.url,
        reset=run_reset,
        out=io.StringIO(),
        err=err,
    )

    assert code == 1
    assert err.getvalue() == f"sandbox reset refused: {DEPLOYMENT_MISMATCH}\n"
    assert await public_tables(scratch) == 0


@pytest.mark.parametrize("environment", ["local", "test", "ci", "production"])
async def test_every_other_environment_refuses_a_staging_database_on_connect(
    scratch: Scratch, environment: str
) -> None:
    await mark(scratch, "staging")
    for engine in (
        create_api_engine(scratch.url, environment=environment),  # type: ignore[arg-type]
        create_command_engine(scratch.url, environment=environment),  # type: ignore[arg-type]
    ):
        try:
            with pytest.raises(DeploymentMismatch):
                async with engine.connect() as connection:
                    await connection.execute(text("CREATE TABLE written (id int)"))
        finally:
            await engine.dispose()
    assert await public_tables(scratch) == 0


async def test_the_evalrun_entry_check_refuses_a_marked_database(scratch: Scratch) -> None:
    await mark(scratch, "staging")

    with pytest.raises(DeploymentMismatch):
        await require_marked_for((scratch.url,), "local", timeout_s=5.0)


async def test_staging_passes_its_own_marker_and_an_unmarked_database_stays_local(
    scratch: Scratch,
) -> None:
    unmarked = create_command_engine(scratch.url, environment="local")
    try:
        async with unmarked.connect() as connection:
            assert (await connection.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await unmarked.dispose()
    with pytest.raises(DeploymentMismatch):
        await require_marked_for((scratch.url,), "staging", timeout_s=5.0)

    await mark(scratch, "staging")

    await require_marked_for((scratch.url,), "staging", timeout_s=5.0)
    with pytest.raises(DeploymentMismatch):
        await require_marked_for((scratch.url,), "local", timeout_s=5.0)


# ── Provisioning writes the marker, as the owner, in one transaction ─────────────────────────


@pytest.fixture
async def throwaway_role() -> AsyncIterator[str]:
    """A role provisioning may set a password on: never `vectapilot_app` (the suite's)."""
    role = f"vp_marker_role_{secrets.token_hex(4)}"
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        yield role
    finally:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        await engine.dispose()


async def test_a_staging_provision_marks_the_database_and_a_local_one_is_refused_after(
    scratch: Scratch, throwaway_role: str
) -> None:
    engine = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        await provision_database(engine, throwaway_role, secrets.token_hex(8), "staging")
        assert await marker_of(scratch) == "staging"  # a new session reads it

        await provision_database(engine, throwaway_role, secrets.token_hex(8), "staging")  # again
        with pytest.raises(ProvisionError) as refused:
            await provision_database(engine, throwaway_role, secrets.token_hex(8), "local")
        assert str(refused.value) == MARKED_FOR_ANOTHER
        with pytest.raises(ProvisionError):
            await provision_database(engine, throwaway_role, secrets.token_hex(8), "production")
    finally:
        await engine.dispose()
    assert await marker_of(scratch) == "staging"


async def test_a_local_provision_never_marks(scratch: Scratch, throwaway_role: str) -> None:
    engine = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        await provision_database(engine, throwaway_role, secrets.token_hex(8), "local")
    finally:
        await engine.dispose()

    assert await marker_of(scratch) is None


# ── zara's PR 5 review, S1: can an owner that is no superuser write the marker? ─────────────
#
# Locally and in CI the owner is the bootstrap superuser, so the tests above never meet a
# privilege check. On a managed Postgres (DigitalOcean, D10) the database's owner is an ordinary
# role. Postgres 15+ may require `GRANT SET ON PARAMETER vectapilot.deployment` before such a
# role can `ALTER DATABASE ... SET` an unknown placeholder. These two tests answer it on the
# local server; the mechanism is not changed here (a decision for shesha, plan Q1).

GRANT_SET_NEEDED: Final = (
    "SQLSTATE 42501 as a NOSUPERUSER NOCREATEROLE owner: Postgres requires GRANT SET ON PARAMETER"
    " vectapilot.deployment for this mechanism (or the COMMENT ON DATABASE fallback): a decision"
    " for shesha (M10 plan, PR 5, Q1)"
)


@dataclass(frozen=True)
class PlainOwner:
    role: str
    password: str
    database: Scratch


@pytest.fixture
async def plain_owner() -> AsyncIterator[PlainOwner]:
    """A NOSUPERUSER NOCREATEROLE login role that owns a scratch database of its own."""
    role = f"vp_marker_owner_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    name = f"vp_marker_{secrets.token_hex(4)}"
    admin = await autocommit(owner_url())
    try:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(
                f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB'
                f" PASSWORD '{password}'"
            )
            await connection.exec_driver_sql(f'CREATE DATABASE "{name}" OWNER "{role}"')
        url = (
            make_url(owner_url())
            .set(database=name, username=role, password=password)
            .render_as_string(hide_password=False)
        )
        yield PlainOwner(role, password, Scratch(name, url))
    finally:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            await connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        await admin.dispose()


async def test_s1_a_nosuperuser_owner_can_set_the_marker_or_needs_grant_set_on_parameter(
    plain_owner: PlainOwner,
) -> None:
    """The marker step alone, the exact statement provisioning builds (`_MARK_DATABASE`)."""
    engine = create_async_engine(plain_owner.database.url, poolclass=pool.NullPool)
    try:
        async with engine.begin() as connection:
            built = await connection.execute(
                db_provision._MARK_DATABASE, {"environment": "staging"}
            )
            try:
                await connection.exec_driver_sql(built.scalar_one())
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) == "42501":
                    pytest.fail(GRANT_SET_NEEDED)
                raise
    finally:
        await engine.dispose()

    assert await marker_of(plain_owner.database) == "staging"


async def test_s1_provision_database_as_a_nosuperuser_owner_marks_staging(
    plain_owner: PlainOwner,
) -> None:
    """The whole of `provision_database` for staging as that owner. Its role step targets the
    owner itself (a role may set its own password): an owner without CREATEROLE could not set
    `vectapilot_app`'s. If this fails but the test above passes, the role step is the cause."""
    engine = create_async_engine(plain_owner.database.url, poolclass=pool.NullPool)
    try:
        await provision_database(engine, plain_owner.role, plain_owner.password, "staging")
    finally:
        await engine.dispose()

    assert await marker_of(plain_owner.database) == "staging"
