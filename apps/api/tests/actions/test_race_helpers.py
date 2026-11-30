"""`until_waiting` sees a waiter that arrives after its first read (#91's CI failure).

Postgres keeps one view of the other backends (`pg_stat_activity`) per transaction, so a poll
that read it once inside a transaction kept seeing that view: three race tests failed on CI with
"at most 1 seen" while the second request was already waiting. This test makes the waiter
arrive only after the poll has read at least once, which is exactly CI's timing.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.actions.db import until_waiting
from tests.conftest import integration
from tests.tools.sandbox_db import app_url, fresh_engine, owner_url

pytestmark = [integration, pytest.mark.anyio]

KEY: Final = 9_160_091  # an advisory lock key no other test uses
LOCK: Final = text("SELECT pg_advisory_lock(:key)")
UNLOCK: Final = text("SELECT pg_advisory_unlock(:key)")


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


async def test_a_waiter_that_arrives_after_the_first_read_is_seen(
    owner: AsyncEngine, app: AsyncEngine
) -> None:
    async with owner.connect() as holder:
        await holder.execute(LOCK, {"key": KEY})
        await holder.commit()  # a session-level advisory lock outlives the transaction
        poll = asyncio.create_task(until_waiting(owner, 1, timeout_s=10.0))
        await asyncio.sleep(0.5)  # the poll has read 0 waiters many times by now
        assert not poll.done()
        async with app.connect() as waiter:
            blocked = asyncio.create_task(waiter.execute(LOCK, {"key": KEY}))
            await poll  # raises AssertionError ("at most 0 seen") with the frozen view
            assert not blocked.done()  # it was really waiting at the lock
            await holder.execute(UNLOCK, {"key": KEY})
            await holder.commit()
            await blocked
            await waiter.execute(UNLOCK, {"key": KEY})
