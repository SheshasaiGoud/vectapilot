"""The M11 hold's owner command and the owner's purges against Postgres (ledger N10, Q-N10-3 and
Q-N10-4 (a); migration 0020). Integration.

- **`owner m11-hold open|close|status`'s bodies** (`owner.cli.hold_with_owner`,
  `status_with_owner`): an unregistered business is a refused row and nothing written; `open`
  stamps the time once and a repeat changes nothing (the age keeps counting); `close` clears it;
  an ok row per run; `status` reads and writes no row; neither touches the kill switches.
- **The owner's purges** (`trace purge`, `extraction purge`, `staff purge-handoffs`; local, test
  and ci): a business whose database hold is open is refused inside its transaction, before any
  statement, nothing changed; `staff purge-handoffs` writes a refused row.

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
from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import business_transaction
from vectapilot_api.extraction import cli as extraction_cli
from vectapilot_api.owner.cli import hold_with_owner, status_with_owner
from vectapilot_api.owner.switches import SwitchSet
from vectapilot_api.retention.hold import HELD_IN_DATABASE, HeldInDatabase
from vectapilot_api.staff.cli import PurgeHandoffs, run_with_owner
from vectapilot_api.trace import cli as trace_cli

pytestmark = [integration, pytest.mark.anyio]

ACTOR: Final = "test-suite"
ROW: Final = text(
    "SELECT paid_calls, tool_writes, m11_hold, m11_hold_since FROM business_switches"
    " WHERE business_id = :b"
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
    business_id = f"hold-{secrets.token_hex(4)}"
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


async def row(owner: AsyncEngine, business_id: str) -> tuple[object, ...] | None:
    async with owner.connect() as connection:
        found = (await connection.execute(ROW, {"b": business_id})).one_or_none()
    return None if found is None else tuple(found)


async def hold(business_id: str, action: str) -> SwitchSet:
    return await hold_with_owner(
        owner_url(),
        business_id,
        "test",
        actor=ACTOR,
        action=action,  # type: ignore[arg-type]
    )


async def test_an_unregistered_business_is_refused_and_nothing_is_written(
    owner: AsyncEngine, business: str
) -> None:
    assert await hold(business, "open") is SwitchSet.UNREGISTERED
    assert await row(owner, business) is None
    assert await status_with_owner(owner_url(), business, "test") is None
    assert await audit_rows(owner, business) == [AuditRow("m11-hold-open", "refused", ACTOR, {})]


async def test_open_close_and_status_audit_each_change_and_never_touch_a_switch(
    owner: AsyncEngine, business: str
) -> None:
    await register(owner, business)

    before = await status_with_owner(owner_url(), business, "test")
    opened = await hold(business, "open")
    first = await row(owner, business)
    again = await hold(business, "open")
    second = await row(owner, business)
    while_open = await status_with_owner(owner_url(), business, "test")
    closed = await hold(business, "close")
    closed_again = await hold(business, "close")
    after = await status_with_owner(owner_url(), business, "test")

    assert before is not None and not before.open  # no row: closed
    assert (opened, again, closed, closed_again) == (
        SwitchSet.CHANGED,
        SwitchSet.UNCHANGED,
        SwitchSet.CHANGED,
        SwitchSet.UNCHANGED,
    )
    assert first is not None and first[:3] == ("enabled", "enabled", "open") and first[3]
    assert second == first  # a repeat open keeps the first time: the age is never reset
    assert while_open is not None and while_open.open and while_open.days() == 0
    assert await row(owner, business) == ("enabled", "enabled", "closed", None)
    assert after is not None and not after.open
    # One ok row per open and close; status writes none.
    assert await audit_rows(owner, business) == [
        AuditRow("m11-hold-open", "ok", ACTOR, {}),
        AuditRow("m11-hold-open", "ok", ACTOR, {}),
        AuditRow("m11-hold-close", "ok", ACTOR, {}),
        AuditRow("m11-hold-close", "ok", ACTOR, {}),
    ]


async def test_the_owners_purges_refuse_a_business_whose_database_hold_is_open(
    owner: AsyncEngine, business: str
) -> None:
    await register(owner, business)
    await hold(business, "open")
    await forget_audit(owner, business)  # only the purges' rows below

    with pytest.raises(HeldInDatabase) as traced:
        await trace_cli.purge_with_owner(owner_url(), business, dry_run=False, environment="test")
    with pytest.raises(HeldInDatabase) as extracted:  # zara S2 on N10
        await extraction_cli.purge_with_owner(owner_url(), business, "test")
    with pytest.raises(HeldInDatabase) as staffed:
        await run_with_owner(owner_url(), PurgeHandoffs(business), "test", actor=ACTOR)
    refused_rows = await audit_rows(owner, business)
    await hold(business, "close")
    await forget_audit(owner, business)
    purged = await trace_cli.purge_with_owner(
        owner_url(), business, dry_run=True, environment="test"
    )
    extractions = await extraction_cli.purge_with_owner(owner_url(), business, "test")

    assert str(traced.value) == str(extracted.value) == str(staffed.value) == HELD_IN_DATABASE
    assert refused_rows == [AuditRow("staff-purge-handoffs", "refused", ACTOR, {})]
    assert purged["trace_spans"] == 0  # positive control: closed, the same purges run
    assert extractions == 0
