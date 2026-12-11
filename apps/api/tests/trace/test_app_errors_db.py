"""M10 PR 12 against Postgres: untraced app errors stored per business under RLS, counted exactly
across writers, and purged at expiry by the owner (D28 (a), O1, O2, O12). Integration only
(`make up`, migrations at head, 0013 included).

As tests/trace/test_store_db.py: the owner (VECTAPILOT_MIGRATION_DATABASE_URL, the bootstrap
superuser locally and in CI) registers two fictional businesses per test and removes them
afterwards; the writer writes as the app role on its own one-connection engine
(`open_trace_store`), exactly as the app's lifespan builds it.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import business_transaction, create_api_engine
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.purge import purge_expired_rows
from vectapilot_api.trace.rows import catalog_prices
from vectapilot_api.trace.types import UntracedError
from vectapilot_api.trace.writer import TraceWriter, open_trace_store

pytestmark = [integration, pytest.mark.anyio]

PRICES: Final = catalog_prices(load_embedding_catalog())
APP_ERRORS: Final = text(
    "SELECT business_id, error_type, sum(count) FROM trace_drops WHERE reason = 'app_error'"
    " GROUP BY business_id, error_type ORDER BY 1, 2"
)
"""What a reader sees, under RLS as the app role: one total per class name (rows summed)."""
APP_ERROR_AS_OWNER: Final = text(
    "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, created_at,"
    " error_type) VALUES (:b, 'app_error', 1, now(), now(), now() - make_interval(days => :age),"
    " 'RuntimeError')"
)
UPROOT: Final = (
    "DELETE FROM trace_drops WHERE business_id = :b",
    "DELETE FROM businesses WHERE business_id = :b",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def businesses(owner: AsyncEngine) -> AsyncIterator[tuple[str, str]]:
    made = [f"apperr-{letter}-{secrets.token_hex(4)}" for letter in "ab"]
    for business in made:
        async with business_transaction(owner, business) as connection:
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
    try:
        yield made[0], made[1]
    finally:
        for business in made:
            async with business_transaction(owner, business) as connection:
                for statement in UPROOT:
                    await connection.execute(text(statement), {"b": business})


def writer(counts: TraceCounts) -> TraceWriter:
    return TraceWriter(
        counts=counts,
        prices=PRICES,
        queue_size=10,
        flush_rows=1_000,
        flush_seconds=30.0,
        write_timeout_s=5.0,
        business_level=True,
    )


async def seen_by_the_app(*businesses: str) -> dict[str, list[tuple[object, ...]]]:
    app = create_api_engine(app_url())
    seen: dict[str, list[tuple[object, ...]]] = {}
    try:
        for business in businesses:
            async with business_transaction(app, business) as connection:
                seen[business] = [tuple(row) for row in await connection.execute(APP_ERRORS)]
    finally:
        await app.dispose()
    return seen


async def test_app_errors_are_stored_for_their_business_and_read_by_it_alone(
    businesses: tuple[str, str],
) -> None:
    a, b = businesses
    counts = TraceCounts()
    traces = writer(counts)
    store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
    await traces.start(store)
    for _ in range(3):
        traces(UntracedError(a, "RuntimeError"))
    traces(UntracedError(a, "KeyError"))
    traces(UntracedError(b, "ValueError"))
    await traces.flush()
    await traces.stop()
    await store.aclose()

    seen = await seen_by_the_app(a, b)

    assert seen == {a: [(a, "KeyError", 1), (a, "RuntimeError", 3)], b: [(b, "ValueError", 1)]}
    assert counts.dropped() == {}


async def test_two_writers_on_one_business_add_up_exactly(businesses: tuple[str, str]) -> None:
    # Two API processes, each with its own writer and engine: rows are inserted, never updated,
    # so concurrent counts add up in the reader's sum.
    a, _ = businesses
    pairs = []
    for _ in range(2):
        traces = writer(TraceCounts())
        store = open_trace_store(app_url(), statement_timeout_s=2.0, environment="test")
        await traces.start(store)
        pairs.append((traces, store))

    for traces, _ in pairs:
        for _ in range(25):
            traces(UntracedError(a, "RuntimeError"))
    await asyncio.gather(*(traces.flush() for traces, _ in pairs))
    for traces, store in pairs:
        await traces.stop()
        await store.aclose()

    assert await seen_by_the_app(a) == {a: [(a, "RuntimeError", 50)]}


async def test_the_owners_purge_deletes_one_businesss_expired_app_errors_only(
    owner: AsyncEngine, businesses: tuple[str, str]
) -> None:
    a, b = businesses
    for business in (a, b):
        async with business_transaction(owner, business) as connection:
            for age in (91, 0):  # expired (90 days by default), and fresh
                await connection.execute(APP_ERROR_AS_OWNER, {"b": business, "age": age})

    async with business_transaction(owner, a) as connection:
        purged = await purge_expired_rows(connection, a)
    remaining = {}
    for business in (a, b):
        async with business_transaction(owner, business) as connection:
            remaining[business] = await connection.scalar(
                text("SELECT count(*) FROM trace_drops WHERE business_id = :b"), {"b": business}
            )

    assert purged["trace_drops"] == 1
    assert remaining == {a: 1, b: 2}  # a's fresh row stays; b is never touched
