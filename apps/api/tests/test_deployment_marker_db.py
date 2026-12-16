"""M10 PR 5's red proof against real Postgres (integration; ADR 0021 decision 3, ananya B1): a
`local` process pointed at a database marked `staging` refuses before any write. Since 2026-12-11
(shesha) the marker is the database comment `vectapilot.deployment=<environment>`.

Isolated from the shared database: each test creates its own scratch database (the owner URL's
server, a random name), marks it as provisioning does, and drops it after (`WITH (FORCE)`), so
no other test, and no developer's `make up` database, ever sees a marker. Provisioning's own
write is tested on a throwaway role, never `vectapilot_app` (its password is the suite's).
"""

import asyncio
import io
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

import pytest
from sqlalchemy import make_url, pool, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import vectapilot_api.db
from tests.conftest import integration
from tests.tools.helpers import SANDBOX_DIR
from vectapilot_api import db_provision
from vectapilot_api.config import AppRoleLimits, MigrationSettings
from vectapilot_api.db import (
    DEPLOYMENT_MISMATCH,
    FOREIGN_COMMENT,
    READ_DEPLOYMENT,
    DeploymentMismatch,
    ForeignComment,
    create_api_engine,
    create_command_engine,
    parse_marker,
    require_marked_for,
)
from vectapilot_api.db_provision import MARKED_FOR_ANOTHER, ProvisionError, provision_database
from vectapilot_api.tools.cli import ToolsCliSettings, main, run_reset

pytestmark = [integration, pytest.mark.anyio]

LIMITS: Final = AppRoleLimits(
    statement_timeout_ms=10_000, idle_in_transaction_timeout_ms=30_000, connection_limit=10
)
"""M10 PR 6: a deployed provision also sets the role's limits (D16 (a)), and needs them."""


@pytest.fixture(autouse=True)
def plain_local_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the marker. The local and CI Postgres has no TLS, so a `staging` or
    `production` engine pointed at it would stop at the transport check first (M10 PR 6,
    `db.require_tls`) and never reach the marker. Set aside for this module only; the transport
    rule has its own tests (tests/test_transport.py, tests/test_hardening_db.py)."""
    monkeypatch.setattr(vectapilot_api.db, "require_tls", lambda url, environment: None)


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


async def comment_on(database: Scratch, comment: str | None) -> None:
    """Set the scratch database's comment as the owner (None removes it)."""
    value = "NULL" if comment is None else f"'{comment}'"
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f'COMMENT ON DATABASE "{database.name}" IS {value}')
    finally:
        await engine.dispose()


async def mark(database: Scratch, environment: str) -> None:
    """What provisioning writes (`db_provision`), written out here."""
    await comment_on(database, f"vectapilot.deployment={environment}")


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


async def comment_of(url: str) -> str | None:
    """The database's comment as the role in `url` reads it (the readers' own query)."""
    engine = await autocommit(url)
    try:
        async with engine.connect() as connection:
            value: str | None = (await connection.execute(text(READ_DEPLOYMENT))).scalar_one()
            return value
    finally:
        await engine.dispose()


async def marker_of(database: Scratch) -> str | None:
    return parse_marker(await comment_of(database.url))


# ── The red proof ────────────────────────────────────────────────────────────────────────────


async def test_a_local_owner_command_refuses_a_staging_database_before_any_write(
    scratch: Scratch,
) -> None:
    await mark(scratch, "staging")
    err = io.StringIO()

    # The sandbox reset is allowed on staging (SANDBOX_RESET_ENVIRONMENTS), but this shell says
    # `local`: the real reset runs against the marked database and must stop at the marker. Its
    # first write would have failed with a missing table instead (an empty database), so the
    # refusal's own text proves that no statement of the reset ran. The CLI is synchronous (its
    # `run_reset` calls `asyncio.run`), so it runs in a worker thread, off this test's loop.
    code = await asyncio.to_thread(
        main,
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
        await provision_database(
            engine, throwaway_role, secrets.token_hex(16), "staging", limits=LIMITS
        )
        assert await marker_of(scratch) == "staging"  # a new session reads it

        await provision_database(
            engine, throwaway_role, secrets.token_hex(16), "staging", limits=LIMITS
        )  # again
        with pytest.raises(ProvisionError) as refused:
            await provision_database(engine, throwaway_role, secrets.token_hex(16), "local")
        assert str(refused.value) == MARKED_FOR_ANOTHER
        with pytest.raises(ProvisionError):
            await provision_database(
                engine, throwaway_role, secrets.token_hex(16), "production", limits=LIMITS
            )
    finally:
        await engine.dispose()
    assert await marker_of(scratch) == "staging"


async def test_a_local_provision_never_marks(scratch: Scratch, throwaway_role: str) -> None:
    engine = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        await provision_database(engine, throwaway_role, secrets.token_hex(16), "local")
    finally:
        await engine.dispose()

    assert await marker_of(scratch) is None


# ── A comment that is not ours: refused everywhere, never overwritten ────────────────────────

FOREIGN_TEXT: Final = "zq7 a note about this database, not a marker"


async def test_a_foreign_comment_is_refused_on_connect_in_every_environment(
    scratch: Scratch,
) -> None:
    await comment_on(scratch, FOREIGN_TEXT)
    for environment in ("local", "test", "ci", "staging", "production"):
        engine = create_command_engine(scratch.url, environment=environment)
        try:
            with pytest.raises(ForeignComment) as refused:
                async with engine.connect():
                    pass
            assert str(refused.value) == FOREIGN_COMMENT
            assert "zq7" not in str(refused.value)  # R7: never the comment
        finally:
            await engine.dispose()


async def test_provisioning_never_overwrites_a_foreign_comment(
    scratch: Scratch, throwaway_role: str
) -> None:
    await comment_on(scratch, FOREIGN_TEXT)
    engine = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        with pytest.raises(ProvisionError) as refused:
            await provision_database(
                engine, throwaway_role, secrets.token_hex(16), "staging", limits=LIMITS
            )
    finally:
        await engine.dispose()

    assert str(refused.value) == FOREIGN_COMMENT
    assert await comment_of(scratch.url) == FOREIGN_TEXT  # untouched


# ── S1 (zara's PR 5 review): an owner that is no superuser writes and reads the marker ───────
#
# On a managed Postgres (DigitalOcean, D10) the database's owner is an ordinary role. The first
# marker, a database-level custom parameter, failed there with SQLSTATE 42501 ("permission denied
# to set parameter", proved by this test's first version on 2026-12-11), so the marker became the
# database comment, which needs ownership only. These tests prove it as a NOSUPERUSER
# NOCREATEROLE owner, and that the app role reads it.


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


def app_url_for(database: Scratch) -> str:
    """The suite's app role (`vectapilot_app`, from Settings) on the scratch database."""
    from vectapilot_api.config import Settings

    app = make_url(str(Settings().database_url.get_secret_value()))
    return app.set(database=database.name).render_as_string(hide_password=False)


async def test_s1_a_nosuperuser_owner_writes_the_marker_and_the_app_role_reads_it(
    plain_owner: PlainOwner,
) -> None:
    """The marker step alone: the exact statement provisioning builds (`_MARK_DATABASE`)."""
    engine = create_async_engine(plain_owner.database.url, poolclass=pool.NullPool)
    try:
        async with engine.begin() as connection:
            built = await connection.execute(
                db_provision._MARK_DATABASE, {"comment": "vectapilot.deployment=staging"}
            )
            await connection.exec_driver_sql(built.scalar_one())
    finally:
        await engine.dispose()

    assert await comment_of(plain_owner.database.url) == "vectapilot.deployment=staging"
    assert await comment_of(app_url_for(plain_owner.database)) == "vectapilot.deployment=staging"
    # The app role's own engine passes the check for staging and refuses it for local.
    await require_marked_for((app_url_for(plain_owner.database),), "staging", timeout_s=5.0)
    with pytest.raises(DeploymentMismatch):
        await require_marked_for((app_url_for(plain_owner.database),), "local", timeout_s=5.0)


ROLE_STEP_NEEDS_CREATEROLE: Final = (
    "provisioning's password step (ALTER ROLE ... WITH LOGIN PASSWORD) is refused with SQLSTATE"
    " 42501 for a NOSUPERUSER NOCREATEROLE owner: the owner needs CREATEROLE, with ADMIN on"
    " vectapilot_app (Postgres 16+)"
)


async def test_s1_finding_a_nocreaterole_owner_cannot_run_provisionings_password_step(
    plain_owner: PlainOwner,
) -> None:
    """A finding, reported rather than hidden (2026-12-11, Postgres 18.6): with neither
    SUPERUSER nor CREATEROLE, `ALTER ROLE ... WITH LOGIN PASSWORD` fails with 42501, even on the
    owner itself, so the whole provisioning transaction rolls back and nothing is marked. The
    marker itself is fine (the test above); the role step decides which owner provisioning
    needs. If Postgres ever allows it, this test turns red and the finding is re-read."""
    engine = create_async_engine(plain_owner.database.url, poolclass=pool.NullPool)
    try:
        with pytest.raises(ProvisionError) as refused:
            await provision_database(
                engine, plain_owner.role, plain_owner.password, "staging", limits=LIMITS
            )
    finally:
        await engine.dispose()

    assert "SQLSTATE 42501" in str(refused.value), ROLE_STEP_NEEDS_CREATEROLE
    assert await marker_of(plain_owner.database) is None  # rolled back whole


@pytest.fixture
async def createrole_owner() -> AsyncIterator[PlainOwner]:
    """A NOSUPERUSER CREATEROLE login role that owns a scratch database: a managed Postgres's
    usual admin user (on DigitalOcean `doadmin` has CREATEROLE but no SUPERUSER; [to verify])."""
    role = f"vp_marker_cr_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    name = f"vp_marker_{secrets.token_hex(4)}"
    admin = await autocommit(owner_url())
    try:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(
                f'CREATE ROLE "{role}" LOGIN NOSUPERUSER CREATEROLE NOCREATEDB'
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
            # Roles this owner created (it administers them) go before the owner itself.
            app_role = f"vp_marker_app_{role[-8:]}"  # the test's own name, never input
            await connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{app_role}"')
            await connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        await admin.dispose()


async def test_s1_a_createrole_owner_provisions_its_own_app_role_and_marks_staging(
    createrole_owner: PlainOwner,
) -> None:
    """The whole of `provision_database` for staging, as on a managed Postgres: the owner
    created the app role (migration 0002 runs as the owner), so it administers it."""
    app_role = f"vp_marker_app_{createrole_owner.role[-8:]}"
    engine = create_async_engine(createrole_owner.database.url, poolclass=pool.NullPool)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(f'CREATE ROLE "{app_role}" NOLOGIN')
        await provision_database(engine, app_role, secrets.token_hex(16), "staging", limits=LIMITS)
    finally:
        await engine.dispose()

    assert await marker_of(createrole_owner.database) == "staging"
    # M10 PR 6 (D16 (a)): such an owner also sets the role's limits, in the same transaction.
    admin = await autocommit(owner_url())
    try:
        async with admin.connect() as connection:
            limit = await connection.scalar(
                text("SELECT rolconnlimit FROM pg_catalog.pg_roles WHERE rolname = :r"),
                {"r": app_role},
            )
            settings = await connection.scalar(
                text(
                    "SELECT s.setconfig FROM pg_catalog.pg_db_role_setting s"
                    " JOIN pg_catalog.pg_roles r ON r.oid = s.setrole"
                    " JOIN pg_catalog.pg_database d ON d.oid = s.setdatabase"
                    " WHERE r.rolname = :r AND d.datname = :d"
                ),
                {"r": app_role, "d": createrole_owner.database.name},
            )
    finally:
        await admin.dispose()
    assert limit == 10
    assert sorted(settings) == [
        "idle_in_transaction_session_timeout=30000",
        "statement_timeout=10000",
    ]
