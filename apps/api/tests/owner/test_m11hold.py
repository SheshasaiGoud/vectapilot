"""`python -m vectapilot_api.owner m11-hold open|close|status` without a database (ledger N10,
Q-N10-4 (a); `owner.m11hold`, migration 0020).

The owner's transaction is replaced by recorders; `test_m11hold_db.py` runs the real ones. Here:
the statements' shape, the business and registry checks before any write, HEAD's retention file
read for `close` and `status`, the refusals before any connection (a `close` while HEAD's file
says open included), the report lines and the exit codes.
"""

import io
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final, cast, get_args

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch
from vectapilot_api.owner import cli
from vectapilot_api.owner.audit import AuditCommand, AuditUnwritten
from vectapilot_api.owner.cli import OwnerCliSettings, main
from vectapilot_api.owner.m11hold import (
    CLOSE_HOLD,
    COMMANDS,
    OPEN_HOLD,
    WRONG_TRANSACTION,
    FileAtHead,
    close_refusal,
    file_at_head,
    head_file_path,
    read_status,
    set_hold,
)
from vectapilot_api.owner.switches import REGISTERED, SwitchRefused, SwitchSet
from vectapilot_api.retention.hold import CLOSED, OPEN, READ_HOLD, DatabaseHold, HoldState

pytestmark = pytest.mark.anyio

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
BUSINESS: Final = "paws-and-co"
NOW: Final = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def retention_bytes(business_id: str = BUSINESS, **changes: Any) -> bytes:
    data = {
        "business_id": business_id,
        "span_retention_days": 14,
        "call_retention_days": 90,
        "m11_window_open": False,
    } | changes
    return json.dumps(data).encode("utf-8")


# ── The statements and the module's checks ──────────────────────────────────────────────────


def test_the_commands_are_audit_commands_and_the_states_are_0020s() -> None:
    assert set(COMMANDS.values()) == {"m11-hold-open", "m11-hold-close"}
    assert set(COMMANDS.values()) <= set(get_args(AuditCommand))
    assert get_args(HoldState) == (OPEN, CLOSED) == ("open", "closed")


def test_open_keeps_the_first_since_and_close_touches_only_an_open_hold() -> None:
    opened, closed = OPEN_HOLD.text, CLOSE_HOLD.text

    assert opened.startswith(
        "INSERT INTO business_switches (business_id, m11_hold, m11_hold_since)"
    )
    # A repeat open changes nothing, so the hold's age is never reset by it.
    assert opened.endswith("WHERE business_switches.m11_hold <> 'open' RETURNING business_id")
    assert closed.startswith(
        "UPDATE business_switches SET m11_hold = 'closed', m11_hold_since = NULL"
    )
    assert "WHERE business_id = :business_id AND m11_hold = 'open'" in closed
    for sql in (opened, closed):
        assert "paid_calls" not in sql and "tool_writes" not in sql  # never another switch


class Scripted:
    """Answers the business setting, the registry and one hold statement."""

    def __init__(self, business: str | None, registered: bool = True, row: object = None) -> None:
        self.business = business
        self.registered = registered
        self.row = row
        self.sent: list[str] = []

    async def scalar(self, statement: object, params: Mapping[str, Any] | None = None) -> object:
        if statement is REGISTERED:
            self.sent.append("registry")
            return BUSINESS if self.registered else None
        self.sent.append("current_business")
        return self.business

    async def execute(self, statement: object, params: Mapping[str, Any] | None = None) -> Any:
        name = {id(OPEN_HOLD): "open", id(CLOSE_HOLD): "close", id(READ_HOLD): "read"}[
            id(statement)
        ]
        self.sent.append(name)
        assert params == {"business_id": BUSINESS}
        return SimpleNamespace(one_or_none=lambda: self.row)


def connection(scripted: Scripted) -> AsyncConnection:
    return cast(AsyncConnection, scripted)


@pytest.mark.parametrize("action", ["open", "close"])
async def test_a_hold_is_set_in_its_own_registered_business_only(action: str) -> None:
    changed = Scripted(BUSINESS, row=SimpleNamespace(business_id=BUSINESS))
    unchanged = Scripted(BUSINESS, row=None)
    unregistered = Scripted(BUSINESS, registered=False)
    other = Scripted("sunrise-clinic")

    assert await set_hold(connection(changed), BUSINESS, action) is SwitchSet.CHANGED  # type: ignore[arg-type]
    assert await set_hold(connection(unchanged), BUSINESS, action) is SwitchSet.UNCHANGED  # type: ignore[arg-type]
    assert (
        await set_hold(connection(unregistered), BUSINESS, action)  # type: ignore[arg-type]
        is SwitchSet.UNREGISTERED
    )
    with pytest.raises(SwitchRefused) as refused:
        await set_hold(connection(other), BUSINESS, action)  # type: ignore[arg-type]

    assert changed.sent == ["current_business", "registry", action]
    assert unregistered.sent == ["current_business", "registry"]  # nothing written
    assert other.sent == ["current_business"]  # refused before anything else
    assert str(refused.value) == WRONG_TRANSACTION


async def test_an_unknown_action_is_refused_before_the_database() -> None:
    scripted = Scripted(BUSINESS)
    with pytest.raises(ValueError, match="an unknown hold action"):
        await set_hold(connection(scripted), BUSINESS, "reset")  # type: ignore[arg-type]
    assert scripted.sent == []


async def test_status_reads_the_hold_and_none_for_an_unregistered_business() -> None:
    row = SimpleNamespace(m11_hold="open", m11_hold_since=NOW - timedelta(days=4), checked_at=NOW)
    found = await read_status(connection(Scripted(BUSINESS, row=row)), BUSINESS)
    absent = await read_status(connection(Scripted(BUSINESS, row=None)), BUSINESS)
    unregistered = await read_status(connection(Scripted(BUSINESS, registered=False)), BUSINESS)

    assert found is not None and found.open and found.days() == 4
    assert absent == DatabaseHold(CLOSED)  # no row: not held
    assert unregistered is None


# ── HEAD's retention file ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (retention_bytes(), FileAtHead(False)),
        (retention_bytes(m11_window_open=True), FileAtHead(True)),
        (None, FileAtHead(None, "no committed data/retention/businesses/paws-and-co.json at HEAD")),
    ],
    ids=["shut", "open", "missing"],
)
def test_heads_file_is_read_as_the_purge_reads_it(data: bytes | None, expected: FileAtHead) -> None:
    found = file_at_head(BUSINESS, data)
    assert found.window_open == expected.window_open
    if expected.problem is None:
        assert found.problem is None
    else:
        assert found.problem is not None and found.problem.startswith(expected.problem)


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe",
        b"{not json",
        retention_bytes(m11_window_open="yes"),
        retention_bytes("sunrise-clinic"),
        b" " * 5000,
        retention_bytes().replace(
            b'"m11_window_open": false', b'"m11_window_open": false, "m11_window_open": true'
        ),
    ],
    ids=["not-utf8", "not-json", "not-a-bool", "other-business", "too-large", "key-twice"],
)
def test_an_unusable_file_at_head_says_nothing_and_close_fails_closed(data: bytes) -> None:
    found = file_at_head(BUSINESS, data)

    assert found.window_open is None and found.problem
    refusal = close_refusal(BUSINESS, data)
    assert refusal is not None and refusal.endswith(
        "close checks that HEAD's retention file says the window is shut"
    )
    assert "sunrise-clinic" not in refusal.replace("names a different business_id", "")


def test_close_is_refused_only_while_heads_file_says_open() -> None:
    assert close_refusal(BUSINESS, retention_bytes()) is None
    assert close_refusal(BUSINESS, retention_bytes(m11_window_open=True)) == (
        "data/retention/businesses/paws-and-co.json at HEAD still says m11_window_open: true;"
        " close the file first (a merged PR), then the database hold"
    )
    assert str(head_file_path(BUSINESS)) == "data/retention/businesses/paws-and-co.json"


# ── The CLI ─────────────────────────────────────────────────────────────────────────────────


class HoldRecorder:
    def __init__(
        self, outcome: SwitchSet = SwitchSet.CHANGED, error: BaseException | None = None
    ) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []
        self.outcome = outcome
        self.error = error

    def __call__(
        self, url: str, business: str, environment: str, actor: str, action: str
    ) -> SwitchSet:
        self.calls.append((url, business, environment, actor, action))
        if self.error is not None:
            raise self.error
        return self.outcome


class StatusRecorder:
    def __init__(self, hold: DatabaseHold | None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.hold = hold
        self.error = error

    def __call__(self, url: str, business: str, environment: str) -> DatabaseHold | None:
        self.calls.append((url, business, environment))
        if self.error is not None:
            raise self.error
        return self.hold


def run(
    *argv: str,
    environment: str = "local",
    url: str | None = OWNER,
    hold: HoldRecorder | None = None,
    status: StatusRecorder | None = None,
    head: bytes | None = None,
    **fields: Any,
) -> tuple[int, str, str, HoldRecorder, StatusRecorder]:
    holding = hold or HoldRecorder()
    reading = status or StatusRecorder(DatabaseHold(CLOSED))
    values: dict[str, Any] = {"environment": environment, **fields}
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: OwnerCliSettings.model_validate(values),
        url=lambda: url,
        hold=holding,
        status=reading,
        head_file=lambda business: head if head is not None else retention_bytes(business),
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), holding, reading


def hold_argv(action: str) -> tuple[str, ...]:
    return ("m11-hold", action, "--business", BUSINESS)


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
@pytest.mark.parametrize("action", ["open", "close"])
def test_open_and_close_run_on_every_environment_audited(environment: str, action: str) -> None:
    code, out, err, hold, _ = run(*hold_argv(action), environment=environment, owner_actor="shesha")

    state = "open" if action == "open" else "closed"
    assert (code, err) == (0, "")
    assert hold.calls == [(OWNER, BUSINESS, environment, "shesha", action)]
    assert out.splitlines() == [
        f"m11-hold {action}: {BUSINESS}: the M11 hold is now {state} (owner_audit row written)",
        cli.HOLD_TAKES_EFFECT[action],  # type: ignore[index]
    ]


@pytest.mark.parametrize("action", ["open", "close"])
def test_a_repeat_says_unchanged(action: str) -> None:
    code, out, _, _, _ = run(*hold_argv(action), hold=HoldRecorder(SwitchSet.UNCHANGED))

    state = "open" if action == "open" else "closed"
    assert code == 0
    assert out.splitlines()[0] == (
        f"m11-hold {action}: {BUSINESS}: the M11 hold was already {state}, nothing changed"
        " (owner_audit row written)"
    )


@pytest.mark.parametrize("action", ["open", "close"])
def test_an_unregistered_business_is_a_refused_row_and_exit_1(action: str) -> None:
    code, out, err, _, _ = run(*hold_argv(action), hold=HoldRecorder(SwitchSet.UNREGISTERED))

    assert (code, out) == (1, "")
    assert err == (
        f"m11-hold {action} refused: {BUSINESS} is not registered (run `business register`"
        " first; owner_audit row written)\n"
    )


def test_close_is_refused_before_any_connection_while_heads_file_says_open() -> None:
    code, out, err, hold, _ = run(*hold_argv("close"), head=retention_bytes(m11_window_open=True))

    assert (code, out, hold.calls) == (1, "", [])
    assert err == (
        "m11-hold close refused: data/retention/businesses/paws-and-co.json at HEAD still says"
        " m11_window_open: true; close the file first (a merged PR), then the database hold\n"
    )


def test_open_never_reads_heads_file_as_a_gate() -> None:
    code, _, _, hold, _ = run(*hold_argv("open"), head=retention_bytes(m11_window_open=True))
    assert code == 0 and len(hold.calls) == 1


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"environment": "staging"}, "set VECTAPILOT_OWNER_ACTOR on a deployed environment"),
        ({"url": None}, "VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set"),
    ],
    ids=["no-actor", "no-url"],
)
@pytest.mark.parametrize("action", ["open", "close"])
def test_open_and_close_refusals_come_before_any_connection(
    action: str, changes: dict[str, Any], expected: str
) -> None:
    code, _, err, hold, _ = run(*hold_argv(action), **changes)

    assert code == 1 and hold.calls == []
    assert err.startswith(f"m11-hold {action} refused: ") and expected in err


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DeploymentMismatch(DEPLOYMENT_MISMATCH), "refused: "),
        (SwitchRefused(WRONG_TRANSACTION), f"refused: {WRONG_TRANSACTION}"),
        (AuditUnwritten("the ok row could not be written"), "failed, nothing changed: the ok"),
        (
            OperationalError("UPDATE ...", {}, Exception("zqx row value")),
            "failed, nothing changed: OperationalError",
        ),
    ],
    ids=["mismatch", "wrong-transaction", "audit", "database"],
)
def test_a_failed_or_refused_hold_names_no_value(error: BaseException, expected: str) -> None:
    code, out, err, _, _ = run(*hold_argv("open"), hold=HoldRecorder(error=error))

    assert (code, out) == (1, "")
    assert expected in err and "zqx" not in err


def test_status_needs_no_actor_writes_nothing_and_shows_both_sources() -> None:
    hold = DatabaseHold(OPEN, since=NOW - timedelta(days=3), checked_at=NOW)
    code, out, err, holding, status = run(
        "m11-hold",
        "status",
        "--business",
        BUSINESS,
        environment="staging",
        status=StatusRecorder(hold),
        head=retention_bytes(m11_window_open=True),
    )

    assert (code, err, holding.calls) == (0, "", [])  # no actor needed, no audited command
    assert status.calls == [(OWNER, BUSINESS, "staging")]
    assert out.splitlines() == [
        f"m11-hold status: {BUSINESS}: database hold open since 2026-12-19 (3 days)",
        f"m11-hold status: {BUSINESS}: retention file at HEAD: m11_window_open true",
    ]


def test_status_flags_a_file_only_hold_and_an_old_one() -> None:
    _, file_only, _, _, _ = run(
        "m11-hold", "status", "--business", BUSINESS, head=retention_bytes(m11_window_open=True)
    )
    old = DatabaseHold(OPEN, since=NOW - timedelta(days=31), checked_at=NOW)
    _, aged, _, _, _ = run("m11-hold", "status", "--business", BUSINESS, status=StatusRecorder(old))

    assert file_only.splitlines() == [
        f"m11-hold status: {BUSINESS}: database hold closed",
        f"m11-hold status: {BUSINESS}: retention file at HEAD: m11_window_open true",
        f"m11-hold status: {BUSINESS}: held by the retention file only: not rollback-safe; run"
        f" owner m11-hold open --business {BUSINESS}",
    ]
    assert aged.splitlines()[0] == (
        f"m11-hold status: {BUSINESS}: database hold open since 2026-11-21 (31 days); open longer"
        " than 30 days: review it (runbook 8.3)"
    )
    assert aged.splitlines()[1].endswith("m11_window_open false")


@pytest.mark.parametrize(
    ("status", "url", "expected"),
    [
        (StatusRecorder(None), OWNER, f"refused: {BUSINESS} is not registered"),
        (StatusRecorder(DatabaseHold(CLOSED)), None, "VECTAPILOT_MIGRATION_DATABASE_URL"),
        (StatusRecorder(None, DeploymentMismatch(DEPLOYMENT_MISMATCH)), OWNER, "refused: "),
        (
            StatusRecorder(None, OperationalError("SELECT", {}, Exception("zqx"))),
            OWNER,
            "failed: OperationalError",
        ),
    ],
    ids=["unregistered", "no-url", "mismatch", "database"],
)
def test_status_refusals_and_failures_exit_1(
    status: StatusRecorder, url: str | None, expected: str
) -> None:
    code, out, err, _, _ = run("m11-hold", "status", "--business", BUSINESS, status=status, url=url)

    assert (code, out) == (1, "")
    assert err.startswith("m11-hold status ") and expected in err and "zqx" not in err


def test_status_says_when_heads_file_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["m11-hold", "status", "--business", BUSINESS],
        settings=lambda: OwnerCliSettings.model_validate({"environment": "local"}),
        url=lambda: OWNER,
        status=StatusRecorder(DatabaseHold(CLOSED)),
        head_file=lambda _: None,
        out=out,
        err=err,
    )

    assert code == 0
    assert (
        out.getvalue()
        .splitlines()[1]
        .startswith(
            f"m11-hold status: {BUSINESS}: retention file at HEAD: unreadable (no committed"
        )
    )


def test_an_invalid_business_or_action_is_refused_before_anything(capsys: Any) -> None:
    code, _, err, hold, status = run("m11-hold", "open", "--business", "Not A Business")
    assert (code, hold.calls, status.calls) == (1, [], [])
    assert "--business is not a valid business id" in err
    with pytest.raises(SystemExit) as exited:
        main(["m11-hold", "reset", "--business", BUSINESS])
    assert exited.value.code == 2


def test_heads_retention_file_is_read_from_the_repository() -> None:
    # The real reader, against this checkout's HEAD: the committed sample says the window is shut.
    data = cli.head_retention_file(BUSINESS)
    assert file_at_head(BUSINESS, data) == FileAtHead(False)
    assert cli.head_retention_file("no-such-business") is None
