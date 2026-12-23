"""Database access scoped to one business (ADR 0004, ADR 0009).

Every unit of work runs inside `business_transaction`: it opens a transaction and, before anything
else, runs `set_config('app.business_id', <id>, true)` (a hybrid search's snapshot transaction
first runs `SET TRANSACTION ... REPEATABLE READ READ ONLY`, which reads and writes nothing, M3 PR
4). `true` makes the setting local to that
transaction, so it ends at commit or rollback and a pooled connection never carries one business
into the next request. Row-level security then filters every business-owned table to that business.

The API connects as `vectapilot_app`, which must not be a superuser, have BYPASSRLS or be a member
of a role that does (any of those skips RLS), nor own a relation or be a member of its owner (an
owner can run `ALTER TABLE ... NO FORCE ROW LEVEL SECURITY`). Nor may a new connection already
have a business (a default `app.business_id` from the role, the database or the connection
options). `Database.verify_role` checks all of that once per process: at startup when the
database answers (an unsafe role stops startup), otherwise before the first business transaction
(fail closed: no business query ever runs before the check passed).

Defence in depth (M3 PR 1, ADR 0009 amendment): the API's engine (`create_api_engine`) also resets
`app.business_id` whenever a connection returns to its pool (`reset_business_on_return`), so a
session-level `SET` or `set_config(..., false)`, which `business_transaction` never does, cannot
reach the next checkout either.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Final, get_args

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import event, text
from sqlalchemy.engine.interfaces import AdaptedConnection, DBAPIConnection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import ConnectionPoolEntry, NullPool, PoolResetState

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    LOCAL_ENVIRONMENTS,
    PLAIN_TRANSPORT_ENVIRONMENTS,
    Environment,
)
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.transport import (
    postgres_key_log_problem,
    postgres_local_problem,
    postgres_root_cert_problem,
    postgres_root_crl_problem,
    postgres_tls_env_problem,
    postgres_tls_problem,
)

logger = logging.getLogger("vectapilot_api.db")

APP_ROLE: Final = "vectapilot_app"
"""The role the API logs in as; created by migration 0002, given its password by
`vectapilot-db-provision`."""
PURGE_ROLE: Final = "vectapilot_purge"
"""The role the scheduled purge logs in as (M10 PR 11, D13 (a)): created NOLOGIN by migration 0017
with DELETE on the closed purge list only and a policy that shows it expired rows only; migration
0018 (E3b) adds UPDATE on expired hand-offs' text columns, which it may only set to NULL; given its
login and password by `vectapilot-db-provision` from `VECTAPILOT_PURGE_DATABASE_URL`."""

_SET_BUSINESS: Final = text("SELECT set_config('app.business_id', :business_id, true)")

SNAPSHOT: Final = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
"""A snapshot transaction's first statement (M3 PR 4; D8, ADR 0014 decision 6, ADR 0011 decision 5
amendment). REPEATABLE READ: every statement sees the data as of the transaction's first query (the
`set_config` right after), so nothing another transaction commits meanwhile is seen. READ ONLY:
any write is refused (SQLSTATE 25006), so the transaction never meets a serialization failure.
Postgres requires it before the transaction's first query."""
_SNAPSHOT: Final = text(SNAPSHOT)

READ_COMMITTED: Final = "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
"""A write transaction's first statement when it depends on READ COMMITTED (M5 PR 3, W8): the
confirm, whose waiting second call must re-read a row instead of failing with SQLSTATE 40001.
Explicit, so a `default_transaction_isolation` from the server, the database or the role
(`ALTER ROLE ... SET`, a managed-Postgres preset) cannot change it. Opt-in: the other callers keep
the session's default and send one statement less."""
_READ_COMMITTED: Final = text(READ_COMMITTED)

RESET_BUSINESS: Final = "RESET app.business_id"
"""What `reset_business_on_return` sends: the session value goes back to the session default:
unset (the policies read NULL and `''` alike as no business). A default from the role, the
database or the connection options would come back, so `verify_role` refuses one
(`require_no_default_business`). Only this setting: `RESET ALL` would also undo any session
setting made after connect (none today), and `DISCARD ALL` would also drop the prepared statements
SQLAlchemy's asyncpg cache still names. asyncpg's own reset query (`RESET ALL` and more) runs only
in asyncpg's pool, which SQLAlchemy does not use."""

# `pg_has_role(..., 'MEMBER')` is true for a role it could `SET ROLE` to, directly or through
# other roles; a membership in a superuser or BYPASSRLS role is as unsafe as the attribute itself.
# The same test finds relations the role owns: a role is a member of itself, and a member of the
# owner can act as the owner. Schemas named `pg_*` (Postgres reserves the prefix: catalog, toast,
# this session's temporary tables) and information_schema are system schemas, not ours.
# `session_business`: this connection's `app.business_id` before any transaction set one (`true`:
# NULL instead of an error when the session never had it).
_ROLE_ATTRIBUTES: Final = text(
    """
    SELECT r.rolsuper, r.rolbypassrls,
           current_setting('app.business_id', true) AS session_business,
           EXISTS (SELECT 1 FROM pg_catalog.pg_roles p
                   WHERE (p.rolsuper OR p.rolbypassrls) AND p.oid <> r.oid
                     AND pg_has_role(r.oid, p.oid, 'MEMBER')) AS member_of_privileged,
           EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                   WHERE NOT starts_with(n.nspname, 'pg_')
                     AND n.nspname <> 'information_schema'
                     AND pg_has_role(r.oid, c.relowner, 'MEMBER')) AS owns_relations
    FROM pg_catalog.pg_roles r
    WHERE r.rolname = current_user
    """
)

_BUSINESS_EXISTS: Final = text(
    "SELECT EXISTS (SELECT 1 FROM businesses WHERE business_id = :business_id)"
)

_business_id: Final = TypeAdapter(BusinessId)


class InvalidBusinessId(ValueError):
    """Not a `BusinessId`. The message never contains the value: it may be caller input."""


DEFAULT_BUSINESS_REFUSED: Final = (
    "a new database connection already has app.business_id set (a default from the role, the"
    " database or the connection options): every connection would start as that business, and the"
    " pool-return RESET would restore it. Remove the default (VECTAPILOT_DATABASE_URL, ADR 0009)"
)
"""`require_no_default_business`'s refusal (shesha, 2026-10-23). Fixed text: it names the setting,
never its value."""


class UnsafeDatabaseRole(RuntimeError):
    """The API's database role or connection would skip or weaken row-level security. Startup
    must stop."""


def parse_business_id(value: object) -> BusinessId:
    """`value` as a `BusinessId`, or `InvalidBusinessId` (without the value, unlike pydantic's)."""
    try:
        return _business_id.validate_python(value)
    except ValidationError:
        raise InvalidBusinessId("not a valid business id") from None


def role_problems(
    *, superuser: bool, bypassrls: bool, member_of_privileged: bool, owns_relations: bool
) -> list[str]:
    """What lets a role skip or switch off row-level security, as text; empty when it is safe."""
    problems: list[str] = []
    if superuser:
        problems.append("is a superuser")
    if bypassrls:
        problems.append("has BYPASSRLS")
    if member_of_privileged:
        problems.append("is a member of a superuser or BYPASSRLS role")
    if owns_relations:
        problems.append("owns a table or other relation, or is a member of its owner")
    return problems


def require_no_default_business(session_business: str | None) -> None:
    """Raise `UnsafeDatabaseRole` unless a new connection's `app.business_id` is unset: NULL (never
    set in the session) or `''` (what a transaction-local `set_config` leaves behind). Anything
    else is a business every connection starts with. The error never contains the value."""
    if session_business is None or session_business == "":
        return
    raise UnsafeDatabaseRole(DEFAULT_BUSINESS_REFUSED)


def reset_business_on_return(
    dbapi_connection: DBAPIConnection,
    connection_record: ConnectionPoolEntry,
    reset_state: PoolResetState,
) -> None:
    """SQLAlchemy's pool `reset` event: `RESET app.business_id` before the connection is pooled.

    Why `reset` and not `checkin` (SQLAlchemy 2.1.4, `pool/base.py`): `reset` runs on every return
    to the pool, and an exception it raises is caught by `_finalize_fairy`, logged ("Exception
    during reset or similar") and the connection invalidated: closed, never pooled again, and the
    request carries on. An exception in a `checkin` listener would skip `pool._return_conn` (the
    pool loses the slot) and reach the request. So if this RESET fails, the connection that may
    still carry a business is thrown away (fail closed). A request's cancel or deadline does not
    interrupt it. SQLAlchemy runs the close in its own shielded task and waits for it, so the
    request ends only after the RESET has finished. Only an exception, or a cancel of that close
    task itself, invalidates the connection. Known limit (shesha, 2026-10-23: a statement timeout
    for every database statement, this RESET included, comes later): until then a database that
    stops answering holds the request until the connection itself fails.

    Order: the event runs before the pool's own rollback (`_ConnectionFairy._reset`), and a RESET
    inside a transaction that is then rolled back is undone (Postgres reverts SET and RESET with
    the transaction). So any open transaction is rolled back first (a no-op when the `Connection`
    already ended it), then the RESET runs outside a transaction on the driver connection: one
    round trip, no prepared statement.

    Skipped when the connection is being terminated instead of pooled (`terminate_only`: a
    detached connection, or one left to the garbage collector, where no I/O is possible).
    """
    if reset_state.terminate_only or not reset_state.asyncio_safe:
        return
    if not isinstance(dbapi_connection, AdaptedConnection):
        raise TypeError("the pool-return reset needs an asyncio driver connection (asyncpg)")
    dbapi_connection.rollback()
    dbapi_connection.run_async(lambda connection: connection.execute(RESET_BUSINESS))


def create_api_engine(
    url: str,
    *,
    environment: Environment | None = None,
    **pool_options: float,
) -> AsyncEngine:
    """The API's engine (ADR 0009): a pool of `vectapilot_app` connections that each reset the
    business when they return (`reset_business_on_return`). `hide_parameters`: a database error's
    text never carries the bound values (document text, vectors) into a log or a traceback.
    `pool_options` (`pool_size`, `max_overflow`, `pool_timeout`): the API passes its settings
    (M10 PR 6, D16 (a)); the trace writer, the ops report and tests a pool of one.

    `environment` (M10 PR 5): the process's own `Settings.environment`; every new connection then
    checks the database's marker first (`check_deployment_on_connect`). Every caller in `src`
    passes it (a static test), except `evalrun/` (M3's fenced window), whose entry check reads the
    marker instead (`require_marked_for`). None is for tests and that one path only.

    With an environment, the URL's transport is checked first (M10 PR 6, `require_tls`)."""
    if environment is not None:
        require_tls(url, environment)
    engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True, **pool_options)
    # Pool events attach to the sync engine; an AsyncEngine refuses them.
    event.listen(engine.sync_engine, "reset", reset_business_on_return)
    if environment is not None:
        check_deployment_on_connect(engine, environment)
    return engine


# ── The database's deployment marker (M10 PR 5, ADR 0021 decision 3; ananya B1) ──────────────

DEPLOYMENT_MARKER: Final = "vectapilot.deployment"
"""The marker's name. Since 2026-12-11 (shesha) the marker is the database's comment, written by
provisioning as `COMMENT ON DATABASE <db> IS 'vectapilot.deployment=<environment>'`
(`db_provision`): a database-level custom parameter needs a superuser or `GRANT SET ON PARAMETER`
(SQLSTATE 42501 for a NOSUPERUSER owner, proved by PR 5's S1 test), and a comment needs only
ownership. Any role reads it, and no session setting can mask it (zara's Q7, N6)."""
MARKER_PREFIX: Final = f"{DEPLOYMENT_MARKER}="
READ_DEPLOYMENT: Final = (
    "SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d"
    " WHERE d.datname = current_database()"
)
"""The database's comment: NULL when it has none."""
ENVIRONMENTS: Final = frozenset(get_args(Environment))


def marker_comment(environment: str) -> str:
    """The exact comment provisioning writes for `environment` (`parse_marker` reads it back)."""
    return f"{MARKER_PREFIX}{environment}"


DEPLOYMENT_MISMATCH: Final = (
    "the database's deployment marker (vectapilot.deployment) does not match"
    " VECTAPILOT_ENVIRONMENT: refused before any statement (ADR 0021; an unmarked database is"
    " local, test or ci, and a marked one only its own environment's)"
)
"""Fixed text (R7): it names the marker and the variable, never the marker's value."""
FOREIGN_COMMENT: Final = (
    "the database has a comment that is not a deployment marker"
    " (vectapilot.deployment=<environment>): refused, never read as unmarked (ADR 0021);"
    " nothing was changed"
)
"""Fixed text (R7): never the comment itself."""
MARKER_UNREAD: Final = (
    "the database's deployment marker (vectapilot.deployment) could not be read: a marker that"
    " cannot be read is not a match"
)
"""Fixed text (R7): the error's class name follows in parentheses, never its message or a URL."""


class DeploymentMismatch(UnsafeDatabaseRole):
    """The database belongs to another environment than this process's. A subclass of
    `UnsafeDatabaseRole`, so every caller that already stops on an unsafe database stops here."""


class MarkerUnread(DeploymentMismatch):
    """The marker could not be read (a connection error or a timeout): refused as a mismatch."""


class ForeignComment(MarkerUnread):
    """The database's comment is neither empty nor exactly one of our markers: refused in every
    environment (fail closed: a foreign comment is never "unmarked"), and never overwritten."""


class InsecureTransport(DeploymentMismatch):
    """M10 PR 6 (D15 (a'), ananya m6): a database URL without the transport its environment
    requires (`require_tls`), refused before any connection. A subclass of `DeploymentMismatch`,
    so every owner CLI that refuses a mismatch refuses this with its fixed text, and `create_app`
    stops (an `UnsafeDatabaseRole`). Fixed text from `transport`: never the URL."""


def require_tls(url: str, environment: str) -> None:
    """Raise `InsecureTransport` unless `url` fits `environment`: in
    `PLAIN_TRANSPORT_ENVIRONMENTS` a host of this machine or the compose stack
    (`transport.postgres_local_problem`, zara's N3); elsewhere `ssl=verify-full` and nothing else
    in the query (`transport.postgres_tls_problem`; S1, and S3 decided by shesha 2026-12-11: the
    API's own URL too). Raised outside any `except`, so nothing (and no URL) is chained to it.

    Ledger N8 (zara's runbook review S6, 2026-12-17): elsewhere the process's environment must
    not hold `SSLKEYLOGFILE` either (`transport.postgres_key_log_problem`: asyncpg would write
    every database TLS session key to it), read here at each call, so every path that connects
    inherits it: both engine constructors, `db_provision.require_transport` (provisioning,
    `deploy preflight`), `migrations/env.py` and `require_markers` (evalrun's entry check).
    N8's follow-up (2026-12-18): nor `PGSSLCRL`, `PGSSLMINPROTOCOLVERSION`,
    `PGSSLMAXPROTOCOLVERSION` or `OPENSSL_CONF` (`transport.postgres_tls_env_problem`), after the
    key log. Ledger N13 (2026-12-18), last: nor `~/.postgresql/root.crl` while `PGSSLCRL` is unset
    (`transport.postgres_root_crl_problem`: asyncpg loads it as `PGSSLCRL`; the home directory
    as asyncpg finds it, `pathlib.Path.home()`; inert in the image, which has none). Ledger N11
    (2026-12-21), after it: `PGSSLROOTCERT` set, absolute and naming a regular file whose every
    certificate matches `VECTAPILOT_DATABASE_CA_SHA256` (`transport.postgres_root_cert_problem`;
    the file read once, here). A deployed API's Settings report the same at `create_app`
    (`_transport_errors`)."""
    if environment in PLAIN_TRANSPORT_ENVIRONMENTS:
        problem = postgres_local_problem(url)
    else:
        problem = (
            postgres_tls_problem(url)
            or postgres_key_log_problem(os.environ)
            or postgres_tls_env_problem(os.environ)
            or postgres_root_crl_problem(os.environ)
            or postgres_root_cert_problem(os.environ)
        )
    if problem is not None:
        raise InsecureTransport(problem)


def parse_marker(comment: str | None) -> str | None:
    """The one parser of the database comment (every reader goes through it): None for an
    unmarked database (no comment, or ''), the environment for exactly
    `vectapilot.deployment=<environment>` with an environment of `Environment`, and
    `ForeignComment` for anything else: no trimming, no case folding."""
    if comment is None or comment == "":
        return None
    if comment.startswith(MARKER_PREFIX):
        environment = comment.removeprefix(MARKER_PREFIX)
        if environment in ENVIRONMENTS:
            return environment
    raise ForeignComment(FOREIGN_COMMENT)


def require_deployment(comment: str | None, environment: str) -> None:
    """Raise `DeploymentMismatch` unless the database's comment fits `environment` (this
    process's): an unmarked database only for local, test and ci; a marked one only for a
    deployed environment of the same name. Anything else, a `local` marker or a foreign comment
    included, is refused (fail closed)."""
    marker = parse_marker(comment)
    if marker is None:
        if environment in LOCAL_ENVIRONMENTS:
            return
    elif marker == environment and environment in DEPLOYED_ENVIRONMENTS:
        return
    raise DeploymentMismatch(DEPLOYMENT_MISMATCH)


def check_deployment_on_connect(engine: AsyncEngine, environment: Environment) -> None:
    """Read the marker on every new connection of `engine`, the first included, before the pool
    hands it to anyone, and refuse a mismatch (`require_deployment`).

    SQLAlchemy's pool `connect` event (2.1.4 `pool/base.py`, `_ConnectionRecord.__connect`):
    it runs after the dialect's own setup, an exception it raises reaches the caller of
    `engine.connect()` unchanged, and the connection it was given is closed then ("stranded by a
    failed connect event"), never pooled. So no statement of the caller's ever runs on a
    database marked for another environment. One round trip per new connection, not per query.
    """

    def check(dbapi_connection: DBAPIConnection, connection_record: ConnectionPoolEntry) -> None:
        if not isinstance(dbapi_connection, AdaptedConnection):
            raise TypeError("the deployment marker check needs an asyncio driver (asyncpg)")
        comment = dbapi_connection.run_async(
            lambda connection: connection.fetchval(READ_DEPLOYMENT)
        )
        require_deployment(comment, environment)

    event.listen(engine.sync_engine, "connect", check)


def create_command_engine(
    url: str,
    *,
    environment: Environment,
    connect_timeout_s: float | None = None,
    command_timeout_s: float | None = None,
) -> AsyncEngine:
    """A command's engine (M10 PR 5): the owner CLIs' and the guards scan's (which connects as the
    app role), hence not "owner" in the name. No pool (`NullPool`: one connection per use, closed
    after, so nothing carries over), `hide_parameters` as the API's, and the marker checked on
    connect for `environment`, the command's own `VECTAPILOT_ENVIRONMENT`.

    M10 PR 6 (ananya m6): the URL's transport is checked before the engine exists
    (`require_tls`), so no connection is ever opened without it: `ssl=verify-full` outside
    `PLAIN_TRANSPORT_ENVIRONMENTS`, and inside them a host of this machine or the compose stack.
    The marker is what binds the environment to the database: a shell that says `local` reaches
    only a local database, whose marker then refuses it if it is marked.

    Ledger E5 (zara's S2, shesha 2026-12-23): `connect_timeout_s` and `command_timeout_s` bound
    each connection attempt and each statement on the client (asyncpg's `timeout` and
    `command_timeout`, the marker's read included). Only the global stop passes them; without
    them the engine is built exactly as before (asyncpg's own defaults)."""
    require_tls(url, environment)
    timeouts: dict[str, float] = {}
    if connect_timeout_s is not None:
        timeouts["timeout"] = connect_timeout_s
    if command_timeout_s is not None:
        timeouts["command_timeout"] = command_timeout_s
    # Empty `connect_args` is SQLAlchemy's own default: the other commands' engines are unchanged.
    engine = create_async_engine(
        url, poolclass=NullPool, hide_parameters=True, connect_args=timeouts
    )
    check_deployment_on_connect(engine, environment)
    return engine


async def require_marked_for(
    urls: tuple[str, ...], environment: Environment, *, timeout_s: float
) -> None:
    """Connect once to each of `urls` with the marker check (`create_command_engine`) and close
    again, each within `timeout_s`: `DeploymentMismatch` for a database of another environment.
    For an entry check whose own engines carry no check (`evalrun`, M3's window). A connection
    error or a timeout propagates: the caller refuses, since a marker that cannot be read is not
    a match."""
    for url in urls:
        engine = create_command_engine(url, environment=environment)
        try:
            async with asyncio.timeout(timeout_s), engine.connect():
                pass
        finally:
            await engine.dispose()


def require_markers(urls: Sequence[str | None], environment: Environment, timeout_s: float) -> None:
    """The synchronous entry check for a command whose own engines carry no marker check
    (`evalrun`, fenced in M3's window: zara's PR 5 review, N4, moved it here): every URL given
    (None skipped) must be a database of `environment` (`require_marked_for`).
    `DeploymentMismatch` for another environment's database, `MarkerUnread` when it cannot
    tell."""
    given = tuple(url for url in urls if url is not None)
    try:
        asyncio.run(require_marked_for(given, environment, timeout_s=timeout_s))
    except DeploymentMismatch:
        raise
    except (OSError, SQLAlchemyError, TimeoutError) as error:
        raise MarkerUnread(f"{MARKER_UNREAD} ({type(error).__name__})") from None


@asynccontextmanager
async def business_transaction(
    engine: AsyncEngine, business_id: str, *, snapshot: bool = False, read_committed: bool = False
) -> AsyncIterator[AsyncConnection]:
    """A transaction in which only `business_id`'s rows exist. Commits on success, rolls back on
    an exception; either way the business setting ends with the transaction.

    The one place that sets the business. One business per transaction: never call `set_config`
    for another business inside it. The API goes through `Database.business_transaction`, which
    checks the role first; owner scripts and tests may call this directly.

    `snapshot` (M3 PR 4, hybrid search): the transaction's first statement is `SNAPSHOT`
    (REPEATABLE READ READ ONLY), then `set_config` as always, so every later statement reads one
    snapshot and none may write. Without it (every other caller): Postgres' default, READ
    COMMITTED, where each statement sees what was committed before it started.

    `read_committed` (M5 PR 3): the first statement sets READ COMMITTED explicitly instead of
    trusting the default (`READ_COMMITTED`). The two are exclusive: `ValueError`.
    """
    if snapshot and read_committed:
        raise ValueError("a transaction is either the snapshot or read committed")
    valid = parse_business_id(business_id)
    async with engine.begin() as connection:
        if snapshot:
            await connection.execute(_SNAPSHOT)
        elif read_committed:
            await connection.execute(_READ_COMMITTED)
        await connection.execute(_SET_BUSINESS, {"business_id": valid})
        yield connection


ROLE_TIMEOUTS: Final = text(
    "SELECT current_setting('statement_timeout') AS statement_timeout,"
    " current_setting('idle_in_transaction_session_timeout') AS idle_timeout"
)
"""The session's two server-side bounds, as the role's settings left them on connect: `'0'` is
off (M10 PR 6, zara's PR 6 review, S4)."""
ROLE_TIMEOUTS_MISSING: Final = (
    "the API's database role has no statement_timeout or no idle_in_transaction_session_timeout"
    " on this database (D16 (a)): run vectapilot-db-provision with this VECTAPILOT_ENVIRONMENT"
    " before the API starts"
)
"""Fixed text (R7): names the settings, never their values."""


def require_role_timeouts(statement_timeout: str, idle_timeout: str) -> None:
    """S4: raise `UnsafeDatabaseRole` when either bound is off (`'0'`)."""
    if statement_timeout == "0" or idle_timeout == "0":
        raise UnsafeDatabaseRole(ROLE_TIMEOUTS_MISSING)


SchemaCheck = Callable[[AsyncConnection], Awaitable[None]]
"""A check `Database.verify_role` runs on its own connection after the role passed (M10 PR 7:
the API's `deploy.schema.require_schema_head`). It raises `UnsafeDatabaseRole` to refuse."""


class Database:
    """The API's engine plus the role check that must pass before any business query.

    `require_role_timeouts` (M10 PR 6, S4): the check also refuses a role without the two
    server-side bounds provisioning sets outside `UNLIMITED_ROLE_ENVIRONMENTS` (`create_app`
    passes it for those environments), so a deployed API never runs on a database that was
    migrated but not provisioned.

    `schema_check` (M10 PR 7): the API passes `deploy.schema.require_schema_head`, so a database
    behind the image's head stops startup or, when the database was down then, fails the first
    business transaction closed. None (every other caller: owner commands, harnesses, the trace
    writer) runs the role check alone, exactly as before."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        require_role_timeouts: bool = False,
        schema_check: SchemaCheck | None = None,
    ) -> None:
        self.engine = engine
        self._require_role_timeouts = require_role_timeouts
        self._schema_check = schema_check
        self._role_verified = False

    @property
    def role_verified(self) -> bool:
        return self._role_verified

    async def verify_role(self) -> None:
        """Raise `UnsafeDatabaseRole` if the connection's role would skip RLS, or the connection
        starts with a business (`require_no_default_business`, checked after the role), or, with
        `require_role_timeouts`, a server-side bound is off (S4), or the schema check (if any)
        refuses, run last on a connection of its own. Checked once: until it passes, every call
        checks again."""
        if self._role_verified:
            return
        async with self.engine.connect() as connection:
            row = (await connection.execute(_ROLE_ATTRIBUTES)).one()
            timeouts = (
                (await connection.execute(ROLE_TIMEOUTS)).one()
                if self._require_role_timeouts
                else None
            )
        problems = role_problems(
            superuser=row.rolsuper,
            bypassrls=row.rolbypassrls,
            member_of_privileged=row.member_of_privileged,
            owns_relations=row.owns_relations,
        )
        if problems:
            raise UnsafeDatabaseRole(
                f"the API's database role {', '.join(problems)}: row-level security would not"
                f" apply. Connect as {APP_ROLE} (VECTAPILOT_DATABASE_URL, ADR 0009)"
            )
        require_no_default_business(row.session_business)
        if timeouts is not None:
            require_role_timeouts(timeouts.statement_timeout, timeouts.idle_timeout)
        if self._schema_check is not None:
            async with self.engine.connect() as connection:
                await self._schema_check(connection)
        self._role_verified = True

    async def verify_role_at_startup(self, timeout_s: float) -> None:
        """`verify_role`, but a database that is down or slow defers the check instead of
        stopping startup: liveness must not depend on the database (`/readyz` reports it), and
        `business_transaction` runs the check before the first business query anyway."""
        try:
            async with asyncio.timeout(timeout_s):
                await self.verify_role()
        except (TimeoutError, OSError, SQLAlchemyError) as error:
            logger.warning("database_role_check_deferred", extra={"reason": type(error).__name__})

    @asynccontextmanager
    async def business_transaction(
        self, business_id: str, *, snapshot: bool = False, read_committed: bool = False
    ) -> AsyncIterator[AsyncConnection]:
        """`business_transaction(self.engine, business_id, ...)` once the role check has
        passed."""
        valid = parse_business_id(business_id)  # before the database: a bad id costs no query
        await self.verify_role()
        async with business_transaction(
            self.engine, valid, snapshot=snapshot, read_committed=read_committed
        ) as connection:
            yield connection

    async def business_exists(self, business_id: str) -> bool:
        """Whether the registry holds `business_id`. RLS shows only that row, and the query also
        names it (defence in depth)."""
        async with self.business_transaction(business_id) as connection:
            result = await connection.execute(_BUSINESS_EXISTS, {"business_id": business_id})
            return bool(result.scalar_one())
