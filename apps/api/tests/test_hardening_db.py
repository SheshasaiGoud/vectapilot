"""M10 PR 6 against real Postgres (integration; shesha's `RUN_INTEGRATION=1` run before push).

- **B1, the SCRAM verifier:** a verifier Postgres itself produced for a known password is
  reproduced byte for byte from its salt and iteration count (the known answer); provisioning
  sends no statement or bound value that holds the password, Postgres stores exactly the
  verifier sent, and the role logs in with the password.
- **D16 (a), the role's limits:** a staging provision sets `statement_timeout`,
  `idle_in_transaction_session_timeout` (in that database only) and `CONNECTION LIMIT`; an
  over-limit statement then gets SQLSTATE 57014. A local provision sets none, and the suite's own
  `vectapilot_app` (local, test and ci) carries no `statement_timeout`.
- **S4, the role check:** a role without the two bounds is refused where they are required (a
  deployed API) and passes once a staging provision has set them.
- **S14 under a full pool:** with every pooled connection taken, a session route answers the
  typed 503 within `session_lookup_timeout_seconds`.

Isolated as PR 5's marker tests are (`test_deployment_marker_db.py`): scratch databases on the
owner's server and throwaway roles, dropped after; `vectapilot_app`'s password and settings are
never changed. Reading `pg_authid` needs a superuser owner (the local stack's and CI's are).
"""

import secrets
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, make_url, pool, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from tests.auth.fakes import TOKEN
from tests.auth.probes import CUSTOMER_PROBE, probe_app
from tests.conftest import integration
from tests.test_deployment_marker_db import Scratch, autocommit, marker_of, owner_url
from vectapilot_api.auth.dependencies import SESSION_STORE_UNAVAILABLE
from vectapilot_api.config import AppRoleLimits, Settings
from vectapilot_api.db import APP_ROLE, ROLE_TIMEOUTS_MISSING, Database, UnsafeDatabaseRole
from vectapilot_api.db_provision import provision_database, set_login_password
from vectapilot_api.scram import parse_verifier, scram_sha256_verifier

pytestmark = [integration, pytest.mark.anyio]

SHORT: Final = AppRoleLimits(
    statement_timeout_ms=200, idle_in_transaction_timeout_ms=1_000, connection_limit=3
)
"""Short on purpose, so the over-limit statement takes a second, not ten (D16's 10 s and 30 s
are the deployed defaults, `MigrationSettings`)."""
QUERY_CANCELED: Final = "57014"


@pytest.fixture
async def scratch() -> AsyncIterator[Scratch]:
    """An empty, unmarked database of its own on the owner's server; dropped afterwards (as PR 5's
    fixture in `test_deployment_marker_db.py`)."""
    name = f"vp_hardening_{secrets.token_hex(4)}"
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


@pytest.fixture
async def login_role() -> AsyncIterator[str]:
    """A NOLOGIN throwaway role that provisioning turns into a login role; dropped after (with
    every setting it got: `DROP ROLE` removes its `pg_db_role_setting` rows)."""
    role = f"vp_hardening_{secrets.token_hex(4)}"
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f'CREATE ROLE "{role}" NOLOGIN')
        yield role
    finally:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        await engine.dispose()


def recording(engine: AsyncEngine) -> list[str]:
    """Every statement `engine` sends and its bound values, as text, in order."""
    sent: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record(conn: Any, cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        sent.append(f"{statement} {parameters!r}")

    return sent


def role_url(database: Scratch, role: str, password: str) -> str:
    return (
        make_url(database.url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )


async def stored_secret(role: str) -> str:
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            query = text("SELECT rolpassword FROM pg_catalog.pg_authid WHERE rolname = :role")
            value: str = (await connection.execute(query, {"role": role})).scalar_one()
            return value
    finally:
        await engine.dispose()


async def role_settings(role: str) -> dict[str | None, list[str]]:
    """The role's `ALTER ROLE ... SET` rows, by database name (None: every database)."""
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text(
                    "SELECT d.datname, s.setconfig FROM pg_catalog.pg_db_role_setting s"
                    " JOIN pg_catalog.pg_roles r ON r.oid = s.setrole"
                    " LEFT JOIN pg_catalog.pg_database d ON d.oid = s.setdatabase"
                    " WHERE r.rolname = :role"
                ),
                {"role": role},
            )
            return {row.datname: sorted(row.setconfig) for row in rows}
    finally:
        await engine.dispose()


async def connection_limit(role: str) -> int:
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            query = text("SELECT rolconnlimit FROM pg_catalog.pg_roles WHERE rolname = :role")
            value: int = (await connection.execute(query, {"role": role})).scalar_one()
            return value
    finally:
        await engine.dispose()


# ── B1: the known answer from Postgres itself ───────────────────────────────────────────────


async def test_postgres_own_verifier_is_reproduced_from_its_salt(login_role: str) -> None:
    password = "Known-Answer-" + secrets.token_urlsafe(12)
    engine = await autocommit(owner_url())
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql("SET password_encryption = 'scram-sha-256'")
            # Postgres hashes this one itself (the plain password, only in this test).
            await connection.exec_driver_sql(f"ALTER ROLE \"{login_role}\" PASSWORD '{password}'")
    finally:
        await engine.dispose()

    postgres = await stored_secret(login_role)
    parsed = parse_verifier(postgres)

    assert scram_sha256_verifier(password, salt=parsed.salt, iterations=parsed.iterations) == (
        postgres
    )


# ── B1: provisioning sends the verifier, Postgres keeps it, the password logs in ────────────


@pytest.mark.parametrize("environment", ["local", "staging"])
async def test_provisioning_never_sends_the_password_and_the_role_logs_in(
    scratch: Scratch, login_role: str, environment: str
) -> None:
    # SQL and URL characters; 36 characters, above a deployed provision's floor (S5).
    password = "p:w'%s$1\"@/x-" + secrets.token_urlsafe(16)
    engine = create_async_engine(scratch.url, poolclass=pool.NullPool)
    sent = recording(engine)
    try:
        await provision_database(engine, login_role, password, environment, limits=SHORT)
    finally:
        await engine.dispose()

    assert sent != []
    assert not any(password in statement for statement in sent)
    stored = await stored_secret(login_role)
    parse_verifier(stored)  # Postgres kept a SCRAM-SHA-256 verifier ...
    assert any(stored in statement for statement in sent)  # ... the very one sent
    login = create_async_engine(role_url(scratch, login_role, password), poolclass=pool.NullPool)
    try:
        async with login.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == login_role
    finally:
        await login.dispose()


async def test_set_login_password_never_sends_the_password(login_role: str) -> None:
    password = "Set-Login-" + secrets.token_urlsafe(12)
    engine = create_async_engine(owner_url(), poolclass=pool.NullPool)
    sent = recording(engine)
    try:
        await set_login_password(engine, login_role, password)
    finally:
        await engine.dispose()

    stored = await stored_secret(login_role)
    assert not any(password in statement for statement in sent)
    assert any(stored in statement for statement in sent)


# ── D16 (a): the role's limits on a deployed database, none on a local one ──────────────────


async def test_a_staging_provision_limits_the_role_and_an_over_limit_statement_is_57014(
    scratch: Scratch, login_role: str
) -> None:
    password = secrets.token_urlsafe(32)  # 43 characters (S5)
    owner = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        await provision_database(owner, login_role, password, "staging", limits=SHORT)
    finally:
        await owner.dispose()

    assert await marker_of(scratch) == "staging"
    assert await connection_limit(login_role) == 3
    # In the scratch database only: another database on the server keeps no limit.
    assert await role_settings(login_role) == {
        scratch.name: ["idle_in_transaction_session_timeout=1000", "statement_timeout=200"]
    }
    login = create_async_engine(role_url(scratch, login_role, password), poolclass=pool.NullPool)
    try:
        async with login.connect() as connection:
            assert await connection.scalar(text("SHOW statement_timeout")) == "200ms"
            assert await connection.scalar(text("SHOW idle_in_transaction_session_timeout")) == (
                "1s"
            )
        async with login.connect() as connection:
            with pytest.raises(DBAPIError) as canceled:
                await connection.execute(text("SELECT pg_sleep(1)"))
        assert getattr(canceled.value.orig, "sqlstate", None) == QUERY_CANCELED
    finally:
        await login.dispose()


async def test_a_local_provision_sets_no_timeout_and_no_limit(
    scratch: Scratch, login_role: str
) -> None:
    password = secrets.token_urlsafe(16)
    owner = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        await provision_database(owner, login_role, password, "local", limits=SHORT)
    finally:
        await owner.dispose()

    assert await role_settings(login_role) == {}
    assert await connection_limit(login_role) == -1
    login = create_async_engine(role_url(scratch, login_role, password), poolclass=pool.NullPool)
    try:
        async with login.connect() as connection:
            assert await connection.scalar(text("SHOW statement_timeout")) == "0"
    finally:
        await login.dispose()


async def test_the_suites_app_role_carries_no_statement_timeout() -> None:
    """Local, test and ci: `vectapilot_app` as `make up` and CI provision it (D16's reason: the
    harness's connections inside M3's window keep no server-side limit)."""
    assert await role_settings(APP_ROLE) == {}
    assert await connection_limit(APP_ROLE) == -1
    engine = create_async_engine(str(Settings().database_url.get_secret_value()))
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == APP_ROLE
            assert await connection.scalar(text("SHOW statement_timeout")) == "0"
            assert await connection.scalar(text("SHOW idle_in_transaction_session_timeout")) == (
                "0"
            )
    finally:
        await engine.dispose()


# ── S4: a deployed API's role check requires the two bounds ─────────────────────────────────


async def verified(database: Scratch, role: str, password: str, *, required: bool) -> None:
    engine = create_async_engine(role_url(database, role, password), poolclass=pool.NullPool)
    try:
        await Database(engine, require_role_timeouts=required).verify_role()
    finally:
        await engine.dispose()


async def test_the_role_check_requires_the_bounds_that_a_deployed_provision_sets(
    scratch: Scratch, login_role: str
) -> None:
    password = secrets.token_urlsafe(32)
    owner = create_async_engine(scratch.url, poolclass=pool.NullPool)
    try:
        # A login role with no bounds yet: what a migrated but unprovisioned database has.
        await provision_database(owner, login_role, password, "local")
        await verified(scratch, login_role, password, required=False)  # local, test and ci
        with pytest.raises(UnsafeDatabaseRole) as refused:
            await verified(scratch, login_role, password, required=True)
        assert str(refused.value) == ROLE_TIMEOUTS_MISSING

        await provision_database(owner, login_role, password, "staging", limits=SHORT)
    finally:
        await owner.dispose()

    await verified(scratch, login_role, password, required=True)


# ── S14: a full pool is the typed 503, within the lookup's bound ────────────────────────────

LOOKUP_S: Final = 0.5


@pytest.fixture
def one_connection_app() -> Iterator[TestClient]:
    """The real app and the probe routes, as the app role, with a pool of exactly one."""
    settings = Settings(
        db_pool_size=1,
        db_max_overflow=0,
        db_pool_timeout_seconds=30.0,  # far above the lookup's bound: the bound must answer
        session_lookup_timeout_seconds=LOOKUP_S,
        readiness_timeout_seconds=5.0,
    )
    with TestClient(probe_app(settings), base_url="https://testserver") as client:
        yield client


def test_a_full_pool_is_the_typed_503_within_the_lookup_bound(
    one_connection_app: TestClient,
) -> None:
    app: Any = one_connection_app.app
    engine: AsyncEngine = app.state.db_engine
    portal = one_connection_app.portal
    assert portal is not None

    async def take() -> AsyncConnection:
        connection = engine.connect()
        await connection.start()
        return connection

    held = portal.call(take)  # the pool's one connection, on the app's own event loop
    try:
        started = time.monotonic()
        response = one_connection_app.get(
            CUSTOMER_PROBE, headers={"authorization": f"Bearer {TOKEN}"}
        )
        elapsed = time.monotonic() - started
    finally:
        portal.call(held.close)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": SESSION_STORE_UNAVAILABLE, "error": "session_store_unavailable"},
    )
    assert LOOKUP_S <= elapsed < LOOKUP_S + 2.0  # the lookup's bound, not the pool's 30 s
