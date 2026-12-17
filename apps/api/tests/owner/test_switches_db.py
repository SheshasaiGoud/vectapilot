"""The switches against Postgres (M10 PR 10; migration 0016, D17 (a)). Integration.

- **The owner CLI's body** (`owner.cli.switch_with_owner`): an unregistered business is a refused
  row and nothing written; a registered one gets its row, one ok row per run, and a second run
  changes nothing; one switch never touches the other.
- **The app role's reader** (`guards.paid_calls.PostgresPaidCalls` on `db.Database`): reads its
  business's switch under RLS, no row is enabled, and the owner's change shows once the cache's
  time is up (0 here).

The test businesses' rows are removed afterwards (switches, audit rows, the registry row).
"""

import secrets
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from tests.owner.audit_db import AuditRow, audit_rows, forget_audit
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import Database, business_transaction, create_api_engine
from vectapilot_api.guards.paid_calls import PostgresPaidCalls
from vectapilot_api.owner.cli import switch_with_owner
from vectapilot_api.owner.switches import SwitchSet

pytestmark = [integration, pytest.mark.anyio]

ACTOR: Final = "test-suite"
SWITCHES: Final = text(
    "SELECT paid_calls, tool_writes FROM business_switches WHERE business_id = :b"
)


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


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
    """A fresh business id, not registered; everything it leaves is removed after."""
    business_id = f"switch-{secrets.token_hex(4)}"
    try:
        yield business_id
    finally:
        await forget_audit(owner, business_id)
        async with business_transaction(owner, business_id) as connection:
            for table in ("business_switches", "businesses"):
                await connection.execute(
                    text(f"DELETE FROM {table} WHERE business_id = :b"),  # noqa: S608
                    {"b": business_id},
                )


async def register(owner: AsyncEngine, business_id: str) -> None:
    async with business_transaction(owner, business_id) as connection:
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business_id}
        )


async def switches(owner: AsyncEngine, business_id: str) -> tuple[str, str] | None:
    async with owner.connect() as connection:
        row = (await connection.execute(SWITCHES, {"b": business_id})).one_or_none()
    return None if row is None else (row.paid_calls, row.tool_writes)


async def switch(business_id: str, name: str, value: str) -> SwitchSet:
    return await switch_with_owner(
        owner_url(),
        business_id,
        "test",
        actor=ACTOR,
        name=name,  # type: ignore[arg-type]
        value=value,  # type: ignore[arg-type]
    )


async def test_an_unregistered_business_is_refused_and_nothing_is_written(
    owner: AsyncEngine, business: str
) -> None:
    assert await switch(business, "paid_calls", "disabled") is SwitchSet.UNREGISTERED
    assert await switches(owner, business) is None
    assert await audit_rows(owner, business) == [
        AuditRow("paid-calls-disable", "refused", ACTOR, {})
    ]


async def test_each_switch_is_set_alone_and_a_second_run_changes_nothing(
    owner: AsyncEngine, business: str
) -> None:
    await register(owner, business)

    outcomes = [
        await switch(business, "tool_writes", "disabled"),
        await switch(business, "tool_writes", "disabled"),
        await switch(business, "paid_calls", "disabled"),
        await switch(business, "tool_writes", "enabled"),
    ]

    assert outcomes == [
        SwitchSet.CHANGED,
        SwitchSet.UNCHANGED,
        SwitchSet.CHANGED,
        SwitchSet.CHANGED,
    ]
    assert await switches(owner, business) == ("disabled", "enabled")
    assert await audit_rows(owner, business) == [
        AuditRow("tool-writes-disable", "ok", ACTOR, {}),
        AuditRow("tool-writes-disable", "ok", ACTOR, {}),
        AuditRow("paid-calls-disable", "ok", ACTOR, {}),
        AuditRow("tool-writes-enable", "ok", ACTOR, {}),
    ]


async def test_the_app_role_reads_the_switch_under_its_business(
    owner: AsyncEngine, business: str
) -> None:
    await register(owner, business)
    settings = Settings()
    engine = create_api_engine(
        str(settings.database_url.get_secret_value()), environment=settings.environment
    )
    try:
        reader = PostgresPaidCalls(Database(engine), ttl_s=0.0, timeout_s=5.0)
        before = await reader.enabled(business)  # no row: enabled
        await switch(business, "paid_calls", "disabled")
        after = await reader.enabled(business)
        other = await reader.enabled(f"switch-{secrets.token_hex(4)}")  # unknown: no row
    finally:
        await engine.dispose()

    assert (before, after, other) == (True, False, True)
