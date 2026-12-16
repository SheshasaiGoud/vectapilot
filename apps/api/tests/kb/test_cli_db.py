"""`python -m vectapilot_api.kb`'s job against Postgres, on the app role, with the fake embedder
(M10 PR 8; D11 (a), ananya M3). Integration only.

`run_job_async` as the command runs it: a business must be registered first; ingest stores the
manifest's documents under RLS and a second run stores nothing (idempotent); reindex finds nothing
to re-embed under the same model; and the owner's URL is refused before the first statement (the
bootstrap superuser can skip RLS); and a business holding chunks under another model is refused
before anything is stored (zara's PR 8 review, S4). A fresh business id holds Paws & Co's synthetic
documents and is removed afterwards, as the owner.
"""

import secrets
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from tests.tools.helpers import REPO_ROOT
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import UnsafeDatabaseRole, business_transaction
from vectapilot_api.deploy.envtemplate import EmbeddingChoice
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.kb import cli
from vectapilot_api.kb.cli import KbJob, NotRegistered, OtherModelStored, run_job_async

pytestmark = [integration, pytest.mark.anyio]

CORPUS: Final = REPO_ROOT / "data" / "sample"
CATALOG: Final = load_embedding_catalog()
FAKE: Final = EmbeddingChoice("fake", CATALOG.resolve("fake", None, 1024))
VECTOR: Final = "[" + ",".join(["0"] * 1023 + ["1"]) + "]"
OTHER_MODEL: Final = "other-embedding-1024"
PLANT_OTHER_MODEL: Final = (
    text(
        "INSERT INTO documents (business_id, source_id, version, title, source_type,"
        " content_kind, language, status, audience, content_sha256)"
        " VALUES (:b, 'planted', '1', 'planted', 'markdown', 'faq', 'en', 'approved', 'public',"
        " repeat('a', 64))"
    ),
    text(
        "INSERT INTO chunks (business_id, document_id, chunk_index, content, embedding,"
        " embedding_model, embedding_dim, ts_config)"
        " SELECT :b, id, 0, 'planted', CAST(:vector AS vector), :model, 1024,"
        " CAST('english' AS regconfig) FROM documents WHERE business_id = :b"
    ),
)


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def business(owner: AsyncEngine) -> AsyncIterator[str]:
    business_id = f"kbcli-{secrets.token_hex(4)}"
    try:
        yield business_id
    finally:
        async with business_transaction(owner, business_id) as connection:
            for table in ("chunks", "documents", "llm_calls", "embedding_calls", "businesses"):
                await connection.execute(
                    text(f"DELETE FROM {table} WHERE business_id = :b"),  # noqa: S608 (constants)
                    {"b": business_id},
                )


def job(action: cli.Action, business_id: str) -> KbJob:
    documents = cli._documents(CORPUS, "paws-and-co", None)[0] if action == "ingest" else ()
    return KbJob(action, business_id, "test", FAKE, documents)


async def test_an_unregistered_business_is_refused(business: str) -> None:
    with pytest.raises(NotRegistered):
        await run_job_async(app_url(), job("ingest", business), CATALOG)


async def test_ingest_is_idempotent_on_the_app_role_and_reindex_finds_nothing(
    owner: AsyncEngine, business: str
) -> None:
    async with business_transaction(owner, business) as connection:
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )
    ingest = job("ingest", business)

    first = await run_job_async(app_url(), ingest, CATALOG)
    second = await run_job_async(app_url(), ingest, CATALOG)
    reindexed = await run_job_async(app_url(), job("reindex", business), CATALOG)

    assert first.documents == first.created == len(ingest.documents) > 0
    assert first.chunks_written > 0
    assert (second.created, second.chunks_written) == (0, 0)
    assert reindexed.chunks_reindexed == 0
    async with owner.connect() as connection:
        stored = await connection.scalar(
            text("SELECT count(*) FROM documents WHERE business_id = :b"), {"b": business}
        )
        models = set(
            (
                await connection.execute(
                    text("SELECT DISTINCT embedding_model FROM chunks WHERE business_id = :b"),
                    {"b": business},
                )
            ).scalars()
        )
    assert stored == len(ingest.documents)
    assert models == {"fake-embedding-1024"}


async def register(owner: AsyncEngine, business: str) -> None:
    async with business_transaction(owner, business) as connection:
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )


async def test_ingest_refuses_a_business_holding_chunks_under_another_model(
    owner: AsyncEngine, business: str
) -> None:
    await register(owner, business)
    async with business_transaction(owner, business) as connection:
        for statement in PLANT_OTHER_MODEL:
            await connection.execute(
                statement, {"b": business, "vector": VECTOR, "model": OTHER_MODEL}
            )

    with pytest.raises(OtherModelStored):
        await run_job_async(app_url(), job("ingest", business), CATALOG)

    async with owner.connect() as connection:
        sources = set(
            (
                await connection.execute(
                    text("SELECT source_id FROM documents WHERE business_id = :b"), {"b": business}
                )
            ).scalars()
        )
    assert sources == {"planted"}  # nothing new was stored


async def test_the_owners_url_is_refused_before_the_first_statement(business: str) -> None:
    with pytest.raises(UnsafeDatabaseRole):
        await run_job_async(owner_url(), job("reindex", business), CATALOG)
