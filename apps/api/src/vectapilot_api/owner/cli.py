"""`uv run python -m vectapilot_api.owner business register --business <id> [--corpus-dir DIR]`
(M10 PR 8; ADR 0021 D11 (a)).

Registers one configured business in the registry, as the owner
(`VECTAPILOT_MIGRATION_DATABASE_URL`), insert only and idempotent (`owner.business`), with one
`owner_audit` row (`owner.audit`): `{"registered": 1}` when it was registered now, `{"registered":
0}` when it already was. Under D11 (a) it runs from shesha's machine against a deployed database,
with `VECTAPILOT_ENVIRONMENT=<target>` set explicitly, the owner URL typed as the API key is today
(`read -s`, in a terminal without an agent) and `ssl=verify-full` in it (`db.require_tls`).

**Configured businesses only** (rule 9): the business's folder in the corpus folder (`--corpus-dir`,
else `VECTAPILOT_CORPUS_DIR`, else the nearest `data/sample` at or above the current folder) must
hold a valid manifest naming it, which says `"synthetic": true` (R11).

**Refused** (exit 1): before any connection, an environment outside `OWNER_COMMAND_ENVIRONMENTS`
or none (no default: this command holds the owner's credential), a business id that is not valid,
no `VECTAPILOT_OWNER_ACTOR` on a deployed environment, no manifest for the business, no owner URL;
then a URL without its environment's transport or a database marked for another environment
(nothing written, nothing audited). A database error prints its type and SQLSTATE only, never its
text, after a failed row was written (or the command says it could not be). Exit codes: 0
registered or already registered · 1 refused or failed · 2 invalid arguments.

**`paid-calls|tool-writes enable|disable --business <id>`** (M10 PR 10; D17 (a);
`owner.switches`): set one registered business's switch, as the owner, with one `owner_audit`
row naming the command (`paid-calls-disable`, ...) and `{}`. The same refusals before any
connection as `business register` but the manifest (the registry decides: an unregistered
business is a refused row, nothing written). Exit codes: 0 set or already set · 1 refused or
failed · 2 invalid arguments. `tool_writes` acts on the next confirm; `paid_calls` within the
API's `paid_calls_cache_seconds`.

**`m11-hold open|close|status --business <id>`** (ledger N10, Q-N10-4 (a); `owner.m11hold`,
migration 0020): one business's database M11 hold, on every environment, as the owner. `open` and
`close` write one `owner_audit` row each (`m11-hold-open`, `m11-hold-close`) and need the actor as
the switches do; `status` is read-only, writes no row and needs no actor. **`close` is refused
before any connection** while HEAD's `data/retention/businesses/<id>.json` says
`m11_window_open: true`, or cannot be read (file first, database second). Exit codes: 0 set,
already set or read · 1 refused or failed (an unregistered business included) · 2 invalid
arguments.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final, TextIO

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.config import OWNER_COMMAND_ENVIRONMENTS, Environment, MigrationSettings
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    business_transaction,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.switches import SwitchName, SwitchValue
from vectapilot_api.llm_cli import GitError, read_git, read_head_file
from vectapilot_api.owner.audit import (
    ACTOR_INVALID,
    ACTOR_REQUIRED,
    AuditUnwritten,
    Done,
    OwnerActorSettings,
    Refused,
    audited,
    error_name,
    invalid_fields,
    transactions,
)
from vectapilot_api.owner.business import RegisterRefused, register_business
from vectapilot_api.owner.corpus import find_corpus_dir, read_manifest
from vectapilot_api.owner.m11hold import COMMANDS as HOLD_COMMANDS
from vectapilot_api.owner.m11hold import (
    HoldAction,
    close_refusal,
    file_at_head,
    head_file_path,
    read_status,
    set_hold,
)
from vectapilot_api.owner.switches import COMMANDS, SwitchRefused, SwitchSet, set_switch
from vectapilot_api.retention.hold import REVIEW_AFTER_DAYS, DatabaseHold, day_count

ENVIRONMENT_REFUSED: Final = "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production"


class OwnerCliSettings(OwnerActorSettings):
    """The environment (required), the actor and the corpus folder."""

    corpus_dir: Path | None = None


def owner_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


async def register_with_owner(
    url: str, business_id: BusinessId, environment: Environment, *, actor: str
) -> bool:
    """`register_business` in one owner transaction of its business, audited, on an engine that
    checks the URL's transport and the database's marker first."""
    engine = create_command_engine(url, environment=environment)

    async def body(connection: AsyncConnection) -> Done[bool]:
        registered = await register_business(connection, business_id)
        return Done(registered, {"registered": int(registered)})

    try:
        return await audited(
            transactions(engine),
            business_id=business_id,
            command="business-register",
            actor=actor,
            body=body,
            refusals=(RegisterRefused,),  # its own guard: audited as refused
        )
    finally:
        await engine.dispose()


Register = Callable[[str, BusinessId, Environment, str], bool]
"""(the owner's URL, the business, the environment, the actor) -> registered now."""


def run_register(url: str, business_id: BusinessId, environment: Environment, actor: str) -> bool:
    return asyncio.run(register_with_owner(url, business_id, environment, actor=actor))


SWITCH_GROUPS: Final[dict[str, SwitchName]] = {
    "paid-calls": "paid_calls",
    "tool-writes": "tool_writes",
}
"""The CLI's group for each switch (`switches.SwitchName`)."""
SWITCH_ACTIONS: Final[dict[str, SwitchValue]] = {"enable": "enabled", "disable": "disabled"}
SWITCH_TAKES_EFFECT: Final[dict[SwitchName, str]] = {
    "paid_calls": (
        "Each API process acts on it within paid_calls_cache_seconds"
        " (VECTAPILOT_PAID_CALLS_CACHE_SECONDS) of its last read."
    ),
    "tool_writes": "A confirm already past its read may still commit within 5 s.",
}
"""One fixed sentence per switch, after a success line (zara's PR 10 review, N4): when the change
acts. The 5 s is `tools.spec.WRITE_TIMEOUT_S`, the confirm transaction's budget (written out, not
imported: this CLI loads no tool code; a test pins the two together)."""


async def switch_with_owner(
    url: str,
    business_id: BusinessId,
    environment: Environment,
    *,
    actor: str,
    name: SwitchName,
    value: SwitchValue,
) -> SwitchSet:
    """`set_switch` in one owner transaction of its business, audited (an unregistered business
    is a refused row), on an engine that checks the URL's transport and the database's marker."""
    engine = create_command_engine(url, environment=environment)

    async def body(connection: AsyncConnection) -> Done[SwitchSet] | Refused[SwitchSet]:
        outcome = await set_switch(connection, business_id, name, value)
        if outcome is SwitchSet.UNREGISTERED:
            return Refused(outcome)
        return Done(outcome)

    try:
        return await audited(
            transactions(engine),
            business_id=business_id,
            command=COMMANDS[(name, value)],
            actor=actor,
            body=body,
            refusals=(SwitchRefused,),  # its own guard: audited as refused
        )
    finally:
        await engine.dispose()


Switch = Callable[[str, BusinessId, Environment, str, SwitchName, SwitchValue], SwitchSet]
"""(the owner's URL, the business, the environment, the actor, the switch, the value) -> what
happened."""


def run_switch(
    url: str,
    business_id: BusinessId,
    environment: Environment,
    actor: str,
    name: SwitchName,
    value: SwitchValue,
) -> SwitchSet:
    return asyncio.run(
        switch_with_owner(url, business_id, environment, actor=actor, name=name, value=value)
    )


HOLD_GROUP: Final = "m11-hold"
HOLD_ACTIONS: Final[tuple[HoldAction, ...]] = ("open", "close")
HOLD_TAKES_EFFECT: Final[dict[HoldAction, str]] = {
    "open": (
        "The scheduled purge holds this business from its next run, whatever image runs it"
        " (migration 0020); open the retention file's window in a PR too."
    ),
    "close": "The scheduled purge purges this business's expired rows from its next run.",
}
"""One fixed sentence after a success line: when the change acts."""


async def hold_with_owner(
    url: str, business_id: BusinessId, environment: Environment, *, actor: str, action: HoldAction
) -> SwitchSet:
    """`set_hold` in one owner transaction of its business, audited (an unregistered business is
    a refused row), on an engine that checks the URL's transport and the database's marker."""
    engine = create_command_engine(url, environment=environment)

    async def body(connection: AsyncConnection) -> Done[SwitchSet] | Refused[SwitchSet]:
        outcome = await set_hold(connection, business_id, action)
        if outcome is SwitchSet.UNREGISTERED:
            return Refused(outcome)
        return Done(outcome)

    try:
        return await audited(
            transactions(engine),
            business_id=business_id,
            command=HOLD_COMMANDS[action],
            actor=actor,
            body=body,
            refusals=(SwitchRefused,),  # its own guard: audited as refused
        )
    finally:
        await engine.dispose()


async def status_with_owner(
    url: str, business_id: BusinessId, environment: Environment
) -> DatabaseHold | None:
    """`read_status` in one owner snapshot of its business (read-only, never audited)."""
    engine = create_command_engine(url, environment=environment)
    try:
        async with business_transaction(engine, business_id, snapshot=True) as connection:
            return await read_status(connection, business_id)
    finally:
        await engine.dispose()


HoldRun = Callable[[str, BusinessId, Environment, str, HoldAction], SwitchSet]
"""(the owner's URL, the business, the environment, the actor, open or close) -> what happened."""
Status = Callable[[str, BusinessId, Environment], DatabaseHold | None]
"""(the owner's URL, the business, the environment) -> the hold, or None (not registered)."""


def run_hold(
    url: str, business_id: BusinessId, environment: Environment, actor: str, action: HoldAction
) -> SwitchSet:
    return asyncio.run(hold_with_owner(url, business_id, environment, actor=actor, action=action))


def run_status(url: str, business_id: BusinessId, environment: Environment) -> DatabaseHold | None:
    return asyncio.run(status_with_owner(url, business_id, environment))


def head_retention_file(business_id: str) -> bytes | None:
    """HEAD's retention file for `business_id`, byte for byte, or None (no repository, no git, or
    no such file at HEAD)."""
    try:
        root = read_git().root
    except (GitError, OSError):
        return None
    return read_head_file(root, PurePosixPath(head_file_path(business_id)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.owner",
        description="The owner's commands on a stack (M10; owner; every environment; audited).",
    )
    groups = parser.add_subparsers(dest="group", required=True)
    business = groups.add_parser("business", help="the business registry")
    actions = business.add_subparsers(dest="action", required=True)
    register = actions.add_parser(
        "register", help="register one configured business (insert only, idempotent)"
    )
    register.add_argument("--business", required=True, help="the business id")
    register.add_argument("--corpus-dir", type=Path, help="the corpus folder (manifests)")
    for group, name in SWITCH_GROUPS.items():
        switch = groups.add_parser(group, help=f"one business's {name} switch (migration 0016)")
        values = switch.add_subparsers(dest="action", required=True)
        for action in SWITCH_ACTIONS:
            chosen = values.add_parser(action, help=f"{action} {name} for one business")
            chosen.add_argument("--business", required=True, help="the business id")
    hold = groups.add_parser(HOLD_GROUP, help="one business's database M11 hold (migration 0020)")
    hold_actions = hold.add_subparsers(dest="action", required=True)
    for action, words in (
        ("open", "open one business's hold (audited)"),
        ("close", "close it, once HEAD's retention file says the window is shut (audited)"),
        ("status", "show the hold and HEAD's retention file (read-only, not audited)"),
    ):
        chosen = hold_actions.add_parser(action, help=words)
        chosen.add_argument("--business", required=True, help="the business id")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], OwnerCliSettings] = OwnerCliSettings,
    url: Callable[[], str | None] = owner_url,
    register: Register = run_register,
    switch: Switch = run_switch,
    hold: HoldRun = run_hold,
    status: Status = run_status,
    head_file: Callable[[str], bytes | None] = head_retention_file,
    cwd: Callable[[], Path] = Path.cwd,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)
    label = f"{arguments.group} {arguments.action}"

    def refuse(message: str) -> int:
        print(f"{label} refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError as error:
        fields = invalid_fields(error)
        if "environment" in fields:
            return refuse(ENVIRONMENT_REFUSED)
        if "owner_actor" in fields:
            return refuse(ACTOR_INVALID)
        return refuse("VECTAPILOT_CORPUS_DIR is not valid")
    environment = cli_settings.environment
    if environment not in OWNER_COMMAND_ENVIRONMENTS:  # pragma: no cover (Environment's values)
        return refuse(ENVIRONMENT_REFUSED)
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    if arguments.group == HOLD_GROUP and arguments.action == "status":
        return _status_main(
            business_id,
            environment,
            url=url,
            status=status,
            head_file=head_file,
            out=stdout,
            err=stderr,
        )
    actor = cli_settings.actor()
    if actor is None:
        return refuse(ACTOR_REQUIRED)
    if arguments.group == HOLD_GROUP:
        return _hold_main(
            arguments.action,
            business_id,
            environment,
            actor,
            url=url,
            hold=hold,
            head_file=head_file,
            out=stdout,
            err=stderr,
        )
    if arguments.group in SWITCH_GROUPS:
        return _switch_main(
            arguments,
            business_id,
            environment,
            actor,
            url=url,
            switch=switch,
            out=stdout,
            err=stderr,
        )
    corpus = arguments.corpus_dir or cli_settings.corpus_dir or find_corpus_dir(cwd())
    if corpus is None:
        return refuse("no --corpus-dir, no VECTAPILOT_CORPUS_DIR and no data/sample found")
    try:
        read_manifest(corpus, business_id)
    except CorpusError as error:
        return refuse(str(error))
    owner = url()
    if owner is None:
        return refuse("VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set")
    try:
        registered = register(owner, business_id, environment, actor)
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except AuditUnwritten as unwritten:
        print(f"business register failed, nothing changed: {unwritten}", file=stderr)
        return 1
    except RegisterRefused as refusal:
        return refuse(str(refusal))
    except (SQLAlchemyError, OSError) as error:  # audited as failed before it reached here
        print(f"business register failed, nothing changed: {error_name(error)}", file=stderr)
        return 1
    if registered:
        print(
            f"business register: {business_id}: registered (owner_audit row written)", file=stdout
        )
    else:
        print(
            f"business register: {business_id}: already registered, nothing changed"
            " (owner_audit row written)",
            file=stdout,
        )
    return 0


def _switch_main(
    arguments: argparse.Namespace,
    business_id: BusinessId,
    environment: Environment,
    actor: str,
    *,
    url: Callable[[], str | None],
    switch: Switch,
    out: TextIO,
    err: TextIO,
) -> int:
    """`paid-calls|tool-writes enable|disable` after the shared refusals (module docstring)."""
    label = f"{arguments.group} {arguments.action}"
    name = SWITCH_GROUPS[arguments.group]
    value = SWITCH_ACTIONS[arguments.action]
    owner = url()
    if owner is None:
        print(
            f"{label} refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set",
            file=err,
        )
        return 1
    try:
        outcome = switch(owner, business_id, environment, actor, name, value)
    except DeploymentMismatch as mismatch:
        print(f"{label} refused: {mismatch}", file=err)
        return 1
    except AuditUnwritten as unwritten:
        print(f"{label} failed, nothing changed: {unwritten}", file=err)
        return 1
    except SwitchRefused as refusal:
        print(f"{label} refused: {refusal}", file=err)
        return 1
    except (SQLAlchemyError, OSError) as error:  # audited as failed before it reached here
        print(f"{label} failed, nothing changed: {error_name(error)}", file=err)
        return 1
    if outcome is SwitchSet.UNREGISTERED:
        print(
            f"{label} refused: {business_id} is not registered (run `business register` first;"
            " owner_audit row written)",
            file=err,
        )
        return 1
    if outcome is SwitchSet.CHANGED:
        print(f"{label}: {business_id}: {name} is now {value} (owner_audit row written)", file=out)
    else:
        print(
            f"{label}: {business_id}: {name} was already {value}, nothing changed"
            " (owner_audit row written)",
            file=out,
        )
    print(SWITCH_TAKES_EFFECT[name], file=out)
    return 0


def _hold_main(
    action: HoldAction,
    business_id: BusinessId,
    environment: Environment,
    actor: str,
    *,
    url: Callable[[], str | None],
    hold: HoldRun,
    head_file: Callable[[str], bytes | None],
    out: TextIO,
    err: TextIO,
) -> int:
    """`m11-hold open|close` after the shared refusals (module docstring)."""
    label = f"{HOLD_GROUP} {action}"
    if action == "close" and (problem := close_refusal(business_id, head_file(business_id))):
        print(f"{label} refused: {problem}", file=err)
        return 1
    owner = url()
    if owner is None:
        print(
            f"{label} refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set",
            file=err,
        )
        return 1
    try:
        outcome = hold(owner, business_id, environment, actor, action)
    except (DeploymentMismatch, SwitchRefused) as refusal:
        print(f"{label} refused: {refusal}", file=err)
        return 1
    except AuditUnwritten as unwritten:
        print(f"{label} failed, nothing changed: {unwritten}", file=err)
        return 1
    except (SQLAlchemyError, OSError) as error:  # audited as failed before it reached here
        print(f"{label} failed, nothing changed: {error_name(error)}", file=err)
        return 1
    if outcome is SwitchSet.UNREGISTERED:
        print(
            f"{label} refused: {business_id} is not registered (run `business register` first;"
            " owner_audit row written)",
            file=err,
        )
        return 1
    state = "open" if action == "open" else "closed"
    if outcome is SwitchSet.CHANGED:
        print(
            f"{label}: {business_id}: the M11 hold is now {state} (owner_audit row written)",
            file=out,
        )
    else:
        print(
            f"{label}: {business_id}: the M11 hold was already {state}, nothing changed"
            " (owner_audit row written)",
            file=out,
        )
    print(HOLD_TAKES_EFFECT[action], file=out)
    return 0


def _status_main(
    business_id: BusinessId,
    environment: Environment,
    *,
    url: Callable[[], str | None],
    status: Status,
    head_file: Callable[[str], bytes | None],
    out: TextIO,
    err: TextIO,
) -> int:
    """`m11-hold status`: the database hold and HEAD's file, read-only, never audited."""
    label = f"{HOLD_GROUP} status"
    owner = url()
    if owner is None:
        print(
            f"{label} refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set",
            file=err,
        )
        return 1
    try:
        found = status(owner, business_id, environment)
    except (DeploymentMismatch, SwitchRefused) as refusal:
        print(f"{label} refused: {refusal}", file=err)
        return 1
    except (SQLAlchemyError, OSError) as error:
        print(f"{label} failed: {error_name(error)}", file=err)
        return 1
    if found is None:
        print(f"{label} refused: {business_id} is not registered", file=err)
        return 1
    if found.open:
        since = found.since.date().isoformat() if found.since is not None else "unknown"
        days = found.days()
        review = (
            f"; open longer than {REVIEW_AFTER_DAYS} days: review it (runbook 8.3)"
            if days > REVIEW_AFTER_DAYS
            else ""
        )
        database = f"open since {since} ({day_count(days)}){review}"
    else:
        database = "closed"
    file = file_at_head(business_id, head_file(business_id))
    if file.problem is not None:
        on_file = f"unreadable ({file.problem})"
    else:
        on_file = f"m11_window_open {'true' if file.window_open else 'false'}"
    print(f"{label}: {business_id}: database hold {database}", file=out)
    print(f"{label}: {business_id}: retention file at HEAD: {on_file}", file=out)
    if file.window_open and not found.open:
        print(
            f"{label}: {business_id}: held by the retention file only: not rollback-safe; run"
            f" owner m11-hold open --business {business_id}",
            file=out,
        )
    return 0
