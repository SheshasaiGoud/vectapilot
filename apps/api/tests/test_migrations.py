import importlib.util
import json
import re
import secrets
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Final, Literal, NamedTuple, cast, get_args, get_origin
from uuid import UUID

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import TextClause, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.catalog import load_key_indexes
from tests.conftest import integration
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.auth import store as auth_store
from vectapilot_api.auth import tokens as auth_tokens
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import APP_ROLE, PURGE_ROLE
from vectapilot_api.extraction import config as extraction_config
from vectapilot_api.extraction import routing as extraction_routing
from vectapilot_api.extraction import text as extraction_text
from vectapilot_api.extraction.prompt import EXTRACT_PROMPT_VERSION
from vectapilot_api.extraction.service import STORED_VALUE_MAX
from vectapilot_api.extraction.signals import EXTRACTION_RULES_VERSION, SPAN_MAX
from vectapilot_api.handoffs import store as handoff_store
from vectapilot_api.ingestion.language_map import (
    FALLBACK_CONFIG,
    TEXT_SEARCH_CONFIGS,
    text_search_config,
)
from vectapilot_api.intents.policy import Priority

API_ROOT = Path(__file__).resolve().parents[1]
VERSIONS = API_ROOT / "migrations" / "versions"
MIGRATION_0002 = VERSIONS / "0002_app_role_and_business_tables.py"
MIGRATION_0004 = VERSIONS / "0004_one_approved_version_per_source.py"
MIGRATION_0005 = VERSIONS / "0005_chunk_full_text_columns.py"
MIGRATION_0017 = VERSIONS / "0017_purge_role.py"
"""M10 PR 11: the purge role's policies name `expires_at` on the trace tables, the turns, the
ratings and `extractions`, so a round trip through 0007, 0009 or 0012 steps down through 0017 first
and back up through it last, as alembic would."""
MIGRATION_0018 = VERSIONS / "0018_purge_blanks_handoff_text.py"
"""M10 E3b: 0018's privileges and policies on `handoffs` name the purge role, so 0017's downgrade
(which drops the role) needs 0018's first: every round trip through 0017 steps through 0018 too
(`purge_role_steps`), and 0008's and 0009's (whose downgrades drop `handoffs`) as well."""
MIGRATION_0019 = VERSIONS / "0019_handoff_client_group.py"
"""M10 N5: 0019's column, grants and altered policy on `handoffs` name 0018's policy and 0017's
role, so every round trip through 0017 or 0018 steps through 0019 first and last too
(`purge_role_steps`), and with them 0008's and 0009's."""
COLUMNS_ADDED_0019: Final = {"handoffs": {"client_group"}}
"""M10 N5: the hand-off's network key (tests/test_migration_0019.py)."""
MIGRATION_0020 = VERSIONS / "0020_m11_hold.py"
"""M10 N10: 0020's trigger on every table the purge role may change and its column grant to the
purge role on `business_switches` name 0017's role, so every round trip through 0017 steps
through 0020 first and last too (`purge_role_steps`; 0017's downgrade drops the role)."""


def load_migration(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migration_0002() -> ModuleType:
    return load_migration(MIGRATION_0002)


def migration_0004() -> ModuleType:
    return load_migration(MIGRATION_0004)


def migration_0017() -> ModuleType:
    return load_migration(MIGRATION_0017)


def migration_0018() -> ModuleType:
    return load_migration(MIGRATION_0018)


def migration_0019() -> ModuleType:
    return load_migration(MIGRATION_0019)


def migration_0020() -> ModuleType:
    return load_migration(MIGRATION_0020)


def purge_role_steps() -> SimpleNamespace:
    """0017 to 0020 as one step, as alembic would step through them: down 0020, 0019, 0018 then
    0017, up 0017, 0018, 0019 then 0020 (`MIGRATION_0018`, `MIGRATION_0019`, `MIGRATION_0020`)."""
    steps = (migration_0017(), migration_0018(), migration_0019(), migration_0020())
    return SimpleNamespace(
        DOWNGRADE=tuple(statement for step in reversed(steps) for statement in step.DOWNGRADE),
        UPGRADE=tuple(statement for step in steps for statement in step.UPGRADE),
    )


def policies_added_0018() -> frozenset[tuple[str, str]]:
    """M10 E3b: 0018's two restrictive policies on `handoffs` (0009's tests leave them out)."""
    module = migration_0018()
    return frozenset((module.TABLE, policy) for policy in (module.BLANK_POLICY, module.SEE_POLICY))


def policies_added_0017() -> frozenset[tuple[str, str]]:
    """M10 PR 11: 0017's restrictive policy on each listed table (earlier migrations' tests leave
    it out of their own policy lists)."""
    module = migration_0017()
    return frozenset((table, module.POLICY) for table in module.PURGED_TABLES)


def migration_0005() -> ModuleType:
    return load_migration(MIGRATION_0005)


def test_migration_history_has_a_single_head() -> None:
    # Two branches adding migrations in parallel can fork the history; Alembic then refuses to
    # `upgrade head`. Catch that in CI instead of on deploy.
    scripts = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))

    assert len(scripts.get_heads()) == 1


@integration
@pytest.mark.anyio
async def test_migrations_enable_pgvector() -> None:
    settings = Settings()
    engine = create_async_engine(str(settings.database_url.get_secret_value()))
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            version = result.scalar_one_or_none()
    finally:
        await engine.dispose()

    assert version is not None, "pgvector missing — run `alembic upgrade head` first"


@integration
@pytest.mark.anyio
async def test_the_downgrade_drops_only_a_role_the_upgrade_created() -> None:
    # Migration 0002's own role SQL, on two throwaway roles: one it creates, one that existed
    # before it. Red if the downgrade drops unconditionally (both gone) or the upgrade stops
    # marking the role it creates (both stay).
    module = migration_0002()
    created = f"vectapilot_test_{secrets.token_hex(4)}"
    existing = f"{created}_existing"
    roles = text("SELECT rolname FROM pg_roles WHERE rolname IN (:created, :existing)")
    engine = create_async_engine(str(MigrationSettings().migration_database_url.get_secret_value()))
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(f"CREATE ROLE {existing} NOLOGIN")
        async with engine.begin() as connection:
            for role in (created, existing):
                await connection.execute(text(module.create_role_sql(role)))
        async with engine.begin() as connection:
            before = set(
                await connection.scalars(roles, {"created": created, "existing": existing})
            )
            for role in (created, existing):
                await connection.execute(text(module.drop_role_sql(role)))
            after = set(await connection.scalars(roles, {"created": created, "existing": existing}))
    finally:
        async with engine.begin() as connection:
            for role in (created, existing):
                await connection.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        await engine.dispose()

    assert before == {created, existing}
    assert after == {existing}


# ── Migration 0004: one approved version per source (ADR 0010) ──────────────────────────────


class RecordingOp:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def execute(self, statement: str) -> None:
        self.executed.append(statement)


def test_migration_0004_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0004()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0004", "0003")


def test_migration_0004s_index_starts_with_business_id_and_its_error_names_no_data() -> None:
    module = migration_0004()

    assert module.CREATE_INDEX == (
        "CREATE UNIQUE INDEX documents_one_approved_version"
        " ON documents (business_id, source_id) WHERE status = 'approved'"
    )
    assert module.CREATE_INDEX in module.UPGRADE[0]
    # Postgres' own error (it prints the duplicated key) is replaced, not passed on.
    assert "EXCEPTION WHEN unique_violation THEN" in module.UPGRADE[0]
    assert f"RAISE EXCEPTION '{module.DUPLICATES_FOUND}'" in module.UPGRADE[0]
    # Inside RAISE '...': a quote would end the literal, a percent sign is a placeholder.
    assert "'" not in module.DUPLICATES_FOUND and "%" not in module.DUPLICATES_FOUND
    assert module.DOWNGRADE == ("DROP INDEX documents_one_approved_version",)
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


INDEX_EXISTS: Final = text(
    "SELECT count(*) FROM pg_catalog.pg_indexes"
    " WHERE tablename = 'documents' AND indexname = 'documents_one_approved_version'"
)


@asynccontextmanager
async def owner_rolled_back() -> AsyncIterator[AsyncConnection]:
    """An owner connection whose every change, DDL included, is undone at the end."""
    engine = create_async_engine(
        str(MigrationSettings().migration_database_url.get_secret_value()), poolclass=NullPool
    )
    try:
        async with engine.connect() as connection:
            try:
                yield connection
            finally:
                await connection.rollback()
    finally:
        await engine.dispose()


@integration
@pytest.mark.anyio
async def test_migration_0004_downgrades_and_upgrades() -> None:
    # CI ran `alembic upgrade head` before the tests: the index is there. Its own downgrade and
    # upgrade SQL, in one transaction that is rolled back (Postgres DDL is transactional).
    module = migration_0004()
    async with owner_rolled_back() as connection:
        assert await connection.scalar(INDEX_EXISTS) == 1
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        assert await connection.scalar(INDEX_EXISTS) == 0
        for statement in module.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        keys = {key.name: key for key in await load_key_indexes(connection)}

    index = keys[module.INDEX]
    assert (index.columns, index.predicate) == (
        ("business_id", "source_id"),
        "(status = 'approved'::text)",
    )


@integration
@pytest.mark.anyio
async def test_migration_0004_refuses_two_approved_versions_without_naming_them() -> None:
    # A database from before 0004 with two approved versions of one source: the upgrade stops
    # with the fixed message, never Postgres' "Key (business_id, source_id)=(...)" detail.
    module = migration_0004()
    business = f"mig-test-{secrets.token_hex(4)}"
    source = f"source-{secrets.token_hex(4)}"
    insert = text(
        "INSERT INTO documents (business_id, source_id, version, title, source_type,"
        " content_kind, language, status, audience, content_sha256)"
        " VALUES (:b, :s, :v, 'Two approved', 'markdown', 'faq', 'en', 'approved', 'public',"
        " repeat('a', 64))"
    )
    async with owner_rolled_back() as connection:
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": business}
        )
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        for version in ("1", "2"):
            await connection.execute(insert, {"b": business, "s": source, "v": version})
        with pytest.raises(DBAPIError) as refused:
            for statement in module.UPGRADE:
                await connection.execute(text(statement))  # as op.execute does

    message = str(refused.value.orig)
    assert module.DUPLICATES_FOUND in message
    assert business not in message and source not in message
    assert getattr(refused.value.orig, "sqlstate", None) == "23505"


# ── Migration 0005: the full-text columns on chunks (ADR 0014, M3 PR 2) ─────────────────────


def test_migration_0005_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0005()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0005", "0004")


def test_migration_0005s_statements_are_the_decided_ones() -> None:
    module = migration_0005()

    # Backfill before NOT NULL, and tsv last: one rewrite, from the backfilled config.
    assert module.UPGRADE == (
        "ALTER TABLE chunks ADD COLUMN ts_config regconfig",
        module.BACKFILL,
        "ALTER TABLE chunks ALTER COLUMN ts_config SET NOT NULL",
        "ALTER TABLE chunks ADD COLUMN tsv tsvector"
        " GENERATED ALWAYS AS (to_tsvector(ts_config, content)) STORED",
    )
    assert module.BACKFILL == (
        "UPDATE chunks AS c SET ts_config = CAST(CASE lower(split_part(d.language, '-', 1))"
        " WHEN 'en' THEN 'english' WHEN 'hi' THEN 'hindi' ELSE 'simple' END AS regconfig)"
        " FROM documents AS d WHERE d.business_id = c.business_id AND d.id = c.document_id"
    )
    assert module.DOWNGRADE == (
        "ALTER TABLE chunks DROP COLUMN tsv",
        "ALTER TABLE chunks DROP COLUMN ts_config",
    )
    # No index (D6), so nothing that could need CONCURRENTLY; no default on ts_config.
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        assert "INDEX" not in statement and "DEFAULT" not in statement, statement
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def written_out_language_maps() -> list[tuple[str, ModuleType]]:
    """Every migration that writes the language map out (`LANGUAGE_MAP`), oldest first."""
    found = []
    for path in sorted(VERSIONS.glob("[0-9][0-9][0-9][0-9]_*.py")):
        module = load_migration(path)
        if hasattr(module, "LANGUAGE_MAP"):
            found.append((path.name, module))
    return found


def test_the_newest_written_out_language_map_is_the_platform_map() -> None:
    # A stored tsv does not follow a map change (ADR 0014): red when the map changes without a
    # migration that backfills with the new copy.
    maps = written_out_language_maps()
    assert maps and maps[0][0] == MIGRATION_0005.name
    name, newest = maps[-1]

    assert dict(newest.LANGUAGE_MAP) == dict(TEXT_SEARCH_CONFIGS), name
    assert newest.FALLBACK == FALLBACK_CONFIG, name


CHUNK_COLUMNS: Final = text(
    "SELECT a.attname::text AS name, format_type(a.atttypid, a.atttypmod) AS type,"
    " a.attnotnull, a.attgenerated::text AS generated, a.atthasdef,"
    " pg_get_expr(d.adbin, d.adrelid) AS expression"
    " FROM pg_catalog.pg_attribute a"
    " LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
    " WHERE a.attrelid = 'chunks'::regclass AND a.attname IN ('ts_config', 'tsv')"
    " AND NOT a.attisdropped ORDER BY 1"
)
INDEXES_ON_TSV: Final = text(
    "SELECT count(*) FROM pg_catalog.pg_indexes"
    " WHERE tablename = 'chunks' AND indexdef LIKE '%tsv%'"
)
COLUMNS_AT_0005: Final = [
    # name, type, NOT NULL, generated ('' none, 's' stored), has a default/expression, expression
    ("ts_config", "regconfig", True, "", False, None),
    ("tsv", "tsvector", False, "s", True, "to_tsvector(ts_config, content)"),
]


async def chunk_columns(connection: AsyncConnection) -> list[tuple[object, ...]]:
    return [tuple(row) for row in (await connection.execute(CHUNK_COLUMNS)).all()]


@integration
@pytest.mark.anyio
async def test_migration_0005_downgrades_and_upgrades() -> None:
    # CI ran `alembic upgrade head` before the tests: the columns are there. Their own downgrade
    # and upgrade SQL, in one transaction that is rolled back.
    module = migration_0005()
    async with owner_rolled_back() as connection:
        assert await chunk_columns(connection) == COLUMNS_AT_0005
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        assert await chunk_columns(connection) == []
        for statement in module.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        assert await chunk_columns(connection) == COLUMNS_AT_0005
        assert await connection.scalar(INDEXES_ON_TSV) == 0  # no GIN index (D6)


@integration
@pytest.mark.anyio
async def test_migration_0005s_sql_rule_is_the_maps_rule() -> None:
    module = migration_0005()
    tags = ["en", "en-IN", "EN", "hi", "hi-Latn", "hi-Deva-IN", "te", "te-IN", "fr", "und", "eng"]
    statement = text(
        f"SELECT tag, CAST({module.config_for('tag')} AS regconfig)::text AS config"  # noqa: S608
        " FROM unnest(CAST(:tags AS text[])) AS t(tag)"
    )
    async with owner_rolled_back() as connection:
        rows = (await connection.execute(statement, {"tags": tags})).all()

    assert {row.tag: row.config for row in rows} == {tag: text_search_config(tag) for tag in tags}


# Rows as they were before 0005: no ts_config. The owner (a superuser here) skips RLS.
PRE_0005_DOCUMENT: Final = text(
    "INSERT INTO documents (business_id, source_id, version, title, source_type, content_kind,"
    " language, status, audience, content_sha256)"
    " VALUES (:b, :source_id, '1', 'Before 0005', 'markdown', 'faq', :language, 'approved',"
    " 'public', repeat('a', 64))"
    " RETURNING id"
)
PRE_0005_CHUNK: Final = text(
    "INSERT INTO chunks (business_id, document_id, chunk_index, content, embedding,"
    " embedding_model, embedding_dim)"
    " VALUES (:b, :document_id, :chunk_index, :content, CAST(:embedding AS vector), 'fake', 1024)"
)
VECTOR: Final = "[" + ",".join(["0"] * 1023 + ["1"]) + "]"
BACKFILLED: Final = text(
    "SELECT c.business_id, d.language, c.ts_config::text AS ts_config,"
    " c.tsv = to_tsvector(c.ts_config, c.content) AS tsv_matches"
    " FROM chunks c JOIN documents d ON d.business_id = c.business_id AND d.id = c.document_id"
    " WHERE c.business_id IN (:a, :b)"
    " ORDER BY c.business_id, d.language, c.chunk_index"
)
LANGUAGES_OF: Final = {
    "a": ("en", "hi", "te"),
    "b": ("en-IN", "hi-Latn", "fr"),
}
"""Each business's documents, one per language, two chunks each."""


async def plant_before_0005(connection: AsyncConnection) -> dict[str, str]:
    """Two fresh businesses with documents and chunks as 0004 left them; {letter: business id}."""
    businesses = {letter: f"mig-{letter}-{secrets.token_hex(4)}" for letter in LANGUAGES_OF}
    for letter, business in businesses.items():
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )
        for language in LANGUAGES_OF[letter]:
            document_id = await connection.scalar(
                PRE_0005_DOCUMENT, {"b": business, "source_id": language, "language": language}
            )
            for chunk_index in (0, 1):
                await connection.execute(
                    PRE_0005_CHUNK,
                    {
                        "b": business,
                        "document_id": document_id,
                        "chunk_index": chunk_index,
                        "content": f"Our fees, part {chunk_index}",
                        "embedding": VECTOR,
                    },
                )
    return businesses


@integration
@pytest.mark.anyio
async def test_migration_0005_backfills_every_businesss_rows_through_the_map() -> None:
    module = migration_0005()
    async with owner_rolled_back() as connection:
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))
        businesses = await plant_before_0005(connection)
        for statement in module.UPGRADE:
            await connection.execute(text(statement))
        rows = (await connection.execute(BACKFILLED, businesses)).all()

    expected = [
        (business, language, text_search_config(language), True)
        for letter, business in sorted(businesses.items(), key=lambda item: item[1])
        for language in sorted(LANGUAGES_OF[letter])
        for _ in (0, 1)
    ]
    assert [tuple(row) for row in rows] == expected
    assert {config for _, _, config, _ in expected} == {"english", "hindi", "simple"}


async def as_a_non_superuser_owner(connection: AsyncConnection, attributes: str) -> dict[str, str]:
    """Before 0005, with rows of two businesses; then documents and chunks owned by a fresh
    non-superuser role with `attributes`, acting as it with business a set (all rolled back)."""
    for statement in migration_0005().DOWNGRADE:
        await connection.execute(text(statement))
    businesses = await plant_before_0005(connection)
    owner = f"vectapilot_test_{secrets.token_hex(4)}"
    await connection.exec_driver_sql(f"CREATE ROLE {owner} NOLOGIN NOSUPERUSER {attributes}")
    for table in ("documents", "chunks"):
        await connection.exec_driver_sql(f"ALTER TABLE {table} OWNER TO {owner}")
    await connection.exec_driver_sql(f"SET LOCAL ROLE {owner}")
    await connection.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": businesses["a"]}
    )
    return businesses


@integration
@pytest.mark.anyio
async def test_migration_0005_under_force_rls_stops_at_not_null_on_a_hidden_row() -> None:
    # M10's owner is no superuser. Under FORCE RLS its backfill sees only business a; b's rows
    # stay NULL, and SET NOT NULL stops the migration instead of leaving them so.
    module = migration_0005()
    async with owner_rolled_back() as connection:
        businesses = await as_a_non_superuser_owner(connection, "NOBYPASSRLS")
        await connection.execute(text(module.ADD_TS_CONFIG))
        backfilled = await connection.execute(text(module.BACKFILL))
        # The premise, observed: no error, and only a's rows were updated (3 documents x 2
        # chunks); b's rows were hidden and skipped silently.
        assert backfilled.rowcount == 6
        with pytest.raises(DBAPIError) as refused:
            await connection.execute(text(module.SET_NOT_NULL))

    assert getattr(refused.value.orig, "sqlstate", None) == "23502"  # not_null_violation
    message = str(refused.value.orig)
    assert 'column "ts_config" of relation "chunks" contains null values' in message
    assert all(business not in message for business in businesses.values())


@integration
@pytest.mark.anyio
async def test_migration_0005_as_a_non_superuser_owner_with_bypassrls_backfills_everyone() -> None:
    # The fix the migration's docstring names, and the positive control for the test above: the
    # same owner change and business, with BYPASSRLS, upgrades and backfills both businesses.
    module = migration_0005()
    async with owner_rolled_back() as connection:
        businesses = await as_a_non_superuser_owner(connection, "BYPASSRLS")
        for statement in module.UPGRADE:
            await connection.execute(text(statement))
        rows = (await connection.execute(BACKFILLED, businesses)).all()

    assert {row.business_id for row in rows} == set(businesses.values())
    assert len(rows) == 12
    assert all(row.ts_config == text_search_config(row.language) for row in rows)


# ── Migration 0006: the sandbox and the tool tables (ADR 0016, M5 PR 1) ─────────────────────

MIGRATION_0006 = VERSIONS / "0006_sandbox_and_tool_tables.py"
TABLES_0006: Final = (
    "sandbox_slots",
    "sandbox_orders",
    "pending_actions",
    "sandbox_bookings",
    "sandbox_tickets",
    "tool_audit",
)


def migration_0006() -> ModuleType:
    return load_migration(MIGRATION_0006)


def test_migration_0006_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0006()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0006", "0005")


def test_migration_0006_puts_every_table_under_the_business_policy_and_grants_no_delete() -> None:
    module = migration_0006()

    assert module.TABLES == TABLES_0006
    assert module.APP_ROLE == APP_ROLE
    for table in TABLES_0006:
        for statement in module.row_security(table):
            assert statement in module.UPGRADE, statement
    grants = " ".join(module.GRANTS)
    assert "DELETE" not in grants and "TRUNCATE" not in grants and " ALL " not in grants
    assert module.DOWNGRADE == (
        "DROP TABLE tool_audit, sandbox_tickets, sandbox_bookings, pending_actions,"
        " sandbox_orders, sandbox_slots",
    )
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


SCHEMA_0006: Final = {
    "tables": text(
        "SELECT relname::text, relrowsecurity, relforcerowsecurity FROM pg_catalog.pg_class"
        " WHERE relname = ANY(CAST(:tables AS text[])) AND relkind = 'r' ORDER BY 1"
    ),
    "columns": text(
        "SELECT c.relname::text, a.attname::text, format_type(a.atttypid, a.atttypmod),"
        " a.attnotnull, pg_get_expr(d.adbin, d.adrelid)"
        " FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid"
        " LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
        " WHERE c.relname = ANY(CAST(:tables AS text[])) AND a.attnum > 0"
        " AND NOT a.attisdropped ORDER BY 1, 2"
    ),
    "constraints": text(
        "SELECT conrelid::regclass::text, conname::text, contype::text,"
        " pg_get_constraintdef(oid) FROM pg_catalog.pg_constraint"
        " WHERE conrelid::regclass::text = ANY(CAST(:tables AS text[])) ORDER BY 1, 2"
    ),
    "indexes": text(
        "SELECT tablename::text, indexname::text, indexdef FROM pg_catalog.pg_indexes"
        " WHERE tablename = ANY(CAST(:tables AS text[])) ORDER BY 1, 2"
    ),
    "policies": text(
        "SELECT tablename::text, policyname::text, permissive, roles::text[], cmd, qual,"
        " with_check FROM pg_catalog.pg_policies"
        " WHERE tablename = ANY(CAST(:tables AS text[])) ORDER BY 1, 2"
    ),
    "table_grants": text(
        "SELECT table_name::text, privilege_type::text FROM information_schema.role_table_grants"
        " WHERE grantee = :role AND table_name = ANY(CAST(:tables AS text[])) ORDER BY 1, 2"
    ),
    "column_grants": text(
        "SELECT table_name::text, column_name::text, privilege_type::text"
        " FROM information_schema.column_privileges"
        " WHERE grantee = :role AND privilege_type <> 'SELECT'"
        " AND table_name = ANY(CAST(:tables AS text[])) ORDER BY 1, 2, 3"
    ),
}


async def catalog_rows(
    connection: AsyncConnection, tables: Sequence[str]
) -> dict[str, list[tuple[object, ...]]]:
    """Everything about `tables`, as catalog rows: tables, columns, constraints, indexes,
    policies and the app role's grants (`SCHEMA_0006`'s queries)."""
    params = {"tables": list(tables), "role": APP_ROLE}
    return {
        name: [tuple(row) for row in (await connection.execute(query, params)).all()]
        for name, query in SCHEMA_0006.items()
    }


async def schema_0006(connection: AsyncConnection) -> dict[str, list[tuple[object, ...]]]:
    """Everything 0006 creates, as catalog rows."""
    return await catalog_rows(connection, TABLES_0006)


@integration
@pytest.mark.anyio
async def test_migration_0006_downgrades_and_upgrades_to_the_same_schema() -> None:
    # CI ran `alembic upgrade head`: the tables are there. Their own downgrade and upgrade SQL, in
    # one transaction that is rolled back; the catalog afterwards equals the one before, so the
    # database at head is exactly this file (grants and policies included). M9 PR 2: 0012 indexes
    # `tool_audit` and `pending_actions` by confirm trace id (PR 4's report), so it goes first and
    # comes back last, as alembic would step down and up through both. M10 PR 11: so does 0017
    # (its policies name 0012's expiry columns), and with it 0018 (E3b: it names 0017's role).
    module, latest, purge = migration_0006(), migration_0012(), purge_role_steps()
    async with owner_rolled_back() as connection:
        before = await schema_0006(connection)
        for statement in (*purge.DOWNGRADE, *latest.DOWNGRADE, *module.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        gone = await schema_0006(connection)
        for statement in (*module.UPGRADE, *latest.UPGRADE, *purge.UPGRADE):
            await connection.execute(text(statement))  # as op.execute does
        after = await schema_0006(connection)

    assert before["tables"] == [(table, True, True) for table in sorted(TABLES_0006)]
    assert all(rows == [] for rows in gone.values()), gone
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0006s_app_grants_are_the_decided_ones() -> None:
    module = migration_0006()
    async with owner_rolled_back() as connection:
        schema = await schema_0006(connection)

    assert set(schema["table_grants"]) == {(table, "SELECT") for table in TABLES_0006}
    expected = {
        ("pending_actions", "INSERT", module.ACTION_INSERT_COLUMNS),
        ("pending_actions", "UPDATE", module.ACTION_UPDATE_COLUMNS),
        ("sandbox_bookings", "INSERT", module.BOOKING_INSERT_COLUMNS),
        ("sandbox_bookings", "UPDATE", module.BOOKING_UPDATE_COLUMNS),
        ("sandbox_tickets", "INSERT", module.TICKET_INSERT_COLUMNS),
        ("tool_audit", "INSERT", module.AUDIT_INSERT_COLUMNS),
    }
    assert set(schema["column_grants"]) == {
        (table, column, privilege) for table, privilege, columns in expected for column in columns
    }
    # Never a column the database fills or only a confirm may set; a uuid key is never chosen
    # by the app (the canary's random-uuid exception relies on it), only a booking's text id.
    inserted = {(t, c) for t, c, p in schema["column_grants"] if p == "INSERT"}
    filled = {"created_at", "confirmed_at", "confirm_trace_id", "finished_at", "result"}
    assert not {c for _, c in inserted} & (filled | {"retired_by_action_id", "failure_reason"})
    assert {t for t, c in inserted if c == "id"} == {"sandbox_bookings"}
    restrictive = [p for p in schema["policies"] if p[2] == "RESTRICTIVE"]
    assert restrictive == [
        (
            table,
            "app_writes_are_actions",
            "RESTRICTIVE",
            [APP_ROLE],
            "INSERT",
            None,
            "(origin = 'action'::text)",
        )
        for table in ("sandbox_bookings", "sandbox_tickets")
    ]


# ── Migration 0007: the extraction tables (ADR 0017, M6 PR 3) ─────────────────────────────────

MIGRATION_0007 = VERSIONS / "0007_extraction_tables.py"
TABLES_0007: Final = ("extractions", "extraction_fields")
COLUMNS_0007: Final = {
    "extractions": {
        "business_id",
        "id",
        "kind",
        "template_version",
        "prompt_version",
        "rules_version",
        "status",
        "failure_reason",
        "file_sha256",
        "pages",
        "image_pages",
        "trace_id",
        "retention_days",
        "created_at",
        "expires_at",
    },
    "extraction_fields": {
        "business_id",
        "extraction_id",
        "field",
        "status",
        "level",
        "reasons",
        "value",
        "span",
        "page",
    },
}
"""D6 (a): metadata, and per field only the value, its page and a short span. No file, no text."""


def migration_0007() -> ModuleType:
    return load_migration(MIGRATION_0007)


def test_migration_0007_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0007()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0007", "0006")


def test_migration_0007_puts_both_tables_under_the_business_policy_and_grants_no_change() -> None:
    module = migration_0007()

    assert module.TABLES == TABLES_0007
    assert module.APP_ROLE == APP_ROLE
    for table in TABLES_0007:
        for statement in module.row_security(table):
            assert statement in module.UPGRADE, statement
        # Literal too: `row_security` comes from the same file, so a change to it passes above.
        for mode in ("ENABLE", "FORCE"):
            assert f"ALTER TABLE {table} {mode} ROW LEVEL SECURITY" in module.UPGRADE, table
    grants = " ".join(module.GRANTS)
    for privilege in ("UPDATE", "DELETE", "TRUNCATE", " ALL "):
        assert privilege not in grants, privilege
    assert module.DOWNGRADE == ("DROP TABLE extraction_fields, extractions",)
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0007s_checks_mirror_the_extraction_core() -> None:
    module = migration_0007()
    config = extraction_config

    assert tuple(s.value for s in extraction_routing.DocumentStatus) == module.DOCUMENT_STATUSES
    assert tuple(s.value for s in extraction_routing.FieldStatus) == module.FIELD_STATUSES
    assert tuple(level.value for level in extraction_routing.Level) == module.LEVELS
    assert tuple(reason.value for reason in extraction_routing.Reason) == module.REASONS
    assert set(module.FAILURES) == {reason.value for reason in extraction_routing.FAILURES}
    assert module.MAX_PAGES == extraction_text.MAX_PAGES
    assert extraction_text.DEFAULT_LIMITS.max_pages == module.MAX_PAGES
    assert module.SPAN_MAX == SPAN_MAX
    # The longest `FieldSpec.value_bound`: text and identifier `max_length`, a date, an enum id
    # (snake case) or synonym (a label). The service withholds anything longer.
    longest = max(
        config.TEXT_MAX,
        config.IDENTIFIER_MAX,
        config.DATE_VALUE_MAX,
        config.LABEL_MAX,
        config.SNAKE_MAX,
    )
    assert longest == module.VALUE_MAX == STORED_VALUE_MAX
    assert module.RETENTION_DAYS == config.RETENTION_DAYS
    assert config.SNAKE_PATTERN.replace("(?:", "(") == module.SNAKE
    assert module.SNAKE_LENGTH == (2, config.SNAKE_MAX)
    for version in (EXTRACT_PROMPT_VERSION, EXTRACTION_RULES_VERSION):
        assert re.fullmatch(module.VERSION, version), version
        assert len(version) <= module.VERSION_MAX


@integration
@pytest.mark.anyio
async def test_migration_0007_downgrades_and_upgrades_to_the_same_schema() -> None:
    # As 0006: its own downgrade and upgrade SQL in one rolled-back transaction; the catalog
    # afterwards equals the one before, so the database at head is exactly this file.
    # M8 PR 3b: 0011's `extraction_reviews` references `extraction_fields`, so it goes first and
    # comes back last, as alembic would step down and up through both. M10 PR 11: so does 0017
    # (a policy and grants on `extractions`), and with it 0018 (E3b: it names 0017's role).
    module, later, purge = migration_0007(), migration_0011(), purge_role_steps()
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, TABLES_0007)
        for statement in (*purge.DOWNGRADE, *later.DOWNGRADE, *module.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLES_0007)
        for statement in (*module.UPGRADE, *later.UPGRADE, *purge.UPGRADE):
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLES_0007)

    assert before["tables"] == [(table, True, True) for table in sorted(TABLES_0007)]
    assert all(rows == [] for rows in gone.values()), gone
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0007_stores_no_file_and_only_the_decided_columns() -> None:
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0007)

    types = {(row[0], row[1]): row[2] for row in schema["columns"]}
    assert {table: {c for t, c in types if t == table} for table in TABLES_0007} == COLUMNS_0007
    assert "bytea" not in types.values()  # E10: the file is hashed, never stored
    assert types[("extractions", "file_sha256")] == "text"
    assert types[("extraction_fields", "value")] == "jsonb"
    defaults = {(row[0], row[1]): row[4] for row in schema["columns"]}
    assert defaults[("extractions", "expires_at")] == (
        "date_add(created_at, make_interval(days => retention_days), 'UTC'::text)"
    )


PRIVILEGED_ROLES: Final = text(
    "SELECT c.relname::text, CASE WHEN a.grantee = 0 THEN 'PUBLIC'"
    " ELSE pg_get_userbyid(a.grantee)::text END"
    " FROM pg_catalog.pg_class c, aclexplode(c.relacl) a"
    " WHERE c.relname = ANY(CAST(:tables AS text[])) AND a.grantee <> c.relowner"
    " UNION SELECT c.relname::text, CASE WHEN a.grantee = 0 THEN 'PUBLIC'"
    " ELSE pg_get_userbyid(a.grantee)::text END"
    " FROM pg_catalog.pg_attribute t JOIN pg_catalog.pg_class c ON c.oid = t.attrelid,"
    " aclexplode(t.attacl) a"
    " WHERE c.relname = ANY(CAST(:tables AS text[])) AND a.grantee <> c.relowner"
)
"""Every (table, role) holding any privilege on a table or one of its columns, PUBLIC included,
other than the owner: a role that may read a table must be one the expiry policy hides rows from."""


async def privileged_roles(connection: AsyncConnection) -> dict[str, set[str]]:
    rows = (await connection.execute(PRIVILEGED_ROLES, {"tables": list(TABLES_0007)})).all()
    found: dict[str, set[str]] = {table: set() for table in TABLES_0007}
    for table, role in rows:
        found[table].add(role)
    return found


@integration
@pytest.mark.anyio
async def test_migration_0007_grants_only_roles_its_expiry_policy_covers() -> None:
    # `hidden_at_expiry` is TO the app role only: any other role granted a privilege (a reader
    # role in M8 or M9, a GRANT TO PUBLIC) would see expired rows. The red-proof grants one.
    # M10 PR 11: the purge role holds DELETE on `extractions` under its own restrictive policy,
    # which shows it expired rows only; every granted role is still one a restrictive policy names.
    async with owner_rolled_back() as connection:
        policies = await catalog_rows(connection, TABLES_0007)
        covered: dict[str, set[str]] = {}
        for p in policies["policies"]:
            if p[2] == "RESTRICTIVE":
                roles = cast("list[str]", p[3])  # pg_policies.roles, a name[]
                covered.setdefault(str(p[0]), set()).update(roles)
        granted = await privileged_roles(connection)
        await connection.execute(text("GRANT SELECT ON extractions TO PUBLIC"))
        widened = await privileged_roles(connection)

    assert covered == {"extractions": {APP_ROLE, PURGE_ROLE}, "extraction_fields": {APP_ROLE}}
    assert granted == covered
    assert widened["extractions"] == {APP_ROLE, PURGE_ROLE, "PUBLIC"} != covered["extractions"]


@integration
@pytest.mark.anyio
async def test_migration_0007s_app_grants_and_policies_are_the_decided_ones() -> None:
    module = migration_0007()
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0007)

    assert set(schema["table_grants"]) == {(table, "SELECT") for table in TABLES_0007}
    expected = {
        ("extractions", "INSERT", module.EXTRACTION_INSERT_COLUMNS),
        ("extraction_fields", "INSERT", module.FIELD_INSERT_COLUMNS),
    }
    assert set(schema["column_grants"]) == {
        (table, column, privilege) for table, privilege, columns in expected for column in columns
    }
    # The database draws the id and sets both times; the app never chooses them.
    inserted = {c for t, c, _ in schema["column_grants"] if t == "extractions"}
    assert not inserted & {"id", "created_at", "expires_at"}
    restrictive = {
        p[0]: p[1:]
        for p in schema["policies"]
        if p[2] == "RESTRICTIVE" and (p[0], p[1]) not in policies_added_0017()  # M10 PR 11's
    }
    assert set(restrictive) == set(TABLES_0007)
    for name, _, roles, command, _, check in restrictive.values():
        assert (name, roles, command, check) == ("hidden_at_expiry", [APP_ROLE], "SELECT", None)
    assert restrictive["extractions"][4] == "(expires_at > now())"
    parent = str(restrictive["extraction_fields"][4])
    assert "FROM extractions e" in parent and "(e.expires_at > now())" in parent
    permissive = sorted((p[0], p[1]) for p in schema["policies"] if p[2] == "PERMISSIVE")
    assert permissive == sorted((table, "business_isolation") for table in TABLES_0007)


NEW_EXTRACTION: Final = text(
    "INSERT INTO extractions (business_id, kind, template_version, prompt_version,"
    " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days)"
    " VALUES (:b, 'intake', 1, 'extract-fields.1', 'extraction-rules.1', 'needs_review',"
    " repeat('a', 64), 2, '{}', repeat('c', 32), :days)"
    " RETURNING id, created_at, expires_at"
)
NEW_FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page)"
    " VALUES (:b, :extraction_id, 'policy_number', 'review', 'medium', ARRAY['always_review'],"
    " to_jsonb(CAST('PN-1' AS text)), 'Policy no. PN-1', 1)"
)
AGE: Final = text(
    "UPDATE extractions SET created_at = created_at - make_interval(days => :days)"
    " WHERE business_id = :b AND id = :id RETURNING expires_at < now()"
)
SET_BUSINESS: Final = text("SELECT set_config('app.business_id', :b, true)")


async def refused_sqlstate(
    connection: AsyncConnection, statement: TextClause, params: Mapping[str, object]
) -> str | None:
    """The SQLSTATE `statement` fails with, inside a savepoint (the transaction goes on)."""
    with pytest.raises(DBAPIError) as refused:
        async with connection.begin_nested():
            await connection.execute(statement, params)
    return getattr(refused.value.orig, "sqlstate", None)


@integration
@pytest.mark.anyio
async def test_migration_0007s_expiry_is_set_by_the_database_and_hides_rows_from_the_app() -> None:
    async with owner_rolled_back() as connection:
        a, b = (f"mig-{letter}-{secrets.token_hex(4)}" for letter in "ab")
        for business in (a, b):
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
        fresh = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 30})).one()
        expired = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 7})).one()
        others = (await connection.execute(NEW_EXTRACTION, {"b": b, "days": 30})).one()
        for business, row in ((a, fresh), (a, expired), (b, others)):
            await connection.execute(NEW_FIELD, {"b": business, "extraction_id": row.id})
        # The owner moves `created_at` back 8 days: the generated expiry follows (7 days).
        assert await connection.scalar(AGE, {"b": a, "id": expired.id, "days": 8}) is True

        await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        await connection.execute(SET_BUSINESS, {"b": a})
        seen = set(await connection.scalars(text("SELECT id FROM extractions")))
        fields = set(await connection.scalars(text("SELECT extraction_id FROM extraction_fields")))
        mine = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 30})).one()
        await connection.execute(NEW_FIELD, {"b": a, "extraction_id": mine.id})
        visible = set(await connection.scalars(text("SELECT extraction_id FROM extraction_fields")))
        refusals = {
            "choose an id": await refused_sqlstate(
                connection,
                text(
                    "INSERT INTO extractions (business_id, id, kind, template_version,"
                    " prompt_version, rules_version, status, file_sha256, pages, image_pages,"
                    " trace_id, retention_days) SELECT business_id, gen_random_uuid(), kind,"
                    " template_version, prompt_version, rules_version, status, file_sha256,"
                    " pages, image_pages, trace_id, retention_days FROM extractions"
                    " WHERE id = :id"
                ),
                {"id": mine.id},
            ),
            "choose created_at": await refused_sqlstate(
                connection,
                text(
                    "INSERT INTO extractions (business_id, kind, template_version,"
                    " prompt_version, rules_version, status, file_sha256, pages, image_pages,"
                    " trace_id, retention_days, created_at) SELECT business_id, kind,"
                    " template_version, prompt_version, rules_version, status, file_sha256,"
                    " pages, image_pages, trace_id, retention_days, now() - interval '1 year'"
                    " FROM extractions WHERE id = :id"
                ),
                {"id": mine.id},
            ),
            "write expires_at": await refused_sqlstate(
                connection,
                text(
                    "INSERT INTO extractions (business_id, kind, template_version,"
                    " prompt_version, rules_version, status, file_sha256, pages, image_pages,"
                    " trace_id, retention_days, expires_at) SELECT business_id, kind,"
                    " template_version, prompt_version, rules_version, status, file_sha256,"
                    " pages, image_pages, trace_id, retention_days, now()"
                    " FROM extractions WHERE id = :id"
                ),
                {"id": mine.id},
            ),
            "update": await refused_sqlstate(
                connection, text("UPDATE extractions SET status = 'complete'"), {}
            ),
            "delete a field": await refused_sqlstate(
                connection, text("DELETE FROM extraction_fields"), {}
            ),
            "delete": await refused_sqlstate(connection, text("DELETE FROM extractions"), {}),
            "insert for b": await refused_sqlstate(connection, NEW_EXTRACTION, {"b": b, "days": 1}),
            "a field on b's extraction": await refused_sqlstate(
                connection, NEW_FIELD, {"b": a, "extraction_id": others.id}
            ),
        }

    assert fresh.expires_at - fresh.created_at == timedelta(days=30)
    assert expired.expires_at - expired.created_at == timedelta(days=7)
    assert seen == {fresh.id} and fields == {fresh.id}  # expired and b's rows are hidden
    assert mine.expires_at - mine.created_at == timedelta(days=30)  # the database's clock
    assert visible == {fresh.id, mine.id}
    assert refusals == {
        "choose an id": "42501",  # insufficient_privilege: no column grant
        "choose created_at": "42501",
        "write expires_at": "428C9",  # generated_always: not even the owner writes it
        "update": "42501",
        "delete a field": "42501",
        "delete": "42501",
        "insert for b": "42501",  # the business policy's WITH CHECK
        "a field on b's extraction": "23503",  # the composite key: (a, b's id) does not exist
    }


EXTRACTION_WITH: Final = text(
    "INSERT INTO extractions (business_id, kind, template_version, prompt_version,"
    " rules_version, status, failure_reason, file_sha256, pages, image_pages, trace_id,"
    " retention_days)"
    " VALUES (:b, :kind, 1, 'extract-fields.1', 'extraction-rules.1', :status, :failure,"
    " :sha256, :pages, CAST(:image_pages AS integer[]), repeat('c', 32), :days)"
    " RETURNING id"
)
FIELD_WITH: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page)"
    " VALUES (:b, :extraction_id, :field, :status, :level, CAST(:reasons AS text[]),"
    " CAST(CAST(:value AS text) AS jsonb), :span, :page)"
)
GOOD_EXTRACTION: Final[Mapping[str, object]] = {
    "kind": "intake",
    "status": "needs_review",
    "failure": None,
    "sha256": "a" * 64,
    "pages": 2,
    "image_pages": [2],
    "days": 30,
}
GOOD_FIELDS: Final[Mapping[str, Mapping[str, object]]] = {
    "review": {
        "field": "full_name",
        "status": "review",
        "level": "medium",
        "reasons": ["unsure", "image_on_page"],
        "value": '"Asha Rao"',
        "span": "Name: Asha Rao",
        "page": 2,
    },
    "accepted": {
        "field": "policy_number",
        "status": "accepted",
        "level": "high",
        "reasons": [],
        "value": '"PN-1"',
        "span": "Policy no. PN-1",
        "page": 1,
    },
    "absent": {
        "field": "pet_name",
        "status": "absent",
        "level": None,
        "reasons": [],
        "value": None,
        "span": None,
        "page": None,
    },
    "failed": {
        "field": "visit_date",
        "status": "review",
        "level": None,
        "reasons": ["internal_error"],
        "value": None,
        "span": None,
        "page": None,
    },
    "unverified": {  # E2 did not verify the value: its status and reasons, nothing else
        "field": "owner_name",
        "status": "review",
        "level": None,
        "reasons": ["quote_not_found"],
        "value": None,
        "span": None,
        "page": None,
    },
}
BAD_EXTRACTIONS: Final[Mapping[str, Mapping[str, object]]] = {
    "a failure on a complete extraction": {"status": "complete", "failure": "timeout"},
    "an unknown failure": {"failure": "oops"},
    "no pages without a failure": {"pages": 0, "image_pages": []},
    "pages past E12": {"pages": 6},
    "an image page past the last page": {"image_pages": [3]},
    "an image page zero": {"image_pages": [0]},
    "a null image page": {"image_pages": [None]},
    "two-dimensional image pages": {"image_pages": [[1], [2]]},
    "an uppercase hash": {"sha256": "A" * 64},
    "retention zero": {"days": 0},
    "retention past 90 days": {"days": 91},
    "a kind not in snake case": {"kind": "Intake Form"},
}
BAD_FIELDS: Final[Mapping[str, Mapping[str, object]]] = {
    "a span past SPAN_MAX": {"span": "x" * (SPAN_MAX + 1)},
    "an empty span": {"span": ""},
    "a value past the longest field bound": {"value": '"' + "x" * 201 + '"'},
    "an empty value": {"value": '""'},
    "a number value": {"value": "12"},
    "a JSON null value": {"value": "null"},
    "a page past E12": {"page": 6},
    "an unknown reason": {"reasons": ["made_up"]},
    "a null reason": {"reasons": [None]},
    "an unknown level": {"level": "certain"},
    "an accepted medium value": {"status": "accepted", "level": "medium", "reasons": []},
    "an accepted value with a reason": {"status": "accepted", "level": "high"},
    "an accepted field without a value": {
        "status": "accepted",
        "level": "high",
        "reasons": [],
        "value": None,
        "span": None,
        "page": None,
    },
    "an absent field with a value": {"status": "absent", "level": None, "reasons": []},
    "a review without a reason": {"reasons": []},
    "a level without a value": {"value": None, "span": None, "page": None},
    "a span without a page": {"page": None},
    "a value without a page (an unverified value)": {"span": None, "page": None},
    "a page without a value": {"level": None, "value": None, "span": None},
    "a field not in snake case": {"field": "Full Name"},
}


@integration
@pytest.mark.anyio
async def test_migration_0007s_checks_refuse_every_row_the_service_never_returns() -> None:
    # The service withholds a value over its field's bound and fails closed on anything else that
    # does not fit (`service.storable`; NFKC and NUL in tests/extraction/test_service.py), so
    # each refusal here is a bug's, never a hostile value's.
    async with owner_rolled_back() as connection:
        business = f"mig-c-{secrets.token_hex(4)}"
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )
        extraction_id = await connection.scalar(EXTRACTION_WITH, {"b": business, **GOOD_EXTRACTION})
        for good in GOOD_FIELDS.values():  # the positive control: every shape the core builds
            await connection.execute(
                FIELD_WITH, {"b": business, "extraction_id": extraction_id, **good}
            )
        extractions = {
            case: await refused_sqlstate(
                connection, EXTRACTION_WITH, {"b": business, **GOOD_EXTRACTION, **change}
            )
            for case, change in BAD_EXTRACTIONS.items()
        }
        fields = {
            case: await refused_sqlstate(
                connection,
                FIELD_WITH,
                {
                    "b": business,
                    "extraction_id": extraction_id,
                    **GOOD_FIELDS["review"],
                    "field": "bad_field",
                    **change,
                },
            )
            for case, change in BAD_FIELDS.items()
        }

    assert extractions == dict.fromkeys(BAD_EXTRACTIONS, "23514")  # check_violation
    assert fields == dict.fromkeys(BAD_FIELDS, "23514")


# ── Migration 0008: sessions and staff (ADR 0019, M8 PR 1) ──────────────────────────────────

MIGRATION_0008 = VERSIONS / "0008_sessions_and_staff.py"
TABLES_0008: Final = ("staff_users", "staff_login_links", "sessions")
EXPIRING_0008: Final = ("staff_login_links", "sessions")
ONE_WAY_0008: Final = (
    ("sessions", "revoke_once", "revoked_at"),
    ("staff_login_links", "use_once", "used_at"),
)
"""Migration 0008's restrictive UPDATE policies (zara's review): (table, policy, column)."""
COLUMNS_0008: Final = {
    "staff_users": {"business_id", "id", "display_name", "role", "created_at", "disabled_at"},
    "staff_login_links": {
        "business_id",
        "id",
        "staff_id",
        "token_sha256",
        "created_at",
        "expires_at",
        "used_at",
    },
    "sessions": {
        "business_id",
        "id",
        "kind",
        "staff_id",
        "token_sha256",
        "channel",
        "ui_language",
        "created_at",
        "expires_at",
        "revoked_at",
    },
}
"""S3: a hash, never a token; no name, e-mail or other contact detail for a customer (Q4c)."""


def migration_0008() -> ModuleType:
    return load_migration(MIGRATION_0008)


def test_migration_0008_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0008()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0008", "0007")


def test_migration_0008_puts_every_table_under_the_business_policy_and_grants_no_delete() -> None:
    module = migration_0008()

    assert module.TABLES == TABLES_0008
    assert module.APP_ROLE == APP_ROLE
    for table in TABLES_0008:
        for statement in module.row_security(table):
            assert statement in module.UPGRADE, statement
        for mode in ("ENABLE", "FORCE"):  # literal: `row_security` comes from the same file
            assert f"ALTER TABLE {table} {mode} ROW LEVEL SECURITY" in module.UPGRADE, table
    for table in EXPIRING_0008:
        assert (
            f"CREATE POLICY hidden_at_expiry ON {table} AS RESTRICTIVE FOR SELECT TO {APP_ROLE}"
            " USING (expires_at > now())"
        ) in module.UPGRADE
    # Zara's review: revocation and use are one-way for the app role (literal, as above).
    for table, name, column in ONE_WAY_0008:
        assert (
            f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR UPDATE TO {APP_ROLE}"
            f" USING ({column} IS NULL) WITH CHECK ({column} IS NOT NULL)"
        ) in module.UPGRADE
    grants = " ".join(module.GRANTS)
    for privilege in ("DELETE", "TRUNCATE", " ALL "):
        assert privilege not in grants, privilege
    assert module.DOWNGRADE == ("DROP TABLE sessions, staff_login_links, staff_users",)
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0008s_checks_mirror_the_auth_core() -> None:
    module = migration_0008()

    assert tuple(kind.value for kind in auth_store.SessionKind) == module.SESSION_KINDS
    assert tuple(role.value for role in auth_store.StaffRole) == module.STAFF_ROLES
    assert tuple(channel.value for channel in auth_store.Channel) == module.CHANNELS
    assert module.UI_LANGUAGE == auth_store.UI_LANGUAGE_PATTERN
    assert module.UI_LANGUAGE_MAX == auth_store.UI_LANGUAGE_MAX
    assert module.DISPLAY_NAME_MAX == auth_store.DISPLAY_NAME_MAX
    assert module.SHA256 == auth_tokens.SHA256_PATTERN
    assert re.fullmatch(module.SHA256, auth_tokens.token_sha256("x"))
    # The lifetimes' upper bounds: the CHECK's interval and the code's seconds, both written out.
    assert (module.MAX_SESSION_LIFETIME, auth_store.MAX_SESSION_LIFETIME_S) == ("24 hours", 86_400)
    assert (module.MAX_LINK_LIFETIME, auth_store.MAX_LINK_LIFETIME_S) == ("1 hour", 3_600)
    # The store inserts exactly the columns the app role may insert, in the grant's order.
    columns = auth_store.INSERT_SESSION.text.split("(", 1)[1].split(")", 1)[0]
    assert tuple(c.strip() for c in columns.split(",")) == module.SESSION_INSERT_COLUMNS
    for language in ("en", "hi", "te", "en-IN", "zh-Hant-TW"):
        assert re.fullmatch(module.UI_LANGUAGE, language), language
    for language in ("", "e", "EN", "english", "en_IN", "en-"):
        assert not re.fullmatch(module.UI_LANGUAGE, language), language


@integration
@pytest.mark.anyio
async def test_migration_0008_downgrades_and_upgrades_to_the_same_schema() -> None:
    # As 0006 and 0007: its own downgrade and upgrade SQL in one rolled-back transaction; the
    # catalog afterwards equals the one before, so the database at head is exactly this file.
    # M8 PR 2: 0009's tables reference 0008's, so they go first and come back last, as alembic
    # would step down and up through both. M8 PR 3: so do 0010's CHECK on `handoffs` and 0011's
    # `extraction_reviews` (its `decided_by` references `staff_users`). M9 PR 2: and 0012's
    # `trace_spans` (its session references `sessions`). M10 PR 11: and 0017 (its policies name
    # 0012's expiry columns). M10 E3b: and 0018 (a policy and grants on `handoffs`). M10 N10:
    # 0017 to 0020 as one step (`purge_role_steps`): 0020's column grant to the purge role on
    # `business_switches` outlives 0018's and 0019's downgrades, so 0017's `DROP ROLE` fails
    # unless 0020 goes down first (this list once stopped at 0018 and so failed at head 0020).
    module = migration_0008()
    later = (
        migration_0009(),
        migration_0010(),
        migration_0011(),
        migration_0012(),
    )
    purge_role = purge_role_steps()
    down = (
        *purge_role.DOWNGRADE,
        *(statement for step in reversed(later) for statement in step.DOWNGRADE),
    )
    up = (*(statement for step in later for statement in step.UPGRADE), *purge_role.UPGRADE)
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, TABLES_0008)
        for statement in (*down, *module.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLES_0008)
        for statement in (*module.UPGRADE, *up):
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLES_0008)

    assert before["tables"] == [(table, True, True) for table in sorted(TABLES_0008)]
    assert all(rows == [] for rows in gone.values()), gone
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0008_stores_hashes_and_only_the_decided_columns() -> None:
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0008)

    types = {(row[0], row[1]): row[2] for row in schema["columns"]}
    assert {table: {c for t, c in types if t == table} for table in TABLES_0008} == COLUMNS_0008
    for table in EXPIRING_0008:
        assert types[(table, "token_sha256")] == "text"


@integration
@pytest.mark.anyio
async def test_migration_0008s_app_grants_and_policies_are_the_decided_ones() -> None:
    module = migration_0008()
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0008)
        granted = await privileged_roles_of(connection, TABLES_0008)

    assert set(schema["table_grants"]) == {(table, "SELECT") for table in TABLES_0008}
    expected = {
        ("staff_login_links", "UPDATE", module.LINK_UPDATE_COLUMNS),
        ("sessions", "INSERT", module.SESSION_INSERT_COLUMNS),
        ("sessions", "UPDATE", module.SESSION_UPDATE_COLUMNS),
    }
    assert set(schema["column_grants"]) == {
        (table, column, privilege) for table, privilege, columns in expected for column in columns
    }
    # The database draws every id and sets `created_at`; the app sets only these afterwards.
    inserted = {c for t, c, p in schema["column_grants"] if p == "INSERT"}
    assert not inserted & {"id", "created_at", "revoked_at"}
    updated = {(t, c) for t, c, p in schema["column_grants"] if p == "UPDATE"}
    assert updated == {("staff_login_links", "used_at"), ("sessions", "revoked_at")}
    restrictive = [p for p in schema["policies"] if p[2] == "RESTRICTIVE"]
    hidden = [
        (
            table,
            "hidden_at_expiry",
            "RESTRICTIVE",
            [APP_ROLE],
            "SELECT",
            "(expires_at > now())",
            None,
        )
        for table in EXPIRING_0008
    ]
    one_way = [  # zara's review: revocation and use are one-way for the app role
        (
            table,
            name,
            "RESTRICTIVE",
            [APP_ROLE],
            "UPDATE",
            f"({column} IS NULL)",
            f"({column} IS NOT NULL)",
        )
        for table, name, column in ONE_WAY_0008
    ]
    assert restrictive == sorted([*hidden, *one_way], key=lambda p: (p[0], p[1]))
    permissive = sorted((p[0], p[1]) for p in schema["policies"] if p[2] == "PERMISSIVE")
    assert permissive == sorted((table, "business_isolation") for table in TABLES_0008)
    # Only the app role holds a privilege: the one the expiry policy hides rows from.
    assert granted == {table: {APP_ROLE} for table in TABLES_0008}


async def privileged_roles_of(
    connection: AsyncConnection, tables: Sequence[str]
) -> dict[str, set[str]]:
    rows = (await connection.execute(PRIVILEGED_ROLES, {"tables": list(tables)})).all()
    found: dict[str, set[str]] = {table: set() for table in tables}
    for table, role in rows:
        found[table].add(role)
    return found


STAFF: Final = text(
    "INSERT INTO staff_users (business_id, display_name, role, disabled_at)"
    " VALUES (:b, 'Synthetic Reviewer', 'reviewer', NULL) RETURNING id"
)
LINK: Final = text(
    "INSERT INTO staff_login_links (business_id, staff_id, token_sha256, created_at, expires_at)"
    " VALUES (:b, :staff_id, :sha256, now() - make_interval(mins => :age),"
    " now() - make_interval(mins => :age) + interval '15 minutes')"
)
SESSION_AS_OWNER: Final = text(
    "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, created_at,"
    " expires_at) VALUES (:b, 'customer', :sha256, 'web', 'en',"
    " now() - make_interval(hours => :age), now() - make_interval(hours => :age)"
    " + interval '12 hours') RETURNING id"
)
VISIBLE_SESSIONS: Final = text("SELECT id FROM sessions")
VISIBLE_LINKS: Final = text("SELECT token_sha256 FROM staff_login_links")
DISABLED_STAFF: Final = text(
    "INSERT INTO staff_users (business_id, display_name, role, disabled_at)"
    " VALUES (:b, 'Synthetic Disabled', 'reviewer', now()) RETURNING id"
)
# Zara's review: statements the one-way policies must stop. Each names its row only, with no
# `IS NULL` clause of its own, so only `revoke_once` and `use_once` can stop it.
UNREVOKE: Final = text("UPDATE sessions SET revoked_at = NULL WHERE business_id = :b AND id = :id")
REREVOKE: Final = text("UPDATE sessions SET revoked_at = now() WHERE business_id = :b AND id = :id")
UNUSE: Final = text(
    "UPDATE staff_login_links SET used_at = NULL WHERE business_id = :b AND token_sha256 = :h"
)
STILL_REVOKED: Final = text(
    "SELECT revoked_at IS NOT NULL FROM sessions WHERE business_id = :b AND id = :id"
)
STILL_USED: Final = text(
    "SELECT used_at IS NOT NULL FROM staff_login_links WHERE business_id = :b AND token_sha256 = :h"
)


async def as_app(connection: AsyncConnection, business_id: str) -> None:
    """The rest of this transaction as the app role, acting for `business_id`."""
    await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
    await connection.execute(SET_BUSINESS, {"b": business_id})


def fresh_token(business_id: str) -> auth_tokens.ParsedToken:
    return auth_tokens.parse_token(auth_tokens.make_token(business_id))


@integration
@pytest.mark.anyio
async def test_migration_0008_hides_expired_rows_by_policy_and_lets_the_updates_return() -> None:
    # PR 1's decision, verified: expiry by a restrictive SELECT policy (the app never sees an
    # expired session or link), revocation and use by the statements' own clauses, because
    # Postgres checks the SELECT policies against an UPDATE's new row (the red proof below); and
    # revocation and use one-way by restrictive UPDATE policies (zara's review).
    a, b = (f"mig-{letter}-{secrets.token_hex(4)}" for letter in "ab")
    live_link, old_link, spare_link, disabled_link = (fresh_token(a) for _ in range(4))
    live, expired, revoked = (fresh_token(a) for _ in range(3))
    async with owner_rolled_back() as connection:
        for business in (a, b):
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
        staff_id = await connection.scalar(STAFF, {"b": a})
        others_staff = await connection.scalar(STAFF, {"b": b})
        disabled_staff = await connection.scalar(DISABLED_STAFF, {"b": a})
        for token, age, member in (
            (live_link, 0, staff_id),
            (old_link, 30, staff_id),
            (spare_link, 0, staff_id),
            (disabled_link, 0, disabled_staff),
        ):
            await connection.execute(
                LINK, {"b": a, "staff_id": member, "sha256": token.sha256, "age": age}
            )
        old_session = await connection.scalar(
            SESSION_AS_OWNER, {"b": a, "sha256": expired.sha256, "age": 13}
        )

        await as_app(connection, a)
        stored = await auth_store.insert_session(
            connection,
            live,
            kind=auth_store.SessionKind.CUSTOMER,
            lifetime_s=43_200,
            ui_language="en",
        )
        to_revoke = await auth_store.insert_session(
            connection,
            revoked,
            kind=auth_store.SessionKind.CUSTOMER,
            lifetime_s=60,
            ui_language="hi",
        )
        staff_token = fresh_token(a)
        await auth_store.insert_session(
            connection,
            staff_token,
            kind=auth_store.SessionKind.STAFF,
            lifetime_s=28_800,
            staff_id=staff_id,
        )
        created = await connection.scalar(
            text("SELECT created_at FROM sessions WHERE id = :id"), {"id": stored.session_id}
        )
        sessions_seen = set(await connection.scalars(VISIBLE_SESSIONS))
        links_seen = set(await connection.scalars(VISIBLE_LINKS))
        revoked_now = await auth_store.revoke_session(connection, a, to_revoke.session_id)
        revoked_again = await auth_store.revoke_session(connection, a, to_revoke.session_id)
        found = {
            name: await auth_store.find_customer_session(connection, token)
            for name, token in (("live", live), ("expired", expired), ("revoked", revoked))
        }
        staff_found = await auth_store.find_staff_session(connection, staff_token)
        used = [await auth_store.use_login_link(connection, live_link) for _ in range(2)]
        old_used = await auth_store.use_login_link(connection, old_link)
        disabled_used = await auth_store.use_login_link(connection, disabled_link)
        refusals = {
            case: await refused_sqlstate(connection, text(sql), params)
            for case, (sql, params) in session_refusals(a, b, others_staff, staff_id).items()
        }
        # Zara's review: revocation and use are one-way (`revoke_once`, `use_once`). A revoked
        # session or a used link is out of reach of any UPDATE (USING filters it: 0 rows), and
        # clearing the column on a live row is refused (WITH CHECK: 42501).
        session_key = {"b": a, "id": to_revoke.session_id}
        link_key = {"b": a, "h": live_link.sha256}
        undone = {
            "un-revoke a revoked session": (
                await connection.execute(UNREVOKE, session_key)
            ).rowcount,
            "re-revoke a revoked session": (
                await connection.execute(REREVOKE, session_key)
            ).rowcount,
            "un-use a used link": (await connection.execute(UNUSE, link_key)).rowcount,
        }
        still = (
            await connection.scalar(STILL_REVOKED, session_key),
            await connection.scalar(STILL_USED, link_key),
        )
        cleared = {
            "clear revoked_at on a live session": await refused_sqlstate(
                connection, UNREVOKE, {"b": a, "id": stored.session_id}
            ),
            "clear used_at on an unused link": await refused_sqlstate(
                connection, UNUSE, {"b": a, "h": spare_link.sha256}
            ),
        }

        # The red proof: revocation or use in a restrictive policy would refuse the UPDATE's new
        # row (rowsecurity.c adds the SELECT policies as WITH CHECK options when the statement
        # reads the table), so the logout and S5's link use could not work.
        await connection.exec_driver_sql("RESET ROLE")
        for table, column in (("sessions", "revoked_at"), ("staff_login_links", "used_at")):
            await connection.exec_driver_sql(
                f"CREATE POLICY probe_{column} ON {table} AS RESTRICTIVE FOR SELECT"
                f" TO {APP_ROLE} USING ({column} IS NULL)"
            )
        await as_app(connection, a)
        probes = {
            "revoke": await refused_sqlstate(
                connection,
                auth_store.REVOKE_SESSION,
                {"business_id": a, "session_id": stored.session_id},
            ),
            "use a link": await refused_sqlstate(
                connection,
                auth_store.USE_LOGIN_LINK,
                {"business_id": a, "token_sha256": spare_link.sha256},
            ),
        }

    assert stored.expires_at - created == timedelta(hours=12)  # the database's clock (P1)
    assert old_session not in sessions_seen  # expired: hidden from the app by the policy
    assert {stored.session_id, to_revoke.session_id} <= sessions_seen
    # The expired link is hidden.
    assert links_seen == {live_link.sha256, spare_link.sha256, disabled_link.sha256}
    assert (revoked_now, revoked_again) == (True, False)  # UPDATE ... RETURNING under the policy
    assert found["live"] is not None and found["live"].session_id == stored.session_id
    assert found["live"].customer_ref == f"s-{stored.session_id.hex}"
    assert (found["expired"], found["revoked"]) == (None, None)
    assert staff_found is not None and staff_found.staff_id == staff_id
    assert used == [auth_store.UsedLink(a, staff_id, enabled=True), None]  # S5: once
    assert old_used is None
    # Zara's review: a disabled member's link is used up, and says the member is not enabled
    # (the subquery reads `staff_users` under the app role's RLS).
    assert disabled_used == auth_store.UsedLink(a, disabled_staff, enabled=False)
    assert refusals == SESSION_REFUSALS
    assert undone == dict.fromkeys(undone, 0) and still == (True, True)
    assert cleared == dict.fromkeys(cleared, "42501")  # the policies' WITH CHECK
    assert probes == {"revoke": "42501", "use a link": "42501"}


SESSION_REFUSALS: Final = {
    "choose an id": "42501",  # insufficient_privilege: no column grant
    "choose created_at": "42501",
    "insert revoked": "42501",
    "update the kind": "42501",
    "extend expires_at": "42501",
    "delete a session": "42501",
    "insert a staff member": "42501",
    "update a role": "42501",
    "insert a link": "42501",
    "extend a link": "42501",
    "delete a link": "42501",
    "insert for b": "42501",  # the business policy's WITH CHECK
    "a staff session for b's member": "23503",  # the composite key: (a, b's id) does not exist
    "a lifetime past 24 hours": "23514",
    "a staff session without a member": "23514",
    "a customer session with a member": "23514",  # the CHECK, before the key (an after-trigger)
    "a customer session without a language": "23514",
    "a staff session with a language": "23514",
    "an uppercase hash": "23514",
    "another channel": "23514",
    "a language that is not a tag": "23514",
}


def session_refusals(
    a: str, b: str, others_staff: object, staff_id: object
) -> dict[str, tuple[str, Mapping[str, object]]]:
    """Each statement the app role must never get through, as (SQL, parameters), acting for a."""
    values = (
        "VALUES (:b, :kind, :staff, :sha256, :channel, :language,"
        " now() + make_interval(hours => :hours))"
    )
    insert = (
        "INSERT INTO sessions (business_id, kind, staff_id, token_sha256, channel, ui_language,"
        f" expires_at) {values}"
    )
    good: dict[str, object] = {
        "b": a,
        "kind": "customer",
        "staff": None,
        "sha256": fresh_token(a).sha256,
        "channel": "web",
        "language": "en",
        "hours": 1,
    }

    def session(**changes: object) -> tuple[str, Mapping[str, object]]:
        return insert, {**good, "sha256": fresh_token(a).sha256, **changes}

    extra = (
        "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, expires_at,"
        " {column}) VALUES (:b, 'customer', :sha256, 'web', 'en', now() + interval '1 hour',"
        " {value})"
    )
    return {
        "choose an id": (
            extra.format(column="id", value="gen_random_uuid()"),
            {"b": a, "sha256": fresh_token(a).sha256},
        ),
        "choose created_at": (
            extra.format(column="created_at", value="now() - interval '1 day'"),
            {"b": a, "sha256": fresh_token(a).sha256},
        ),
        "insert revoked": (
            extra.format(column="revoked_at", value="now()"),
            {"b": a, "sha256": fresh_token(a).sha256},
        ),
        "update the kind": ("UPDATE sessions SET kind = 'staff'", {}),
        "extend expires_at": ("UPDATE sessions SET expires_at = expires_at + interval '1 day'", {}),
        "delete a session": ("DELETE FROM sessions", {}),
        "insert a staff member": (
            "INSERT INTO staff_users (business_id, display_name, role)"
            " VALUES (:b, 'Synthetic Admin', 'admin')",
            {"b": a},
        ),
        "update a role": ("UPDATE staff_users SET role = 'admin'", {}),
        "insert a link": (
            "INSERT INTO staff_login_links (business_id, staff_id, token_sha256, expires_at)"
            " VALUES (:b, :staff, :sha256, now() + interval '15 minutes')",
            {"b": a, "staff": staff_id, "sha256": fresh_token(a).sha256},
        ),
        "extend a link": (
            "UPDATE staff_login_links SET expires_at = expires_at + interval '1 day'",
            {},
        ),
        "delete a link": ("DELETE FROM staff_login_links", {}),
        "insert for b": session(b=b, sha256=fresh_token(b).sha256),
        "a staff session for b's member": session(kind="staff", staff=others_staff, language=None),
        "a lifetime past 24 hours": session(hours=25),
        "a staff session without a member": session(kind="staff", language=None),
        "a customer session with a member": session(staff=others_staff),
        "a customer session without a language": session(language=None),
        "a staff session with a language": session(kind="staff", staff=staff_id),
        "an uppercase hash": session(sha256="A" * 64),
        "another channel": session(channel="whatsapp"),
        "a language that is not a tag": session(language="English"),
    }


# ── Migration 0009: hand-offs, widget turns and turn feedback (ADR 0019, M8 PR 2) ────────────

MIGRATION_0009 = VERSIONS / "0009_handoffs_and_turns.py"
TABLES_0009: Final = ("handoffs", "widget_turns", "turn_feedback")
COLUMNS_0009: Final = {
    "handoffs": {
        "business_id",
        "id",
        "session_id",
        "trace_id",
        "origin",
        "reason",
        "priority",
        "count",
        "intent",
        "channel",
        "ui_language",
        "guidance_shown",
        "message_masked",
        "status",
        "claimed_by",
        "claimed_at",
        "resolved_by",
        "resolved_at",
        "staff_label",
        "reply",
        "replied_at",
        "raised_at",
        "pressed_at",
        "retention_days",
        "created_at",
        "expires_at",
    },
    "widget_turns": {
        "business_id",
        "id",
        "session_id",
        "trace_id",
        "kind",
        "reason",
        "priority",
        "intent",
        "answer_outcome",
        "channel",
        "ui_language",
        "server_latency_ms",
        "created_at",
    },
    "turn_feedback": {"business_id", "id", "session_id", "trace_id", "rating", "created_at"},
}
"""S11, D6 (a): the masked message, the guidance sent and one staff reply are the only text; a
turn and a rating hold none. No contact detail of a customer (Q4c)."""


def migration_0009() -> ModuleType:
    return load_migration(MIGRATION_0009)


def test_migration_0009_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0009()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0009", "0008")


def test_migration_0009_puts_every_table_under_the_business_policy_and_grants_no_delete() -> None:
    module = migration_0009()

    assert module.TABLES == TABLES_0009
    assert module.APP_ROLE == APP_ROLE
    for table in TABLES_0009:
        for statement in module.row_security(table):
            assert statement in module.UPGRADE, statement
        for mode in ("ENABLE", "FORCE"):  # literal: `row_security` comes from the same file
            assert f"ALTER TABLE {table} {mode} ROW LEVEL SECURITY" in module.UPGRADE, table
    assert (
        f"CREATE POLICY hidden_at_expiry ON handoffs AS RESTRICTIVE FOR SELECT TO {APP_ROLE}"
        " USING (expires_at > now())"
    ) in module.UPGRADE
    assert (
        f"CREATE POLICY resolved_is_final ON handoffs AS RESTRICTIVE FOR UPDATE TO {APP_ROLE}"
        " USING (status <> 'resolved') WITH CHECK (true)"
    ) in module.UPGRADE
    # S17: one open hand-off per session, `business_id` first (uniqueness ignores RLS).
    assert (
        "CREATE UNIQUE INDEX handoffs_one_open_per_session ON handoffs (business_id, session_id)"
        " WHERE status <> 'resolved'"
    ) in module.UPGRADE
    grants = " ".join(module.GRANTS)
    for privilege in ("DELETE", "TRUNCATE", " ALL "):
        assert privilege not in grants, privilege
    assert module.DOWNGRADE == ("DROP TABLE turn_feedback, widget_turns, handoffs",)
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0009s_checks_mirror_the_code() -> None:
    from vectapilot_api.agent.responses import GUIDANCE_LINES_MAX
    from vectapilot_api.answer.types import AnswerOutcome
    from vectapilot_api.handoffs.at_rest import TEXT_MAX
    from vectapilot_api.intents.taxonomy import Intent
    from vectapilot_api.tooleval.metrics import (
        DECISION_HANDOFF_REASONS,
        INFRASTRUCTURE_HANDOFF_REASONS,
    )
    from vectapilot_api.widget import config as widget_config

    module = migration_0009()

    assert tuple(reason.value for reason in HandoffReason) == module.REASONS
    # The plan's pin: the system set is tooleval's, and every reason is in exactly one set.
    assert tuple(sorted(INFRASTRUCTURE_HANDOFF_REASONS)) == module.SYSTEM_REASONS
    assert set(module.REASONS) == DECISION_HANDOFF_REASONS | INFRASTRUCTURE_HANDOFF_REASONS
    assert not DECISION_HANDOFF_REASONS & INFRASTRUCTURE_HANDOFF_REASONS
    assert HandoffReason.CUSTOMER_ASKED.value == module.BUTTON_REASON
    assert tuple(priority.value for priority in Priority) == module.PRIORITIES
    assert tuple(p.value for p in handoff_store.RISING_PRIORITIES) == module.RISING
    assert tuple(reversed(module.PRIORITIES)) == module.RISING
    assert tuple(intent.value for intent in Intent) == module.INTENTS
    assert tuple(origin.value for origin in handoff_store.Origin) == module.ORIGINS
    assert tuple(status.value for status in handoff_store.HandoffStatus) == module.STATUSES
    assert tuple(kind.value for kind in handoff_store.TurnKind) == module.KINDS
    assert get_args(AnswerOutcome) == module.ANSWER_OUTCOMES  # noah's PR 2 review
    assert tuple(channel.value for channel in auth_store.Channel) == module.CHANNELS
    assert module.UI_LANGUAGE == auth_store.UI_LANGUAGE_PATTERN
    assert module.UI_LANGUAGE_MAX == auth_store.UI_LANGUAGE_MAX
    assert module.MESSAGE_MAX == TEXT_MAX
    assert module.GUIDANCE_LINES_MAX == GUIDANCE_LINES_MAX
    assert module.RETENTION_DAYS == widget_config.RETENTION_DAYS
    assert re.fullmatch(module.TRACE_ID, "0123456789abcdef" * 2)
    # The store inserts exactly the columns the app role may insert, in the grant's order, and
    # raises exactly the columns it may update (S17).
    # M10 N5: and the network key 0019 grants INSERT on, last.
    inserted = (*module.HANDOFF_INSERT_COLUMNS, migration_0019().COLUMN)
    for statement, columns in (
        (handoff_store.STORE_HANDOFF, inserted),
        (handoff_store.PRESS_BUTTON, inserted),
        (handoff_store.INSERT_TURN, module.TURN_INSERT_COLUMNS),
    ):
        named = statement.text.split("(", 1)[1].split(")", 1)[0]
        assert tuple(c.strip() for c in named.split(",")) == columns
    raised = {*handoff_store.RAISED_COLUMNS, "count", "raised_at"}
    assert raised == set(module.HANDOFF_RAISE_COLUMNS)


@integration
@pytest.mark.anyio
async def test_migration_0009_downgrades_and_upgrades_to_the_same_schema() -> None:
    # M8 PR 3: 0010 adds a CHECK to `handoffs`, so it goes first and comes back last, as alembic
    # would step down and up through both. M9 PR 2: so does 0012 (an expiry on the turns and the
    # ratings). M10 PR 11: so does 0017 (a policy and grants on the turns and the ratings). M10
    # E3b: and 0018 (two policies and column grants on `handoffs`). M10 N5: and 0019 (a column,
    # its index and grants, and 0018's policy altered).
    module, later, latest = migration_0009(), migration_0010(), migration_0012()
    purge = purge_role_steps()
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, TABLES_0009)
        for statement in (
            *purge.DOWNGRADE,
            *latest.DOWNGRADE,
            *later.DOWNGRADE,
            *module.DOWNGRADE,
        ):
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLES_0009)
        for statement in (*module.UPGRADE, *later.UPGRADE, *latest.UPGRADE, *purge.UPGRADE):
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLES_0009)

    assert before["tables"] == [(table, True, True) for table in sorted(TABLES_0009)]
    assert all(rows == [] for rows in gone.values()), gone
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0009_stores_only_the_decided_columns() -> None:
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0009)

    types = {(row[0], row[1]): row[2] for row in schema["columns"]}
    at_head = {table: {c for t, c in types if t == table} for table in TABLES_0009}
    # M9 PR 2: 0012 gives the turns and the ratings a retention and an expiry, no text. M10 N5:
    # 0019 gives the hand-offs their network key.
    assert at_head == {
        t: COLUMNS_0009[t] | COLUMNS_ADDED_0012.get(t, set()) | COLUMNS_ADDED_0019.get(t, set())
        for t in TABLES_0009
    }
    assert types[("handoffs", "client_group")] == "text"
    assert types[("handoffs", "guidance_shown")] == "text[]"


@integration
@pytest.mark.anyio
async def test_migration_0009s_app_grants_and_policies_are_the_decided_ones() -> None:
    module = migration_0009()
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0009)
        granted = await privileged_roles_of(connection, TABLES_0009)

    assert set(schema["table_grants"]) == {(table, "SELECT") for table in TABLES_0009}
    expected = {
        # M10 N5: 0019 adds INSERT on the network key, and no UPDATE (S17 keeps the first key).
        ("handoffs", "INSERT", (*module.HANDOFF_INSERT_COLUMNS, migration_0019().COLUMN)),
        (
            "handoffs",
            "UPDATE",
            (
                *module.HANDOFF_RAISE_COLUMNS,
                *module.HANDOFF_PRESS_COLUMNS,
                *module.HANDOFF_STAFF_COLUMNS,
            ),
        ),
        ("widget_turns", "INSERT", module.TURN_INSERT_COLUMNS),
        ("turn_feedback", "INSERT", module.FEEDBACK_INSERT_COLUMNS),
    }
    assert set(schema["column_grants"]) == {
        (table, column, privilege) for table, privilege, columns in expected for column in columns
    }
    inserted = {c for t, c, p in schema["column_grants"] if p == "INSERT"}
    assert not inserted & {"id", "created_at", "expires_at", "status", "count", "staff_label"}
    updated = {c for t, c, p in schema["column_grants"] if p == "UPDATE"}
    assert not updated & {"business_id", "session_id", "channel", "ui_language", "retention_days"}
    restrictive = [
        p
        for p in schema["policies"]
        if p[2] == "RESTRICTIVE"
        and (p[0], p[1]) not in POLICIES_ADDED_0012  # M9 PR 2's
        and (p[0], p[1]) not in policies_added_0017()  # M10 PR 11's
        and (p[0], p[1]) not in policies_added_0018()  # M10 E3b's
    ]
    assert restrictive == [
        (
            "handoffs",
            "hidden_at_expiry",
            "RESTRICTIVE",
            [APP_ROLE],
            "SELECT",
            "(expires_at > now())",
            None,
        ),
        (
            "handoffs",
            "resolved_is_final",
            "RESTRICTIVE",
            [APP_ROLE],
            "UPDATE",
            "(status <> 'resolved'::text)",
            "true",
        ),
    ]
    permissive = sorted((p[0], p[1]) for p in schema["policies"] if p[2] == "PERMISSIVE")
    assert permissive == sorted((table, "business_isolation") for table in TABLES_0009)
    # M10 PR 11: the purge role deletes expired turns and ratings (0017); M10 E3b: it blanks expired
    # hand-offs' text (0018: column grants only, never a DELETE; tests/test_migration_0018.py).
    assert granted == {
        "handoffs": {APP_ROLE, PURGE_ROLE},
        "widget_turns": {APP_ROLE, PURGE_ROLE},
        "turn_feedback": {APP_ROLE, PURGE_ROLE},
    }


SESSION_FOR: Final = text(
    "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, expires_at)"
    " VALUES (:b, 'customer', :sha256, 'web', 'en', now() + interval '1 hour') RETURNING id"
)
TURN_FOR: Final = text(
    "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, channel, ui_language,"
    " server_latency_ms) VALUES (:b, :s, :t, 'reply', 'web', 'en', 1)"
)
FEEDBACK_FOR: Final = text(
    "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating)"
    " VALUES (:b, :s, :t, 'up')"
)
HANDOFF_AS_OWNER: Final = text(
    "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, retention_days, created_at)"
    " VALUES (:b, :s, :t, 'turn', 'safety', 'urgent', 'web', 'en', :days,"
    " now() - make_interval(days => :age)) RETURNING id"
)
RESOLVE: Final = text(
    "UPDATE handoffs SET status = 'resolved', resolved_at = now(), resolved_by = :staff,"
    " staff_label = 'needed' WHERE business_id = :b AND id = :id RETURNING id"
)
REOPEN: Final = text("UPDATE handoffs SET status = 'open', staff_label = NULL WHERE id = :id")
VISIBLE_HANDOFFS: Final = text("SELECT id FROM handoffs")


def new_handoff(
    business_id: str, session_id: UUID, priority: str, reason: str
) -> handoff_store.NewHandoff:
    return handoff_store.NewHandoff(
        business_id=business_id,
        session_id=session_id,
        trace_id=secrets.token_hex(16),
        origin=handoff_store.Origin.TURN,
        reason=HandoffReason(reason),
        priority=Priority(priority),
        intent=None,
        ui_language="en",
        guidance_shown=(f"line {priority}",),
        message_masked=f"message {priority}",
        retention_days=30,
    )


@integration
@pytest.mark.anyio
async def test_migration_0009_keeps_one_open_hand_off_per_session_and_raises_it_upwards() -> None:
    # S17 against Postgres, as the app role: the store's own statements, its partial index and the
    # app role's grants (the CASE over `array_position` and `ON CONFLICT ... WHERE`).
    a = f"mig-a-{secrets.token_hex(4)}"
    async with owner_rolled_back() as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": a})
        staff = await connection.scalar(STAFF, {"b": a})
        await as_app(connection, a)
        session = await connection.scalar(SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256})
        add = handoff_store.store_handoff
        first = await add(connection, new_handoff(a, session, "normal", "safety_floor_off"))
        same = await add(connection, new_handoff(a, session, "normal", "guard_error"))
        raised = await add(connection, new_handoff(a, session, "urgent", "safety"))
        lower = await add(connection, new_handoff(a, session, "high", "budget"))
        pressed = await handoff_store.press_button(
            connection,
            handoff_store.NewHandoff(
                business_id=a,
                session_id=session,
                trace_id=secrets.token_hex(16),
                origin=handoff_store.Origin.BUTTON,
                reason=HandoffReason.CUSTOMER_ASKED,
                priority=Priority.NORMAL,
                intent=None,
                ui_language="en",
                guidance_shown=(),
                message_masked=None,
                retention_days=30,
            ),
        )
        row = (
            await connection.execute(
                text(
                    "SELECT reason, priority, count, message_masked, guidance_shown, raised_at"
                    " IS NOT NULL AS raised, pressed_at IS NOT NULL AS pressed, status"
                    " FROM handoffs WHERE id = :id"
                ),
                {"id": first.id},
            )
        ).one()
        resolved = await connection.scalar(RESOLVE, {"b": a, "id": first.id, "staff": staff})
        reopened = (await connection.execute(REOPEN, {"id": first.id})).rowcount
        after = await add(connection, new_handoff(a, session, "normal", "other"))

    assert {first.id, same.id, raised.id, lower.id, pressed.id} == {first.id}
    assert [h.count for h in (first, same, raised, lower, pressed)] == [1, 2, 3, 4, 4]
    assert [h.priority.value for h in (first, same, raised, lower)] == [
        "normal",
        "normal",
        "urgent",
        "urgent",
    ]
    assert tuple(row) == (
        "safety",
        "urgent",
        4,
        "message urgent",
        ["line urgent"],
        True,
        True,  # the press is recorded on the open row (noah's PR 2 review)
        "open",
    )
    # D11 from the row as stored (zara's PR 2 review): a normal system row invites a follow-up;
    # once raised to an urgent `safety` row, neither the store nor the press does.
    assert [h.follow_up for h in (first, same, raised, lower, pressed)] == [
        True,
        True,
        False,
        False,
        False,
    ]
    assert resolved == first.id
    assert reopened == 0  # `resolved_is_final` [proposal]
    assert after.id != first.id and after.count == 1  # a resolved row left the index


HANDOFF_REFUSALS: Final = {
    "choose an id": "42501",
    "choose created_at": "42501",
    "insert a status": "42501",
    "move it to another session": "42501",
    "change its retention": "42501",
    "delete a hand-off": "42501",
    "delete a turn": "42501",
    "update a turn": "42501",
    "insert for b": "42501",
    "a second open row": "23505",
    "a button that is not customer_asked": "23514",
    "a label on a system reason": "23514",
    "a label on an open row": "23514",
    "an unknown reason": "23514",
    "a masked message over the bound": "23514",
    "an empty guidance line": "23514",
    "a hand-off of b's session": "23503",
    "a turn of b's session": "23503",
    "a hand-off with a reason and no priority": "23502",
    "a turn that hands off with no reason": "23514",
    "an answer without its outcome": "23514",
    "an outcome on a turn that is no answer": "23514",
    "an unknown answer outcome": "23514",
    "a button without its press time": "23514",
    "a press time before the row": "23514",
    "a rating of another session's turn": "23503",
    "a second rating of one turn": "23505",
}


@integration
@pytest.mark.anyio
async def test_migration_0009_refuses_what_the_app_role_must_never_write() -> None:
    a, b = (f"mig-{letter}-{secrets.token_hex(4)}" for letter in "ab")
    async with owner_rolled_back() as connection:
        for business in (a, b):
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
        others = await connection.scalar(SESSION_FOR, {"b": b, "sha256": fresh_token(b).sha256})
        staff = await connection.scalar(STAFF, {"b": a})
        await as_app(connection, a)
        mine = await connection.scalar(SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256})
        second = await connection.scalar(SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256})
        trace, unrated = secrets.token_hex(16), secrets.token_hex(16)
        for turn_trace in (trace, unrated):
            await connection.execute(TURN_FOR, {"b": a, "s": mine, "t": turn_trace})
        await connection.execute(
            text(
                "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority,"
                " channel, ui_language, retention_days) VALUES (:b, :s, :t, 'turn', 'safety',"
                " 'urgent', 'web', 'en', 30)"
            ),
            {"b": a, "s": mine, "t": secrets.token_hex(16)},
        )
        await connection.execute(FEEDBACK_FOR, {"b": a, "s": mine, "t": trace})
        refusals = {
            case: await refused_sqlstate(connection, text(sql), params)
            for case, (sql, params) in handoff_refusals(
                a, b, Sessions(mine, second, others), staff, (trace, unrated)
            ).items()
        }

    assert refusals == HANDOFF_REFUSALS


class Sessions(NamedTuple):
    mine: object
    """a's session with an open hand-off, a rated turn and an unrated one."""
    second: object
    """Another session of a, with nothing yet."""
    others: object
    """b's session."""


def handoff_refusals(
    a: str, b: str, sessions: Sessions, staff: object, traces: tuple[str, str]
) -> dict[str, tuple[str, Mapping[str, object]]]:
    """Each statement the app role must never get through, acting for a (`sessions`; `traces`:
    the rated and the unrated turn of `sessions.mine`; `staff`: a's member)."""
    mine, second, others = sessions
    trace, unrated = traces
    columns = (
        "business_id, session_id, trace_id, origin, reason, priority, channel, ui_language,"
        " retention_days"
    )
    good = {
        "b": a,
        "s": second,
        "t": secrets.token_hex(16),
        "origin": "turn",
        "reason": "safety",
        "priority": "urgent",
    }
    insert = (
        f"INSERT INTO handoffs ({columns}) VALUES (:b, :s, :t, :origin, :reason, :priority,"  # noqa: S608 (constants, no input)
        " 'web', 'en', 30)"
    )

    def handoff(**changes: object) -> tuple[str, Mapping[str, object]]:
        return insert, {**good, **changes}

    def extra(column: str, value: str) -> tuple[str, Mapping[str, object]]:
        sql = (
            f"INSERT INTO handoffs ({columns}, {column}) VALUES (:b, :s, :t, 'turn', 'safety',"  # noqa: S608 (constants)
            f" 'urgent', 'web', 'en', 30, {value})"
        )
        return sql, {"b": a, "s": second, "t": secrets.token_hex(16)}

    turn = (
        "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, reason, priority,"
        " answer_outcome, channel, ui_language, server_latency_ms) VALUES (:b, :s, :t, :kind,"
        " :reason, :priority, :outcome, 'web', 'en', 1)"
    )

    def turn_of(**changes: object) -> tuple[str, Mapping[str, object]]:
        values = {"b": a, "s": mine, "t": secrets.token_hex(16), "kind": "reply"}
        return turn, {"reason": None, "priority": None, "outcome": None, **values, **changes}

    return {
        "choose an id": extra("id", "gen_random_uuid()"),
        "choose created_at": extra("created_at", "now() - interval '1 day'"),
        "insert a status": extra("status", "'claimed'"),
        "move it to another session": ("UPDATE handoffs SET session_id = :s", {"s": second}),
        "change its retention": ("UPDATE handoffs SET retention_days = 90", {}),
        "delete a hand-off": ("DELETE FROM handoffs", {}),
        "delete a turn": ("DELETE FROM widget_turns", {}),
        "update a turn": ("UPDATE widget_turns SET kind = 'answer'", {}),
        "insert for b": handoff(b=b, s=others),
        "a second open row": handoff(s=mine),
        "a button that is not customer_asked": handoff(origin="button"),
        "a label on a system reason": (
            "UPDATE handoffs SET status = 'resolved', resolved_at = now(), resolved_by = :staff,"
            " staff_label = 'needed', reason = 'guard_error' WHERE session_id = :s",
            {"s": mine, "staff": staff},
        ),
        "a label on an open row": (
            "UPDATE handoffs SET staff_label = 'needed' WHERE session_id = :s",
            {"s": mine},
        ),
        "an unknown reason": handoff(reason="because"),
        "a masked message over the bound": (
            "UPDATE handoffs SET message_masked = repeat('m', 2001) WHERE session_id = :s",
            {"s": mine},
        ),
        "an empty guidance line": (
            "UPDATE handoffs SET guidance_shown = ARRAY['ok', ''] WHERE session_id = :s",
            {"s": mine},
        ),
        "a hand-off of b's session": handoff(s=others),
        "a turn of b's session": turn_of(s=others),
        "a hand-off with a reason and no priority": handoff(priority=None),
        "a turn that hands off with no reason": turn_of(kind="handoff", priority="urgent"),
        # noah's PR 2 review: an answer and an abstention are told apart, on answers only.
        "an answer without its outcome": turn_of(kind="answer"),
        "an outcome on a turn that is no answer": turn_of(outcome="answered"),
        "an unknown answer outcome": turn_of(kind="answer", outcome="maybe"),
        "a button without its press time": (
            "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority,"
            " channel, ui_language, retention_days) VALUES (:b, :s, :t, 'button',"
            " 'customer_asked', 'normal', 'web', 'en', 30)",
            {"b": a, "s": second, "t": secrets.token_hex(16)},
        ),
        "a press time before the row": (
            "UPDATE handoffs SET pressed_at = created_at - interval '1 second'"
            " WHERE session_id = :s",
            {"s": mine},
        ),
        "a rating of another session's turn": (  # unrated: only the turn's key can refuse it
            "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating)"
            " VALUES (:b, :s, :t, 'down')",
            {"b": a, "s": second, "t": unrated},
        ),
        "a second rating of one turn": (
            "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating)"
            " VALUES (:b, :s, :t, 'down')",
            {"b": a, "s": mine, "t": trace},
        ),
    }


@integration
@pytest.mark.anyio
async def test_migration_0009_hides_an_expired_hand_off_from_the_app_and_sets_expiry_itself() -> (
    None
):
    a = f"mig-a-{secrets.token_hex(4)}"
    async with owner_rolled_back() as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": a})
        sessions = [
            await connection.scalar(SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256})
            for _ in range(2)
        ]
        old = await connection.scalar(
            HANDOFF_AS_OWNER,
            {"b": a, "s": sessions[0], "t": secrets.token_hex(16), "days": 1, "age": 2},
        )
        live = await connection.scalar(
            HANDOFF_AS_OWNER,
            {"b": a, "s": sessions[1], "t": secrets.token_hex(16), "days": 30, "age": 0},
        )
        span = await connection.scalar(
            text("SELECT expires_at - created_at FROM handoffs WHERE id = :id"), {"id": live}
        )
        await as_app(connection, a)
        seen = set(await connection.scalars(VISIBLE_HANDOFFS))

    assert span == timedelta(days=30)  # generated from the retention, in UTC
    assert seen == {live} and old not in seen  # the expired one is hidden by `hidden_at_expiry`


# ── Migration 0010: a resolved decision hand-off always carries its label (M8 PR 3) ──────────

MIGRATION_0010 = VERSIONS / "0010_decision_label_required.py"


def migration_0010() -> ModuleType:
    return load_migration(MIGRATION_0010)


def test_migration_0010_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0010()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0010", "0009")
    assert (
        "ALTER TABLE handoffs ADD CONSTRAINT handoffs_decision_label_at_resolve CHECK ("
        f"{module.LABEL_REQUIRED})",
    ) == module.UPGRADE
    assert module.DOWNGRADE == (
        "ALTER TABLE handoffs DROP CONSTRAINT handoffs_decision_label_at_resolve",
    )
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0010s_system_set_is_the_codes_and_0009s() -> None:
    from vectapilot_api.staff.handoffs import SYSTEM_REASONS
    from vectapilot_api.tooleval.metrics import INFRASTRUCTURE_HANDOFF_REASONS

    module = migration_0010()

    assert module.SYSTEM_REASONS == migration_0009().SYSTEM_REASONS
    assert tuple(sorted(INFRASTRUCTURE_HANDOFF_REASONS)) == module.SYSTEM_REASONS
    assert tuple(sorted(reason.value for reason in SYSTEM_REASONS)) == module.SYSTEM_REASONS
    assert module.LABEL_REQUIRED.startswith("status <> 'resolved' OR origin <> 'turn' OR reason")
    assert module.LABEL_REQUIRED.endswith(" OR staff_label IS NOT NULL")


@integration
@pytest.mark.anyio
async def test_migration_0010_downgrades_and_upgrades_to_the_same_schema() -> None:
    module = migration_0010()
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, ("handoffs",))
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, ("handoffs",))
        for statement in module.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, ("handoffs",))

    names = {row[1] for row in before["constraints"]}
    assert "handoffs_decision_label_at_resolve" in names
    assert {row[1] for row in gone["constraints"]} == names - {"handoffs_decision_label_at_resolve"}
    assert after == before


RESOLVE_AS: Final = text(
    "UPDATE handoffs SET status = 'resolved', resolved_at = now(), resolved_by = :staff,"
    " staff_label = CAST(:label AS text), origin = :origin, reason = :reason,"
    " pressed_at = coalesce(pressed_at, now())"
    " WHERE business_id = :b AND id = :id"
)
"""The owner's direct resolve of one row as `origin` and `reason`, with or without a label (a
press time set, so 0009's "a button has its press time" never decides a case)."""


@integration
@pytest.mark.anyio
async def test_migration_0010_requires_a_label_exactly_on_a_resolved_decision_turn() -> None:
    # The label rule both ways, by the database alone (0009's CHECK refuses a label where none
    # belongs; 0010's requires one where it does): on the owner's connection, so no RLS or grant
    # decides anything here.
    a = f"mig-a-{secrets.token_hex(4)}"
    cases = {
        "a decision turn without a label": ("turn", "customer_asked", None),
        "a safety turn without a label": ("turn", "safety", None),
        "a decision turn with a label": ("turn", "routed", "needed"),
        "a system turn without a label": ("turn", "guard_error", None),
        "a system turn with a label": ("turn", "safety_floor_off", "unsure"),
        "a button without a label": ("button", "customer_asked", None),
        "a button with a label": ("button", "customer_asked", "not_needed"),
    }
    async with owner_rolled_back() as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": a})
        staff = await connection.scalar(STAFF, {"b": a})
        outcomes: dict[str, str | None] = {}
        for case, (origin, reason, label) in cases.items():
            session = await connection.scalar(
                SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256}
            )
            row = await connection.scalar(
                HANDOFF_AS_OWNER,
                {"b": a, "s": session, "t": secrets.token_hex(16), "days": 30, "age": 0},
            )
            params = {"b": a, "id": row, "staff": staff, "label": label}
            statement = RESOLVE_AS.bindparams(origin=origin, reason=reason)
            try:
                async with connection.begin_nested():
                    await connection.execute(statement, params)
                outcomes[case] = None
            except DBAPIError as error:
                outcomes[case] = getattr(error.orig, "sqlstate", None)

    assert outcomes == {
        "a decision turn without a label": "23514",  # 0010
        "a safety turn without a label": "23514",  # 0010: `safety` is a decision
        "a decision turn with a label": None,
        "a system turn without a label": None,
        "a system turn with a label": "23514",  # 0009
        "a button without a label": None,
        "a button with a label": "23514",  # 0009
    }


@integration
@pytest.mark.anyio
async def test_the_staff_statements_claim_once_and_check_the_label_rule_in_the_resolve() -> None:
    # PR 3a's store as the app role, under RLS, with 0009's grants and policies and 0010's CHECK:
    # one claim wins, a second is refused; a claimed system row raised by S17 to a decision row
    # now needs a label, checked in the resolve's own UPDATE; the resolve is final.
    from vectapilot_api.staff import handoffs as staff

    a = f"mig-a-{secrets.token_hex(4)}"
    async with owner_rolled_back() as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": a})
        member = await connection.scalar(STAFF, {"b": a})
        other = await connection.scalar(STAFF, {"b": a})
        await as_app(connection, a)
        session = await connection.scalar(SESSION_FOR, {"b": a, "sha256": fresh_token(a).sha256})
        row = await handoff_store.store_handoff(
            connection, new_handoff(a, session, "high", "not_covered_language")
        )
        claimed = await staff.claim_handoff(connection, a, row.id, member)
        again = await staff.claim_handoff(connection, a, row.id, other)
        unknown = await staff.claim_handoff(connection, a, UUID(int=1), member)
        # S17 raises the claimed system row to a decision at the same priority (Z3 (a)), and
        # bumps its count: a resolve of the version read before (count 1) is refused (zara).
        await handoff_store.store_handoff(connection, new_handoff(a, session, "high", "safety"))
        stale = await staff.resolve_handoff(
            connection,
            a,
            row.id,
            member,
            label=staff.StaffLabel.NOT_NEEDED,
            reply=None,
            seen_count=1,
        )
        by_other = await staff.resolve_handoff(
            connection, a, row.id, other, label=staff.StaffLabel.NEEDED, reply=None, seen_count=2
        )
        unlabelled = await staff.resolve_handoff(
            connection, a, row.id, member, label=None, reply=None, seen_count=2
        )
        replied = await staff.resolve_handoff(
            connection,
            a,
            row.id,
            member,
            label=staff.StaffLabel.NEEDED,
            reply="Hello",
            seen_count=2,
        )
        resolved = await staff.resolve_handoff(
            connection, a, row.id, member, label=staff.StaffLabel.NEEDED, reply=None, seen_count=2
        )
        twice = await staff.resolve_handoff(
            connection, a, row.id, member, label=staff.StaffLabel.NEEDED, reply=None, seen_count=2
        )
        page = await staff.queue_page(connection, a, status=handoff_store.HandoffStatus.RESOLVED)

    assert not isinstance(claimed, staff.Refusal) and claimed.claimed_by == member
    assert (again, unknown) == (staff.Refusal.ALREADY_CLAIMED, staff.Refusal.NOT_FOUND)
    assert stale is staff.Refusal.CHANGED  # never a `not_needed` label on an unread emergency
    assert by_other is staff.Refusal.NOT_CLAIMED
    assert unlabelled is staff.Refusal.LABEL_REQUIRED  # the raise made it a decision row
    assert replied is staff.Refusal.REPLY_NOT_SHOWN  # `safety`: the widget never polls it
    assert not isinstance(resolved, staff.Refusal)
    assert (resolved.status, resolved.reason) == (
        handoff_store.HandoffStatus.RESOLVED,
        HandoffReason.SAFETY,
    )
    assert twice is staff.Refusal.NOT_CLAIMED  # `resolved_is_final`: no second resolve
    assert [placed.item.id for placed in page.rows] == [row.id]
    assert page.urgent_open == 0  # high, then resolved: nothing urgent is open


# ── Migration 0011: extraction review decisions, append-only (M8 PR 3, part 3b) ──────────────

MIGRATION_0011 = VERSIONS / "0011_extraction_reviews.py"
TABLES_0011: Final = ("extraction_reviews",)
COLUMNS_0011: Final = {
    "business_id",
    "id",
    "extraction_id",
    "field",
    "decision",
    "value",
    "decided_by",
    "decided_at",
}
"""The decision, its value and who decided when: no other text."""


def migration_0011() -> ModuleType:
    return load_migration(MIGRATION_0011)


def test_migration_0011_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0011()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0011", "0010")
    assert module.DOWNGRADE == ("DROP TABLE extraction_reviews",)


def test_migration_0011_is_under_the_business_policy_and_grants_no_change() -> None:
    module = migration_0011()

    assert (module.TABLE,) == TABLES_0011 and module.APP_ROLE == APP_ROLE
    for statement in module.row_security("extraction_reviews"):
        assert statement in module.UPGRADE, statement
    for mode in ("ENABLE", "FORCE"):
        assert f"ALTER TABLE extraction_reviews {mode} ROW LEVEL SECURITY" in module.UPGRADE
    grants = " ".join(module.GRANTS)
    for privilege in ("UPDATE", "DELETE", "TRUNCATE", " ALL "):
        assert privilege not in grants, privilege  # append-only: the app never changes a row
    assert not {"id", "decided_at"} & set(module.INSERT_COLUMNS)
    # The field's key, ON DELETE CASCADE (the owner's extraction purge takes decisions too), and
    # the staff member's, without: both pair the business.
    assert (
        "FOREIGN KEY (business_id, extraction_id, field)\n"
        "            REFERENCES extraction_fields (business_id, extraction_id, field) ON DELETE"
        " CASCADE" in module.CREATE_TABLE
    )
    assert (
        "FOREIGN KEY (business_id, decided_by) REFERENCES staff_users (business_id, id),"
        in module.CREATE_TABLE
    )
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0011s_checks_mirror_the_code_and_0007() -> None:
    from vectapilot_api.staff.extractions import DECIDE, VALUE_MAX, Decision

    module, extraction_tables = migration_0011(), migration_0007()

    assert tuple(decision.value for decision in Decision) == module.DECISIONS
    assert Decision.CORRECTED.value == module.CORRECTED
    assert Decision.CONFIRMED.value == module.CONFIRMED
    assert module.VALUE_MAX == extraction_tables.VALUE_MAX == VALUE_MAX == STORED_VALUE_MAX
    assert (module.SNAKE, module.SNAKE_LENGTH) == (
        extraction_tables.SNAKE,
        extraction_tables.SNAKE_LENGTH,
    )
    assert extraction_routing.FieldStatus.REVIEW.value == module.REVIEW_STATUS
    # The route's insert names exactly the granted columns.
    inserted = DECIDE.text.split("(", 1)[1].split(")", 1)[0]
    assert tuple(column.strip() for column in inserted.split(",")) == module.INSERT_COLUMNS


@integration
@pytest.mark.anyio
async def test_migration_0011_downgrades_and_upgrades_to_the_same_schema() -> None:
    module = migration_0011()
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, TABLES_0011)
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLES_0011)
        for statement in module.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLES_0011)

    assert before["tables"] == [("extraction_reviews", True, True)]
    assert all(rows == [] for rows in gone.values()), gone
    assert after == before
    columns = {row[1] for row in before["columns"]}
    assert columns == COLUMNS_0011
    defaults = {row[1]: row[4] for row in before["columns"]}
    assert defaults["decided_at"] == "clock_timestamp()"


@integration
@pytest.mark.anyio
async def test_migration_0011s_app_grants_and_policies_are_the_decided_ones() -> None:
    module = migration_0011()
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0011)
        granted = await privileged_roles_of(connection, TABLES_0011)

    assert set(schema["table_grants"]) == {("extraction_reviews", "SELECT")}
    assert set(schema["column_grants"]) == {
        ("extraction_reviews", column, "INSERT") for column in module.INSERT_COLUMNS
    }
    restrictive = {p[1]: p for p in schema["policies"] if p[2] == "RESTRICTIVE"}
    assert set(restrictive) == {"hidden_at_expiry", "decided_on_a_live_field"}
    hidden, decided = restrictive["hidden_at_expiry"], restrictive["decided_on_a_live_field"]
    assert (hidden[3], hidden[4], hidden[6]) == ([APP_ROLE], "SELECT", None)
    assert "FROM extractions e" in str(hidden[5]) and "(e.expires_at > now())" in str(hidden[5])
    assert (decided[3], decided[4], decided[5]) == ([APP_ROLE], "INSERT", None)
    assert "(f.status = 'review'::text)" in str(decided[6])
    assert "(extraction_reviews.decision <> 'confirmed'::text)" in str(decided[6])
    assert "(e.expires_at > now())" in str(decided[6])
    permissive = [(p[0], p[1]) for p in schema["policies"] if p[2] == "PERMISSIVE"]
    assert permissive == [("extraction_reviews", "business_isolation")]
    assert granted == {"extraction_reviews": {APP_ROLE}}


REVIEW_FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page) VALUES (:b, :e, :field, 'review', 'medium', ARRAY['always_review'],"
    " to_jsonb(CAST('Bella' AS text)), 'Pet name: Bella', 1)"
)
ACCEPTED_FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page) VALUES (:b, :e, 'pet_species', 'accepted', 'high', '{}',"
    " to_jsonb(CAST('dog' AS text)), 'Species: dog', 1)"
)
RAW_DECISION: Final = text(
    "INSERT INTO extraction_reviews (business_id, extraction_id, field, decision, value,"
    " decided_by) VALUES (:b, :e, :field, :decision, :value, :staff)"
)
"""A decision written directly, past the route's own conditions: only the database stops it."""
VISIBLE_DECISIONS: Final = text("SELECT extraction_id FROM extraction_reviews")


@integration
@pytest.mark.anyio
async def test_migration_0011_appends_decisions_on_live_fields_and_confirms_only_in_review() -> (
    None
):
    from vectapilot_api.staff import extractions as review

    a, b = (f"mig-{letter}-{secrets.token_hex(4)}" for letter in "ab")
    async with owner_rolled_back() as connection:
        for business in (a, b):
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
        member = await connection.scalar(STAFF, {"b": a})
        other_member = await connection.scalar(STAFF, {"b": b})
        live = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 30})).one()
        expired = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 7})).one()
        others = (await connection.execute(NEW_EXTRACTION, {"b": b, "days": 30})).one()
        for business, row in ((a, live), (a, expired), (b, others)):
            await connection.execute(
                REVIEW_FIELD, {"b": business, "e": row.id, "field": "pet_name"}
            )
        await connection.execute(ACCEPTED_FIELD, {"b": a, "e": live.id})
        # The owner decides on the soon-expired extraction while it is live, then ages it.
        await connection.execute(
            RAW_DECISION,
            {
                "b": a,
                "e": expired.id,
                "field": "pet_name",
                "decision": "rejected",
                "value": None,
                "staff": member,
            },
        )
        assert await connection.scalar(AGE, {"b": a, "id": expired.id, "days": 8}) is True

        await as_app(connection, a)
        first = await review.decide_field(
            connection,
            a,
            live.id,
            "pet_name",
            member,
            decision=review.Decision.CORRECTED,
            value="Bela",
        )
        undo = await review.decide_field(
            connection,
            a,
            live.id,
            "pet_name",
            member,
            decision=review.Decision.CONFIRMED,
            value=None,
        )
        # ananya's PR 3 review: a silent error found in review is recorded on an accepted field.
        silent = await review.decide_field(
            connection,
            a,
            live.id,
            "pet_species",
            member,
            decision=review.Decision.CORRECTED,
            value="cat",
        )
        reviewed = await review.review_page(connection, a, status=review.ReviewStatus.REVIEWED)
        waiting = await review.review_page(connection, a)
        refused = {
            "accepted": await review.decide_field(
                connection,
                a,
                live.id,
                "pet_species",
                member,
                decision=review.Decision.CONFIRMED,
                value=None,
            ),
            "unknown field": await review.decide_field(
                connection,
                a,
                live.id,
                "microchip",
                member,
                decision=review.Decision.CONFIRMED,
                value=None,
            ),
            "expired": await review.decide_field(
                connection,
                a,
                expired.id,
                "pet_name",
                member,
                decision=review.Decision.CONFIRMED,
                value=None,
            ),
            "b's": await review.decide_field(
                connection,
                a,
                others.id,
                "pet_name",
                member,
                decision=review.Decision.CONFIRMED,
                value=None,
            ),
            "unchanged": await review.decide_field(
                connection,
                a,
                live.id,
                "pet_name",
                member,
                decision=review.Decision.CORRECTED,
                value="Bella",  # the stored value
            ),
        }
        # The undo (ananya): withdrawn, the field is undecided again and the extraction back in
        # the working list; a second withdrawal has nothing to take back.
        withdrawn = await review.decide_field(
            connection,
            a,
            live.id,
            "pet_name",
            member,
            decision=review.Decision.WITHDRAWN,
            value=None,
        )
        twice = await review.decide_field(
            connection,
            a,
            live.id,
            "pet_name",
            member,
            decision=review.Decision.WITHDRAWN,
            value=None,
        )
        detail = await review.extraction_detail(connection, a, live.id)
        waiting_again = await review.review_page(connection, a)
        visible = set(await connection.scalars(VISIBLE_DECISIONS))

        def raw(**changes: object) -> dict[str, object]:
            return {
                "b": a,
                "e": live.id,
                "field": "pet_name",
                "decision": "confirmed",
                "value": None,
                "staff": member,
                **changes,
            }

        refusals = {
            "update": await refused_sqlstate(
                connection, text("UPDATE extraction_reviews SET decision = 'rejected'"), {}
            ),
            "delete": await refused_sqlstate(
                connection, text("DELETE FROM extraction_reviews"), {}
            ),
            "choose decided_at": await refused_sqlstate(
                connection,
                text(
                    "INSERT INTO extraction_reviews (business_id, extraction_id, field, decision,"
                    " decided_by, decided_at) VALUES (:b, :e, 'pet_name', 'confirmed', :staff,"
                    " now() - interval '1 year')"
                ),
                {"b": a, "e": live.id, "staff": member},
            ),
            "a confirm on an accepted field": await refused_sqlstate(
                connection, RAW_DECISION, raw(field="pet_species")
            ),
            "an expired extraction": await refused_sqlstate(
                connection, RAW_DECISION, raw(e=expired.id)
            ),
            "a correction without a value": await refused_sqlstate(
                connection, RAW_DECISION, raw(decision="corrected")
            ),
            "a value on a confirm": await refused_sqlstate(
                connection, RAW_DECISION, raw(value="Bela")
            ),
            "a value over the bound": await refused_sqlstate(
                connection, RAW_DECISION, raw(decision="corrected", value="x" * 201)
            ),
            "another decision": await refused_sqlstate(
                connection, RAW_DECISION, raw(decision="maybe")
            ),
            "b's member": await refused_sqlstate(connection, RAW_DECISION, raw(staff=other_member)),
            "for b": await refused_sqlstate(connection, RAW_DECISION, raw(b=b, e=others.id)),
            "a value on a withdrawal": await refused_sqlstate(
                connection, RAW_DECISION, raw(decision="withdrawn", value="Bela")
            ),
        }
        # The policy lets a rejection through on an accepted field (the positive control).
        async with connection.begin_nested() as allowed:
            await connection.execute(RAW_DECISION, raw(field="pet_species", decision="rejected"))
            await allowed.rollback()

    assert not isinstance(first, review.DecisionRefusal)
    assert not isinstance(undo, review.DecisionRefusal)
    assert (first.decision, first.value, first.decided_by) == (
        review.Decision.CORRECTED,
        "Bela",
        member,
    )
    assert undo.decided_at > first.decided_at  # clock_timestamp(): ordered in one transaction
    assert not isinstance(silent, review.DecisionRefusal) and silent.value == "cat"
    assert refused == {
        "accepted": review.DecisionRefusal.NOT_IN_REVIEW,  # nobody needs to confirm it
        "unknown field": review.DecisionRefusal.FIELD_NOT_FOUND,
        "expired": review.DecisionRefusal.EXTRACTION_NOT_FOUND,
        "b's": review.DecisionRefusal.EXTRACTION_NOT_FOUND,
        "unchanged": review.DecisionRefusal.CORRECTION_UNCHANGED,
    }
    # Before the withdrawal: the latest row wins (the confirm), and the extraction is reviewed
    # (its one field in review decided; the accepted field's correction counts for nothing here).
    assert [row.id for row in reviewed.rows] == [live.id]
    assert live.id not in [row.id for row in waiting.rows]
    assert not isinstance(withdrawn, review.DecisionRefusal)
    assert twice is review.DecisionRefusal.NOTHING_TO_WITHDRAW
    assert detail is not None
    fields = {row.field: row for row in detail.fields}
    assert (fields["pet_name"].current, fields["pet_name"].decisions) == (None, 3)
    species = fields["pet_species"].current
    assert species is not None and (species.decision, species.value) == (
        review.Decision.CORRECTED,
        "cat",
    )
    assert live.id in [row.id for row in waiting_again.rows]  # undecided again
    assert visible == {live.id}  # the expired extraction's decision is hidden with it
    assert refusals == {
        "update": "42501",  # no UPDATE grant: append-only
        "delete": "42501",
        "choose decided_at": "42501",  # no column grant: the database's clock
        "a confirm on an accepted field": "42501",  # `decided_on_a_live_field`'s WITH CHECK
        "an expired extraction": "42501",
        "a correction without a value": "23514",
        "a value on a confirm": "23514",
        "a value over the bound": "23514",
        "another decision": "23514",
        "b's member": "23503",  # the composite key pairs the business
        "for b": "42501",  # the business policy's WITH CHECK
        "a value on a withdrawal": "23514",
    }


@integration
@pytest.mark.anyio
async def test_migration_0011s_decisions_go_with_their_extraction_in_the_owners_purge() -> None:
    from vectapilot_api.extraction.purge import purge_expired

    a = f"mig-a-{secrets.token_hex(4)}"
    count = text("SELECT count(*) FROM extraction_reviews WHERE business_id = :b")
    async with owner_rolled_back() as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": a})
        member = await connection.scalar(STAFF, {"b": a})
        expired = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 7})).one()
        live = (await connection.execute(NEW_EXTRACTION, {"b": a, "days": 30})).one()
        for row in (expired, live):
            await connection.execute(REVIEW_FIELD, {"b": a, "e": row.id, "field": "pet_name"})
            await connection.execute(
                RAW_DECISION,
                {
                    "b": a,
                    "e": row.id,
                    "field": "pet_name",
                    "decision": "confirmed",
                    "value": None,
                    "staff": member,
                },
            )
        assert await connection.scalar(AGE, {"b": a, "id": expired.id, "days": 8}) is True
        before = await connection.scalar(count, {"b": a})
        await connection.execute(SET_BUSINESS, {"b": a})
        purged = await purge_expired(connection, a)
        after = await connection.scalar(count, {"b": a})

    assert (before, purged, after) == (2, 1, 1)  # the cascade: field, then its decisions


# ── Migration 0012: the trace store (ADR 0020, M9 PR 2) ─────────────────────────────────────

MIGRATION_0012 = VERSIONS / "0012_trace_store.py"
MIGRATION_0013 = VERSIONS / "0013_untraced_app_errors.py"
LATEST_TRACE_CHECKS: Final = MIGRATION_0012
"""The migration whose named list CHECKs on the trace tables are current (noah F4, review of PR
2), but those `TRACE_CHECKS_READDED` names. When the code adds a span name, status, attribute key,
check code, call outcome, input type or stored drop reason, a NEW migration drops and re-adds that
named CHECK and `TRACE_CHECKS_READDED` maps the name to it: 0012 is never edited once merged."""
TRACE_CHECKS_READDED: Final = {"trace_drops_reason": MIGRATION_0013}
"""Each named list CHECK a later migration dropped and re-added, and that migration (M10 PR 12:
`app_error`)."""
FROZEN: Final = (
    "the code's list changed: add a NEW migration that drops and re-adds this named CHECK and map"
    " it in TRACE_CHECKS_READDED; never edit 0012 or 0013 (merged: a database already at them keeps"
    " the old CHECK and refuses every batch that carries the new value)"
)
NEW_TABLES_0012: Final = ("trace_spans", "embedding_calls", "trace_drops")
TABLES_0012: Final = (*NEW_TABLES_0012, "llm_calls", "widget_turns", "turn_feedback")
COLUMNS_ADDED_0012: Final = {
    "llm_calls": {"retention_days", "expires_at"},
    "widget_turns": {"retention_days", "expires_at"},
    "turn_feedback": {"retention_days", "expires_at"},
}
POLICIES_ADDED_0012: Final = frozenset(
    (table, "hidden_at_expiry") for table in ("widget_turns", "turn_feedback")
)
"""What 0012 adds to 0009's tables (0009's own tests leave it out)."""
SPAN_COLUMNS_0012: Final = {
    "business_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "seq",
    "session_id",
    "started_at",
    "start_offset_ms",
    "duration_ms",
    "approximate",
    "status",
    "attrs",
    "retention_days",
    "created_at",
    "expires_at",
}
"""O1's columns, `seq` and `approximate`, and the retention: no text column (O1)."""
DROP_COLUMNS_0012: Final = {
    "business_id",
    "id",
    "reason",
    "count",
    "first_at",
    "last_at",
    "retention_days",
    "created_at",
    "expires_at",
}
"""noah F2 (c): a closed reason, a count and its window, and the retention."""


def migration_0012() -> ModuleType:
    return load_migration(MIGRATION_0012)


def migration_0013() -> ModuleType:
    return load_migration(MIGRATION_0013)


def code_lists() -> dict[str, set[str]]:
    """Each named list CHECK on the trace tables, and the code's list it must hold (noah F4)."""
    from vectapilot_api.embeddings.base import InputType
    from vectapilot_api.gateway.types import CallOutcome
    from vectapilot_api.trace.types import CheckCode, SpanAttrs, SpanName, SpanStatus, StoredDrop

    outcomes = {outcome.value for outcome in CallOutcome}
    return {
        "trace_spans_name": {name.value for name in SpanName},
        "trace_spans_status": {status.value for status in SpanStatus},
        "trace_spans_attrs_keys": set(SpanAttrs.model_fields),
        "trace_spans_attrs_durations": set(get_args(CheckCode)),
        "embedding_calls_outcome": outcomes,
        "embedding_calls_input_type": set(get_args(InputType)),
        "trace_drops_reason": {reason.value for reason in StoredDrop},
        "llm_calls_outcome": outcomes,
    }


def test_migration_0012_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0012()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0012", "0011")
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0012_puts_its_tables_under_the_business_policy_and_grants_no_change() -> None:
    module = migration_0012()

    assert module.NEW_TABLES == NEW_TABLES_0012 and module.APP_ROLE == APP_ROLE
    for table in NEW_TABLES_0012:
        for statement in module.row_security(table):
            assert statement in module.UPGRADE, statement
    grants = " ".join(module.GRANTS)
    for privilege in ("UPDATE", "DELETE", "TRUNCATE", " ALL "):
        assert privilege not in grants, privilege  # append-only: only the owner's purge deletes
    for columns in (
        module.SPAN_INSERT_COLUMNS,
        module.EMBEDDING_INSERT_COLUMNS,
        module.DROP_INSERT_COLUMNS,
        module.LLM_INSERT_COLUMNS,
    ):
        assert not {"id", "created_at", "expires_at"} & set(columns)
    # [proposal] 0002's table-wide INSERT on `llm_calls` is narrowed, and comes back on downgrade.
    assert module.GRANTS[-2:] == (
        f"REVOKE INSERT ON llm_calls FROM {APP_ROLE}",
        f"GRANT INSERT ({', '.join(module.LLM_INSERT_COLUMNS)}) ON llm_calls TO {APP_ROLE}",
    )
    assert module.DOWNGRADE[:2] == (
        f"REVOKE INSERT ON llm_calls FROM {APP_ROLE}",
        f"GRANT INSERT ON llm_calls TO {APP_ROLE}",
    )
    assert module.DOWNGRADE[-1] == "DROP TABLE trace_drops, embedding_calls, trace_spans"
    assert "PRIMARY KEY (business_id, trace_id, span_id)" in module.CREATE_TABLES[0]
    assert (
        "FOREIGN KEY (business_id, session_id) REFERENCES sessions (business_id, id)"
        in module.CREATE_TABLES[0]
    )


def test_migration_0012_grants_insert_by_named_columns_and_hides_expiry_restrictively() -> None:
    # Mutations G1 and G2 (review of PR 2), caught without Postgres: a table-wide INSERT would let
    # the app set `created_at` (and so its own expiry); a PERMISSIVE expiry policy would be OR-ed
    # with `business_isolation` and show every business's unexpired rows.
    module = migration_0012()

    inserts = [grant for grant in module.GRANTS if grant.startswith("GRANT INSERT")]
    assert len(inserts) == 4
    for grant in module.GRANTS:
        assert grant.startswith(("GRANT SELECT ON", "GRANT INSERT (", "REVOKE INSERT ON")), grant
    assert len(module.EXPIRY_POLICIES) == len(TABLES_0012)
    for policy in module.EXPIRY_POLICIES:
        assert f" AS RESTRICTIVE FOR SELECT TO {APP_ROLE} USING (" in policy, policy


def test_the_latest_trace_checks_mirror_the_code() -> None:
    # noah F4: compared with the migration that holds each current CHECK, never by editing 0012.
    latest = load_migration(LATEST_TRACE_CHECKS)
    holders = {name: latest for name in latest.LIST_CHECKS}
    holders |= {name: load_migration(path) for name, path in TRACE_CHECKS_READDED.items()}

    assert set(holders) == set(code_lists())
    for name, values in code_lists().items():
        listed = holders[name].LIST_CHECKS[name]
        assert len(set(listed)) == len(listed) and set(listed) == values, f"{name}: {FROZEN}"
    for name, holder in holders.items():  # each is a named CHECK in its holder's upgrade
        assert f"CONSTRAINT {name} CHECK (" in " ".join(holder.UPGRADE), name


def test_migration_0012s_checks_mirror_the_trace_core_and_the_records() -> None:
    from vectapilot_api.embeddings.runner import EmbeddingCallRecord
    from vectapilot_api.gateway.types import SLUG_PATTERN, CallRecord
    from vectapilot_api.trace import rows, writer
    from vectapilot_api.trace.types import ATTR_KEYS, KB_OPERATIONS, SpanName

    module = migration_0012()

    assert SpanName.HTTP_REQUEST.value == module.ROOT
    assert set(module.ATTR_KEYS) == ATTR_KEYS
    assert all(f"'{key}'" in module.ATTRS_KEYS_CHECK for key in ATTR_KEYS)
    assert set(module.KB_OPERATIONS) == KB_OPERATIONS
    assert "^" + SLUG_PATTERN.replace("(?:", "(") + "$" == module.SLUG
    assert module.TRACE_ID == migration_0009().TRACE_ID
    assert module.RETENTION_DAYS == rows.RETENTION_DAYS
    assert (
        module.SPAN_RETENTION_DAYS,
        module.CALL_RETENTION_DAYS,
        module.TURN_RETENTION_DAYS,
    ) == (rows.SPAN_RETENTION_DAYS, rows.CALL_RETENTION_DAYS, rows.TURN_RETENTION_DAYS)
    assert module.MAX_DURATION_MS == rows.MAX_DURATION_MS
    assert module.EXPIRES_AT == migration_0007().EXPIRES_AT
    # The writer's statements name exactly the granted columns: the records' fields, the cost,
    # the retention.
    assert module.SPAN_INSERT_COLUMNS == writer.SPAN_COLUMNS
    assert module.LLM_INSERT_COLUMNS == writer.LLM_CALL_COLUMNS
    assert module.EMBEDDING_INSERT_COLUMNS == writer.EMBEDDING_CALL_COLUMNS
    added = migration_0013().DROP_INSERT_COLUMNS  # M10 PR 12: and 0013's `error_type`
    assert (*module.DROP_INSERT_COLUMNS, *added) == writer.DROP_COLUMNS
    assert set(module.LLM_INSERT_COLUMNS) == set(CallRecord.model_fields) | {"retention_days"}
    assert set(module.EMBEDDING_INSERT_COLUMNS) == set(EmbeddingCallRecord.model_fields) | {
        "cost_usd",
        "cost_complete",
        "usd_per_million_tokens",
        "price_checked",
        "retention_days",
    }


# zara 2 (review of PR 2): the `attrs` CHECKs hold value shapes too. Postgres runs them; here
# their Python mirror shows that every value `SpanAttrs` allows fits, so they can never refuse a
# batch the writer makes (a refused batch is a lost one).


def fits_the_attrs_checks(attrs: Mapping[str, object], module: ModuleType) -> bool:
    """The four `trace_spans_attrs_*` CHECKs, in Python (`json.dumps` as Postgres prints jsonb)."""
    string = re.compile(module.ATTR_STRING)
    printed = json.dumps(dict(attrs), separators=(", ", ": "))
    if len(printed.encode()) > module.ATTRS_MAX_BYTES or set(attrs) - set(module.ATTR_KEYS):
        return False
    for key, value in attrs.items():
        if key == "durations_ms":
            if not isinstance(value, dict) or set(value) - set(module.CHECK_CODES):
                return False
            numbers = [v for v in value.values() if type(v) in (int, float)]
            if len(numbers) != len(value) or not all(
                0 <= v <= module.MAX_DURATION_MS for v in numbers
            ):
                return False
        elif isinstance(value, dict | list) or (
            isinstance(value, str) and string.fullmatch(value) is None
        ):
            return False
    return True


def largest_span_attrs() -> dict[str, object]:
    """Every `SpanAttrs` key at its longest valid value, as the writer would store it."""
    import uuid

    from vectapilot_api.trace import types as trace_types

    def longest(literal: object) -> str:
        return max((str(v) for v in get_args(literal)), key=len)

    raw: dict[str, object] = {
        "route": "/" + "a" * 127,
        "method": longest(trace_types.HttpMethod),
        "http_status": 599,
        "error_type": "E" + "a" * 99,
        "kind": longest(trace_types.KindCode),
        "reason": longest(trace_types.ReasonCode),
        "priority": longest(trace_types.PriorityCode),
        "intent": longest(trace_types.IntentCode),
        "outcome": "a" + "b" * 39,
        "decided_by": longest(trace_types.DecidedByCode),
        "action": longest(trace_types.GuardActionCode),
        "phase": longest(trace_types.PhaseCode),
        "tool": longest(trace_types.ToolNameCode),
        "model_called": False,
        "audited": False,
        "hits": 1_000_000,
        "evidence": 1_000_000,
        "cited": 1_000_000,
        "top_score": -0.12345678901234568,
        "min_score": -0.12345678901234568,
        "action_id": uuid.UUID(int=2**128 - 1),
        "router_artifact": "f" * 64,
        "durations_ms": dict.fromkeys(get_args(trace_types.CheckCode), 86_399_999.99999999),
        "spans_dropped": 1_000_000,
        "records_dropped": 1_000_000,
        "prompt_version": "a" * 38 + ".9",
        "routing": longest(trace_types.RoutingCode),
        "router_timeout": False,
        "steps": 1_000_000,
        "operation": "a" * 64,
        "alias": "a" * 64,
        "input_type": longest(trace_types.InputTypeCode),
        "model_requested": "a" * 128,
        "model_answered": "a" * 128,
        "catalog_version": "a" * 128,
    }
    assert set(raw) == set(trace_types.SpanAttrs.model_fields)
    dumped: dict[str, object] = trace_types.SpanAttrs.model_validate(raw).model_dump(mode="json")
    return dumped


def test_every_value_span_attrs_allows_fits_the_attrs_checks() -> None:
    from vectapilot_api.trace import types as trace_types

    module = migration_0012()
    largest = largest_span_attrs()

    assert fits_the_attrs_checks(largest, module)  # every key at once, each at its longest
    string = re.compile(module.ATTR_STRING)
    literals = [
        part
        for field in trace_types.SpanAttrs.model_fields.values()
        for part in get_args(field.annotation)
        if get_origin(part) is Literal
    ]
    assert len(literals) >= 10  # the closed codes are read, not skipped
    for literal in literals:  # every closed code, each value
        for value in get_args(literal):
            assert string.fullmatch(str(value)), value
    # The red cases the integration test sends: each refused by the mirror too.
    for refused in (
        {"outcome": "a customer message with spaces"},
        {"durations_ms": {"free text": 1}},
        {"durations_ms": {"clean": "1"}},
        {"durations_ms": {"clean": -1}},
        {"durations_ms": [1]},
        {"route": ["/v1/answer"]},
        {"route": {"path": "/v1/answer"}},
        {"outcome": "a" * 129},
        {"message": "hello"},
    ):
        assert not fits_the_attrs_checks(refused, module), refused


def test_every_span_the_writer_makes_from_the_records_fits_the_attrs_checks() -> None:
    from tests.trace.records import SAMPLES, entry, finished
    from vectapilot_api.embeddings.catalog import load_embedding_catalog
    from vectapilot_api.trace.rows import DEFAULT_RETENTION, catalog_prices, trace_rows

    module = migration_0012()
    made = trace_rows(
        finished(*(entry(kind, seq=i + 2) for i, kind in enumerate(SAMPLES))),
        retention=DEFAULT_RETENTION,
        prices=catalog_prices(load_embedding_catalog()),
    )

    assert len(made.spans) == 2 + len(SAMPLES)
    for span in made.spans:
        assert isinstance(span["attrs"], str)
        assert fits_the_attrs_checks(json.loads(span["attrs"]), module), span["name"]


@integration
@pytest.mark.anyio
async def test_migration_0012_downgrades_and_upgrades_to_the_same_schema() -> None:
    # CI ran `alembic upgrade head`: everything 0012 made is there. Its own downgrade and upgrade
    # SQL in one rolled-back transaction; the catalog afterwards equals the one before. M10 PR 12:
    # 0013 changes `trace_drops`, so it goes first and comes back last, as alembic would step.
    # M10 PR 11: so does 0017 (its policies name 0012's expiry columns), before 0013; and with it
    # 0018 (E3b: it names 0017's role).
    module, later, purge = migration_0012(), migration_0013(), purge_role_steps()
    async with owner_rolled_back() as connection:
        before = await catalog_rows(connection, TABLES_0012)
        for statement in (*purge.DOWNGRADE, *later.DOWNGRADE, *module.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLES_0012)
        for statement in (*module.UPGRADE, *later.UPGRADE, *purge.UPGRADE):
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLES_0012)

    assert before["tables"] == [(table, True, True) for table in sorted(TABLES_0012)]
    assert {row[0] for row in gone["tables"]} == {"llm_calls", "widget_turns", "turn_feedback"}
    gone_columns = {(row[0], row[1]) for row in gone["columns"]}
    assert not gone_columns & {(t, c) for t, cs in COLUMNS_ADDED_0012.items() for c in cs}
    assert not {row[1] for row in gone["constraints"]} & {"llm_calls_outcome", "llm_calls_trace_id"}
    # 0002's table-wide INSERT is back on downgrade.
    assert ("llm_calls", "INSERT") in set(gone["table_grants"])
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0012_stores_only_the_decided_columns() -> None:
    from vectapilot_api.embeddings.runner import EmbeddingCallRecord
    from vectapilot_api.gateway.types import CallRecord

    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0012)

    columns = {table: {r[1] for r in schema["columns"] if r[0] == table} for table in TABLES_0012}
    defaults = {(r[0], r[1]): r[4] for r in schema["columns"]}
    assert columns["trace_spans"] == SPAN_COLUMNS_0012
    assert columns["embedding_calls"] == set(EmbeddingCallRecord.model_fields) | {
        "id",
        "cost_usd",
        "cost_complete",
        "usd_per_million_tokens",
        "price_checked",
        "retention_days",
        "created_at",
        "expires_at",
    }
    assert columns["trace_drops"] == DROP_COLUMNS_0012 | {"error_type"}  # M10 PR 12, 0013
    # ananya C1: `llm_calls` stays `CallRecord`'s fields plus the retention columns.
    assert columns["llm_calls"] == set(CallRecord.model_fields) | {
        "id",
        "created_at",
        "retention_days",
        "expires_at",
    }
    for table, days in (
        ("trace_spans", "14"),
        ("embedding_calls", "90"),
        ("trace_drops", "90"),
        ("llm_calls", "90"),
        ("widget_turns", "90"),
        ("turn_feedback", "90"),
    ):
        assert defaults[(table, "retention_days")] == days, table
        assert defaults[(table, "created_at")] == "now()", table


LIST_CHECK_DEFINITIONS: Final = text(
    "SELECT conname::text, pg_get_constraintdef(oid) FROM pg_catalog.pg_constraint"
    " WHERE contype = 'c' AND conname = ANY(CAST(:names AS text[]))"
)


def listed_values(definition: str) -> set[str]:
    """The quoted values of the first `ARRAY[...]` in a CHECK as Postgres prints it back."""
    array = re.search(r"ARRAY\[(.*?)\]", definition)
    assert array is not None, definition
    return set(re.findall(r"'([^']*)'::text", array[1]))


@integration
@pytest.mark.anyio
async def test_the_live_trace_checks_at_head_mirror_the_code() -> None:
    # noah F4: the database's own CHECKs, read back at head. A list that changed in the code but
    # not in a migration fails here, and on every database a new value would be refused.
    expected = code_lists()
    async with owner_rolled_back() as connection:
        rows = (await connection.execute(LIST_CHECK_DEFINITIONS, {"names": list(expected)})).all()

    found = {name: listed_values(definition) for name, definition in rows}
    assert set(found) == set(expected)
    for name, values in expected.items():
        assert found[name] == values, f"{name}: {FROZEN}"


@integration
@pytest.mark.anyio
async def test_migration_0012s_app_grants_and_policies_are_the_decided_ones() -> None:
    module = migration_0012()
    async with owner_rolled_back() as connection:
        schema = await catalog_rows(connection, TABLES_0012)
        granted = await privileged_roles_of(connection, TABLES_0012)

    table_grants = set(schema["table_grants"])
    assert table_grants == {(table, "SELECT") for table in TABLES_0012}  # no table-wide INSERT
    expected = {
        ("trace_spans", module.SPAN_INSERT_COLUMNS),
        ("embedding_calls", module.EMBEDDING_INSERT_COLUMNS),
        # M10 PR 12: 0013 adds `error_type`.
        ("trace_drops", (*module.DROP_INSERT_COLUMNS, *migration_0013().DROP_INSERT_COLUMNS)),
        ("llm_calls", module.LLM_INSERT_COLUMNS),
        ("widget_turns", migration_0009().TURN_INSERT_COLUMNS),
        ("turn_feedback", migration_0009().FEEDBACK_INSERT_COLUMNS),
    }
    assert set(schema["column_grants"]) == {
        (table, column, "INSERT") for table, columns in expected for column in columns
    }
    restrictive = {(p[0], p[1]): p for p in schema["policies"] if p[2] == "RESTRICTIVE"}
    assert {key for key in restrictive if key[1] == "hidden_at_expiry"} == {
        (table, "hidden_at_expiry") for table in TABLES_0012
    }
    for table in (*NEW_TABLES_0012, "llm_calls", "widget_turns"):
        policy = restrictive[(table, "hidden_at_expiry")]
        assert (policy[3], policy[4], policy[5], policy[6]) == (
            [APP_ROLE],
            "SELECT",
            "(expires_at > now())",
            None,
        ), table
    rating = str(restrictive[("turn_feedback", "hidden_at_expiry")][5])
    assert "(expires_at > now())" in rating and "FROM widget_turns t" in rating
    permissive = sorted((p[0], p[1]) for p in schema["policies"] if p[2] == "PERMISSIVE")
    assert permissive == sorted((table, "business_isolation") for table in TABLES_0012)
    # Only the app role holds a privilege on any of the five: the one the expiry policy hides
    # rows from (leo 3: a grant to another role, or PUBLIC, would show it expired rows). M10 PR 11:
    # and the purge role, under its own restrictive policy that shows it expired rows only.
    assert granted == {table: {APP_ROLE, PURGE_ROLE} for table in TABLES_0012}
    purge = {key: p for key, p in restrictive.items() if key in policies_added_0017()}
    assert set(purge) == {(table, "purge_sees_expired") for table in TABLES_0012}
    assert all(p[3] == [PURGE_ROLE] and p[4] == "ALL" for p in purge.values())


SPAN_AS_OWNER: Final = text(
    "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
    " session_id, started_at, start_offset_ms, duration_ms, status, attrs, created_at)"
    " VALUES (:b, :t, :s, :p, :name, :seq, :session, now(), 0, 1, 'ok', CAST(:attrs AS jsonb),"
    " now() - make_interval(days => :age))"
)
EMBEDDING_AS_OWNER: Final = text(
    "INSERT INTO embedding_calls (business_id, operation, input_type, model_requested,"
    " model_answered, outcome, inputs, token_estimate, reported_tokens, attempts, retries,"
    " latency_ms, trace_id, cost_usd, cost_complete, created_at)"
    " VALUES (:b, :operation, 'query', 'voyage-4', 'voyage-4', 'ok', 1, 10, :reported, 1, 0, 1,"
    " :t, :cost, true, now() - make_interval(days => :age))"
)
DROP_AS_OWNER: Final = text(
    "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, created_at)"
    " VALUES (:b, :reason, 1, now(), now(), now() - make_interval(days => :age))"
)
LLM_CALL_COLUMNS_0012: Final = (
    "business_id, record_version, alias, catalog_version, outcome, attempts, retries, repairs,"
    " attempt_timeouts, input_tokens, output_tokens, cache_read_tokens, cache_write_5m_tokens,"
    " cache_write_1h_tokens, cost_usd, cost_complete, cache_hit, latency_ms, trace_id, operation"
)
LLM_CALL_VALUES_0012: Final = (
    ":b, 1, 'small', 'canary', :outcome, 1, 0, 0, 0, 1, 1, 0, 0, 0, 0, true, false, 1, :t,"
    " 'rag-answer'"
)
EMBEDDING_COLUMNS_0012: Final = (
    "business_id, operation, input_type, model_requested, outcome, inputs, token_estimate,"
    " reported_tokens, attempts, retries, latency_ms, trace_id, cost_usd, cost_complete,"
    " usd_per_million_tokens, price_checked"
)
EMBEDDING_VALUES_0012: Final = (
    ":b, :operation, 'query', 'voyage-4', 'ok', 1, 10, :reported, 1, 0, 1, :t, :cost, true,"
    " :price, :checked"
)
DROP_COLUMNS_SQL_0012: Final = "business_id, reason, count, first_at, last_at"
DROP_VALUES_0012: Final = ":b, :reason, :count, now() - make_interval(mins => :before), now()"


def insert_into(
    table: str, columns: str, values: str, column: str = "", value: str = ""
) -> TextClause:
    """An insert of `columns`, plus `column` (with `value`) when one is named. S608: every part is
    this module's own fixed text, never input."""
    extra, more = (f", {column}", f", {value}") if column else ("", "")
    return text(f"INSERT INTO {table} ({columns}{extra}) VALUES ({values}{more})")  # noqa: S608


def llm_call_insert(column: str = "", value: str = "") -> TextClause:
    """An `llm_calls` insert of `CallRecord`'s required fields, plus `column` if named."""
    return insert_into("llm_calls", LLM_CALL_COLUMNS_0012, LLM_CALL_VALUES_0012, column, value)


def embedding_insert(column: str = "", value: str = "") -> TextClause:
    return insert_into(
        "embedding_calls", EMBEDDING_COLUMNS_0012, EMBEDDING_VALUES_0012, column, value
    )


def drop_insert(column: str = "", value: str = "") -> TextClause:
    return insert_into("trace_drops", DROP_COLUMNS_SQL_0012, DROP_VALUES_0012, column, value)


LLM_AS_OWNER: Final = llm_call_insert("created_at", "now() - make_interval(days => :age)")
VISIBLE_SPANS: Final = text("SELECT span_id FROM trace_spans")
VISIBLE_EMBEDDINGS: Final = text("SELECT operation FROM embedding_calls")
VISIBLE_DROPS: Final = text("SELECT reason FROM trace_drops")


def span_params(business: str, **changes: object) -> dict[str, object]:
    return {
        "b": business,
        "t": "c" * 32,
        "s": "d" * 16,
        "p": None,
        "name": "http.request",
        "seq": 0,
        "session": None,
        "attrs": '{"route": "/v1/answer"}',
        "age": 0,
    } | changes


async def new_business(connection: AsyncConnection) -> str:
    business = f"mig-{secrets.token_hex(4)}"
    await connection.execute(
        text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
    )
    return business


@integration
@pytest.mark.anyio
async def test_migration_0012_hides_expired_rows_from_the_app_and_sets_their_expiry_itself() -> (
    None
):
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await connection.execute(SPAN_AS_OWNER, span_params(business))
        await connection.execute(SPAN_AS_OWNER, span_params(business, t="e" * 32, age=15))
        embedding = {"b": business, "t": "c" * 32, "reported": 10, "cost": Decimal(0), "age": 0}
        await connection.execute(EMBEDDING_AS_OWNER, embedding | {"operation": "rag-search"})
        await connection.execute(
            EMBEDDING_AS_OWNER, embedding | {"operation": "kb-ingest", "age": 91}
        )
        await connection.execute(DROP_AS_OWNER, {"b": business, "reason": "queue_full", "age": 0})
        await connection.execute(
            DROP_AS_OWNER, {"b": business, "reason": "write_failed", "age": 91}
        )
        expiry = await connection.scalar(
            text(
                "SELECT expires_at - created_at FROM trace_spans WHERE business_id = :b AND"
                " trace_id = :t"
            ),
            {"b": business, "t": "c" * 32},
        )
        await as_app(connection, business)
        spans = (await connection.execute(VISIBLE_SPANS)).scalars().all()
        embeddings = (await connection.execute(VISIBLE_EMBEDDINGS)).scalars().all()
        drops = (await connection.execute(VISIBLE_DROPS)).scalars().all()

    assert expiry == timedelta(days=14)  # the column default, from the database's clock
    assert spans == ["d" * 16]  # the 15-day-old root is hidden: spans keep 14 days
    assert embeddings == ["rag-search"]  # the 91-day-old call is hidden: calls keep 90
    assert drops == ["queue_full"]  # drops keep 90 days too


TURN_AS_OWNER: Final = text(
    "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, channel, ui_language,"
    " server_latency_ms, created_at) VALUES (:b, :session, :t, 'reply', 'web', 'en', 1,"
    " now() - make_interval(days => :age))"
)
RATING_AS_OWNER: Final = text(
    "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating, created_at)"
    " VALUES (:b, :session, :t, 'up', now() - make_interval(days => :age))"
)


@integration
@pytest.mark.anyio
async def test_migration_0012_hides_a_rating_with_its_expired_turn_and_expired_llm_calls() -> None:
    # leo 2 (review of PR 2): on real rows, not by the policy's text. A rating 89 days old is
    # within its own 90 days, but its turn is 91 days old: the rating goes with its turn. A wrong
    # join inside the policy's EXISTS (an unqualified column resolving to `t`'s own) would leave
    # it visible.
    old, fresh = "a" * 32, "b" * 32
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        session = await connection.scalar(
            SESSION_AS_OWNER, {"b": business, "sha256": secrets.token_hex(32), "age": 0}
        )
        for trace_id, turn_age, rating_age in ((old, 91, 89), (fresh, 0, 0)):
            turn = {"b": business, "session": session, "t": trace_id}
            await connection.execute(TURN_AS_OWNER, turn | {"age": turn_age})
            await connection.execute(RATING_AS_OWNER, turn | {"age": rating_age})
        for trace_id, age in ((old, 91), (fresh, 0)):
            await connection.execute(
                LLM_AS_OWNER, {"b": business, "outcome": "ok", "t": trace_id, "age": age}
            )
        await as_app(connection, business)
        ratings = (await connection.execute(text("SELECT trace_id FROM turn_feedback"))).all()
        turns = (await connection.execute(text("SELECT trace_id FROM widget_turns"))).all()
        calls = (await connection.execute(text("SELECT trace_id FROM llm_calls"))).all()

    assert [row[0] for row in ratings] == [fresh]
    assert [row[0] for row in turns] == [fresh]
    assert [row[0] for row in calls] == [fresh]


@integration
@pytest.mark.anyio
async def test_migration_0012_refuses_what_the_app_role_must_never_write() -> None:
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await as_app(connection, business)

        async def insert(statement: TextClause, params: Mapping[str, object]) -> str | None:
            return await refused_sqlstate(connection, statement, params)

        span = text(
            "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
            " session_id, started_at, start_offset_ms, duration_ms, status, attrs)"
            " VALUES (:b, :t, :s, :p, :name, :seq, :session, now(), 0, 1, 'ok',"
            " CAST(:attrs AS jsonb))"
        )
        # The app role's column grants: no `created_at`, so no row can be inserted already
        # expired, nor expire more than 90 days from now.
        assert await insert(SPAN_AS_OWNER, span_params(business)) == "42501"
        checks = [
            span_params(business, attrs='{"message": "hello"}'),  # a key outside O1's list
            span_params(business, attrs='["route"]'),  # not an object
            span_params(business, s="0" * 16),  # an all-zero span id
            span_params(business, t="0" * 32),
            span_params(business, name="db.query"),  # not a P1 name
            span_params(business, p="d" * 16),  # a root with a parent (its own)
            span_params(business, name="turn", seq=1),  # a child without a parent
            span_params(business, name="turn", p="e" * 16, seq=0),  # a child without a seq
        ]
        # zara 2 (review of PR 2): text under an allowed key, or in an allowed shape that is not
        # the key's, is refused too: no sentence, no array, no other object, no free check code,
        # no number of the wrong kind, and nothing past the size bound.
        for attrs in (
            {"outcome": "a customer message with spaces"},
            {"outcome": "a" * 129},
            {"route": ["/v1/answer"]},
            {"route": {"path": "/v1/answer"}},
            {"durations_ms": {"free text": 1}},
            {"durations_ms": {"clean": "1"}},
            {"durations_ms": {"clean": -1}},
            {"durations_ms": [1]},
        ):
            checks.append(span_params(business, attrs=json.dumps(attrs)))
        checks.append(span_params(business, attrs='{"hits": 1' + "0" * 4200 + "}"))
        for params in checks:
            assert await insert(span, params) == "23514", params
        # A session is a widget root's alone, and pairs the business (a foreign key).
        child_session = span_params(business, name="turn", p="e" * 16, seq=1, session=UUID(int=1))
        assert await insert(span, child_session) == "23514"
        assert await insert(span, span_params(business, session=UUID(int=1))) == "23503"
        # The largest attributes `SpanAttrs` allows are stored (the positive control).
        largest = span_params(business, t="9" * 32, attrs=json.dumps(largest_span_attrs()))
        await connection.execute(span, largest)
        # One root per trace (a partial unique index, `business_id` first).
        await connection.execute(span, span_params(business))
        assert await insert(span, span_params(business, s="f" * 16)) == "23505"
        # A row without a trace id is a KB ingest or reindex call only (decided (b)); a call with
        # no reported tokens costs $0; a price comes with its checked day.
        embedding = embedding_insert()
        good = {
            "b": business,
            "operation": "kb-ingest",
            "reported": 10,
            "t": None,
            "cost": Decimal(0),
            "price": None,
            "checked": None,
        }
        for bad_call in (
            {"operation": "rag-search"},
            {"reported": None, "cost": Decimal(1)},
            {"price": Decimal(1)},
            {"operation": "Rag Search", "t": "c" * 32},
        ):
            assert await insert(embedding, good | bad_call) == "23514", bad_call
        await connection.execute(embedding, good)
        # noah F2 (c): a drop has a closed reason, a positive count and a window in order.
        drop = drop_insert()
        good_drop = {"b": business, "reason": "queue_full", "count": 2, "before": 5}
        for bad_drop in ({"reason": "lost"}, {"count": 0}, {"before": -5}):
            assert await insert(drop, good_drop | bad_drop) == "23514", bad_drop
        await connection.execute(drop, good_drop)
        # [proposal] leo: `llm_calls` holds the shapes `embedding_calls` holds.
        llm = llm_call_insert()
        good_llm = {"b": business, "outcome": "ok", "t": "c" * 32}
        for bad_llm in ({"outcome": "maybe"}, {"t": "not-a-trace-id"}, {"t": "0" * 32}):
            assert await insert(llm, good_llm | bad_llm) == "23514", bad_llm
        await connection.execute(llm, good_llm)  # the positive control, as the app role
        # leo 1 (review of PR 2): every write the app role must never make, refused by privilege
        # at run time, not only absent from the catalog: an id or `created_at` it would choose
        # (proposal 1 on `llm_calls`), an update, a delete, a truncate.
        never: list[tuple[TextClause, Mapping[str, object]]] = [
            (llm_call_insert("id", "gen_random_uuid()"), good_llm),
            (llm_call_insert("created_at", "now()"), good_llm),
            (embedding_insert("id", "gen_random_uuid()"), good),
            (embedding_insert("created_at", "now()"), good),
            (drop_insert("id", "gen_random_uuid()"), good_drop),
            (drop_insert("created_at", "now()"), good_drop),
        ]
        for sql in (
            "UPDATE trace_spans SET retention_days = 90 WHERE business_id = :b",
            "UPDATE embedding_calls SET cost_usd = 0 WHERE business_id = :b",
            "UPDATE llm_calls SET cost_usd = 0 WHERE business_id = :b",
            "UPDATE trace_drops SET count = 1 WHERE business_id = :b",
            "DELETE FROM trace_spans WHERE business_id = :b",
            "DELETE FROM embedding_calls WHERE business_id = :b",
            "DELETE FROM llm_calls WHERE business_id = :b",
            "DELETE FROM trace_drops WHERE business_id = :b",
        ):
            never.append((text(sql), {"b": business}))
        for refused, values in never:
            assert await insert(refused, values) == "42501", refused.text
        assert await insert(text("TRUNCATE trace_spans"), {}) == "42501"
        # RLS: another business's row is refused (WITH CHECK).
        other = await new_business_as_owner(connection)
        assert await insert(span, span_params(other, t="a" * 32)) == "42501"


async def new_business_as_owner(connection: AsyncConnection) -> str:
    """A second registered business, planted as the owner from inside an app-role transaction."""
    await connection.exec_driver_sql("RESET ROLE")
    business = await new_business(connection)
    await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
    return business
