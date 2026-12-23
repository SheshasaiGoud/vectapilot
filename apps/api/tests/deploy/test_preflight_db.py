"""The preflight against real Postgres (M10 PR 7). Integration only (`RUN_INTEGRATION=1`,
migrations at head, provisioned).

Locally and in CI the owner is the bootstrap superuser (ADR 0009, "Limit"), so the whole run's
expected outcome is exactly the owner's misses (a superuser with BYPASSRLS, and no ADMIN OPTION
row on the app role it did not create as a non-superuser): a stack shaped like D10 (a) exists
only on staging. Every other check passes here. The red proofs a transaction can stage run in one
the owner rolls back: a table without FORCE, a superuser app role, an owner with BYPASSRLS, a
revision the image does not know, the probe against a mutated constant.
"""

import io
import secrets
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from tests.kb.test_postgres_full_text import store_one_chunk
from tests.kb.test_postgres_store import registered_business
from tests.test_migrations import owner_rolled_back
from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import APP_ROLE
from vectapilot_api.deploy import checks, cli, preflight
from vectapilot_api.deploy.checks import DatabaseFacts, Finding, ModelCount, Status
from vectapilot_api.deploy.preflight import (
    PreflightError,
    Target,
    app_session,
    count_models,
    gather_findings,
    manifest_businesses,
    preflight_engine,
    read_app_role,
    read_app_session,
    read_database,
    read_owner,
    read_probes,
    read_relations,
    read_server,
)
from vectapilot_api.deploy.schema import SCHEMA_HEAD
from vectapilot_api.deploy.textprobe import PROBES
from vectapilot_api.embeddings.catalog import load_embedding_catalog

pytestmark = [integration, pytest.mark.anyio]

CORPUS = Path(__file__).resolve().parents[4] / "data" / "sample"
READ_ONLY_TRANSACTION = "25006"


def urls() -> tuple[str, str]:
    settings = MigrationSettings()
    assert settings.database_url is not None
    return (
        str(settings.migration_database_url.get_secret_value()),
        str(settings.database_url.get_secret_value()),
    )


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    built = preflight_engine(urls()[0])
    yield built
    await built.dispose()


def configured_model() -> str:
    return load_embedding_catalog().resolve("fake", None, 1024).model


def target(**changes: object) -> Target:
    base = Target(
        environment="ci",
        mode="deploy",
        after_migrate=True,
        model=configured_model(),
        corpus_dir=CORPUS,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def by_check(findings: list[Finding]) -> dict[str, list[Finding]]:
    grouped: dict[str, list[Finding]] = {}
    for finding in findings:
        grouped.setdefault(finding.check, []).append(finding)
    return grouped


async def test_the_whole_preflight_misses_only_on_the_local_owner() -> None:
    owner, app = urls()

    findings = await gather_findings(owner, app, target())

    misses = [(f.check, f.detail) for f in findings if f.status is Status.MISS]
    assert misses == [
        ("owner role", "is a superuser; has BYPASSRLS"),
        (
            f"owner administers {APP_ROLE}",
            f"no ADMIN OPTION on {APP_ROLE}: a NOSUPERUSER owner then cannot set its password"
            " (42501)",
        ),
    ]
    checks_found = by_check(findings)
    assert checks_found["schema revision (deploy)"][0].detail == (
        f"at this image's head {SCHEMA_HEAD}"
    )
    assert checks_found["deployment marker"][0].status is Status.OK
    assert checks_found["encoding"][0].status is Status.OK
    assert checks_found["pgvector"][0].status is Status.OK
    assert checks_found["pgvector on the app role's search_path"][0].status is Status.OK
    assert checks_found[f"{APP_ROLE} reads the schema revision"][0].status is Status.OK
    assert checks_found["row-level security"][0].status is Status.OK
    for probe in PROBES:
        [found] = checks_found[f"text-search probe: {probe.label} ({probe.config})"]
        assert found.status is Status.OK
    assert {f.status for f in checks_found["locale (recorded)"]} == {Status.INFO}
    # Both sample businesses counted, by id from their manifests, never a chunk id; with no
    # chunks a business warns (S1), it never passes.
    model = checks_found["embedding model"]
    assert [f.detail.split(":")[0] for f in model] == ["paws-and-co", "sunrise-clinic"]
    for finding in model:
        expected = Status.WARN if finding.detail.endswith(": no chunks") else Status.OK
        assert finding.status is expected
    # Ledger N10: the open database holds counted, never named (a fresh stack holds none).
    [hold] = checks_found["m11 hold (database)"]
    assert hold.status is Status.INFO
    assert hold.detail.endswith(
        "of 2 configured business(es) have an open M11 hold"
        " (`owner m11-hold status` names it per business)"
    )


def test_the_cli_exits_1_on_the_local_owner_and_prints_no_url() -> None:
    # Synchronous: the CLI runs its own event loop (asyncio.run).
    out, err = io.StringIO(), io.StringIO()

    code = cli.main(
        ["preflight", "--after-migrate"],
        settings=lambda: cli.PreflightSettings(_env_file=None, environment="ci", corpus_dir=CORPUS),
        out=out,
        err=err,
    )

    assert code == 1
    assert err.getvalue() == ""
    printed = out.getvalue()
    assert printed.splitlines()[-1].startswith("preflight refused: 2 miss(es)")
    for url in urls():
        assert url not in printed
        password = make_url(url).password
        assert password is not None and str(password) not in printed


async def test_every_preflight_connection_is_read_only_and_bounded(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert await connection.scalar(text("SHOW default_transaction_read_only")) == "on"
        assert await connection.scalar(text("SHOW statement_timeout")) == "30s"
        # A no-op write, so nothing changes even if the guard were gone.
        with pytest.raises(DBAPIError) as refused:
            await connection.execute(text("UPDATE alembic_version SET version_num = version_num"))
    assert getattr(refused.value.orig, "sqlstate", None) == READ_ONLY_TRANSACTION


async def test_the_app_session_sees_its_search_path_and_the_revision() -> None:
    session = await app_session(urls()[1])

    assert session is not None
    assert "public" in session.searchable_schemas
    assert session.revisions == (SCHEMA_HEAD,)


async def test_an_app_url_that_cannot_log_in_reads_as_no_session() -> None:
    wrong = make_url(urls()[1]).set(password=secrets.token_urlsafe(16))  # never the real one
    assert await app_session(wrong.render_as_string(hide_password=False)) is None


async def test_an_app_url_for_another_role_is_refused() -> None:
    with pytest.raises(PreflightError):
        await app_session(urls()[0])  # the owner's URL, which logs in fine: not the app role


async def test_the_probe_matches_on_this_server(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        outputs = await read_probes(connection, (await read_server(connection)).configs)

    assert {f.status for f in checks.probe_findings(outputs)} == {Status.OK}


async def test_red_a_mutated_probe_constant_fails_against_this_server(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with engine.connect() as connection:
        outputs = await read_probes(connection, (await read_server(connection)).configs)
    mutated = replace(PROBES[1], tsquery=PROBES[1].tsquery.replace(" & ", " | "))
    monkeypatch.setattr(checks, "PROBES", (PROBES[0], mutated, *PROBES[2:]))

    found = checks.probe_findings(outputs)

    assert [f.status for f in found] == [
        Status.MISS if i == 1 else Status.OK for i in range(len(PROBES))
    ]


async def test_red_a_table_without_force_fails() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql("ALTER TABLE chunks NO FORCE ROW LEVEL SECURITY")
        found = checks.rls_finding(
            await read_relations(connection), fresh=False, after_migrate=True
        )

    assert (found.status, found.detail) == (Status.MISS, "chunks: not forced")


async def test_red_a_superuser_app_role_fails() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(f"ALTER ROLE {APP_ROLE} SUPERUSER")
        found = checks.app_role_finding(
            await read_app_role(connection), fresh=False, after_migrate=True
        )

    # A superuser is a member of every role, so the membership problem follows it.
    assert found.status is Status.MISS
    assert found.detail.startswith("is a superuser")


async def test_red_an_owner_with_bypassrls_fails() -> None:
    # A NOSUPERUSER CREATEROLE owner shaped like D10 (a), but with BYPASSRLS: its own finding.
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(
            "CREATE ROLE preflight_owner_probe NOSUPERUSER CREATEROLE BYPASSRLS"
        )
        await connection.exec_driver_sql("SET LOCAL ROLE preflight_owner_probe")
        owner = await read_owner(connection)

    found = checks.owner_findings(owner, fresh=False, after_migrate=True)[0]
    assert found.status is Status.MISS
    assert found.detail == "has BYPASSRLS; does not own the database"


async def test_red_a_normal_deploy_on_a_revision_the_image_does_not_know_fails() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql("UPDATE alembic_version SET version_num = '9999'")
        facts = await read_database(connection)

    assert facts == DatabaseFacts(comment=None, revisions=("9999",))
    assert checks.revision_finding(facts, "deploy", after_migrate=False).status is Status.MISS
    assert checks.revision_finding(facts, "rollback", after_migrate=False).status is Status.OK


async def test_a_database_without_the_version_table_reads_as_fresh() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql("ALTER TABLE alembic_version RENAME TO alembic_moved")
        facts = await read_database(connection)

    assert facts.fresh is True


async def test_the_manifests_name_the_sample_businesses() -> None:
    assert manifest_businesses(CORPUS) == ("paws-and-co", "sunrise-clinic")


# ── ananya's review (B1, S1, S2, N3, N4) ────────────────────────────────────────────────────

C_CTYPE_TSVECTORS = {
    "hindi with danda and rupee": "'ठीक':4 'शुल्क':1 'है।':3 '₹500':2",
    "non-ascii capitals": "'ÉtÉ':1 'été':2",
}
"""What ananya measured on her scratch database (B1); read live again below."""


async def test_red_a_c_ctype_database_fails_the_two_locale_probes() -> None:
    # B1: a scratch database with LC_CTYPE 'C', created and dropped by the owner (the bootstrap
    # superuser locally and in CI). The four original probes cannot tell it apart; the two
    # locale probes can.
    owner = urls()[0]
    name = f"preflight_probe_c_{secrets.token_hex(4)}"
    admin = create_async_engine(owner, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as connection:
            await connection.exec_driver_sql(
                f"CREATE DATABASE {name} TEMPLATE template0 ENCODING 'UTF8'"
                " LC_CTYPE 'C' LC_COLLATE 'C'"
            )
        try:
            url = make_url(owner).set(database=name).render_as_string(hide_password=False)
            scratch = preflight_engine(url)
            try:
                async with scratch.connect() as connection:
                    outputs = await read_probes(connection, (await read_server(connection)).configs)
            finally:
                await scratch.dispose()
        finally:
            async with admin.connect() as connection:
                await connection.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
    finally:
        await admin.dispose()

    found = checks.probe_findings(outputs)

    assert [f.check for f in found if f.status is Status.MISS] == [
        "text-search probe: hindi with danda and rupee (hindi)",
        "text-search probe: non-ascii capitals (simple)",
    ]
    live = {
        probe.label: output[0]
        for probe, output in zip(PROBES, outputs, strict=True)
        if output is not None and probe.label in C_CTYPE_TSVECTORS
    }
    assert live == C_CTYPE_TSVECTORS


@pytest.fixture
async def two_businesses() -> AsyncIterator[tuple[str, str]]:
    async with registered_business() as stored, registered_business() as empty:
        yield stored, empty


async def test_the_model_check_counts_another_model_and_warns_on_no_chunks(
    two_businesses: tuple[str, str], engine: AsyncEngine
) -> None:
    # S1: one chunk stored as the app role under model "m" (store_one_chunk), counted by the
    # preflight's owner engine in that business's own snapshot; the other business has none.
    stored, empty = two_businesses
    app_engine = create_async_engine(urls()[1], poolclass=NullPool)
    try:
        await store_one_chunk(app_engine, stored, "en", "Our fees are listed below.")
    finally:
        await app_engine.dispose()

    counts = await count_models(engine, (stored, empty), configured_model())

    assert counts == {stored: ModelCount(total=1, other=1), empty: ModelCount(total=0, other=0)}
    assert {stored: counts[stored].other} == {stored: 1}
    findings = checks.model_findings(
        counts, "staging", model=configured_model(), fresh=False, after_migrate=True
    )
    by_business = {f.detail.split(":")[0]: f for f in findings}
    assert by_business[empty] == Finding("embedding model", Status.WARN, f"{empty}: no chunks")
    assert by_business[stored].status is Status.WARN  # staging warns; production would miss
    assert by_business[stored].detail == (
        f"{stored}: 1 of 1 chunk(s) under another model than {configured_model()}"
    )


async def test_a_probe_whose_config_is_missing_is_skipped_never_a_42704(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S2: a probe naming a config pg_catalog lacks (Postgres has no `telugu`) is not run.
    extra = replace(PROBES[0], label="telugu probe", config="telugu")
    probes = (*PROBES, extra)
    monkeypatch.setattr(preflight, "PROBES", probes)
    monkeypatch.setattr(checks, "PROBES", probes)

    async with engine.connect() as connection:
        configs = (await read_server(connection)).configs
        outputs = await read_probes(connection, configs)

    assert "telugu" not in configs
    assert outputs[-1] is None
    assert all(output is not None for output in outputs[:-1])
    found = checks.probe_findings(outputs)
    assert found[-1] == Finding(
        "text-search probe: telugu probe (telugu)",
        Status.MISS,
        "not run: pg_catalog has no 'telugu' config",
    )


async def test_the_probe_reads_pg_catalogs_config_never_a_same_named_one() -> None:
    # N3: a config named `english` in public, first on the search path, copied from `simple`
    # (no stemming). Unqualified, the code-mixed probe would read it ('appointment', 'fees').
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(
            "CREATE TEXT SEARCH CONFIGURATION public.english (COPY = pg_catalog.simple)"
        )
        await connection.exec_driver_sql("SET LOCAL search_path = public, pg_catalog")
        shadowed = await connection.scalar(text("SELECT to_tsvector('english', 'fees')::text"))
        outputs = await read_probes(connection, (await read_server(connection)).configs)

    assert shadowed == "'fees':1"  # the shadow is real
    assert {f.status for f in checks.probe_findings(outputs)} == {Status.OK}


async def test_a_schema_name_that_needs_quotes_compares_unquoted() -> None:
    # N4: pgvector moved (in a rolled-back transaction) to a schema whose name needs quotes:
    # the server facts name it bare, as the app role's current_schemas does.
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql('CREATE SCHEMA "Vector Ext"')
        await connection.exec_driver_sql('ALTER EXTENSION vector SET SCHEMA "Vector Ext"')
        await connection.exec_driver_sql(f'GRANT USAGE ON SCHEMA "Vector Ext" TO {APP_ROLE}')
        await connection.exec_driver_sql('SET LOCAL search_path = "Vector Ext", public')
        server = await read_server(connection)
        await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        session = await read_app_session(connection)

    assert server.vector_schema == "Vector Ext"
    assert "Vector Ext" in session.searchable_schemas
    found = checks.vector_path_finding(
        server.vector_schema, session, fresh=False, after_migrate=True
    )
    assert found.status is Status.OK
