"""`uv run python -m vectapilot_api.extraction purge --business <id>` (M6 PR 3, E10).

Deletes one business's expired extractions and their fields, as the owner
(`VECTAPILOT_MIGRATION_DATABASE_URL`, as Alembic), in one transaction (`purge.purge_expired`): on
any error nothing changes. Without a retention folder it reads no configuration folder: a business
whose extraction file was removed still has rows that must expire and go.

**The M11 hold** (ledger N10, zara S2 on N10): as `trace purge`. With
`VECTAPILOT_RETENTION_CONFIG_DIR` set, the folder is read as the scheduled purge reads it
(`retention.config.hold_refusal`) and a business in an open M11 window is refused before any
connection; and the business's database hold (migration 0020) is read inside its transaction
before any statement (`retention.hold.refuse_open_hold`): open, it is refused (exit 1) and nothing
changes. The owner is not bound by 0020's triggers, so it asks.

**Refused** (exit 1, before any connection): an environment outside `local`, `test` and `ci`, or
none (`VECTAPILOT_ENVIRONMENT` has no default here, unlike the API's `local`: this command holds
the owner's credential, so a shell that only has an owner URL must not pass the guard by saying
nothing, as M5's sandbox reset); a malformed business id; no owner URL. A database error prints its
type and SQLSTATE only, never its text (a row's values could be in it). Exit codes: 0 purged ·
1 refused or failed · 2 invalid arguments.

**The database names its environment** (M10 PR 5): the owner engine reads the database's marker
on connect and refuses, before any statement, a database marked for another environment than
`VECTAPILOT_ENVIRONMENT` (`db.create_command_engine`).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.config import Environment, MigrationSettings, VectaPilotSettings
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    business_transaction,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.extraction.purge import (
    PURGE_ENVIRONMENTS,
    PURGE_REFUSED,
    PurgeRefused,
    purge_expired,
)
from vectapilot_api.retention.config import hold_refusal
from vectapilot_api.retention.hold import HeldInDatabase, refuse_open_hold


class ExtractionCliSettings(VectaPilotSettings):
    """What the command reads besides the owner URL: the environment, required, and the folders
    that say whether the retention file holds the business (ledger N10)."""

    environment: Environment
    retention_config_dir: Path | None = None
    corpus_dir: Path | None = None


def owner_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


async def purge_with_owner(url: str, business_id: str, environment: Environment) -> int:
    """`purge_expired` in one owner transaction for `business_id` (committed on success), on an
    engine that refuses a database marked for another environment (M10 PR 5)."""
    engine = create_command_engine(url, environment=environment)
    try:
        async with business_transaction(engine, business_id) as connection:
            await refuse_open_hold(connection, business_id)  # ledger N10, before any statement
            return await purge_expired(connection, business_id)
    finally:
        await engine.dispose()


Purge = Callable[[str, str, Environment], int]
"""(the owner's URL, the business, the command's own environment) -> rows deleted."""


def run_purge(url: str, business_id: str, environment: Environment) -> int:
    return asyncio.run(purge_with_owner(url, business_id, environment))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.extraction", description="Extraction commands (M6)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser(
        "purge", help="delete one business's expired extractions (owner; local/test/ci)"
    )
    purge.add_argument("--business", required=True, help="the business id to purge")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], ExtractionCliSettings] = ExtractionCliSettings,
    url: Callable[[], str | None] = owner_url,
    purge: Purge = run_purge,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"extraction purge refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError:
        return refuse("set VECTAPILOT_ENVIRONMENT to local, test or ci")
    if cli_settings.environment not in PURGE_ENVIRONMENTS:
        return refuse("the purge runs only in local, test and ci")
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    held = hold_refusal(cli_settings.retention_config_dir, cli_settings.corpus_dir, business_id)
    if held is not None:
        return refuse(held)
    owner = url()
    if owner is None:
        return refuse("VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set")
    try:
        purged = purge(owner, business_id, cli_settings.environment)
    except PurgeRefused:
        return refuse(PURGE_REFUSED)
    except HeldInDatabase as held_here:
        return refuse(str(held_here))
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except (SQLAlchemyError, OSError) as failure:
        state = getattr(getattr(failure, "orig", None), "sqlstate", None)
        detail = type(failure).__name__ + (f" (SQLSTATE {state})" if state else "")
        print(f"extraction purge failed, nothing changed: {detail}", file=stderr)
        return 1
    print(
        f"extraction purge: {business_id}: {purged} expired extraction(s) deleted, with their"
        " fields; unexpired extractions untouched",
        file=stdout,
    )
    return 0
