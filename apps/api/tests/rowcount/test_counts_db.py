"""The row counts against real Postgres (ledger N7). Integration only (`RUN_INTEGRATION=1`,
migrations at head).

Locally and in CI the owner is the bootstrap superuser, which RLS skips (ADR 0009 "Limit"), so the
counts' own `business_id` clause is what keeps businesses apart there; a scratch NOSUPERUSER owner
(`tests/owner/audit_db.become_scratch_owner`) stands in for a deployed one, where FORCE RLS binds.
Rows are planted only inside transactions that are rolled back. Two databases are not available
here: the two-node path runs against the same database twice, the CLI with a restored URL that
names another database name but is counted on this one, and a planted difference through a stub.

1. The tables found are exactly the canary suite's `all_business_tables`, and follow the schema
   (a scratch table with `business_id` is found by both, one without by neither).
2. Planted rows for two businesses: each business counts only its own, the expired hand-offs
   holding text are counted as of the given instant, and a deployed owner counts the same.
3. The engine is read-only with the preflight's statement timeout; each business is its own
   repeatable-read, read-only snapshot (a transaction without the snapshot is refused), and the
   business setting ends with the transaction (a session-level setting would be seen).
4. The node's identity and the server's `now()`: the same database read twice is one node.
5. The CLI on one node; on "two" (a stub gives the second a distinct identity) with and without
   a planted difference; and the same database under another spelling, refused once connected.
"""

import io
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, cast

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.catalog import all_business_tables
from tests.conftest import integration
from tests.owner.audit_db import become_scratch_owner
from tests.test_migration_0018 import plant
from tests.test_migrations import (
    SESSION_FOR,
    SET_BUSINESS,
    fresh_token,
    new_business,
    owner_rolled_back,
)
from vectapilot_api.config import Environment, MigrationSettings
from vectapilot_api.db import business_transaction
from vectapilot_api.deploy.preflight import STATEMENT_TIMEOUT_MS, manifest_businesses
from vectapilot_api.rowcount import cli
from vectapilot_api.rowcount.counts import (
    EXPIRED_TEXT,
    NodeResult,
    NotCounted,
    RowCountRefused,
    business_tables,
    count_business,
    count_node,
    count_url,
    row_count_engine,
)

pytestmark = [integration, pytest.mark.anyio]

CORPUS: Final = Path(__file__).resolve().parents[4] / "data" / "sample"
READ_ONLY_TRANSACTION: Final = "25006"
REPEATABLE_READ: Final = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
READ_ONLY: Final = text("SET TRANSACTION READ ONLY")
SESSION_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
PLANTED: Final = {"businesses": 1, "sessions": 4, "handoffs": 4, "staff_users": 1}
"""What `test_migration_0018.plant` leaves for one new business: a session per hand-off, four
hand-offs (expired with text, expired blank, live with text, expired resolved with text), the
staff member who resolved one."""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def environment() -> Environment:
    return MigrationSettings().environment  # VECTAPILOT_ENVIRONMENT: test locally, ci in CI


def businesses() -> tuple[str, ...]:
    return manifest_businesses(CORPUS)


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


def nonzero(counts: dict[str, object]) -> dict[str, object]:
    return {name: count for name, count in counts.items() if count != 0}


# ── 1. The canary's tables ───────────────────────────────────────────────────────────────────


async def test_the_tables_are_the_canary_suites_own_list(owner: AsyncEngine) -> None:
    async with owner.connect() as connection:
        ours = await business_tables(connection)
        canary = await all_business_tables(connection)

    assert list(ours) == canary
    assert {"businesses", "handoffs", "owner_audit", "chunks"} <= set(ours)  # registry, owner-only


async def test_a_new_business_table_is_found_by_both_and_a_plain_table_by_neither() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql("CREATE TABLE n7_scratch (business_id text, n int)")
        await connection.exec_driver_sql("CREATE TABLE n7_plain (n int)")
        ours = await business_tables(connection)
        canary = await all_business_tables(connection)

    assert "n7_scratch" in ours
    assert "n7_plain" not in ours
    assert list(ours) == canary


# ── 2. Planted rows: each business only its own ─────────────────────────────────────────────


async def plant_two(connection: AsyncConnection) -> tuple[str, str]:
    """Two new businesses planted alike, the second with one session more. The transaction is
    REPEATABLE READ from its first statement, as a business snapshot is."""
    await connection.execute(REPEATABLE_READ)
    first, second = await new_business(connection), await new_business(connection)
    await plant(connection, first)
    await plant(connection, second)
    await connection.execute(SESSION_FOR, {"b": second, "sha256": fresh_token(second).sha256})
    return first, second


async def count_planted(
    connection: AsyncConnection, planted: Sequence[str], as_of: datetime
) -> list[dict[str, object]]:
    """Each planted business counted on `connection`, set to it as `business_transaction`
    would, after the transaction has turned read-only (allowed after writes, never back)."""
    await connection.execute(READ_ONLY)
    tables = await business_tables(connection)
    counted: list[dict[str, object]] = []
    for business_id in planted:
        await connection.execute(SET_BUSINESS, {"b": business_id})
        counted.append(dict(await count_business(connection, business_id, tables, as_of)))
    return counted


async def test_each_business_counts_only_its_own_rows() -> None:
    async with owner_rolled_back() as connection:
        first, second = await plant_two(connection)
        counted = await count_planted(connection, (first, second), datetime.now(UTC))

    # Two of the four hand-offs are expired and still hold text (the resolved one included).
    assert nonzero(counted[0]) == PLANTED | {EXPIRED_TEXT: 2}
    assert nonzero(counted[1]) == PLANTED | {"sessions": 5, EXPIRED_TEXT: 2}
    assert not [
        c for c in (*counted[0].values(), *counted[1].values()) if isinstance(c, NotCounted)
    ]


async def test_expired_means_expired_as_of_the_instant_given() -> None:
    # The planted expired hand-offs expired a day ago: three days ago they were live.
    async with owner_rolled_back() as connection:
        first, _ = await plant_two(connection)
        [counted] = await count_planted(connection, (first,), datetime.now(UTC) - timedelta(days=3))

    assert counted[EXPIRED_TEXT] == 0
    assert counted["handoffs"] == 4


async def test_a_deployed_owner_counts_the_same_under_forced_rls() -> None:
    async with owner_rolled_back() as connection:
        first, second = await plant_two(connection)
        await become_scratch_owner(connection, await business_tables(connection))
        counted = await count_planted(connection, (first, second), datetime.now(UTC))
        # FORCE RLS binds this owner: set to the second business, the first's rows do not exist,
        # even when asked for by name (the runbook's "zero rows without a business set").
        await connection.execute(SET_BUSINESS, {"b": second})
        unseen = await connection.scalar(
            text("SELECT count(*) FROM sessions WHERE business_id = :b"), {"b": first}
        )
        everything = await connection.scalar(text("SELECT count(*) FROM sessions"))

    assert nonzero(counted[0]) == PLANTED | {EXPIRED_TEXT: 2}
    assert nonzero(counted[1]) == PLANTED | {"sessions": 5, EXPIRED_TEXT: 2}
    assert (unseen, everything) == (0, 5)


# ── 3. Read-only, one snapshot per business, the setting ends with it ───────────────────────


async def test_the_engine_is_read_only_with_the_preflights_statement_timeout() -> None:
    engine = row_count_engine(owner_url(), environment())
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SHOW default_transaction_read_only")) == "on"
            timeout = await connection.scalar(
                text("SELECT current_setting('statement_timeout')::interval")
            )
            assert timeout == timedelta(milliseconds=STATEMENT_TIMEOUT_MS)
            with pytest.raises(DBAPIError) as refused:
                await connection.exec_driver_sql("CREATE TEMP TABLE n7_write (n int)")
            assert getattr(refused.value.orig, "sqlstate", None) == READ_ONLY_TRANSACTION
    finally:
        await engine.dispose()


async def test_a_node_counts_every_table_for_every_configured_business() -> None:
    engine = row_count_engine(owner_url(), environment())
    try:
        async with engine.connect() as connection:
            tables = await business_tables(connection)
        counted = (await count_node(engine, businesses(), datetime.now(UTC))).counts
    finally:
        await engine.dispose()

    assert list(counted) == list(businesses())
    for business_counts in counted.values():
        assert list(business_counts) == [*tables, EXPIRED_TEXT]
        assert all(isinstance(count, int) for count in business_counts.values())


async def test_a_run_on_one_url_counts_every_business_and_closes_its_engine() -> None:
    counted = (await count_url(owner_url(), environment(), businesses(), datetime.now(UTC))).counts

    assert list(counted) == list(businesses())
    for business_counts in counted.values():
        assert EXPIRED_TEXT in business_counts
        assert all(isinstance(count, int) for count in business_counts.values())


async def test_a_transaction_without_the_snapshot_is_refused() -> None:
    # The mutant `snapshot=False`: read-only by the session default still, but READ COMMITTED,
    # so the counts of one business could come from different moments.
    engine = row_count_engine(owner_url(), environment())

    def without_snapshot(business_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(engine, business_id)

    try:
        with pytest.raises(RowCountRefused):
            await count_node(
                engine, businesses(), datetime.now(UTC), open_business=without_snapshot
            )
    finally:
        await engine.dispose()


async def test_a_writable_transaction_is_refused(owner: AsyncEngine) -> None:
    # Without the engine's session default and without the snapshot: writable, refused.
    def writable(business_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(owner, business_id)

    with pytest.raises(RowCountRefused):
        await count_node(owner, businesses(), datetime.now(UTC), open_business=writable)


async def test_the_business_setting_ends_with_each_transaction() -> None:
    # One pooled connection, reused for every transaction: a session-level set_config (the
    # mutant `set_config(..., false)`) would still be there when it comes back.
    engine = create_async_engine(owner_url(), pool_size=1, max_overflow=0)
    try:
        await count_node(engine, businesses(), datetime.now(UTC))
        async with engine.connect() as connection:
            leftover = await connection.scalar(SESSION_BUSINESS)
        assert leftover in (None, "")

        # Red proof: the probe does see a session-level setting on that same connection.
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.business_id', :b, false)"), {"b": businesses()[0]}
            )
        async with engine.connect() as connection:
            assert await connection.scalar(SESSION_BUSINESS) == businesses()[0]
    finally:
        await engine.dispose()


# ── 4. Identity and the server's instant ──────────────────────────────────────────────────


async def test_the_first_node_counts_as_of_its_servers_now(owner: AsyncEngine) -> None:
    before = await scalar_now(owner)
    result = await count_url(owner_url(), environment(), businesses(), None)
    after = await scalar_now(owner)

    assert before <= result.as_of <= after  # the server's clock, not this machine's
    async with owner.connect() as connection:
        database = await connection.scalar(text("SELECT current_database()"))
    assert result.identity.database == database


async def test_the_same_database_read_twice_is_one_node() -> None:
    # zara B1 (b): two engines, two connections, one server: the identities match, so the CLI
    # refuses (test_the_cli_refuses_the_same_database_under_another_name below).
    first = await count_url(owner_url(), environment(), businesses(), None)
    second = await count_url(owner_url(), environment(), businesses(), first.as_of)

    assert first.identity.same_node(second.identity)
    assert second.as_of == first.as_of


async def scalar_now(engine: AsyncEngine) -> datetime:
    async with engine.connect() as connection:
        return cast(datetime, await connection.scalar(text("SELECT clock_timestamp()")))


# ── 5. The CLI ───────────────────────────────────────────────────────────────────────────────


def other_database_url() -> str:
    """The owner's URL with another database name: past the CLI's same-database refusal, never
    connected to (the stub counts this database instead)."""
    url = make_url(owner_url())
    return url.set(database=f"{url.database}_restored").render_as_string(hide_password=False)


def cli_main(
    *,
    restored: str | None,
    planted: int = 0,
    summary: Path | None = None,
    distinct: bool = True,
) -> tuple[int, str, str, list[str]]:
    """The CLI on this database. The stub counts this database for the restored URL too and,
    with `distinct`, gives that result another node's identity (a server started a microsecond
    later), since two real nodes are not available here."""
    out, err = io.StringIO(), io.StringIO()
    asked: list[str] = []
    source, table = owner_url(), "chunks"

    def count(
        url: str, given: Environment, configured: Sequence[str], as_of: datetime | None
    ) -> NodeResult:
        asked.append("source" if url == source else "restored")
        result = cli.run_count(source, given, configured, as_of)  # always this database
        if url == source:
            return result
        counted = result.counts
        if planted:
            first = configured[0]
            moved = dict(counted[first])
            moved[table] = cast(int, moved[table]) + planted
            counted = {**counted, first: moved}
        identity = result.identity
        if distinct:
            identity = replace(identity, started=identity.started + timedelta(microseconds=1))
        return NodeResult(identity, result.as_of, counted)

    argv = ["count", "--corpus-dir", str(CORPUS)]
    argv += ["--summary", str(summary)] if summary is not None else []
    code = cli.main(
        argv,
        settings=lambda: cli.RowCountSettings(_env_file=None, restored_database_url=restored),
        count=count,
        out=out,
        err=err,
    )
    text_out = out.getvalue() + err.getvalue()
    password = make_url(owner_url()).password
    assert not password or password not in text_out
    return code, out.getvalue(), err.getvalue(), asked


def test_the_cli_counts_one_node(tmp_path: Path) -> None:
    summary = tmp_path / "t.txt"
    code, out, err, asked = cli_main(restored=None, summary=summary)

    assert (code, err, asked) == (0, "", ["source"])
    last = out.splitlines()[-1]
    assert last.startswith(f"row counts: counted ({len(businesses())} businesses, ")
    assert last.endswith(" tables; one node, nothing compared)")
    assert summary.read_text("utf-8") == out


def test_the_cli_finds_two_equal_nodes_equal() -> None:
    code, out, _, asked = cli_main(restored=other_database_url())

    assert (code, asked) == (0, ["source", "restored"])
    assert out.splitlines()[-1].startswith(f"row counts: equal ({len(businesses())} businesses, ")


def test_the_cli_reports_a_planted_difference() -> None:
    code, out, _, _ = cli_main(restored=other_database_url(), planted=1)

    assert code == 1
    assert out.splitlines()[-1] == "row counts: DIFFER (1 cells)"
    [line] = [line for line in out.splitlines() if line.endswith("<- differs")]
    assert line.split()[0] == "chunks"
    assert line.split()[3] == "+1"


def test_the_cli_refuses_the_same_database_twice() -> None:
    code, out, err, asked = cli_main(restored=owner_url())

    assert (code, out, asked) == (1, "", [])
    assert err == f"row counts refused: {cli.SAME_DATABASE}\n"


def test_the_cli_refuses_the_same_database_under_another_name() -> None:
    # zara B1 (b): the restored URL's spelling differs, but both counts come from this database
    # and keep its real identity: refused once connected, nothing printed but the refusal.
    code, out, err, asked = cli_main(restored=other_database_url(), distinct=False)

    assert (code, out, asked) == (1, "", ["source", "restored"])
    assert err == f"row counts refused: {cli.SAME_DATABASE}\n"
