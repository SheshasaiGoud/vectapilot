"""`python -m vectapilot_api.retention purge [--dry-run]`: the scheduled purge (M10 PR 11; ADR 0021
D13 (a)). The command a platform schedule runs (PR 14 writes that entry as code); it may also be
run by hand.

It connects as `vectapilot_purge` (`VECTAPILOT_PURGE_DATABASE_URL`), never as the owner, and
purges every configured business's expired rows and blanks its expired hand-offs' text (E3b), one
business per transaction (`retention.purge`): the corpus manifests name the businesses
(`VECTAPILOT_CORPUS_DIR`), and each business's retention file (`VECTAPILOT_RETENTION_CONFIG_DIR`)
says whether an M11 window holds it.
`--dry-run` sends the same statements and rolls each transaction back.

**Refused** (exit 1) before any connection: an environment outside
`config.SCHEDULED_PURGE_ENVIRONMENTS`, or none (`VECTAPILOT_ENVIRONMENT` has no default here); on
a deployed environment, a job whose environment holds the owner's or the app's URL
(`VECTAPILOT_MIGRATION_DATABASE_URL`, `VECTAPILOT_DATABASE_URL`,
`VECTAPILOT_RESTORED_DATABASE_URL`, any letter case, as
`config.Settings` refuses them in a deployed API: zara S2); no purge URL, or one that does not log
in as `vectapilot_purge` (an owner URL in the wrong variable is refused here, and again by the
role check after connecting); no corpus folder; a retention folder that cannot be used (in every
environment: required, with a file for every configured business, so an M11 hold can never be
missed, zara S1); a URL without the transport its environment needs (`db.require_tls`). Then one
connection checks the role once (`retention.purge.check_role_once`, zara N4): a database marked
for another environment (`db.create_command_engine`), a role that cannot log in, is not the narrow
purge role or lacks its provisioned bounds is one refusal line. A failing business is reported
with its error's class and SQLSTATE only, the others still purged; the run then exits 1.

Exit codes: 0 every business purged, held or dry-run · 1 refused, or a business failed · 2
invalid arguments. Output: counts and fixed text only, never a row's value.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import PostgresDsn, Secret, ValidationError
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    SCHEDULED_PURGE_ENVIRONMENTS,
    UNLIMITED_ROLE_ENVIRONMENTS,
    Environment,
    VectaPilotSettings,
)
from vectapilot_api.db import (
    PURGE_ROLE,
    DeploymentMismatch,
    business_transaction,
    create_command_engine,
)
from vectapilot_api.retention.config import RetentionConfigError
from vectapilot_api.retention.purge import (
    BLANKED_TABLES,
    PURGE_ROLE_TABLES,
    BusinessResult,
    Outcome,
    PurgeRefused,
    PurgeRoleRefused,
    PurgeTarget,
    check_role_once,
    purge_businesses,
    purge_targets,
)

PROG = "python -m vectapilot_api.retention"
OTHER_URLS = frozenset(
    {
        "VECTAPILOT_MIGRATION_DATABASE_URL",
        "VECTAPILOT_DATABASE_URL",
        "VECTAPILOT_RESTORED_DATABASE_URL",
    }
)
"""The owner's and the app's URLs, and the row-count command's second owner URL (ledger N7):
never in a deployed purge job's environment (zara S2)."""
OTHER_URLS_REFUSED = (
    "a deployed purge job's environment must not hold VECTAPILOT_MIGRATION_DATABASE_URL,"
    " VECTAPILOT_DATABASE_URL or VECTAPILOT_RESTORED_DATABASE_URL (the owner's and the app's"
    " URLs): only the purge role's"
)


class PurgeJobSettings(VectaPilotSettings):
    """What the scheduled purge reads: never the owner's URL."""

    environment: Environment
    purge_database_url: Secret[PostgresDsn] | None = None
    corpus_dir: Path | None = None
    retention_config_dir: Path | None = None


async def purge_with_role(
    url: str, targets: Sequence[PurgeTarget], *, dry_run: bool, environment: Environment
) -> tuple[BusinessResult, ...]:
    """`purge_businesses` over the purge role's engine (no pool, TLS checked first, the marker
    on connect), each business in `db.business_transaction`."""
    engine = create_command_engine(url, environment=environment)
    timeouts = environment not in UNLIMITED_ROLE_ENVIRONMENTS
    try:
        await check_role_once(engine.connect, timeouts=timeouts)
        return await purge_businesses(
            lambda business_id: business_transaction(engine, business_id),
            targets,
            dry_run=dry_run,
            timeouts=timeouts,
        )
    finally:
        await engine.dispose()


Run = Callable[[str, Sequence[PurgeTarget], bool, Environment], tuple[BusinessResult, ...]]
"""(the purge role's URL, the targets, dry run, the environment) -> one result per target."""


def run_purge(
    url: str, targets: Sequence[PurgeTarget], dry_run: bool, environment: Environment
) -> tuple[BusinessResult, ...]:
    return asyncio.run(purge_with_role(url, targets, dry_run=dry_run, environment=environment))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Retention commands (M10 PR 11): the scheduled purge."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser(
        "purge",
        help=(
            "delete every configured business's expired rows and blank its expired hand-offs'"
            " text as vectapilot_purge"
        ),
    )
    purge.add_argument("--dry-run", action="store_true", help="count what would go, then roll back")
    return parser


def report_line(result: BusinessResult) -> str:
    """One business's line: counts and fixed text only."""
    if result.outcome is Outcome.HELD:
        return f"{result.business_id}: held, an M11 window is open (retention file): nothing sent"
    if result.outcome is Outcome.FAILED:
        return f"{result.business_id}: failed, rolled back: {result.failure}"
    counts = result.counts or {}
    deleted = ", ".join(f"{table} {counts.get(table, 0)}" for table in PURGE_ROLE_TABLES)
    blanked = ", ".join(f"{table} {counts.get(table, 0)}" for table in BLANKED_TABLES)
    dry = result.outcome is Outcome.DRY_RUN
    verb = "a purge would delete" if dry else "deleted"
    blank_verb = "a purge would blank" if dry else "blanked"
    return (
        f"{result.business_id}: expired rows {verb}: {deleted};"
        f" expired hand-offs' text {blank_verb}: {blanked}"
    )


def report(results: Sequence[BusinessResult], *, dry_run: bool) -> str:
    lines = [f"retention purge (as {PURGE_ROLE}): {len(results)} configured business(es)"]
    lines += [report_line(result) for result in results]
    lines.append(
        "extractions go with their fields and review decisions; hand-offs keep every column but"
        " their text; unexpired rows untouched; tool_audit and owner_audit never touched"
    )
    if dry_run:
        lines.append("dry run: rolled back, nothing changed")
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], PurgeJobSettings] = PurgeJobSettings,
    run: Run = run_purge,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"retention purge refused: {message}", file=stderr)
        return 1

    try:
        job = settings()
    except ValidationError:
        return refuse(
            "set VECTAPILOT_ENVIRONMENT to one of local, test, ci, staging, production, and"
            " check VECTAPILOT_PURGE_DATABASE_URL, VECTAPILOT_CORPUS_DIR and"
            " VECTAPILOT_RETENTION_CONFIG_DIR"
        )
    if job.environment not in SCHEDULED_PURGE_ENVIRONMENTS:
        return refuse("the scheduled purge does not run in this environment")
    if job.environment in DEPLOYED_ENVIRONMENTS and any(
        name.upper() in OTHER_URLS for name in os.environ
    ):
        return refuse(OTHER_URLS_REFUSED)
    if job.purge_database_url is None:
        return refuse("VECTAPILOT_PURGE_DATABASE_URL (the purge role's URL) is not set")
    url = str(job.purge_database_url.get_secret_value())
    try:
        user = make_url(url).username
    except ArgumentError:  # pragma: no cover (PostgresDsn validated it)
        user = None
    if user != PURGE_ROLE:
        return refuse(f"VECTAPILOT_PURGE_DATABASE_URL must log in as {PURGE_ROLE}")
    if job.corpus_dir is None:
        return refuse("VECTAPILOT_CORPUS_DIR (the corpus manifests name the businesses) is not set")
    try:
        targets = purge_targets(job.corpus_dir, job.retention_config_dir)
    except RetentionConfigError as problem:
        return refuse(str(problem))
    try:
        results = run(url, targets, arguments.dry_run, job.environment)
    except (PurgeRoleRefused, PurgeRefused, DeploymentMismatch) as refused:
        return refuse(str(refused))
    print(report(results, dry_run=arguments.dry_run), file=stdout)
    return 1 if any(result.outcome is Outcome.FAILED for result in results) else 0
