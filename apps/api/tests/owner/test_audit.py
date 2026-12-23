"""`owner_audit`'s writer without a database (M10 PR 8; migration 0015, D11 (a), leo M4).

`audited` against `tests.owner.fakes.FakeTransactions`: a success row in the command's own
transaction; a refusal or failure row in a transaction of its own after the rollback; the command
fails closed (`AuditUnwritten`) when that row cannot be written; another environment's database is
never audited. `AuditEntry` mirrors the migration's CHECKs, and the migration's lists mirror the
module's types (a static read of 0015). Against Postgres: `test_audit_db.py`.
"""

import importlib.util
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, Final, get_args

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.owner.fakes import FakeTransactions
from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch, MarkerUnread
from vectapilot_api.owner import audit
from vectapilot_api.owner.audit import (
    AuditEntry,
    AuditUnwritten,
    Done,
    OwnerActorSettings,
    Refused,
    audited,
    record_alone,
)

pytestmark = pytest.mark.anyio

BUSINESS: Final = "paws-and-co"
MIGRATION: Final = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0015_owner_audit.py"
)
MARKER: Final = "zqxmarker"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def entry(**fields: Any) -> AuditEntry:
    values = {"business_id": BUSINESS, "actor": "shesha", "command": "staff-add", "outcome": "ok"}
    return AuditEntry.model_validate(values | fields)


async def run(
    transactions: FakeTransactions, result: Done[str] | Refused[str] | BaseException
) -> str:
    async def body(connection: AsyncConnection) -> Done[str] | Refused[str]:
        await connection.execute(text("UPDATE staff_users SET x = 1"))
        if isinstance(result, BaseException):
            raise result
        return result

    return await audited(
        transactions, business_id=BUSINESS, command="staff-add", actor="shesha", body=body
    )


# ── audited ──────────────────────────────────────────────────────────────────────────────────


async def test_done_writes_its_ok_row_in_the_commands_own_transaction() -> None:
    transactions = FakeTransactions()

    assert await run(transactions, Done("value", {"members": 1})) == "value"
    assert transactions.log == [
        ("begin", BUSINESS),
        ("statement", "UPDATE staff_users SET x = 1"),
        ("audit", entry(counts={"members": 1}).params()),
        ("commit", BUSINESS),
    ]


async def test_refused_rolls_back_then_writes_a_refused_row_alone_and_returns() -> None:
    transactions = FakeTransactions()

    assert await run(transactions, Refused("nothing")) == "nothing"
    assert transactions.log == [
        ("begin", BUSINESS),
        ("statement", "UPDATE staff_users SET x = 1"),
        ("rollback", BUSINESS),  # the body's work is gone before the row is written
        ("begin", BUSINESS),
        ("audit", entry(outcome="refused").params()),
        ("commit", BUSINESS),
    ]


async def test_a_failure_rolls_back_writes_a_failed_row_alone_and_propagates() -> None:
    transactions = FakeTransactions()
    error = OSError(MARKER)

    with pytest.raises(OSError) as raised:
        await run(transactions, error)

    assert raised.value is error
    assert transactions.log[2:] == [
        ("rollback", BUSINESS),
        ("begin", BUSINESS),
        ("audit", entry(outcome="failed").params()),
        ("commit", BUSINESS),
    ]


@pytest.mark.parametrize("mismatch", [DeploymentMismatch(DEPLOYMENT_MISMATCH), MarkerUnread("x")])
async def test_another_environments_database_is_never_audited(
    mismatch: DeploymentMismatch,
) -> None:
    transactions = FakeTransactions()

    with pytest.raises(DeploymentMismatch):
        await run(transactions, mismatch)

    assert transactions.audits() == []
    assert transactions.opened == 1


async def test_a_failed_row_that_cannot_be_written_fails_closed_naming_types_only() -> None:
    insert_error = PermissionError(MARKER)
    transactions = FakeTransactions(fail_inserts={2: insert_error})

    with pytest.raises(AuditUnwritten) as raised:
        await run(transactions, OSError(MARKER))

    assert str(raised.value) == (
        "OSError, and the failed row could not be written to owner_audit: PermissionError"
    )
    assert MARKER not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


async def test_a_refused_row_that_cannot_be_written_fails_closed() -> None:
    transactions = FakeTransactions(fail_inserts={2: OSError(MARKER)})

    with pytest.raises(AuditUnwritten) as raised:
        await run(transactions, Refused("nothing"))

    assert str(raised.value) == "the refused row could not be written to owner_audit: OSError"


async def test_an_ok_row_that_cannot_be_written_rolls_the_command_back() -> None:
    # The success row is in the command's transaction: if it fails, the command fails with it,
    # and a failed row is attempted alone (W12).
    transactions = FakeTransactions(fail_inserts={1: OSError(MARKER)})

    with pytest.raises(OSError):
        await run(transactions, Done("value", {"members": 1}))

    assert ("rollback", BUSINESS) in transactions.log
    assert transactions.audits() == [entry(outcome="failed").params()]


async def test_an_invalid_actor_runs_nothing() -> None:
    transactions = FakeTransactions()

    async def body(connection: AsyncConnection) -> Done[None]:
        raise AssertionError("ran")

    with pytest.raises(ValidationError):
        await audited(
            transactions,
            business_id=BUSINESS,
            command="staff-add",
            actor=f"{MARKER}@example.com",
            body=body,
        )
    assert transactions.log == []


async def test_counts_outside_the_closed_list_fail_the_command_and_are_audited_as_failed() -> None:
    transactions = FakeTransactions()

    with pytest.raises(ValidationError):
        await run(transactions, Done("value", {"tokens": 1}))  # type: ignore[dict-item]

    assert transactions.audits() == [entry(outcome="failed").params()]


class OwnGuardRefused(RuntimeError):
    """Stands in for `SandboxRefused`, `PurgeRefused`, `RegisterRefused` (N1)."""


async def test_a_commands_own_guard_is_audited_as_refused_and_propagates() -> None:
    transactions = FakeTransactions()

    async def body(connection: AsyncConnection) -> Done[str]:
        raise OwnGuardRefused("outside its business's transaction")

    with pytest.raises(OwnGuardRefused):
        await audited(
            transactions,
            business_id=BUSINESS,
            command="staff-add",
            actor="shesha",
            body=body,
            refusals=(OwnGuardRefused,),
        )

    assert transactions.audits() == [entry(outcome="refused").params()]


async def test_without_refusals_the_same_error_is_a_failure() -> None:
    transactions = FakeTransactions()

    with pytest.raises(OwnGuardRefused):
        await run(transactions, OwnGuardRefused("x"))

    assert transactions.audits() == [entry(outcome="failed").params()]


@pytest.mark.parametrize("mismatch", [DeploymentMismatch(DEPLOYMENT_MISMATCH), MarkerUnread("x")])
async def test_record_alone_lets_a_deployment_mismatch_through_untouched(
    mismatch: DeploymentMismatch,
) -> None:
    # zara's PR 8 review, S2: another environment's database is not "an audit row missing".
    def refusing(business_id: str) -> Any:
        raise mismatch

    with pytest.raises(DeploymentMismatch) as raised:
        await record_alone(refusing, entry(outcome="refused"))

    assert raised.value is mismatch


class FakeEngine:
    """`create_command_engine`'s stand-in: `connect()` raises `on_connect` on entry (as the
    marker check does), `begin()` opens a fake transaction; both logged."""

    def __init__(self, on_connect: BaseException | None) -> None:
        self.on_connect = on_connect
        self.transactions = FakeTransactions()
        self.log: list[str] = []

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[None]:
        self.log.append("connect")
        if self.on_connect is not None:
            raise self.on_connect
        yield

    def begin(self) -> Any:
        self.log.append("begin")
        return self.transactions(BUSINESS)

    async def dispose(self) -> None:
        self.log.append("dispose")


async def refusal_on(
    monkeypatch: pytest.MonkeyPatch, on_connect: BaseException | None
) -> FakeEngine:
    engine = FakeEngine(on_connect)
    monkeypatch.setattr(audit, "create_command_engine", lambda url, environment: engine)
    await audit.record_refusal(
        "postgresql+asyncpg://x@127.0.0.1/db",
        "staging",
        business_id=BUSINESS,
        command="staff-export-candidates",
        actor="shesha",
    )
    return engine


async def test_record_refusal_checks_the_marker_on_its_own_connection_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = await refusal_on(monkeypatch, None)

    assert engine.log == ["connect", "begin", "dispose"]
    assert engine.transactions.audits() == [
        entry(command="staff-export-candidates", outcome="refused").params()
    ]


async def test_record_refusal_lets_a_marker_mismatch_through_and_opens_no_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mismatch = DeploymentMismatch(DEPLOYMENT_MISMATCH)
    with pytest.raises(DeploymentMismatch) as raised:
        await refusal_on(monkeypatch, mismatch)

    assert raised.value is mismatch


async def test_record_refusal_that_cannot_connect_is_audit_unwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(AuditUnwritten) as raised:
        await refusal_on(monkeypatch, OSError(MARKER))

    assert str(raised.value) == "the refused row could not be written to owner_audit: OSError"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


async def test_record_alone_returns_quietly_when_written() -> None:
    transactions = FakeTransactions()

    await record_alone(transactions, entry(outcome="refused"))

    assert transactions.audits() == [entry(outcome="refused").params()]


# ── AuditEntry: the migration's CHECKs, before the database ─────────────────────────────────


@pytest.mark.parametrize(
    "actor", ["shesha", "ci", "deploy-bot-2", "a1", "x" * 40], ids=lambda a: a[:12]
)
def test_actor_labels_are_lowercase_slugs(actor: str) -> None:
    assert entry(actor=actor).actor == actor


@pytest.mark.parametrize(
    "actor",
    [
        "s",
        "x" * 41,
        "Shesha",
        "she sha",
        "she--sha",
        "-shesha",
        "shesha-",
        "a@b.example",
        "she_sha",
    ],
)
def test_anything_else_is_refused_without_echoing_it(actor: str) -> None:
    with pytest.raises(ValidationError) as raised:
        entry(actor=actor)

    assert "input_value" not in str(raised.value)


@pytest.mark.parametrize(
    "counts",
    [{"tokens": 1}, {"members": -1}, {"members": 1_000_000_001}, {"members": 1.5}],
)
def test_counts_are_closed_keys_with_whole_numbers(counts: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        entry(counts=counts)


def test_params_are_counts_as_sorted_json_and_nothing_else() -> None:
    assert entry(counts={"orders": 4, "bookings": 3, "slots": 12}).params() == {
        "business_id": BUSINESS,
        "actor": "shesha",
        "command": "staff-add",
        "outcome": "ok",
        "counts": '{"bookings": 3, "orders": 4, "slots": 12}',
    }


def test_an_entry_has_no_field_for_a_name_an_email_or_a_token() -> None:
    assert set(AuditEntry.model_fields) == {"business_id", "actor", "command", "outcome", "counts"}
    with pytest.raises(ValidationError):
        entry(token_sha256="a" * 64)


# ── OwnerActorSettings ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("environment", "actor", "expected"),
    [
        ("local", None, "local"),
        ("test", None, "local"),
        ("ci", "ci-bot", "ci-bot"),
        ("staging", None, None),
        ("production", None, None),
        ("staging", "shesha", "shesha"),
        ("staging", "local", None),  # N3: a deployed row must name someone
        ("production", "local", None),
        ("ci", "local", "local"),
    ],
)
def test_the_actor_is_required_only_on_deployed_environments(
    environment: str, actor: str | None, expected: str | None
) -> None:
    settings = OwnerActorSettings.model_validate({"environment": environment, "owner_actor": actor})
    assert settings.actor() == expected


def test_invalid_fields_names_the_settings_never_their_values() -> None:
    with pytest.raises(ValidationError) as raised:
        OwnerActorSettings.model_validate({"environment": "demo", "owner_actor": MARKER.upper()})

    assert audit.invalid_fields(raised.value) == {"environment", "owner_actor"}


# ── The migrations mirror the types (0015 is the source of the CHECKs; 0016 widens COMMANDS) ─


def migration(path: Path = MIGRATION, name: str = "migration_0015") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migration_0016() -> ModuleType:
    return migration(MIGRATION.with_name("0016_business_switches.py"), "migration_0016")


@pytest.mark.parametrize(
    ("constant", "kind"),
    [
        ("OUTCOMES", audit.AuditOutcome),
        ("COUNT_KEYS", audit.CountKey),
    ],
)
def test_the_migrations_lists_are_the_modules_types_in_order(constant: str, kind: object) -> None:
    assert getattr(migration(), constant) == get_args(kind)


def test_0016s_commands_are_the_modules_and_0015s_come_first() -> None:
    """M10 PR 10: 0016 replaces the command CHECK with 0015's list and the four switch commands
    appended; its downgrade restores 0015's list exactly. Ledger N10: 0020 appends the two hold
    commands after 0016's (tests/test_migration_0020.py compares the whole list)."""
    commands = get_args(audit.AuditCommand)
    later = migration_0016()
    assert commands[: len(later.COMMANDS)] == later.COMMANDS
    assert commands[len(later.COMMANDS) :] == ("m11-hold-open", "m11-hold-close")
    assert later.COMMANDS_0015 == migration().COMMANDS == commands[: len(migration().COMMANDS)]
    assert later.SWITCH_COMMANDS == (
        "paid-calls-enable",
        "paid-calls-disable",
        "tool-writes-enable",
        "tool-writes-disable",
    )


def test_the_migrations_actor_pattern_and_cap_are_the_modules() -> None:
    module = migration()
    assert (module.ACTOR, module.COUNT_MAX) == (audit.ACTOR_PATTERN, audit.COUNT_MAX)
    assert (module.revision, module.down_revision) == ("0015", "0014")


def test_the_migration_grants_nothing_and_fences_every_change() -> None:
    upgrade = migration().UPGRADE
    assert not [s for s in upgrade if "GRANT" in s.replace("REVOKE ALL", "")]
    assert "ALTER TABLE owner_audit FORCE ROW LEVEL SECURITY" in upgrade
    assert "REVOKE ALL ON owner_audit FROM PUBLIC" in upgrade
    [trigger] = [s for s in upgrade if s.startswith("CREATE TRIGGER")]
    assert "BEFORE UPDATE OR DELETE OR TRUNCATE ON owner_audit FOR EACH STATEMENT" in trigger
    # ALWAYS: it fires under session_replication_role = replica too (test_audit_db.py).
    assert upgrade[upgrade.index(trigger) + 1] == (
        "ALTER TABLE owner_audit ENABLE ALWAYS TRIGGER owner_audit_append_only"
    )
