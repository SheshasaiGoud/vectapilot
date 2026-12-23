"""The global stop against Postgres (ledger E5; migrations 0015 and 0016). Integration.

- **The command, end to end through the CLI** (`owner.cli.main`, the real `owner.stop` loop on
  one owner engine): two registered businesses, one already disabled, and one configured but not
  registered. The stop changes one, reports one as already disabled and one as not registered,
  writes two ok rows and one refused row, and its verdict is complete; a repeat changes nothing;
  the app role then reads `disabled` for both; `enable --business` of the changed one leaves the
  other disabled. `tool-writes` sets its own switch only. A folder whose businesses are all
  unregistered stops nothing: `NOTHING STOPPED`, exit 1 (zara's B1, Q-B1 (a)).
- **The limits** (zara's S2, Q-S2 (a)): a business whose switch row another session holds locked
  fails within the stop's `lock_timeout` (SQLSTATE 55P03), its failed row is written, and the
  next business is still stopped.
- **What a customer gets, $0** (the plan's E5 §6): after the stop, with the reader's cache at 0 s,
  a benign message to each business is a `budget` hand-off decided by `paid_calls_off`, with its
  guidance and no provider call, and a red-flag message is still an urgent `safety` hand-off.
  The guards run as `create_app` wires them, on stand-ins (`tests.guards.agent_helpers`), and the
  switch is read by the real reader under RLS as the app role.
- **The stop's body under a deployed owner** (not a superuser, no BYPASSRLS, FORCE RLS binding:
  `tests.owner.audit_db.become_scratch_owner`, one rolled-back transaction): the switch and its
  audit row for each business, inside that business only. Locally and in CI the owner is the
  bootstrap superuser, which RLS never binds; the loop's own engine cannot log in as the scratch
  role, so the body is run as the loop runs it, business by business.

The test businesses' rows are removed afterwards (switches, audit rows, the registry rows).
"""

import asyncio
import io
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.agent.fakes import one_step_stand_in
from tests.agent.test_service import CannedAnswers
from tests.conftest import integration
from tests.guards.agent_helpers import (
    CLINIC,
    CUSTOMER,
    SHOP,
    FixedCheck,
    IdentityMask,
    LookupMatcher,
    WithholdingRecorder,
    guarded,
)
from tests.guards.test_spend_controls import AGENT_RED_FLAGS, BENIGN, TRACE, the_record
from tests.owner.audit_db import (
    AuditRow,
    audit_rows,
    become_scratch_owner,
    forget_audit,
    set_business,
)
from tests.tools.helpers import REPO_ROOT
from tests.tools.test_sandbox_reset import owner_is_superuser
from vectapilot_api.agent.responses import AgentRequest, HandoffReason, HandoffResponse
from vectapilot_api.agent.types import TurnReply
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import Database, business_transaction, create_api_engine
from vectapilot_api.guards.paid_calls import PaidCalls, PostgresPaidCalls, SwitchedLimiter
from vectapilot_api.intents.policy import Priority
from vectapilot_api.owner.audit import AuditEntry, record
from vectapilot_api.owner.cli import OwnerCliSettings, main
from vectapilot_api.owner.switches import SET_SWITCH, SwitchSet, set_switch

pytestmark = [integration, pytest.mark.anyio]

ACTOR: Final = "test-suite"
SAMPLE_MANIFEST: Final = REPO_ROOT / "data" / "sample" / "paws-and-co" / "manifest.json"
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
async def trio(owner: AsyncEngine) -> AsyncIterator[tuple[str, str, str]]:
    """Three fresh business ids in sorted order, none registered; everything they leave is
    removed after."""
    token = secrets.token_hex(4)
    businesses = (f"stop-{token}-a", f"stop-{token}-b", f"stop-{token}-c")
    try:
        yield businesses
    finally:
        await forget_audit(owner, *businesses)
        for business_id in businesses:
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


def corpus(root: Path, *businesses: str) -> Path:
    """A corpus folder naming `businesses` (Paws & Co's manifest, renamed)."""
    template = json.loads(SAMPLE_MANIFEST.read_text("utf-8"))
    folder = root / "corpus"
    for business in businesses:
        (folder / business).mkdir(parents=True)
        data = {**template, "business_id": business}
        (folder / business / "manifest.json").write_text(json.dumps(data), "utf-8")
    return folder


def cli(*argv: str) -> tuple[int, list[str], str]:
    """`owner.cli.main` with the real seams, as the test environment and this suite's actor."""
    out, err = io.StringIO(), io.StringIO()
    values = {"environment": "test", "owner_actor": ACTOR}
    code = main(
        list(argv),
        settings=lambda: OwnerCliSettings.model_validate(values),
        url=owner_url,
        out=out,
        err=err,
    )
    return code, out.getvalue().splitlines(), err.getvalue()


async def run_cli(*argv: str) -> tuple[int, list[str], str]:
    return await asyncio.to_thread(cli, *argv)  # main runs its own event loop


async def app_reader() -> tuple[AsyncEngine, PostgresPaidCalls]:
    """The API's switch reader as the app role, its cache off (`paid_calls_cache_seconds` 0)."""
    settings = Settings()
    engine = create_api_engine(
        str(settings.database_url.get_secret_value()), environment=settings.environment
    )
    return engine, PostgresPaidCalls(Database(engine), ttl_s=0.0, timeout_s=5.0)


async def test_the_stop_reports_each_business_and_holds_until_one_is_resumed(
    owner: AsyncEngine, trio: tuple[str, str, str], tmp_path: Path
) -> None:
    a, b, c = trio
    await register(owner, a)
    await register(owner, b)
    folder = corpus(tmp_path, a, b, c)
    code, _, _ = await run_cli("paid-calls", "disable", "--business", b)  # off before the stop
    assert code == 0

    code, lines, err = await run_cli(
        "paid-calls", "disable", "--all-configured", "--corpus-dir", str(folder)
    )

    assert (code, err) == (0, "")
    assert lines[1:4] == [
        f"paid-calls disable: {a}: now disabled (owner_audit row written)",
        f"paid-calls disable: {b}: already disabled, nothing changed (owner_audit row written)",
        f"paid-calls disable: {c}: not registered: it cannot serve, nothing to stop (owner_audit"
        " refused row written)",
    ]
    assert lines[5].startswith("database time after the last commit: 20")
    assert f"  uv run python -m vectapilot_api.owner paid-calls enable --business {a}" in lines
    assert not any(line.endswith(f"enable --business {b}") for line in lines)
    assert lines[-1] == (
        "global stop: paid_calls disabled for every configured business (3: 1 changed, 1 already,"
        " 1 not registered)"
    )
    ok = AuditRow("paid-calls-disable", "ok", ACTOR, {})
    assert await audit_rows(owner, a) == [ok]
    assert await audit_rows(owner, b) == [ok, ok]  # its own disable, then the stop's
    assert await audit_rows(owner, c) == [AuditRow("paid-calls-disable", "refused", ACTOR, {})]
    assert await switches(owner, a) == ("disabled", "enabled")  # tool_writes untouched
    assert await switches(owner, c) is None  # nothing written for an unregistered business

    # A repeat changes nothing and has nothing to resume.
    code, lines, _ = await run_cli(
        "paid-calls", "disable", "--all-configured", "--corpus-dir", str(folder)
    )
    assert code == 0
    assert lines[-1].endswith("(3: 0 changed, 2 already, 1 not registered)")
    assert not any("enable --business" in line for line in lines)

    engine, reader = await app_reader()
    try:
        stopped = (await reader.enabled(a), await reader.enabled(b))
        code, _, _ = await run_cli("paid-calls", "enable", "--business", a)  # the resume block
        resumed = (await reader.enabled(a), await reader.enabled(b))
    finally:
        await engine.dispose()

    assert (stopped, code, resumed) == ((False, False), 0, (True, False))


async def test_the_tool_writes_stop_sets_its_own_switch_only(
    owner: AsyncEngine, trio: tuple[str, str, str], tmp_path: Path
) -> None:
    a, b, _ = trio
    await register(owner, a)
    await register(owner, b)

    code, lines, _ = await run_cli(
        "tool-writes", "disable", "--all-configured", "--corpus-dir", str(corpus(tmp_path, a, b))
    )

    assert code == 0
    assert lines[-1].endswith("(2: 2 changed, 0 already, 0 not registered)")
    assert await switches(owner, a) == ("enabled", "disabled")
    assert await switches(owner, b) == ("enabled", "disabled")
    assert await audit_rows(owner, a) == [AuditRow("tool-writes-disable", "ok", ACTOR, {})]


async def test_a_folder_of_unregistered_businesses_stops_nothing_and_exits_1(
    owner: AsyncEngine, trio: tuple[str, str, str], tmp_path: Path
) -> None:
    a, b, _ = trio  # neither registered: the wrong folder, or the wrong database
    code, lines, _ = await run_cli(
        "paid-calls", "disable", "--all-configured", "--corpus-dir", str(corpus(tmp_path, a, b))
    )
    assert code == 1
    assert lines[-1] == (
        "global stop: NOTHING STOPPED: none of the 2 configured businesses is registered in this"
        " database (wrong --corpus-dir or database?); runbook 7.4"
    )
    refused = AuditRow("paid-calls-disable", "refused", ACTOR, {})
    assert (await audit_rows(owner, a), await audit_rows(owner, b)) == ([refused], [refused])


async def test_a_locked_switch_row_fails_its_business_in_seconds_and_the_stop_goes_on(
    owner: AsyncEngine, trio: tuple[str, str, str], tmp_path: Path
) -> None:
    a, b, _ = trio
    await register(owner, a)
    await register(owner, b)
    code, _, _ = await run_cli("tool-writes", "disable", "--business", a)  # a's row exists
    assert code == 0
    folder = corpus(tmp_path, a, b)
    async with owner.connect() as holder:
        await holder.begin()
        await holder.execute(
            text("SELECT 1 FROM business_switches WHERE business_id = :b FOR UPDATE"), {"b": a}
        )
        started = time.monotonic()
        code, lines, _ = await run_cli(
            "paid-calls", "disable", "--all-configured", "--corpus-dir", str(folder)
        )
        elapsed = time.monotonic() - started
        await holder.rollback()

    assert code == 1
    assert lines[1].startswith(f"paid-calls disable: {a}: failed: ")
    assert "(SQLSTATE 55P03)" in lines[1]  # lock_not_available: the stop's lock_timeout
    assert lines[2] == f"paid-calls disable: {b}: now disabled (owner_audit row written)"
    assert elapsed < 15  # a bound on the test, not a measurement: 2 s lock_timeout, then b
    assert await switches(owner, a) == ("enabled", "disabled")  # paid_calls unchanged
    assert (await audit_rows(owner, a))[-1] == AuditRow("paid-calls-disable", "failed", ACTOR, {})


class Renamed:
    """The real reader, asked for the registered test business that stands for each fixture
    business of the guard folder (fixed ids, never written to the shared database)."""

    def __init__(self, reader: PaidCalls, names: Mapping[str, str]) -> None:
        self.reader = reader
        self.names = names
        self.asked: list[str] = []

    async def enabled(self, business_id: str) -> bool:
        self.asked.append(business_id)
        return await self.reader.enabled(self.names[business_id])


async def respond(built: Any, business: str, message: str) -> Any:
    return await built.guard.respond(
        business,
        AgentRequest(message=message, customer_ref=CUSTOMER),
        trace_id=TRACE,
        service=built.service,
        read_only=built.read_only,
    )


async def test_after_the_stop_a_customer_is_handed_off_with_guidance_and_no_paid_call(
    owner: AsyncEngine,
    trio: tuple[str, str, str],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clinic, shop, _ = trio
    await register(owner, clinic)
    await register(owner, shop)
    code, _, _ = await run_cli(
        "paid-calls",
        "disable",
        "--all-configured",
        "--corpus-dir",
        str(corpus(tmp_path, clinic, shop)),
    )
    assert code == 0

    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    engine, reader = await app_reader()
    switch = Renamed(reader, {CLINIC: clinic, SHOP: shop})
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        matcher=LookupMatcher({message: {term} for _, message, term in AGENT_RED_FLAGS.values()}),
        budget=lambda inner: SwitchedLimiter(inner, switch),
    )
    try:
        for business in (CLINIC, SHOP):
            caplog.clear()
            response = await respond(built, business, BENIGN)
            assert isinstance(response, HandoffResponse)
            assert response.reason is HandoffReason.BUDGET
            assert response.guidance  # the business's guidance, shown
            assert the_record(caplog)["decided_by"] == "paid_calls_off"
        assert switch.asked == [CLINIC, SHOP]
        for business, message, _ in AGENT_RED_FLAGS.values():
            caplog.clear()
            response = await respond(built, business, message)
            assert isinstance(response, HandoffResponse)
            assert (response.reason, response.priority) == (HandoffReason.SAFETY, Priority.URGENT)
            assert response.guidance
        assert switch.asked == [CLINIC, SHOP]  # a red flag never reads the switch
    finally:
        await engine.dispose()

    assert built.provider.calls == []  # zero provider calls, $0


async def test_the_stops_body_under_a_deployed_owner_stays_inside_each_business(
    owner: AsyncEngine,
) -> None:
    assert await owner_is_superuser(owner), "needs the bootstrap owner to make the scratch role"
    token = secrets.token_hex(4)
    a, b = f"stop-{token}-a", f"stop-{token}-b"
    async with owner.connect() as connection:
        try:
            await connection.begin()
            for business_id in (a, b):  # as the bootstrap owner: rolled back with the rest
                await connection.execute(
                    text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business_id}
                )
            await become_scratch_owner(
                connection, ("businesses", "business_switches", "owner_audit")
            )
            outcomes: list[SwitchSet] = []
            for business_id in (a, b):  # as the loop: one business at a time, its row with it
                await set_business(connection, business_id)
                outcomes.append(await set_switch(connection, business_id, "paid_calls", "disabled"))
                await record(
                    connection,
                    AuditEntry(
                        business_id=business_id,
                        actor=ACTOR,
                        command="paid-calls-disable",
                        outcome="ok",
                    ),
                )
            await set_business(connection, a)
            seen = (
                await connection.execute(
                    text("SELECT business_id, paid_calls FROM business_switches")
                )
            ).all()
            audited = await connection.scalar(text("SELECT count(*) FROM owner_audit"))
            with pytest.raises(DBAPIError) as refused:  # B's row from A's transaction: WITH CHECK
                async with connection.begin_nested():
                    await connection.execute(
                        SET_SWITCH["paid_calls"], {"business_id": b, "value": "enabled"}
                    )
        finally:
            await connection.rollback()

    assert outcomes == [SwitchSet.CHANGED, SwitchSet.CHANGED]
    assert [tuple(row) for row in seen] == [(a, "disabled")]  # only A's row exists for A
    assert audited == 1  # A's own audit row, not B's
    assert getattr(refused.value.orig, "sqlstate", None) == "42501"
