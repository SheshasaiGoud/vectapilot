"""The preflight's reads (M10 PR 7; ADR 0021 D9 (a), D10 (a)): facts from the target database, as
the owner and as the app role, then `checks` decides.

**Read-only by construction.** Every new connection first sets, for its session,
`default_transaction_read_only = on` (Postgres refuses any write, SQLSTATE 25006) and a
`statement_timeout` (`read_only_on_connect`, a pool `connect` event as `db`'s marker check, so no
connect-time options: tests/test_environments.py keeps those to the db modules); the model check's
transactions are also `REPEATABLE READ READ ONLY` snapshots. The whole run, connecting included,
is bounded by `PREFLIGHT_TIMEOUT_S`. No statement changes a role, a table, a setting or the
marker.

**Its own engines, without the marker listener.** Every other command's engine refuses an
unmarked database on a deployed environment (`db.create_command_engine`), but a first deploy's
database is unmarked until provisioning runs after the upgrade. So the preflight reads the
marker itself and reports it as one check (`checks.marker_finding`): a mismatch is a miss, and
nothing here writes.

**The app role's connection** (the API's URL, `VECTAPILOT_DATABASE_URL`, which must log in as
`vectapilot_app`: `db_provision.app_password`) answers what only that role can: its
`search_path` with USAGE, and whether it may read `alembic_version`. On a first deploy it cannot
log in yet (provisioning gives it a password), which is pending, not a miss.

**Business ids come from the image's corpus manifests** (`corpus_dir/<id>/manifest.json`): an
owner without BYPASSRLS cannot list `businesses` (FORCE RLS), so each count runs in that
business's own transaction.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import event, text
from sqlalchemy.engine.interfaces import AdaptedConnection, DBAPIConnection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import ConnectionPoolEntry, NullPool

from vectapilot_api.db import APP_ROLE, READ_DEPLOYMENT, business_transaction, parse_business_id
from vectapilot_api.deploy.catalog import BUSINESS_RELATIONS
from vectapilot_api.deploy.checks import (
    SERVER_MAJOR,
    VECTOR_EXTENSION,
    AppSession,
    DatabaseFacts,
    Finding,
    HoldCount,
    LocaleFacts,
    Mode,
    ModelCount,
    OwnerFacts,
    Relation,
    RoleFacts,
    ServerFacts,
    app_revision_finding,
    app_role_finding,
    locale_findings,
    m11_hold_finding,
    marker_finding,
    model_findings,
    owner_findings,
    probe_findings,
    revision_finding,
    rls_finding,
    server_findings,
    vector_path_finding,
)
from vectapilot_api.deploy.schema import read_schema_revision
from vectapilot_api.deploy.textprobe import PROBE_SQL, PROBES
from vectapilot_api.evalset.corpus import CORPUS_MANIFEST_FILE, CorpusError, load_corpus_manifest

PREFLIGHT_TIMEOUT_S: Final = 120.0
"""The whole run [proposal, not a measurement]."""
STATEMENT_TIMEOUT_MS: Final = 30_000
"""Each statement [proposal]."""
READ_ONLY_SESSION: Final = (
    f"SET default_transaction_read_only = on; SET statement_timeout = {STATEMENT_TIMEOUT_MS}"
)
"""What every preflight connection runs first (`read_only_on_connect`): two statements in one
simple-protocol round trip (asyncpg's `execute` without arguments)."""
MAX_MANIFEST_BYTES: Final = 1_000_000
"""A manifest larger than this is refused unread [proposal]."""

SERVER: Final = text(
    "SELECT current_setting('server_version_num')::int AS version_num,"
    " current_setting('server_encoding') AS server_encoding,"
    " (SELECT e.extversion FROM pg_catalog.pg_extension e WHERE e.extname = :vector)"
    " AS vector_version,"
    " (SELECT n.nspname::text FROM pg_catalog.pg_extension e"
    "  JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace"
    "  WHERE e.extname = :vector) AS vector_schema,"
    " array(SELECT c.cfgname::text FROM pg_catalog.pg_ts_config c"
    "  WHERE c.cfgnamespace = 'pg_catalog'::regnamespace) AS configs"
)
"""`vector_schema` is the bare `nspname` (ananya N4), as `current_schemas` lists names:
`regnamespace::text` would quote one that needs quotes, and the two would never compare equal."""
LOCALE: Final = text(
    "SELECT d.datlocprovider::text AS provider, d.datcollate AS collate, d.datctype AS ctype,"
    " d.datlocale AS locale, d.datcollversion AS collversion,"
    " pg_catalog.pg_database_collation_actual_version(d.oid) AS actual_collversion"
    " FROM pg_catalog.pg_database d WHERE d.datname = current_database()"
)
"""PostgreSQL 17+ columns (`datlocale`): read only when the server is major 18."""
# Can SET ROLE to a superuser or BYPASSRLS role (`db._ROLE_ATTRIBUTES`' test), written out in
# both queries (an f-string with SELECT reads to S608 as a query built from input).
OWNER: Final = text(
    "SELECT r.rolsuper, r.rolbypassrls, r.rolcreaterole,"
    " EXISTS (SELECT 1 FROM pg_catalog.pg_roles p"
    "  WHERE (p.rolsuper OR p.rolbypassrls) AND p.oid <> r.oid"
    "  AND pg_catalog.pg_has_role(r.oid, p.oid, 'MEMBER')) AS member_of_privileged,"
    " d.datdba = r.oid AS owns_database,"
    " (SELECT bool_or(m.admin_option) FROM pg_catalog.pg_auth_members m"
    "  JOIN pg_catalog.pg_roles a ON a.oid = m.roleid"
    "  WHERE a.rolname = :app AND m.member = r.oid) AS admin_option,"
    " EXISTS (SELECT 1 FROM pg_catalog.pg_roles a WHERE a.rolname = :app) AS app_exists"
    " FROM pg_catalog.pg_roles r, pg_catalog.pg_database d"
    " WHERE r.rolname = current_user AND d.datname = current_database()"
)
APP_ROLE_FACTS: Final = text(
    "SELECT r.rolsuper, r.rolbypassrls,"
    " EXISTS (SELECT 1 FROM pg_catalog.pg_roles p"
    "  WHERE (p.rolsuper OR p.rolbypassrls) AND p.oid <> r.oid"
    "  AND pg_catalog.pg_has_role(r.oid, p.oid, 'MEMBER')) AS member_of_privileged"
    " FROM pg_catalog.pg_roles r WHERE r.rolname = :app"
)
VERSION_TABLE: Final = text("SELECT to_regclass('alembic_version') IS NOT NULL")
"""Resolved as Alembic resolves it (the connection's search_path), so `read_schema_revision`
then reads the same table."""
APP_SESSION: Final = text("SELECT current_user AS role, current_schemas(false)::text[] AS schemas")
MODEL_COUNTS: Final = text(
    "SELECT count(*) AS total, count(*) FILTER (WHERE embedding_model <> :model) AS other"
    " FROM chunks WHERE business_id = :business_id"
)
"""Both counts in one statement (ananya S1), so they come from one snapshot."""
_PROBE: Final = text(PROBE_SQL)
HOLD_COLUMNS: Final = text(
    "SELECT count(*) = 2 FROM pg_catalog.pg_attribute"
    " WHERE attrelid = to_regclass('business_switches')"
    " AND attname IN ('m11_hold', 'm11_hold_since') AND attnum > 0 AND NOT attisdropped"
)
"""Whether migration 0020's two columns exist (a database being deployed may be older)."""
OPEN_HOLD: Final = text(
    "SELECT count(*) FROM business_switches WHERE business_id = :business_id AND m11_hold = 'open'"
)
"""One business's open hold (0 or 1), in its own snapshot: a count, never which (ledger N10)."""


class PreflightError(RuntimeError):
    """The preflight could not run (fixed text: never a URL or a value read)."""


@dataclass(frozen=True)
class Target:
    """What the preflight checks, besides the database."""

    environment: str
    mode: Mode
    after_migrate: bool
    model: str
    """The configured embedding model (`embeddings.catalog`'s resolution of Settings)."""
    corpus_dir: Path | None


def read_only_on_connect(
    dbapi_connection: DBAPIConnection, connection_record: ConnectionPoolEntry
) -> None:
    """SQLAlchemy's pool `connect` event (as `db.check_deployment_on_connect`): runs before the
    pool hands the new connection to anyone, outside any transaction, so the settings hold for
    the session. An exception closes the connection unused."""
    if not isinstance(dbapi_connection, AdaptedConnection):
        raise TypeError("the preflight needs an asyncio driver connection (asyncpg)")
    dbapi_connection.run_async(lambda connection: connection.execute(READ_ONLY_SESSION))


def preflight_engine(url: str) -> AsyncEngine:
    """A read-only engine (module docstring): no pool, bound values hidden, every transaction
    READ ONLY, every statement bounded."""
    engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
    event.listen(engine.sync_engine, "connect", read_only_on_connect)
    return engine


def manifest_businesses(corpus_dir: Path) -> tuple[str, ...]:
    """The business ids of the image's corpus manifests, sorted: each folder's
    `manifest.json`, whose `business_id` must be the folder's name. `CorpusError` otherwise."""
    if not corpus_dir.is_dir():
        raise CorpusError("the corpus folder (VECTAPILOT_CORPUS_DIR) is missing")
    found: list[str] = []
    for folder in sorted(path for path in corpus_dir.iterdir() if path.is_dir()):
        path = folder / CORPUS_MANIFEST_FILE
        if not path.is_file():
            continue
        where = f"{folder.name}/{CORPUS_MANIFEST_FILE}"
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise CorpusError(f"{where} is larger than {MAX_MANIFEST_BYTES} bytes")
        manifest = load_corpus_manifest(path.read_text("utf-8"), where=where)
        if manifest.business_id != folder.name:
            raise CorpusError(f"{where} names another business than its folder")
        found.append(parse_business_id(manifest.business_id))
    return tuple(found)


async def read_server(connection: AsyncConnection) -> ServerFacts:
    row = (await connection.execute(SERVER, {"vector": VECTOR_EXTENSION})).one()
    return ServerFacts(
        version_num=int(row.version_num),
        server_encoding=str(row.server_encoding),
        vector_version=row.vector_version,
        vector_schema=row.vector_schema,
        configs=frozenset(row.configs),
    )


async def read_locale(connection: AsyncConnection) -> LocaleFacts:
    row = (await connection.execute(LOCALE)).one()
    return LocaleFacts(
        provider=str(row.provider),
        collate=row.collate,
        ctype=row.ctype,
        locale=row.locale,
        collversion=row.collversion,
        actual_collversion=row.actual_collversion,
    )


async def read_probes(
    connection: AsyncConnection, configs: frozenset[str]
) -> list[tuple[str, str] | None]:
    """Each probe's outputs, in `PROBES`' order; None for one whose config is not in `configs`
    (`pg_catalog`'s, from `read_server`): never run, so never a 42704 (ananya S2)."""
    outputs: list[tuple[str, str] | None] = []
    for probe in PROBES:
        if probe.config not in configs:
            outputs.append(None)
            continue
        params = {"config": probe.config, "text": probe.text}
        row = (await connection.execute(_PROBE, params)).one()
        outputs.append((str(row.tsvector), str(row.tsquery)))
    return outputs


async def read_owner(connection: AsyncConnection) -> OwnerFacts:
    row = (await connection.execute(OWNER, {"app": APP_ROLE})).one()
    return OwnerFacts(
        superuser=row.rolsuper,
        bypassrls=row.rolbypassrls,
        member_of_privileged=row.member_of_privileged,
        createrole=row.rolcreaterole,
        owns_database=row.owns_database,
        admin_of_app=bool(row.admin_option) if row.app_exists else None,
    )


async def read_app_role(connection: AsyncConnection) -> RoleFacts | None:
    row = (await connection.execute(APP_ROLE_FACTS, {"app": APP_ROLE})).one_or_none()
    if row is None:
        return None
    return RoleFacts(row.rolsuper, row.rolbypassrls, row.member_of_privileged)


async def read_relations(connection: AsyncConnection) -> list[Relation]:
    rows = (await connection.execute(text(BUSINESS_RELATIONS))).all()
    return [Relation(r.name, r.kind, r.relrowsecurity, r.relforcerowsecurity) for r in rows]


async def read_database(connection: AsyncConnection) -> DatabaseFacts:
    comment = await connection.scalar(text(READ_DEPLOYMENT))
    revisions = None
    if await connection.scalar(VERSION_TABLE):
        revisions = (await read_schema_revision(connection)).revisions
    return DatabaseFacts(comment=comment, revisions=revisions)


async def read_app_session(connection: AsyncConnection) -> AppSession:
    row = (await connection.execute(APP_SESSION)).one()
    if row.role != APP_ROLE:  # app_password checked the URL; this is the server's word for it
        raise PreflightError(f"VECTAPILOT_DATABASE_URL did not log in as {APP_ROLE}")
    schemas = tuple(str(schema) for schema in row.schemas)
    revisions = (await read_schema_revision(connection)).revisions
    return AppSession(searchable_schemas=schemas, revisions=revisions)


async def count_models(
    engine: AsyncEngine, businesses: tuple[str, ...], model: str
) -> Mapping[str, ModelCount]:
    """Per business, in its own read-only snapshot (FORCE RLS binds the owner): its chunks in
    all and under another model than `model`. Counts only, never ids."""
    counts: dict[str, ModelCount] = {}
    for business_id in businesses:
        async with business_transaction(engine, business_id, snapshot=True) as connection:
            params = {"business_id": business_id, "model": model}
            row = (await connection.execute(MODEL_COUNTS, params)).one()
            counts[business_id] = ModelCount(total=int(row.total), other=int(row.other))
    return counts


async def count_open_holds(engine: AsyncEngine, businesses: tuple[str, ...]) -> HoldCount:
    """Per business, in its own read-only snapshot (FORCE RLS binds the owner): whether its
    database M11 hold is open. Summed: a count, never which."""
    opened = 0
    for business_id in businesses:
        async with business_transaction(engine, business_id, snapshot=True) as connection:
            opened += int(await connection.scalar(OPEN_HOLD, {"business_id": business_id}) or 0)
    return HoldCount(open=opened, of=len(businesses))


LOGIN_REFUSED_CLASS: Final = "28"
"""SQLSTATE class 28, invalid authorization: no such role, no LOGIN, or a wrong password."""


async def app_session(url: str) -> AppSession | None:
    """The app role's view, or None when it cannot log in (SQLSTATE class 28: a first deploy,
    before provisioning gives it a password): the checks decide whether that is pending or a
    miss. Any other error propagates."""
    engine = preflight_engine(url)
    try:
        async with engine.connect() as connection:
            return await read_app_session(connection)
    except DBAPIError as error:
        state = getattr(error.orig, "sqlstate", None)
        if isinstance(state, str) and state.startswith(LOGIN_REFUSED_CLASS):
            return None
        raise
    finally:
        await engine.dispose()


async def gather_findings(owner_url: str, app_url: str, target: Target) -> list[Finding]:
    """Every check's findings, in report order (module docstring), within
    `PREFLIGHT_TIMEOUT_S`."""
    async with asyncio.timeout(PREFLIGHT_TIMEOUT_S):
        return await _gather(owner_url, app_url, target)


async def _gather(owner_url: str, app_url: str, target: Target) -> list[Finding]:
    engine = preflight_engine(owner_url)
    try:
        async with engine.connect() as connection:
            server = await read_server(connection)
            on_major = server.version_num // 10_000 == SERVER_MAJOR
            locale = await read_locale(connection) if on_major else None
            probes = await read_probes(connection, server.configs)
            owner = await read_owner(connection)
            app_role = await read_app_role(connection)
            relations = await read_relations(connection)
            database = await read_database(connection)
            hold_columns = not database.fresh and bool(await connection.scalar(HOLD_COLUMNS))
        app = await app_session(app_url)
        counts: Mapping[str, ModelCount] | None = None
        holds: HoldCount | None = None
        if target.corpus_dir is not None:
            businesses = manifest_businesses(target.corpus_dir)
            fresh = database.fresh
            counts = {} if fresh else await count_models(engine, businesses, target.model)
            if hold_columns:
                holds = await count_open_holds(engine, businesses)
    finally:
        await engine.dispose()

    fresh, after = database.fresh, target.after_migrate
    findings = [
        marker_finding(database, target.environment, after_migrate=after),
        revision_finding(database, target.mode, after_migrate=after),
        *server_findings(server),
        vector_path_finding(server.vector_schema, app, fresh=fresh, after_migrate=after),
        *probe_findings(probes),
        *(locale_findings(locale) if locale is not None else []),
        *owner_findings(owner, fresh=fresh, after_migrate=after),
        app_role_finding(app_role, fresh=fresh, after_migrate=after),
        app_revision_finding(app, database, after_migrate=after),
        rls_finding(relations, fresh=fresh, after_migrate=after),
        *model_findings(
            counts, target.environment, model=target.model, fresh=fresh, after_migrate=after
        ),
        m11_hold_finding(holds, columns=hold_columns, fresh=fresh),
    ]
    return findings
