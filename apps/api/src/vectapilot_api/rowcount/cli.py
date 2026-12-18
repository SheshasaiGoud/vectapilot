"""`uv run python -m vectapilot_api.rowcount count [--corpus-dir DIR] [--summary FILE]` (ledger N7;
runbook §10.5, D20's restore drill and §12's dump and restore).

Counts every configured business's rows in every business table, plus its expired hand-offs that
still hold text, as the owner, read-only (`counts`), and prints them per business (`report`):

- **one node** (`VECTAPILOT_MIGRATION_DATABASE_URL` alone): the counts, for the reading at time T
  before a restore;
- **two nodes** (also `VECTAPILOT_RESTORED_DATABASE_URL`, the restored or new node, as the owner):
  both nodes' counts side by side, `restored - source`, and the cells that differ.

Both URLs are built in the shell with `read -rs` as in runbook §3 (never typed into a command
line), and both are the owner's. Under D11 (a) it runs from shesha's machine in a terminal without
an agent, with `VECTAPILOT_ENVIRONMENT=<target>` set explicitly; it writes nothing to a database
and nothing to `owner_audit` (a read).

**Businesses from configuration** (rule 9, as the scheduled purge): the corpus manifests
(`--corpus-dir`, else `VECTAPILOT_CORPUS_DIR`, else the nearest `data/sample` at or above the
current folder), never the `businesses` table, which FORCE row-level security hides from a
deployed owner with no business set. A business the manifests do not name is not counted.

**Refused** (exit 1) before any connection: no `VECTAPILOT_ENVIRONMENT` (no default: the owner's
credential is in reach) or one outside `OWNER_COMMAND_ENVIRONMENTS`; no owner URL; a URL that
logs in as the app or the purge role; two URLs naming the same database (host, without case or
a trailing dot, port, and name, the user's when none is given); a URL without its environment's
transport (`db.require_tls`, `SSLKEYLOGFILE` included); no corpus
folder, an unreadable manifest, or none; a `--summary` file that already exists or whose folder
does not. Then, per node: a database marked for another environment (`db.create_command_engine`:
both nodes must carry this environment's marker), or a transaction that is not its business's
read-only snapshot (`counts.RowCountRefused`); then, after both, two nodes that turn out to be
one database reached by two spellings (a private alias, a pool in front, zara B1): the same
`current_database()` and postmaster start time (`counts.NodeIdentity`), compared, never printed.

**Expiry is counted as of the source's `now()`** (the server's clock, as the purge's), and the
restored node is counted as of that same instant.

**A configured business with no `businesses` row** on a node is named on its own line; on a
deployed environment the verdict is then `UNREGISTERED`, exit 1 (zara S4 [proposal for shesha]).

Exit codes: 0 equal, or one node fully counted · 1 differ, not fully counted, unregistered
(deployed), or refused · 2 invalid arguments, or cannot run (a connection or database error: its
type and SQLSTATE only; a timeout; any other error, its type only), or the `--summary` file could
not be written (the report is printed first). The last line is the verdict (`report`). Nothing
printed names a URL, a host or a row's value.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final, TextIO

from pydantic import PostgresDsn, Secret, ValidationError
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    OWNER_COMMAND_ENVIRONMENTS,
    Environment,
    MigrationSettings,
    VectaPilotSettings,
)
from vectapilot_api.db import APP_ROLE, PURGE_ROLE, DeploymentMismatch, require_tls
from vectapilot_api.deploy.preflight import manifest_businesses
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.owner.corpus import find_corpus_dir
from vectapilot_api.rowcount.counts import NodeResult, RowCountRefused, count_url
from vectapilot_api.rowcount.report import NODE_NAMES, report

PROG: Final = "python -m vectapilot_api.rowcount"
SOURCE_URL: Final = "VECTAPILOT_MIGRATION_DATABASE_URL"
RESTORED_URL: Final = "VECTAPILOT_RESTORED_DATABASE_URL"
EXIT_CANNOT_RUN: Final = 2

ENVIRONMENT_REFUSED: Final = (
    "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production, and check"
    f" {RESTORED_URL} and VECTAPILOT_CORPUS_DIR"
)
OWNER_URL_REQUIRED: Final = f"{SOURCE_URL} (the owner's URL of the source node) is required"
OWNER_ROLE_REQUIRED: Final = (
    f"{SOURCE_URL} and {RESTORED_URL} must both be the owner's: neither may log in as"
    f" {APP_ROLE} or {PURGE_ROLE}"
)
SAME_DATABASE: Final = (
    f"{SOURCE_URL} and {RESTORED_URL} reach the same database: a comparison needs two nodes"
)
URL_UNREADABLE: Final = "a database URL cannot be read"
NO_BUSINESS: Final = "the corpus folder configures no business (no manifest.json)"
NO_CORPUS: Final = (
    "no corpus folder: pass --corpus-dir, set VECTAPILOT_CORPUS_DIR, or run inside a checkout"
)
SUMMARY_EXISTS: Final = "--summary names a file that already exists: a reading is never overwritten"
SUMMARY_FOLDER: Final = "--summary names a file in a folder that does not exist"
SUMMARY_NOT_WRITTEN: Final = (
    "row counts: --summary not written (the report above is complete; nothing was overwritten)"
)
RERUN: Final = "; the source's counts are not kept: re-run the command"
"""Fixed texts: variables and rules, never a value."""


class RowCountSettings(VectaPilotSettings):
    """The target environment (required), the restored node's owner URL (optional: one-node mode
    without it) and the corpus folder. The source's URL is `MigrationSettings`' own."""

    environment: Environment
    restored_database_url: Secret[PostgresDsn] | None = None
    corpus_dir: Path | None = None


def source_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


Count = Callable[[str, Environment, Sequence[str], datetime | None], NodeResult]
"""(a node's owner URL, the environment, the businesses, the instant for expiry or None for the
node's own `now()`) -> its result."""


def run_count(
    url: str, environment: Environment, businesses: Sequence[str], as_of: datetime | None
) -> NodeResult:
    return asyncio.run(count_url(url, environment, businesses, as_of))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Row counts per configured business (ledger N7; owner, read-only).",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser(
        "count",
        help=(
            f"count every business table per business on one node ({SOURCE_URL}), or on two"
            f" (also {RESTORED_URL}) and print the difference"
        ),
    )
    count.add_argument("--corpus-dir", type=Path, help="the corpus folder (manifests)")
    count.add_argument(
        "--summary",
        type=Path,
        help="also write the report to this new file (e.g. under evals/reports/tmp/)",
    )
    return parser


def database_of(url: str) -> tuple[str | None, int, str | None, str | None]:
    """(host, port, database, user) of `url`, as a server reads them: the host without case or a
    trailing dot (DNS ignores both), the default port, and the user's name for a missing database
    name (libpq's default). `ArgumentError` or `ValueError` if unreadable."""
    parsed = make_url(url)
    host = parsed.host.lower().removesuffix(".") if parsed.host else parsed.host
    return host, parsed.port or 5432, parsed.database or parsed.username, parsed.username


def url_refusal(urls: Sequence[str], environment: Environment) -> str | None:
    """Why the URLs are refused before any connection (module docstring), or None."""
    try:
        parsed = [database_of(url) for url in urls]
    except (ArgumentError, ValueError):
        return URL_UNREADABLE
    if any(user in (APP_ROLE, PURGE_ROLE) for *_, user in parsed):
        return OWNER_ROLE_REQUIRED
    if len(parsed) == 2 and parsed[0][:3] == parsed[1][:3]:
        return SAME_DATABASE
    try:
        for url in urls:
            require_tls(url, environment)
    except DeploymentMismatch as insecure:
        return str(insecure)
    return None


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], RowCountSettings] = RowCountSettings,
    source: Callable[[], str | None] = source_url,
    count: Count = run_count,
    cwd: Callable[[], Path] = Path.cwd,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"row counts refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError:
        return refuse(ENVIRONMENT_REFUSED)
    environment = cli_settings.environment
    if environment not in OWNER_COMMAND_ENVIRONMENTS:  # pragma: no cover (Environment's values)
        return refuse(ENVIRONMENT_REFUSED)
    owner = source()
    if owner is None:
        return refuse(OWNER_URL_REQUIRED)
    restored = cli_settings.restored_database_url
    urls = [owner] if restored is None else [owner, str(restored.get_secret_value())]
    if (problem := url_refusal(urls, environment)) is not None:
        return refuse(problem)
    corpus = arguments.corpus_dir or cli_settings.corpus_dir or find_corpus_dir(cwd())
    if corpus is None:
        return refuse(NO_CORPUS)
    try:
        businesses = manifest_businesses(corpus)
    except CorpusError as error:
        return refuse(str(error))
    if not businesses:
        return refuse(NO_BUSINESS)
    summary: Path | None = arguments.summary
    if summary is not None and summary.exists():
        return refuse(SUMMARY_EXISTS)
    if summary is not None and not summary.parent.is_dir():
        return refuse(SUMMARY_FOLDER)

    names = NODE_NAMES[: len(urls)]
    results: list[NodeResult] = []
    as_of: datetime | None = None  # the source's now(), then the same instant for the restored
    for name, url in zip(names, urls, strict=True):
        rerun = RERUN if results else ""
        try:
            result = count(url, environment, businesses, as_of)
        except (RowCountRefused, DeploymentMismatch) as refused:
            return refuse(f"{name} node: {refused}")
        except Exception as failure:
            # Any other error cannot run (exit 2), never a traceback: a connection or database
            # error, a timeout, and a raw driver error from a pool connect event (zara N1), which
            # is neither an SQLAlchemyError nor an OSError. Its type, and a SQLAlchemy error's
            # SQLSTATE, only: never its message, which may hold a host or a value.
            orig = getattr(failure, "orig", None) if isinstance(failure, SQLAlchemyError) else None
            state = getattr(orig, "sqlstate", None)
            detail = type(failure).__name__ + (f" (SQLSTATE {state})" if state else "")
            print(
                f"row counts failed on the {name} node, nothing changed: {detail}{rerun}",
                file=stderr,
            )
            return EXIT_CANNOT_RUN
        as_of = result.as_of
        results.append(result)
    if len(results) == 2 and results[0].identity.same_node(results[1].identity):
        return refuse(SAME_DATABASE)
    text, outcome = report(
        [result.counts for result in results],
        businesses,
        environment=environment,
        as_of=results[0].as_of,
        labels=dict(zip(names, (SOURCE_URL, RESTORED_URL), strict=False)),
        strict=environment in DEPLOYED_ENVIRONMENTS,
    )
    print(text, file=stdout)
    if summary is not None:
        try:
            with summary.open("x", encoding="utf-8") as file:
                file.write(text + "\n")
        except OSError:
            print(SUMMARY_NOT_WRITTEN, file=stderr)
            return EXIT_CANNOT_RUN
    return outcome.exit_code
