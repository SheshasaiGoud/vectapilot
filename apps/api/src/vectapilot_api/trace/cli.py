"""`uv run python -m vectapilot_api.trace purge --business <id> [--dry-run]` (M9 PR 2; D4 (a), P4).

Purges one business's expired rows as the owner (`VECTAPILOT_MIGRATION_DATABASE_URL`, as Alembic),
in one transaction (`purge.purge_expired_rows`): spans, LLM and embedding calls, stored drops,
expired turns and their ratings, then M6's extraction purge and M8's hand-off purge. On any error
nothing changes. `--dry-run` sends the same statements and rolls back, so its counts are what a
purge would remove. Without a retention folder it reads no configuration: a business whose files
were removed still has rows that must expire and go. **Cadence [P4]: weekly, by hand, while the
stack is local.** Never `tool_audit`.

**The M11 hold** (M10 PR 11, zara Q4): with `VECTAPILOT_RETENTION_CONFIG_DIR` set, the folder is
read as the scheduled purge reads it (`retention.config.hold_refusal`: with the corpus, a file for
every configured business) and a business in an open M11 window is refused, before any
connection. Since ledger N10 (migration 0020) the business's database hold is read too, inside its
transaction before any statement (`retention.hold.refuse_open_hold`): open, it is refused and
nothing changes. The owner is not bound by 0020's triggers, so it asks.

**Refused** (exit 1, before any connection): an environment outside `local`, `test` and `ci`, or
none (`VECTAPILOT_ENVIRONMENT` has no default here, as M6's extraction purge: this command holds
the owner's credential); a malformed business id; no owner URL. A database error prints its type
and SQLSTATE only, never its text (a row's values could be in it). Exit codes: 0 purged (or dry
run) · 1 refused or failed · 2 invalid arguments.

**The database names its environment** (M10 PR 5): the owner engine reads the database's marker
on connect and refuses, before any statement, a database marked for another environment than
`VECTAPILOT_ENVIRONMENT` (`db.create_command_engine`).

The one module of `trace/` that prints: counts and fixed text to the owner's terminal, never a
value of a row. It builds no span, record or row (tests/trace/test_app.py's fence allows it alone).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Mapping, Sequence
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
from vectapilot_api.retention.config import hold_refusal
from vectapilot_api.retention.hold import HeldInDatabase, refuse_open_hold
from vectapilot_api.trace.purge import (
    EXTRACTIONS,
    HANDOFFS,
    PURGE_ENVIRONMENTS,
    PURGE_REFUSED,
    PURGE_STATEMENTS,
    PurgeRefused,
    purge_expired_rows,
)


class TraceCliSettings(VectaPilotSettings):
    """What the command reads besides the owner URL: the environment, required, and the folders
    that say whether an M11 window holds the business (M10 PR 11)."""

    environment: Environment
    retention_config_dir: Path | None = None
    corpus_dir: Path | None = None


class _DryRun(Exception):
    """A dry run's counts, raised to roll its transaction back."""

    def __init__(self, purged: Mapping[str, int]) -> None:
        super().__init__()
        self.purged = purged


def owner_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


async def purge_with_owner(
    url: str, business_id: str, *, dry_run: bool, environment: Environment
) -> Mapping[str, int]:
    """`purge_expired_rows` in one owner transaction for `business_id`: committed, or for a dry
    run rolled back. The engine refuses a database marked for another environment (M10 PR 5)."""
    engine = create_command_engine(url, environment=environment)
    try:
        try:
            async with business_transaction(engine, business_id) as connection:
                await refuse_open_hold(connection, business_id)  # ledger N10
                purged = await purge_expired_rows(connection, business_id)
                if dry_run:
                    raise _DryRun(purged)
                return purged
        except _DryRun as rolled_back:
            return rolled_back.purged
    finally:
        await engine.dispose()


Purge = Callable[[str, str, bool, Environment], Mapping[str, int]]
"""(the owner's URL, the business, dry run, the command's own environment) -> the counts."""


def run_purge(
    url: str, business_id: str, dry_run: bool, environment: Environment
) -> Mapping[str, int]:
    return asyncio.run(purge_with_owner(url, business_id, dry_run=dry_run, environment=environment))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.trace", description="Trace store commands (M9)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser(
        "purge", help="delete one business's expired trace and turn rows (owner; local/test/ci)"
    )
    purge.add_argument("--business", required=True, help="the business id to purge")
    purge.add_argument("--dry-run", action="store_true", help="count what would go, then roll back")
    return parser


def report(business_id: str, purged: Mapping[str, int], *, dry_run: bool) -> str:
    """The command's summary: counts and fixed text only."""
    deleted = ", ".join(f"{table} {purged[table]}" for table, _ in PURGE_STATEMENTS)
    verb = "a purge would delete" if dry_run else "deleted"
    removed = "a purge would remove" if dry_run else "was removed"
    lines = [
        f"trace purge: {business_id}: expired rows {verb}: {deleted}",
        f"expired extractions {verb}, with their fields and decisions: {purged[EXTRACTIONS]}",
        f"expired hand-offs whose text {removed} (metadata and labels kept): {purged[HANDOFFS]}",
        "unexpired rows untouched; tool_audit and pending actions never touched",
    ]
    if dry_run:
        lines.append("dry run: rolled back, nothing changed")
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], TraceCliSettings] = TraceCliSettings,
    url: Callable[[], str | None] = owner_url,
    purge: Purge = run_purge,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"trace purge refused: {message}", file=stderr)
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
        purged = purge(owner, business_id, arguments.dry_run, cli_settings.environment)
    except PurgeRefused:
        return refuse(PURGE_REFUSED)
    except HeldInDatabase as held_here:
        return refuse(str(held_here))
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except (SQLAlchemyError, OSError) as failure:
        state = getattr(getattr(failure, "orig", None), "sqlstate", None)
        detail = type(failure).__name__ + (f" (SQLSTATE {state})" if state else "")
        print(f"trace purge failed, nothing changed: {detail}", file=stderr)
        return 1
    print(report(business_id, purged, dry_run=arguments.dry_run), file=stdout)
    return 0
