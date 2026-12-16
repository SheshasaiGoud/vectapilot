"""The `tool_writes` switch in the confirm transaction, against Postgres (M10 PR 10; D17 (a), leo
M2; migration 0016). Integration.

Propose, then the owner disables writes (the CLI's own body, audited), then confirm: the action is
finished `failed` with `writes_disabled`, no write row exists for it, and exactly one `tool_audit`
row records the confirm. A repeat after writes are back on returns the stored failure (W5) and
still writes nothing; an action proposed after they are back on executes as before.
"""

from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.actions.db import Bench, action_row, active_on, audits, bench, written_by
from tests.conftest import integration
from tests.tools.sandbox_db import app_url, fresh_engine, owner_url
from vectapilot_api.actions.types import FAILURE_MESSAGES, ActionStatus, PendingAction
from vectapilot_api.owner.cli import switch_with_owner
from vectapilot_api.owner.switches import SwitchSet
from vectapilot_api.tools.types import WriteFailure

pytestmark = [integration, pytest.mark.anyio]

FREE: Final = "S-09"
OTHER_FREE: Final = "S-10"


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = fresh_engine(owner_url())
    yield engine
    await engine.dispose()


@pytest.fixture
async def app() -> AsyncIterator[AsyncEngine]:
    engine = fresh_engine(app_url())
    yield engine
    await engine.dispose()


@pytest.fixture
async def paws(owner: AsyncEngine, app: AsyncEngine) -> AsyncIterator[Bench]:
    async with bench(owner, app, letter="w") as made:  # uproot removes its switch row too
        yield made


async def writes(paws: Bench, value: str) -> SwitchSet:
    return await switch_with_owner(
        owner_url(),
        paws.business_id,
        "test",
        actor="test-suite",
        name="tool_writes",
        value=value,  # type: ignore[arg-type]
    )


async def book(paws: Bench, slot: str = FREE) -> PendingAction:
    return await paws.propose("book", {"slot_id": slot}, "cust-001")


async def test_writes_disabled_after_the_proposal_leave_no_write_and_one_audit_row(
    owner: AsyncEngine, paws: Bench
) -> None:
    action = await book(paws)
    assert await writes(paws, "disabled") is SwitchSet.CHANGED

    response = await paws.confirm(action)

    assert (response.status, response.failure_reason) == (
        ActionStatus.FAILED,
        WriteFailure.WRITES_DISABLED,
    )
    assert response.message == FAILURE_MESSAGES[WriteFailure.WRITES_DISABLED]
    assert await written_by(owner, paws.business_id, action) == 0  # zero write rows
    assert await active_on(owner, paws.business_id, FREE) == []
    row = await action_row(owner, paws.business_id, action)
    assert (row.status, row.failure_reason) == ("failed", "writes_disabled")
    assert row.confirmed_at is not None and row.finished_at is not None
    confirms = [a for a in await audits(owner, paws.business_id) if a[0] == "confirm"]
    assert confirms == [("confirm", "writes_disabled", action.id)]  # exactly one audit row


async def test_a_repeat_after_writes_are_back_returns_the_stored_failure(
    owner: AsyncEngine, paws: Bench
) -> None:
    action = await book(paws)
    await writes(paws, "disabled")
    first = await paws.confirm(action)
    await writes(paws, "enabled")

    again = await paws.confirm(action)
    fresh = await book(paws, OTHER_FREE)
    executed = await paws.confirm(fresh)

    assert again == first  # W5: the stored result, never a second attempt
    assert await written_by(owner, paws.business_id, action) == 0
    assert executed.status is ActionStatus.EXECUTED
    assert len(await active_on(owner, paws.business_id, OTHER_FREE)) == 1
    outcomes = [a[1] for a in await audits(owner, paws.business_id) if a[0] == "confirm"]
    assert outcomes == ["writes_disabled", "replayed", "executed"]


async def test_without_a_switch_row_writes_run_as_before(owner: AsyncEngine, paws: Bench) -> None:
    action = await book(paws)

    response = await paws.confirm(action)

    assert response.status is ActionStatus.EXECUTED
    assert await written_by(owner, paws.business_id, action) == 1
