"""`python -m vectapilot_api.owner paid-calls|tool-writes enable|disable` without a database (M10
PR 10; D17 (a)). The CLI's switch seam is a recorder here and the body runs on a scripted
connection; `test_switches_db.py` runs both against Postgres (migration 0016, RLS, the audit row).
"""

import asyncio
import io
from collections.abc import Mapping
from types import ModuleType
from typing import Any, Final, get_args

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.owner.fakes import FakeTransactions
from tests.owner.test_audit import migration_0016
from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch
from vectapilot_api.guards.switches import (
    READ_PAID_CALLS,
    READ_TOOL_WRITES,
    SwitchName,
    SwitchValue,
)
from vectapilot_api.owner import cli as owner_cli
from vectapilot_api.owner.audit import AuditCommand, AuditUnwritten, audited
from vectapilot_api.owner.cli import SWITCH_TAKES_EFFECT, OwnerCliSettings, main
from vectapilot_api.owner.switches import (
    COMMANDS,
    SET_SWITCH,
    SwitchRefused,
    SwitchSet,
    set_switch,
)
from vectapilot_api.tools.spec import WRITE_TIMEOUT_S

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
BUSINESS: Final = "paws-and-co"
MARKER: Final = "zqxmarker"


class Recorder:
    def __init__(self, outcome: SwitchSet = SwitchSet.CHANGED, error: BaseException | None = None):
        self.calls: list[tuple[str, str, str, str, str, str]] = []
        self.outcome = outcome
        self.error = error

    def __call__(
        self,
        url: str,
        business: str,
        environment: str,
        actor: str,
        name: SwitchName,
        value: SwitchValue,
    ) -> SwitchSet:
        self.calls.append((url, business, environment, actor, name, value))
        if self.error is not None:
            raise self.error
        return self.outcome


def run(
    *argv: str,
    environment: str = "local",
    url: str | None = OWNER,
    recorder: Recorder | None = None,
    **fields: Any,
) -> tuple[int, str, str, Recorder]:
    recording = recorder or Recorder()
    values: dict[str, Any] = {"environment": environment, **fields}
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: OwnerCliSettings.model_validate(values),
        url=lambda: url,
        switch=recording,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recording


# ── The CLI ──────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("group", "action", "name", "value"),
    [
        ("paid-calls", "disable", "paid_calls", "disabled"),
        ("paid-calls", "enable", "paid_calls", "enabled"),
        ("tool-writes", "disable", "tool_writes", "disabled"),
        ("tool-writes", "enable", "tool_writes", "enabled"),
    ],
)
@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
def test_each_switch_is_set_on_every_environment(
    environment: str, group: str, action: str, name: str, value: str
) -> None:
    code, out, err, recorder = run(
        group, action, "--business", BUSINESS, environment=environment, owner_actor="shesha"
    )

    assert (code, err) == (0, "")
    assert recorder.calls == [(OWNER, BUSINESS, environment, "shesha", name, value)]
    assert out == (
        f"{group} {action}: {BUSINESS}: {name} is now {value} (owner_audit row written)\n"
        f"{TAKES_EFFECT[name]}\n"
    )


def test_a_second_run_says_nothing_changed() -> None:
    code, out, _, _ = run(
        "paid-calls", "disable", "--business", BUSINESS, recorder=Recorder(SwitchSet.UNCHANGED)
    )
    assert code == 0
    assert out == (
        f"paid-calls disable: {BUSINESS}: paid_calls was already disabled, nothing changed"
        " (owner_audit row written)\n"
        f"{TAKES_EFFECT['paid_calls']}\n"
    )


TAKES_EFFECT: Final = {
    "paid_calls": (
        "Each API process acts on it within paid_calls_cache_seconds"
        " (VECTAPILOT_PAID_CALLS_CACHE_SECONDS) of its last read."
    ),
    "tool_writes": "A confirm already past its read may still commit within 5 s.",
}
"""zara's N4: the sentence after each success line, written out (never read from the CLI)."""


def test_the_tool_writes_sentence_names_the_confirm_transactions_budget() -> None:
    assert WRITE_TIMEOUT_S == 5.0  # the "5 s" above; change both together
    assert SWITCH_TAKES_EFFECT == TAKES_EFFECT


def test_an_unregistered_business_is_refused_with_its_row() -> None:
    code, out, err, _ = run(
        "tool-writes", "disable", "--business", BUSINESS, recorder=Recorder(SwitchSet.UNREGISTERED)
    )
    assert (code, out) == (1, "")
    assert err == (
        f"tool-writes disable refused: {BUSINESS} is not registered (run `business register`"
        " first; owner_audit row written)\n"
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_requires_the_actor(environment: str) -> None:
    code, _, err, recorder = run(
        "paid-calls", "disable", "--business", BUSINESS, environment=environment
    )
    assert (code, recorder.calls) == (1, [])
    assert err.startswith("paid-calls disable refused: set VECTAPILOT_OWNER_ACTOR")


def test_an_invalid_business_id_and_a_missing_url_are_refused_before_any_connection() -> None:
    code, _, err, recorder = run("paid-calls", "disable", "--business", "Not A Business")
    assert (code, recorder.calls) == (1, [])
    assert err == "paid-calls disable refused: --business is not a valid business id\n"
    code, _, err, recorder = run("paid-calls", "disable", "--business", BUSINESS, url=None)
    assert (code, recorder.calls) == (1, [])
    assert err == (
        "paid-calls disable refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not"
        " set\n"
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DeploymentMismatch(DEPLOYMENT_MISMATCH), f"refused: {DEPLOYMENT_MISMATCH}"),
        (
            SwitchRefused("the switch is set inside its own business's transaction"),
            "refused: the switch is set inside its own business's transaction",
        ),
        (
            AuditUnwritten("OSError, and the failed row could not be written to owner_audit"),
            "failed, nothing changed: OSError, and the failed row could not be written to"
            " owner_audit",
        ),
        (
            OperationalError("UPDATE", {}, OSError(MARKER)),
            "failed, nothing changed: OperationalError",
        ),
        (OSError(MARKER), "failed, nothing changed: OSError"),
    ],
    ids=["mismatch", "refused", "audit unwritten", "database error", "os error"],
)
def test_failures_print_fixed_text_and_types_only(error: BaseException, expected: str) -> None:
    code, out, err, _ = run(
        "tool-writes", "enable", "--business", BUSINESS, recorder=Recorder(error=error)
    )
    assert (code, out) == (1, "")
    assert err == f"tool-writes enable {expected}\n"
    assert MARKER not in err


def test_the_cli_and_the_body_name_the_same_switches_and_commands() -> None:
    assert set(owner_cli.SWITCH_GROUPS.values()) == set(get_args(SwitchName))
    assert set(owner_cli.SWITCH_ACTIONS.values()) == set(get_args(SwitchValue))
    later: ModuleType = migration_0016()
    assert tuple(COMMANDS.values()) == later.SWITCH_COMMANDS
    assert set(COMMANDS.values()) <= set(get_args(AuditCommand))
    assert get_args(SwitchName) == later.SWITCHES and get_args(SwitchValue) == later.VALUES


# ── The body (`owner.switches.set_switch`) on a scripted connection ──────────────────────────


class Scripted:
    """A connection: the business setting, then the registry, then the upsert's returned row."""

    def __init__(self, setting: str | None, registered: str | None, returned: bool) -> None:
        self.answers = [setting, registered]
        self.returned = returned
        self.sent: list[tuple[str, Mapping[str, object]]] = []

    async def scalar(self, statement: object, params: Mapping[str, object] | None = None) -> Any:
        self.sent.append((str(statement), dict(params or {})))
        return self.answers.pop(0)

    async def execute(self, statement: object, params: Mapping[str, object]) -> Any:
        self.sent.append((str(statement), dict(params)))
        returned = self.returned

        class Result:
            def one_or_none(self) -> object:
                return (BUSINESS,) if returned else None

        return Result()


def body(connection: Scripted, name: SwitchName, value: SwitchValue) -> SwitchSet:
    return asyncio.run(set_switch(connection, BUSINESS, name, value))  # type: ignore[arg-type]


def test_a_change_is_one_upsert_of_the_one_switch_for_the_business() -> None:
    connection = Scripted(BUSINESS, BUSINESS, returned=True)

    assert body(connection, "tool_writes", "disabled") is SwitchSet.CHANGED

    sql, params = connection.sent[-1]
    assert params == {"business_id": BUSINESS, "value": "disabled"}
    assert sql.startswith("INSERT INTO business_switches (business_id, tool_writes)")
    assert "ON CONFLICT (business_id) DO UPDATE SET tool_writes = EXCLUDED.tool_writes" in sql
    assert "paid_calls" not in sql  # the other switch is never touched


def test_the_same_value_again_changes_nothing() -> None:
    assert body(Scripted(BUSINESS, BUSINESS, returned=False), "paid_calls", "enabled") is (
        SwitchSet.UNCHANGED
    )


def test_an_unregistered_business_writes_nothing() -> None:
    connection = Scripted(BUSINESS, None, returned=True)
    assert body(connection, "paid_calls", "disabled") is SwitchSet.UNREGISTERED
    assert not any("INSERT" in sql for sql, _ in connection.sent)


@pytest.mark.parametrize("setting", [None, "", "sunrise-clinic"])
def test_another_businesss_transaction_is_refused_before_anything_else(setting: str | None) -> None:
    connection = Scripted(setting, BUSINESS, returned=True)
    with pytest.raises(SwitchRefused):
        body(connection, "paid_calls", "disabled")
    assert len(connection.sent) == 1


def test_an_unknown_switch_name_is_refused() -> None:
    with pytest.raises(ValueError):
        body(Scripted(BUSINESS, BUSINESS, True), "everything", "disabled")  # type: ignore[arg-type]


def test_the_reads_and_writes_name_only_migration_0016s_columns() -> None:
    assert set(SET_SWITCH) == set(get_args(SwitchName))
    assert "paid_calls FROM business_switches" in str(READ_PAID_CALLS)
    assert "tool_writes FROM business_switches" in str(READ_TOOL_WRITES)


def test_a_refused_body_is_audited_as_refused_and_rolled_back() -> None:
    """The CLI's audited body on fake transactions: the refused row in its own transaction."""
    transactions = FakeTransactions()

    async def refuse(connection: AsyncConnection) -> Any:
        raise SwitchRefused("the switch is set inside its own business's transaction")

    with pytest.raises(SwitchRefused):
        asyncio.run(
            audited(
                transactions,
                business_id=BUSINESS,
                command="paid-calls-disable",
                actor="local",
                body=refuse,
                refusals=(SwitchRefused,),
            )
        )
    [row] = transactions.audits()
    assert (row["command"], row["outcome"]) == ("paid-calls-disable", "refused")
