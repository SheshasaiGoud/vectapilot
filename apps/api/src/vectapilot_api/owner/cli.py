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
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, TextIO

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.config import OWNER_COMMAND_ENVIRONMENTS, Environment, MigrationSettings
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.switches import SwitchName, SwitchValue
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
from vectapilot_api.owner.switches import COMMANDS, SwitchRefused, SwitchSet, set_switch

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
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], OwnerCliSettings] = OwnerCliSettings,
    url: Callable[[], str | None] = owner_url,
    register: Register = run_register,
    switch: Switch = run_switch,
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
    actor = cli_settings.actor()
    if actor is None:
        return refuse(ACTOR_REQUIRED)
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
