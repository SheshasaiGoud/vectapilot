"""`uv run python -m vectapilot_api.tools sandbox reset --business <id>` (M5 PR 1).

Reseeds one business's sandbox from `<config dir>/<business_id>/seed.json`, as the owner
(`VECTAPILOT_MIGRATION_DATABASE_URL`, as Alembic): it registers the business if it is missing,
deletes that business's sandbox rows and pending actions, inserts the seed, and leaves
`tool_audit` alone (`sandbox.reset_sandbox`). One transaction: on any error nothing changes.

**Audited** (M10 PR 8, D11 (a); `owner.audit`, migration 0015): one `owner_audit` row per reset,
`{"slots": n, "bookings": m, "orders": k}` in the reset's own transaction, or a failed row in a
transaction of its own after the rollback (the command fails closed if that row cannot be
written). A reset refused by its environment (production) is audited as refused when the owner URL
names a database this environment may write. The actor is `VECTAPILOT_OWNER_ACTOR`, self-asserted,
required on staging (`local` in local, test and ci).

The config dir is `--config-dir`, else `VECTAPILOT_TOOLS_CONFIG_DIR`, else the nearest
`data/sandbox` at or above the current directory (the repository's). The whole folder is
validated first, as the API does at startup, so a reset never seeds a business the API would
refuse.

**Refused** (exit 1): an environment outside `local`, `test`, `ci` and `staging`
(`SANDBOX_RESET_ENVIRONMENTS`, D11 (a); audited as above), or none (`VECTAPILOT_ENVIRONMENT` has
no default here, unlike the API's `local`: this command holds the owner's credential, so a shell
that only has an owner URL must not pass the guard by saying nothing [PR 1 review, diego and
zara]); before any connection, an invalid business id, no actor on staging, no owner URL, a
business with no folder, an invalid folder. A database error prints its
type and SQLSTATE only, never its text (a key's values would be in it). Exit codes: 0 reset · 1
refused or failed · 2 invalid arguments.

**The database names its environment** (M10 PR 5): the owner engine reads the database's marker
on connect and refuses, before any statement, a database marked for another environment than
`VECTAPILOT_ENVIRONMENT` (an unmarked one is local, test or ci): a `local` shell with a staging
owner URL typed in stops there (`db.create_command_engine`).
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

from vectapilot_api.config import Environment, MigrationSettings
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.owner.audit import (
    ACTOR_INVALID,
    ACTOR_REQUIRED,
    AuditUnwritten,
    Done,
    OwnerActorSettings,
    RecordRefusal,
    audited,
    error_name,
    invalid_fields,
    record_refusal_now,
    transactions,
)
from vectapilot_api.tools.config import ToolsConfigError
from vectapilot_api.tools.files import load_tools_dir
from vectapilot_api.tools.sandbox import (
    SANDBOX_RESET_ENVIRONMENTS,
    ResetCounts,
    SandboxRefused,
    SandboxSeed,
    reset_sandbox,
)

DEFAULT_DIR: Final = Path("data", "sandbox")
"""The repository's sandbox folder, relative to the repository root."""


RESET_REFUSED: Final = "the sandbox reset runs only in local, test, ci and staging"


class ToolsCliSettings(OwnerActorSettings):
    """What the command reads besides the owner URL: the environment (required), the actor and
    the config dir."""

    tools_config_dir: Path | None = None


def find_sandbox_dir(start: Path) -> Path | None:
    """The nearest `data/sandbox` at or above `start`."""
    for folder in (start.resolve(), *start.resolve().parents):
        if (folder / DEFAULT_DIR).is_dir():
            return folder / DEFAULT_DIR
    return None


def owner_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


async def reset_with_owner(
    url: str, seed: SandboxSeed, environment: Environment, *, actor: str
) -> ResetCounts:
    """`reset_sandbox` in one owner transaction for the seed's business (committed on success),
    audited (`owner.audit.audited`), on an engine that checks the URL's transport and refuses a
    database marked for another environment (M10 PR 5, PR 6)."""
    engine = create_command_engine(url, environment=environment)

    async def body(connection: AsyncConnection) -> Done[ResetCounts]:
        counts = await reset_sandbox(connection, seed)
        return Done(
            counts, {"slots": counts.slots, "bookings": counts.bookings, "orders": counts.orders}
        )

    try:
        return await audited(
            transactions(engine),
            business_id=seed.business_id,
            command="sandbox-reset",
            actor=actor,
            body=body,
            refusals=(SandboxRefused,),  # its own guard: audited as refused
        )
    finally:
        await engine.dispose()


Reset = Callable[[str, SandboxSeed, Environment, str], ResetCounts]
"""(the owner's URL, the seed, the command's own environment, the actor) -> the counts."""


def run_reset(url: str, seed: SandboxSeed, environment: Environment, actor: str) -> ResetCounts:
    return asyncio.run(reset_with_owner(url, seed, environment, actor=actor))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.tools", description="Tool and sandbox commands (M5)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sandbox = commands.add_parser("sandbox", help="the sandbox backend")
    actions = sandbox.add_subparsers(dest="action", required=True)
    reset = actions.add_parser(
        "reset", help="reseed one business's sandbox (owner; local, test, ci and staging)"
    )
    reset.add_argument("--business", required=True, help="the business id to reseed")
    reset.add_argument("--config-dir", type=Path, help="the tool configuration folder")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], ToolsCliSettings] = ToolsCliSettings,
    url: Callable[[], str | None] = owner_url,
    reset: Reset = run_reset,
    refusal: RecordRefusal = record_refusal_now,
    cwd: Callable[[], Path] = Path.cwd,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"sandbox reset refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError as error:
        fields = invalid_fields(error)
        if "environment" in fields:
            return refuse("set VECTAPILOT_ENVIRONMENT to local, test, ci or staging")
        if "owner_actor" in fields:
            return refuse(ACTOR_INVALID)
        return refuse("VECTAPILOT_TOOLS_CONFIG_DIR is not valid")
    environment = cli_settings.environment
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    actor = cli_settings.actor()
    if actor is None:
        return refuse(ACTOR_REQUIRED)
    if environment not in SANDBOX_RESET_ENVIRONMENTS:
        owner = url()
        if owner is None:
            return refuse(
                f"{RESET_REFUSED}; not audited: VECTAPILOT_MIGRATION_DATABASE_URL is not set"
            )
        try:
            refusal(owner, environment, business_id, "sandbox-reset", actor)
        except DeploymentMismatch as mismatch:
            return refuse(f"{RESET_REFUSED}; not audited: {mismatch}")
        except AuditUnwritten as unwritten:
            return refuse(f"{RESET_REFUSED}; and {unwritten}")
        return refuse(f"{RESET_REFUSED} (owner_audit row written)")
    directory = arguments.config_dir or cli_settings.tools_config_dir or find_sandbox_dir(cwd())
    if directory is None:
        return refuse("no --config-dir, no VECTAPILOT_TOOLS_CONFIG_DIR and no data/sandbox found")
    try:
        businesses = load_tools_dir(directory)
    except ToolsConfigError as error:
        return refuse(str(error))
    if business_id not in businesses:
        return refuse(f"{business_id} has no sandbox in the tool configuration folder")
    owner = url()
    if owner is None:
        return refuse("VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set")
    seed = businesses[business_id].seed
    try:
        counts = reset(owner, seed, environment, actor)
    except SandboxRefused as error:
        return refuse(str(error))
    except DeploymentMismatch as error:
        return refuse(str(error))
    except AuditUnwritten as unwritten:
        print(f"sandbox reset failed, nothing changed: {unwritten}", file=stderr)
        return 1
    except (SQLAlchemyError, OSError) as error:
        print(f"sandbox reset failed, nothing changed: {error_name(error)}", file=stderr)
        return 1
    print(
        f"sandbox reset: {business_id}: {counts.slots} slots, {counts.bookings} bookings,"
        f" {counts.orders} orders (synthetic seed); tool_audit untouched",
        file=stdout,
    )
    return 0
