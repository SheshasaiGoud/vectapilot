"""Turn on the app role's login and set its password (ADR 0009, "Role and password"); on a
deployed environment, also mark the database with its environment (M10 PR 5, ADR 0021).

Run after `alembic upgrade head` (migration 0002 creates `vectapilot_app` NOLOGIN, without a
password, so no secret is ever in a migration):

    uv run vectapilot-db-provision

It reads two URLs (`MigrationSettings`): the owner's, to connect, and the API's, whose user must be
`vectapilot_app` and whose password becomes the role's. So the API's URL is the password's one
source, and changing it in `infra/.env` then running `make up` again rotates it. Idempotent.

The password is sent as an SQL literal (`ALTER ROLE` takes no bind parameters), quoted by Postgres'
own `format('%L')`. Postgres stores only its SCRAM hash. Error messages carry the error's class
name only, never the statement, which holds the password.

**The deployment marker** (M10 PR 5): everything runs in one owner transaction, in this order:
1. read the database's marker (`current_setting('vectapilot.deployment', true)`) and refuse,
   before any write, a database marked for another environment than `VECTAPILOT_ENVIRONMENT`
   (`provision_problem`): a `local`, `test` or `ci` run only an unmarked database; a deployed
   run an unmarked one (its first provision) or one marked with its own name;
2. `ALTER ROLE vectapilot_app WITH LOGIN PASSWORD ...` as before;
3. on a deployed environment only, `ALTER DATABASE <current_database()> SET
   vectapilot.deployment = '<environment>'`, the database named by Postgres itself and both
   names quoted by `format('%I', '%L')`. Postgres allows it only to the database's owner (or a
   superuser): the owner role must own the database (D10 (a)); otherwise the transaction rolls
   back whole, the password included, and the error names SQLSTATE 42501. A database-level
   setting applies to sessions that start after the commit, so every later connection reads it.
"""

import asyncio
from collections.abc import Callable
from typing import Final, Protocol

from sqlalchemy import make_url, pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from vectapilot_api.config import DEPLOYED_ENVIRONMENTS, MigrationSettings
from vectapilot_api.db import APP_ROLE, DEPLOYMENT_SETTING, READ_DEPLOYMENT

# format() takes arguments of any type, so Postgres cannot infer a bind parameter's type there:
# without the casts it refuses the query ("could not determine data type of parameter $1").
_ALTER_ROLE: Final = text(
    "SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L',"
    " CAST(:role AS text), CAST(:password AS text))"
)
_READ_MARKER: Final = text(READ_DEPLOYMENT)
_MARK_DATABASE: Final = text(
    f"SELECT format('ALTER DATABASE %I SET {DEPLOYMENT_SETTING} = %L',"
    " current_database(), CAST(:environment AS text))"
)

MARKED_FOR_ANOTHER: Final = (
    "the database is marked (vectapilot.deployment) for another environment than"
    " VECTAPILOT_ENVIRONMENT: nothing was changed (ADR 0021)"
)
"""Fixed text (R7): never the marker, the environment or a URL."""


class ProvisionError(RuntimeError):
    """Provisioning refused or failed. Messages never contain a URL or a password."""


def app_password(owner_url: str, app_url: str) -> str:
    """The password to set on `APP_ROLE`, after checking the API's URL really is the app role's.

    Refuses a URL for any other user: running this with the owner's URL as the API's would
    otherwise change the owner's password and point the API at a superuser.
    """
    owner, app = make_url(owner_url), make_url(app_url)
    if app.username != APP_ROLE:
        raise ProvisionError(f"VECTAPILOT_DATABASE_URL must log in as {APP_ROLE}")
    if not app.password:
        raise ProvisionError("VECTAPILOT_DATABASE_URL must contain the app role's password")
    if (owner.host, owner.port, owner.database) != (app.host, app.port, app.database):
        raise ProvisionError("both database URLs must point to the same database")
    return str(app.password)


def provision_problem(marker: str | None, environment: str) -> str | None:
    """Why provisioning as `environment` must not touch a database marked `marker`, or None.
    Unlike `db.require_deployment`, a deployed environment may meet an unmarked database: that is
    its first provision, which writes the marker."""
    unmarked = marker is None or marker == ""
    if unmarked or (environment in DEPLOYED_ENVIRONMENTS and marker == environment):
        return None
    return MARKED_FOR_ANOTHER


# ── Migrations read the marker too (zara's PR 5 review, S5) ──────────────────────────────────

DOWNGRADE_REFUSED: Final = (
    "a downgrade never runs on a database with a deployment marker (vectapilot.deployment):"
    " restore a backup instead (ADR 0021); nothing was changed"
)
"""Fixed text (R7): never the marker, the environment or a revision."""


class MigrationRefused(RuntimeError):
    """`alembic` must not run against this database as this environment (fixed text)."""


def migration_problem(marker: str | None, environment: str, *, downgrade: bool) -> str | None:
    """Why `alembic` as `environment` must not migrate a database marked `marker`, or None.

    The rule is provisioning's (`provision_problem`): a database marked for another environment
    is refused, and an unmarked one is accepted, so a first deploy can upgrade before
    provisioning writes the marker. On top of it, a marked database is never downgraded
    (deployed data is restored from a backup, not migrated down); a local unmarked database
    still downgrades, e.g. `alembic downgrade 0005` after an integration run."""
    if problem := provision_problem(marker, environment):
        return problem
    if downgrade and not (marker is None or marker == ""):
        return DOWNGRADE_REFUSED
    return None


class _VersionStep(Protocol):
    is_upgrade: bool


def migration_guard(connection: Connection, environment: str) -> Callable[..., None]:
    """For `migrations/env.py`, on its connection before `context.configure`: read the marker
    once and refuse a database of another environment now (`MigrationRefused`). Return the
    `on_version_apply` callback that refuses any downgrade step on a marked database.

    Alembic calls that callback after each step, inside the one transaction `env.py` runs every
    step in (no `transaction_per_migration`, no `autocommit_block` in any migration), so the
    raise rolls the step back with everything before it: Postgres DDL is transactional."""
    marker = connection.exec_driver_sql(READ_DEPLOYMENT).scalar()
    # The read autobegan a transaction. End it: alembic takes a connection already in one as
    # "external" and then never commits, so every migration would roll back with the connection.
    connection.rollback()
    if problem := migration_problem(marker, environment, downgrade=False):
        raise MigrationRefused(problem)

    def on_version_apply(*, step: _VersionStep, **_: object) -> None:
        if problem := migration_problem(marker, environment, downgrade=not step.is_upgrade):
            raise MigrationRefused(problem)

    return on_version_apply


def _failed(error: OSError | SQLAlchemyError, what: str) -> ProvisionError:
    # The SQLSTATE is a five-character code from Postgres: safe to show, never the statement.
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    reason = type(error).__name__ + (f", SQLSTATE {sqlstate}" if sqlstate else "")
    return ProvisionError(f"could not {what} ({reason})")


async def _alter_role(connection: AsyncConnection, role: str, password: str) -> None:
    result = await connection.execute(_ALTER_ROLE, {"role": role, "password": password})
    # Raw driver SQL: SQLAlchemy's `text()` would treat a ":word" in the password as a bind
    # parameter.
    await connection.exec_driver_sql(result.scalar_one())


async def set_login_password(engine: AsyncEngine, role: str, password: str) -> None:
    """`ALTER ROLE <role> WITH LOGIN PASSWORD <password>`, run by `engine`'s (owner) role."""
    try:
        async with engine.begin() as connection:
            await _alter_role(connection, role, password)
    except (OSError, SQLAlchemyError) as error:
        raise _failed(error, f"set the password of {role}") from None


async def provision_database(
    engine: AsyncEngine, role: str, password: str, environment: str
) -> None:
    """The module docstring's three steps in one transaction of `engine`'s (owner) role: the
    marker check before any write, the password, then (deployed only) the marker."""
    try:
        async with engine.begin() as connection:
            marker = (await connection.execute(_READ_MARKER)).scalar_one()
            if (problem := provision_problem(marker, environment)) is not None:
                raise ProvisionError(problem)
            await _alter_role(connection, role, password)
            if environment in DEPLOYED_ENVIRONMENTS:
                result = await connection.execute(_MARK_DATABASE, {"environment": environment})
                await connection.exec_driver_sql(result.scalar_one())
    except (OSError, SQLAlchemyError) as error:
        raise _failed(error, f"provision {role} and the database's marker") from None


async def provision(owner_url: str, app_url: str, environment: str = "local") -> None:
    password = app_password(owner_url, app_url)
    engine = create_async_engine(owner_url, poolclass=pool.NullPool, hide_parameters=True)
    try:
        await provision_database(engine, APP_ROLE, password, environment)
    finally:
        await engine.dispose()


def main() -> None:
    settings = MigrationSettings()
    if settings.database_url is None:
        raise SystemExit("VECTAPILOT_DATABASE_URL (the API's URL, as vectapilot_app) is required")
    owner_url = str(settings.migration_database_url.get_secret_value())
    app_url = str(settings.database_url.get_secret_value())
    try:
        asyncio.run(provision(owner_url, app_url, settings.environment))
    except ProvisionError as error:
        raise SystemExit(str(error)) from None
    marked = settings.environment in DEPLOYED_ENVIRONMENTS
    print(f"{APP_ROLE}: login enabled, password set" + ("; database marked" if marked else ""))
