"""Turn on the app role's login and set its password (ADR 0009, "Role and password"); on a
deployed environment, also mark the database with its environment (M10 PR 5, ADR 0021).

Run after `alembic upgrade head` (migration 0002 creates `vectapilot_app` NOLOGIN, without a
password, so no secret is ever in a migration):

    uv run vectapilot-db-provision

It reads two URLs (`MigrationSettings`): the owner's, to connect, and the API's, whose user must be
`vectapilot_app` and whose password becomes the role's. So the API's URL is the password's one
source, and changing it in `infra/.env` then running `make up` again rotates it. Idempotent.

**The password never reaches the server** (M10 PR 6, B1): provisioning builds Postgres's
SCRAM-SHA-256 verifier here (`scram.scram_sha256_verifier`, a fresh random salt) and sends that
as the SQL literal (`ALTER ROLE` takes no bind parameters), quoted by Postgres' own
`format('%L')`. Postgres stores a verifier as it is, so no statement text, server log or
`pg_stat_statements` row ever holds the password. The verifier is still sensitive (an offline
guessing target): error messages carry the error's class name only, never the statement.

**The app role's limits** (M10 PR 6, D16 (a)): outside `UNLIMITED_ROLE_ENVIRONMENTS` the same
transaction also sets `statement_timeout` and `idle_in_transaction_session_timeout` on the app
role in this database (`ALTER ROLE ... IN DATABASE ... SET`: they bind the role only here, and a
local database on the same server keeps none), and its `CONNECTION LIMIT` (a role attribute, for
the whole server). Never in a migration (M9 D19's reason). Without `app_connection_limit` a
deployed provision is refused before it connects. The owner needs CREATEROLE with ADMIN on the
app role (PR 5's S1 finding; D10 (a)).

**Transport** (M10 PR 6, D15 (a')): outside `PLAIN_TRANSPORT_ENVIRONMENTS` both URLs must say
`ssl=verify-full` and nothing else (`db.require_tls`), checked before connecting.

**A deployed app password has at least `MIN_DEPLOYED_PASSWORD_CHARS` characters** (zara's PR 6
review, S5), outside `UNLIMITED_ROLE_ENVIRONMENTS`: refused before connecting, fixed text.

**The purge role** (M10 PR 11, D13 (a)): with `VECTAPILOT_PURGE_DATABASE_URL` set, the same
transaction gives `vectapilot_purge` (migration 0017, created NOLOGIN) its login and password the
way the app role gets them: the URL must log in as `vectapilot_purge` on the owner's database
with a password other than the app role's, the password reaches the server only as its SCRAM
verifier, it has at least `MIN_DEPLOYED_PASSWORD_CHARS` characters outside
`UNLIMITED_ROLE_ENVIRONMENTS`, the URL passes the transport rule, and outside
`UNLIMITED_ROLE_ENVIRONMENTS` the role gets its own `statement_timeout`,
`idle_in_transaction_session_timeout` (`IN DATABASE`) and `CONNECTION LIMIT`
(`MigrationSettings.purge_role_limits`). Outside `UNLIMITED_ROLE_ENVIRONMENTS` the URL is
required: the purges run there under this role, so a deployed database without its login would
keep every expired row. In local, test and ci an unset URL leaves the role as it is (NOLOGIN after
the migration). The owner holds ADMIN on the role because it created it (Postgres 16+ grants a
CREATEROLE creator that option).

**The deployment marker** (M10 PR 5; the database comment since 2026-12-11, shesha): everything
runs in one owner transaction, in this order:
1. read the database's comment (`db.READ_DEPLOYMENT`) and refuse, before any write, a database
   marked for another environment than `VECTAPILOT_ENVIRONMENT`, or one whose comment is not
   ours (`provision_problem`, `db.parse_marker`): a foreign comment is never overwritten;
2. `ALTER ROLE vectapilot_app WITH LOGIN PASSWORD <verifier>`; outside
   `UNLIMITED_ROLE_ENVIRONMENTS` also its limits (above); then, with a purge URL, the same for
   `vectapilot_purge` (above);
3. on a deployed environment only, `COMMENT ON DATABASE <current_database()> IS
   'vectapilot.deployment=<environment>'`, the database named by Postgres itself and both
   quoted by `format('%I', '%L')`. Postgres allows it to the database's owner: the owner role
   must own the database (D10 (a)); otherwise the transaction rolls back whole, the password
   included, and the error names SQLSTATE 42501. A comment needs no superuser and no
   `GRANT SET ON PARAMETER`, unlike a database-level custom setting (PR 5's S1 test: 42501).
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from sqlalchemy import make_url, pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    UNLIMITED_ROLE_ENVIRONMENTS,
    AppRoleLimits,
    MigrationSettings,
)
from vectapilot_api.db import (
    APP_ROLE,
    FOREIGN_COMMENT,
    PURGE_ROLE,
    READ_DEPLOYMENT,
    DeploymentMismatch,
    ForeignComment,
    marker_comment,
    parse_marker,
    require_tls,
)
from vectapilot_api.scram import PasswordRefused, scram_sha256_verifier

# format() takes arguments of any type, so Postgres cannot infer a bind parameter's type there:
# without the casts it refuses the query ("could not determine data type of parameter $1").
_ALTER_ROLE: Final = text(
    "SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L',"
    " CAST(:role AS text), CAST(:verifier AS text))"
)
"""Takes the SCRAM verifier, never the password (M10 PR 6, B1)."""
_LIMIT_ROLE: Final = text(
    "SELECT format('ALTER ROLE %I WITH CONNECTION LIMIT %s',"
    " CAST(:role AS text), CAST(:connection_limit AS integer)),"
    " format('ALTER ROLE %I IN DATABASE %I SET statement_timeout = %L',"
    " CAST(:role AS text), current_database(), CAST(:statement_timeout_ms AS integer)),"
    " format('ALTER ROLE %I IN DATABASE %I SET idle_in_transaction_session_timeout = %L',"
    " CAST(:role AS text), current_database(), CAST(:idle_ms AS integer))"
)
"""The app role's limits (D16 (a)): three statements, built by Postgres's `format` (identifiers
`%I`, the timeouts `%L` in milliseconds, the limit an integer). Outside
`UNLIMITED_ROLE_ENVIRONMENTS` only."""
_READ_MARKER: Final = text(READ_DEPLOYMENT)
_MARK_DATABASE: Final = text(
    "SELECT format('COMMENT ON DATABASE %I IS %L', current_database(), CAST(:comment AS text))"
)

MARKED_FOR_ANOTHER: Final = (
    "the database is marked (vectapilot.deployment) for another environment than"
    " VECTAPILOT_ENVIRONMENT: nothing was changed (ADR 0021)"
)
"""Fixed text (R7): never the marker, the environment or a URL."""


MIN_DEPLOYED_PASSWORD_CHARS: Final = 32
"""S5: `secrets.token_urlsafe(32)` gives 43 characters; 32 is the floor for a deployed app role."""
APP_CREDENTIAL_TOO_SHORT: Final = (
    "the app role's password (in VECTAPILOT_DATABASE_URL) must have at least 32 characters to"
    " provision a deployed environment (S5): nothing was changed"
)
"""Fixed text (R7): never the password or its length."""
LIMITS_REQUIRED: Final = (
    "app_connection_limit (VECTAPILOT_APP_CONNECTION_LIMIT) must be set to provision a deployed"
    " environment (D16 (a)): nothing was changed"
)
"""Fixed text (R7)."""
PURGE_CREDENTIAL_TOO_SHORT: Final = (
    "the purge role's password (in VECTAPILOT_PURGE_DATABASE_URL) must have at least 32 characters"
    " to provision a deployed environment (S5): nothing was changed"
)
"""Fixed text (R7): never the password or its length."""
PURGE_URL_REQUIRED: Final = (
    "VECTAPILOT_PURGE_DATABASE_URL (vectapilot_purge and its password) must be set to provision a"
    " deployed environment (M10 PR 11, D13 (a)): the purges run there under that role; nothing"
    " was changed"
)
"""Fixed text (R7)."""
PURGE_CREDENTIAL_REUSED: Final = (
    "the purge role's password must differ from the app role's and the owner's"
    " (VECTAPILOT_PURGE_DATABASE_URL, VECTAPILOT_DATABASE_URL, VECTAPILOT_MIGRATION_DATABASE_URL):"
    " nothing was changed"
)
"""Fixed text (R7): one leaked password must not open two roles."""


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


@dataclass(frozen=True)
class PurgeLogin:
    """What provisioning sets on `PURGE_ROLE` (module docstring): its password (from
    `VECTAPILOT_PURGE_DATABASE_URL`) and, outside `UNLIMITED_ROLE_ENVIRONMENTS`, its limits."""

    password: str
    limits: AppRoleLimits

    def __repr__(self) -> str:  # never the password, in a traceback or a log line
        return f"PurgeLogin(limits={self.limits!r})"


def purge_password(owner_url: str, purge_url: str, app_password: str) -> str:
    """The password to set on `PURGE_ROLE`, after checking the purge URL really is the purge
    role's, on the owner's database, with a password of its own (fixed text, never a value)."""
    owner, purge = make_url(owner_url), make_url(purge_url)
    if purge.username != PURGE_ROLE:
        raise ProvisionError(f"VECTAPILOT_PURGE_DATABASE_URL must log in as {PURGE_ROLE}")
    if not purge.password:
        raise ProvisionError("VECTAPILOT_PURGE_DATABASE_URL must contain the purge role's password")
    if (owner.host, owner.port, owner.database) != (purge.host, purge.port, purge.database):
        raise ProvisionError("the purge URL must point to the owner's database")
    if str(purge.password) in (app_password, owner.password):  # zara N3: the owner's too
        raise ProvisionError(PURGE_CREDENTIAL_REUSED)
    return str(purge.password)


def provision_problem(comment: str | None, environment: str) -> str | None:
    """Why provisioning as `environment` must not touch a database whose comment is `comment`, or
    None. Unlike `db.require_deployment`, a deployed environment may meet an unmarked database:
    that is its first provision, which writes the marker. A comment that is not ours is refused
    in every environment (`FOREIGN_COMMENT`): provisioning never overwrites it."""
    try:
        marker = parse_marker(comment)
    except ForeignComment:
        return FOREIGN_COMMENT
    if marker is None or (environment in DEPLOYED_ENVIRONMENTS and marker == environment):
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


def migration_problem(comment: str | None, environment: str, *, downgrade: bool) -> str | None:
    """Why `alembic` as `environment` must not migrate a database whose comment is `comment`, or
    None.

    The rule is provisioning's (`provision_problem`): a database marked for another environment
    is refused, and an unmarked one is accepted, so a first deploy can upgrade before
    provisioning writes the marker. On top of it, a marked database is never downgraded
    (deployed data is restored from a backup, not migrated down); a local unmarked database
    still downgrades, e.g. `alembic downgrade 0005` after an integration run."""
    if problem := provision_problem(comment, environment):
        return problem
    if downgrade and parse_marker(comment) is not None:  # parsed above: a marker of ours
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
    comment = connection.exec_driver_sql(READ_DEPLOYMENT).scalar()
    # The read autobegan a transaction. End it: alembic takes a connection already in one as
    # "external" and then never commits, so every migration would roll back with the connection.
    connection.rollback()
    if problem := migration_problem(comment, environment, downgrade=False):
        raise MigrationRefused(problem)

    def on_version_apply(*, step: _VersionStep, **_: object) -> None:
        if problem := migration_problem(comment, environment, downgrade=not step.is_upgrade):
            raise MigrationRefused(problem)

    return on_version_apply


def _failed(error: OSError | SQLAlchemyError, what: str) -> ProvisionError:
    # The SQLSTATE is a five-character code from Postgres: safe to show, never the statement.
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    reason = type(error).__name__ + (f", SQLSTATE {sqlstate}" if sqlstate else "")
    return ProvisionError(f"could not {what} ({reason})")


def verifier_for(password: str) -> str:
    """The SCRAM-SHA-256 verifier for `password` (`scram`), or `ProvisionError` (fixed text)
    for a password outside printable ASCII."""
    try:
        return scram_sha256_verifier(password)
    except PasswordRefused as refused:
        message = str(refused)
    raise ProvisionError(message)  # outside the `except`: nothing chained


async def _alter_role(connection: AsyncConnection, role: str, verifier: str) -> None:
    result = await connection.execute(_ALTER_ROLE, {"role": role, "verifier": verifier})
    # Raw driver SQL: SQLAlchemy's `text()` would treat a ":word" in the literal as a bind
    # parameter.
    await connection.exec_driver_sql(result.scalar_one())


async def _limit_role(connection: AsyncConnection, role: str, limits: AppRoleLimits) -> None:
    built = await connection.execute(
        _LIMIT_ROLE,
        {
            "role": role,
            "connection_limit": limits.connection_limit,
            "statement_timeout_ms": limits.statement_timeout_ms,
            "idle_ms": limits.idle_in_transaction_timeout_ms,
        },
    )
    for statement in built.one():
        await connection.exec_driver_sql(statement)


async def set_login_password(engine: AsyncEngine, role: str, password: str) -> None:
    """`ALTER ROLE <role> WITH LOGIN PASSWORD <verifier>`, run by `engine`'s (owner) role: the
    password's SCRAM verifier, built here (module docstring)."""
    verifier = verifier_for(password)
    try:
        async with engine.begin() as connection:
            await _alter_role(connection, role, verifier)
    except (OSError, SQLAlchemyError) as error:
        raise _failed(error, f"set the password of {role}") from None


async def provision_database(
    engine: AsyncEngine,
    role: str,
    password: str,
    environment: str,
    *,
    limits: AppRoleLimits | None = None,
    purge: PurgeLogin | None = None,
) -> None:
    """The module docstring's steps in one transaction of `engine`'s (owner) role: the marker
    check before any write, the password's verifier (and, outside `UNLIMITED_ROLE_ENVIRONMENTS`,
    the role's `limits`), the same for `PURGE_ROLE` when `purge` is given, then (deployed only)
    the marker.

    Refused before connecting: a password outside printable ASCII (the purge role's too), and,
    where `limits` are set, missing `limits` or a password shorter than
    `MIN_DEPLOYED_PASSWORD_CHARS` (S5; the purge role's too). Inside
    `UNLIMITED_ROLE_ENVIRONMENTS`, `limits` (and the purge role's) are ignored: never sent."""
    verifier = verifier_for(password)
    purge_verifier = None if purge is None else verifier_for(purge.password)
    limited = environment not in UNLIMITED_ROLE_ENVIRONMENTS
    if limited and limits is None:
        raise ProvisionError(LIMITS_REQUIRED)
    if limited and len(password) < MIN_DEPLOYED_PASSWORD_CHARS:
        raise ProvisionError(APP_CREDENTIAL_TOO_SHORT)
    if limited and purge is not None and len(purge.password) < MIN_DEPLOYED_PASSWORD_CHARS:
        raise ProvisionError(PURGE_CREDENTIAL_TOO_SHORT)
    step = "read the database's marker"  # the failure names the step it stopped at (zara N2)
    try:
        async with engine.begin() as connection:
            comment = (await connection.execute(_READ_MARKER)).scalar_one()
            if (problem := provision_problem(comment, environment)) is not None:
                raise ProvisionError(problem)
            step = f"provision {role}"
            await _alter_role(connection, role, verifier)
            if limited and limits is not None:  # `limits` checked above; for the type checker
                await _limit_role(connection, role, limits)
            if purge is not None and purge_verifier is not None:
                step = f"provision {PURGE_ROLE}"
                await _alter_role(connection, PURGE_ROLE, purge_verifier)
                if limited:
                    await _limit_role(connection, PURGE_ROLE, purge.limits)
            if environment in DEPLOYED_ENVIRONMENTS:
                step = "mark the database"
                marker = {"comment": marker_comment(environment)}
                result = await connection.execute(_MARK_DATABASE, marker)
                await connection.exec_driver_sql(result.scalar_one())
    except (OSError, SQLAlchemyError) as error:
        raise _failed(error, step) from None


def require_transport(
    owner_url: str, app_url: str, environment: str, purge_url: str | None = None
) -> None:
    """D15 (a'), M10 PR 6: every URL passes `db.require_tls` (outside
    `PLAIN_TRANSPORT_ENVIRONMENTS` `ssl=verify-full` and nothing else; inside, a local host): the
    owner's, the API's and, when given, the purge role's (M10 PR 11). `ProvisionError` with
    `transport`'s fixed text, before any connection."""
    try:
        for url in (owner_url, app_url, *([] if purge_url is None else [purge_url])):
            require_tls(url, environment)
    except DeploymentMismatch as insecure:
        message = str(insecure)
    else:
        return
    raise ProvisionError(message)  # outside the `except`: nothing chained


async def provision(
    owner_url: str,
    app_url: str,
    environment: str = "local",
    *,
    limits: AppRoleLimits | None = None,
    purge_url: str | None = None,
    purge_limits: AppRoleLimits | None = None,
) -> None:
    """Check every URL (users, then transport), then provision in one owner transaction
    (`provision_database`). Outside `UNLIMITED_ROLE_ENVIRONMENTS` a purge URL is required (module
    docstring), refused before connecting; `purge_limits` default to `MigrationSettings`'
    proposals."""
    password = app_password(owner_url, app_url)
    purge = None
    if purge_url is not None:
        purge = PurgeLogin(
            purge_password(owner_url, purge_url, password),
            purge_limits or _default_purge_limits(),
        )
    require_transport(owner_url, app_url, environment, purge_url)
    if purge is None and environment not in UNLIMITED_ROLE_ENVIRONMENTS:
        raise ProvisionError(PURGE_URL_REQUIRED)
    engine = create_async_engine(owner_url, poolclass=pool.NullPool, hide_parameters=True)
    try:
        await provision_database(
            engine, APP_ROLE, password, environment, limits=limits, purge=purge
        )
    finally:
        await engine.dispose()


def _default_purge_limits() -> AppRoleLimits:
    fields = MigrationSettings.model_fields
    return AppRoleLimits(
        statement_timeout_ms=fields["purge_statement_timeout_ms"].default,
        idle_in_transaction_timeout_ms=fields["purge_idle_in_transaction_timeout_ms"].default,
        connection_limit=fields["purge_connection_limit"].default,
    )


def main() -> None:
    settings = MigrationSettings()
    if settings.database_url is None:
        raise SystemExit("VECTAPILOT_DATABASE_URL (the API's URL, as vectapilot_app) is required")
    owner_url = str(settings.migration_database_url.get_secret_value())
    app_url = str(settings.database_url.get_secret_value())
    purge_url = (
        None
        if settings.purge_database_url is None
        else str(settings.purge_database_url.get_secret_value())
    )
    try:
        asyncio.run(
            provision(
                owner_url,
                app_url,
                settings.environment,
                limits=settings.app_role_limits(),
                purge_url=purge_url,
                purge_limits=settings.purge_role_limits(),
            )
        )
    except ProvisionError as error:
        raise SystemExit(str(error)) from None
    marked = settings.environment in DEPLOYED_ENVIRONMENTS
    purged = "" if purge_url is None else f"; {PURGE_ROLE}: login enabled, password set"
    print(
        f"{APP_ROLE}: login enabled, password set{purged}" + ("; database marked" if marked else "")
    )
