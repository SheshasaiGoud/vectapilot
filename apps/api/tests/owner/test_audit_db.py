"""`owner_audit` against Postgres (M10 PR 8; migration 0015, D11 (a), leo M4). Integration.

- **Append-only:** UPDATE, DELETE and TRUNCATE are refused by the statement trigger, for the
  bootstrap owner and under `session_replication_role = replica` (the trigger is `ENABLE ALWAYS`);
  the red proof shows a plain `ENABLE` would let replica mode through.
- **The CHECKs** refuse an e-mail as the actor, a count key outside the closed list, a fraction
  and an unknown command, even from the owner.
- **The writers:** `record_refusal` writes one refused row on the command's own engine;
  `audited` writes a failed row alone after the rollback; when even that row cannot be written
  (here: the app role, which holds no privilege on the table) the command fails closed with
  `AuditUnwritten`.
- **business register** is insert only and idempotent, one ok row per run.

The test businesses' rows are removed afterwards (`audit_db.forget_audit`). Every statement that
should fail runs inside a savepoint, so one connection checks them all.
"""

import secrets
from collections.abc import AsyncIterator
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from tests.owner.audit_db import TRIGGER, AuditRow, audit_rows, forget_audit
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import business_transaction
from vectapilot_api.owner.audit import (
    AuditEntry,
    AuditUnwritten,
    Done,
    Refused,
    audited,
    record,
    record_refusal,
    transactions,
)
from vectapilot_api.owner.cli import register_with_owner

pytestmark = [integration, pytest.mark.anyio]

ACTOR: Final = "test-suite"
REFUSAL: Final = "owner_audit is append-only (migration 0015): "
INSERT_RAW: Final = text(
    "INSERT INTO owner_audit (business_id, actor, command, outcome, counts)"
    " VALUES (:b, :actor, :command, 'ok', CAST(:counts AS jsonb))"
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
    """A fresh business id with one committed ok row; its rows (and registry row) removed after."""
    business_id = f"audit-{secrets.token_hex(4)}"
    try:
        async with business_transaction(owner, business_id) as connection:
            await record(
                connection,
                AuditEntry(business_id=business_id, actor=ACTOR, command="staff-add", outcome="ok"),
            )
        yield business_id
    finally:
        await forget_audit(owner, business_id)
        async with business_transaction(owner, business_id) as connection:
            await connection.execute(
                text("DELETE FROM businesses WHERE business_id = :b"), {"b": business_id}
            )


async def refused_with(connection: AsyncConnection, statement: str, business_id: str) -> str:
    """Run `statement` in a savepoint; the error's SQLSTATE and message (it must fail)."""
    with pytest.raises(DBAPIError) as raised:
        async with connection.begin_nested():
            await connection.execute(text(statement), {"b": business_id})
    orig = raised.value.orig
    return f"{getattr(orig, 'sqlstate', None)} {orig}"


# ── Append-only ──────────────────────────────────────────────────────────────────────────────

CHANGES: Final = {
    "UPDATE": "UPDATE owner_audit SET outcome = 'failed' WHERE business_id = :b",
    "DELETE": "DELETE FROM owner_audit WHERE business_id = :b",
    "TRUNCATE": "TRUNCATE owner_audit",
}


@pytest.mark.parametrize("replica", [False, True], ids=["origin", "replica"])
async def test_update_delete_and_truncate_are_refused(
    owner: AsyncEngine, business: str, replica: bool
) -> None:
    async with owner.connect() as connection:
        try:
            await connection.begin()
            if replica:  # skips ordinary triggers, never ALWAYS ones (superuser only)
                await connection.exec_driver_sql("SET LOCAL session_replication_role = replica")
            for operation, statement in CHANGES.items():
                found = await refused_with(connection, statement, business)
                assert found.startswith("P0001"), found
                assert f"{REFUSAL}{operation} refused" in found, found
        finally:
            await connection.rollback()

    assert await audit_rows(owner, business) == [AuditRow("staff-add", "ok", ACTOR, {})]


async def test_red_proof_an_ordinary_trigger_lets_replica_mode_delete(
    owner: AsyncEngine, business: str
) -> None:
    async with owner.connect() as connection:
        try:
            await connection.begin()
            await connection.exec_driver_sql(f"ALTER TABLE owner_audit ENABLE TRIGGER {TRIGGER}")
            await connection.exec_driver_sql("SET LOCAL session_replication_role = replica")
            deleted = await connection.execute(text(CHANGES["DELETE"]), {"b": business})
            assert deleted.rowcount == 1
        finally:
            await connection.rollback()

    assert len(await audit_rows(owner, business)) == 1  # rolled back


async def test_the_trigger_is_always_statement_level_on_the_three_events(
    owner: AsyncEngine,
) -> None:
    async with owner.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT tgenabled, tgtype FROM pg_trigger"
                    " WHERE tgrelid = 'owner_audit'::regclass AND tgname = :t"
                ),
                {"t": TRIGGER},
            )
        ).one()
    # tgtype bits: 2 BEFORE, 8 DELETE, 16 UPDATE, 32 TRUNCATE; 1 (ROW) and 4 (INSERT) unset.
    # `tgenabled` is Postgres's one-byte "char" type, which asyncpg returns as bytes.
    assert (row.tgenabled, row.tgtype) == (b"A", 2 | 8 | 16 | 32)


# ── The CHECKs ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("actor", "command", "counts"),
    [
        ("shesha@example.com", "staff-add", "{}"),
        ("Shesha", "staff-add", "{}"),
        (ACTOR, "staff-add", '{"token_sha256": 1}'),
        (ACTOR, "staff-add", '{"members": 1.5}'),
        (ACTOR, "staff-add", '{"members": -1}'),
        (ACTOR, "staff-add", '{"members": "1"}'),
        (ACTOR, "staff-add", "[]"),
        (ACTOR, "trace-purge", "{}"),
    ],
    ids=[
        "e-mail",
        "capitals",
        "unknown key",
        "fraction",
        "negative",
        "string",
        "array",
        "command",
    ],
)
async def test_the_checks_refuse_what_the_model_refuses(
    owner: AsyncEngine, business: str, actor: str, command: str, counts: str
) -> None:
    async with owner.connect() as connection:
        try:
            await connection.begin()
            with pytest.raises(DBAPIError) as raised:
                async with connection.begin_nested():
                    await connection.execute(
                        INSERT_RAW,
                        {"b": business, "actor": actor, "command": command, "counts": counts},
                    )
        finally:
            await connection.rollback()

    assert getattr(raised.value.orig, "sqlstate", None) == "23514"


async def test_the_checks_admit_every_closed_key_with_whole_numbers(
    owner: AsyncEngine, business: str
) -> None:
    counts = '{"slots": 12, "bookings": 3, "orders": 1000000000, "registered": 0}'
    async with owner.connect() as connection:
        try:
            await connection.begin()
            await connection.execute(
                INSERT_RAW,
                {"b": business, "actor": ACTOR, "command": "sandbox-reset", "counts": counts},
            )
        finally:
            await connection.rollback()


# ── The writers ──────────────────────────────────────────────────────────────────────────────


async def test_record_refusal_writes_one_refused_row(owner: AsyncEngine, business: str) -> None:
    await record_refusal(
        owner_url(),
        "test",
        business_id=business,
        command="staff-export-candidates",
        actor=ACTOR,
    )

    assert (await audit_rows(owner, business))[1:] == [
        AuditRow("staff-export-candidates", "refused", ACTOR, {})
    ]


async def test_a_failed_command_leaves_a_failed_row_and_none_of_its_work(
    owner: AsyncEngine, business: str
) -> None:
    async def body(connection: AsyncConnection) -> Done[None]:
        await connection.execute(
            text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
        )
        await connection.execute(text("SELECT 1 / 0"))
        return Done(None)

    with pytest.raises(DBAPIError):
        await audited(
            transactions(owner),
            business_id=business,
            command="business-register",
            actor=ACTOR,
            body=body,
        )

    assert (await audit_rows(owner, business))[1:] == [
        AuditRow("business-register", "failed", ACTOR, {})
    ]
    async with owner.connect() as connection:
        registered = await connection.scalar(
            text("SELECT count(*) FROM businesses WHERE business_id = :b"), {"b": business}
        )
    assert registered == 0  # the body's insert rolled back with it


async def test_without_a_privilege_to_write_the_row_the_command_fails_closed(
    business: str,
) -> None:
    # The app role holds no privilege on owner_audit: the refused row cannot be written, so the
    # command fails with AuditUnwritten, naming the SQLSTATE only (42501, insufficient_privilege).
    app = create_async_engine(app_url(), poolclass=NullPool)
    try:
        with pytest.raises(AuditUnwritten) as raised:
            await audited(
                transactions(app),
                business_id=business,
                command="staff-disable",
                actor=ACTOR,
                body=refused_body,
            )
    finally:
        await app.dispose()

    assert str(raised.value) == (
        "the refused row could not be written to owner_audit: ProgrammingError (SQLSTATE 42501)"
    )


async def refused_body(connection: AsyncConnection) -> Refused[None]:
    return Refused(None)


# ── business register ───────────────────────────────────────────────────────────────────────


async def test_register_is_insert_only_and_idempotent(owner: AsyncEngine, business: str) -> None:
    first = await register_with_owner(owner_url(), business, "test", actor=ACTOR)
    second = await register_with_owner(owner_url(), business, "test", actor=ACTOR)

    assert (first, second) == (True, False)
    assert (await audit_rows(owner, business))[1:] == [
        AuditRow("business-register", "ok", ACTOR, {"registered": 1}),
        AuditRow("business-register", "ok", ACTOR, {"registered": 0}),
    ]
