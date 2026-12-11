"""`uv run python -m vectapilot_api.staff add|issue-link|disable|export-candidates|purge-handoffs`
(M8 PR 1 and PR 3; S5, S11, D4 (a)).

The owner's commands for staff access and staff data, as the owner
(`VECTAPILOT_MIGRATION_DATABASE_URL`, as Alembic and `python -m vectapilot_api.tools`), one
transaction each (`staff.owner`, `staff.export`, `staff.purge`):

    add --business <id> --name "<synthetic display name>" --role reviewer|admin
    issue-link --business <id> --staff <staff id>
    disable --business <id> --staff <staff id>
    export-candidates --business <id>
    purge-handoffs --business <id>

- **`add`** prints the new member's id. Display names are synthetic (rule 5: no real person's
  name while Q4c is open); the command cannot tell, so it says so.
- **`issue-link`** prints `<public_origin>/staff/login#b=<business_id>&t=<token>`, valid for
  `VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS` (P1: 15 minutes) and usable once. The token is in the
  URL **fragment**, which a browser never sends to a server, so it never reaches an access log or
  a `Referer` (S3). `b=` repeats the token's own prefix for the login page to show [proposal]; the
  API reads only the token. The link is a bearer credential printed in a terminal (the plan's
  Risks): it is never logged or stored, only its SHA-256.
- **`disable`** takes effect on the member's next request, and revokes every live session of
  theirs in the same transaction (`staff.owner.disable_member`).
- **`export-candidates`** (PR 3b, cut 5) writes the business's labelled hand-offs and current
  extraction review decisions as JSONL into the git-ignored `evals/reports/tmp/staff-candidates/`
  (`staff.export`: masked text only for hand-offs, provenance on every line, every extraction of a
  `doc_extraction` dataset document left out and counted). It prints counts and the file's path,
  never a line. Refused, before any connection, unless the business's corpus manifest
  (`VECTAPILOT_CORPUS_DIR`, default `data/sample` under the repository root) says
  `"synthetic": true`, the dataset folder exists and git names a commit.
- **`purge-handoffs`** (PR 3b, S11) NULLs the text columns of the business's expired hand-offs and
  keeps their metadata and labels (`staff.purge`).

**Refused** (exit 1, before any connection): an environment outside local, test and ci, or none
(`VECTAPILOT_ENVIRONMENT` has no default here: this command holds the owner's credential, as the
sandbox reset); no owner URL; a business id, staff id or name that is not valid; `issue-link`
without `VECTAPILOT_PUBLIC_ORIGIN`; and, after the database answered, a member that is missing,
disabled (for `issue-link`) or already disabled. A database error prints its type and SQLSTATE
only, never its text. Exit codes: 0 done · 1 refused or failed · 2 invalid arguments.

**The database names its environment** (M10 PR 5): the owner engine reads the database's marker
on connect and refuses, before any statement, a database marked for another environment than
`VECTAPILOT_ENVIRONMENT` (`db.create_command_engine`).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Final, TextIO
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.auth.origins import Origin
from vectapilot_api.auth.store import DISPLAY_NAME_MAX, MAX_LINK_LIFETIME_S, StaffRole
from vectapilot_api.config import Environment, MigrationSettings, VectaPilotSettings
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    business_transaction,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.llm_cli import GitError, GitInfo, read_git
from vectapilot_api.staff.export import (
    DATASET_DIR,
    Candidates,
    ExportRefused,
    Provenance,
    build_export,
    dataset_hashes,
    export_path,
    is_synthetic,
    read_candidates,
    write_export,
)
from vectapilot_api.staff.owner import IssuedLink, add_member, disable_member, issue_link
from vectapilot_api.staff.purge import PurgeRefused, purge_expired_handoffs
from vectapilot_api.tools.config import SingleLine

STAFF_CLI_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""Where the command runs until M10 decides production staff onboarding (D4 (a))."""
LOGIN_PATH: Final = "/staff/login"
"""The dashboard's login page (PR 5), served by the API under D2 (a)."""
SAMPLE_CORPUS: Final = Path("data", "sample")
"""The corpus manifests' default folder, relative to the repository root."""

_DISPLAY_NAME: Final = TypeAdapter(Annotated[SingleLine, Field(max_length=DISPLAY_NAME_MAX)])


class StaffCliSettings(VectaPilotSettings):
    """What the command reads besides the owner URL: the environment (required), the API's public
    origin (for the link) and the link's lifetime."""

    environment: Environment
    public_origin: Origin | None = None
    staff_link_lifetime_seconds: int = Field(default=900, gt=0, le=MAX_LINK_LIFETIME_S)
    corpus_dir: Path | None = None
    """`export-candidates`: where each business's corpus manifest is (default: `data/sample`)."""


@dataclass(frozen=True)
class Add:
    business_id: BusinessId
    display_name: str
    role: StaffRole


@dataclass(frozen=True)
class IssueLink:
    business_id: BusinessId
    staff_id: UUID
    lifetime_s: int
    public_origin: str
    """The API's origin the printed link names (`VECTAPILOT_PUBLIC_ORIGIN`, required here)."""


@dataclass(frozen=True)
class Disable:
    business_id: BusinessId
    staff_id: UUID


@dataclass(frozen=True)
class ExportCandidates:
    business_id: BusinessId


@dataclass(frozen=True)
class PurgeHandoffs:
    business_id: BusinessId


Command = Add | IssueLink | Disable | ExportCandidates | PurgeHandoffs
Outcome = UUID | IssuedLink | bool | Candidates | int | None
"""`add`: the new id · `issue-link`: the link, or None (no enabled member) · `disable`: whether
one was disabled now · `export-candidates`: the rows read · `purge-handoffs`: how many changed."""


async def run_with_owner(url: str, command: Command, environment: Environment) -> Outcome:
    """`command` in one owner transaction of its business (committed on success), on an engine
    that refuses a database marked for another environment (M10 PR 5)."""
    engine = create_command_engine(url, environment=environment)
    try:
        async with business_transaction(engine, command.business_id) as connection:
            if isinstance(command, Add):
                return await add_member(
                    connection, command.business_id, command.display_name, command.role
                )
            if isinstance(command, IssueLink):
                return await issue_link(
                    connection, command.business_id, command.staff_id, lifetime_s=command.lifetime_s
                )
            if isinstance(command, ExportCandidates):
                return await read_candidates(connection, command.business_id)
            if isinstance(command, PurgeHandoffs):
                return await purge_expired_handoffs(connection, command.business_id)
            return await disable_member(connection, command.business_id, command.staff_id)
    finally:
        await engine.dispose()


Run = Callable[[str, Command, Environment], Outcome]
"""(the owner's URL, the command, the command's own environment) -> its outcome."""


def run_owner(url: str, command: Command, environment: Environment) -> Outcome:
    return asyncio.run(run_with_owner(url, command, environment))


def owner_url() -> str | None:
    try:
        return str(MigrationSettings().migration_database_url.get_secret_value())
    except ValidationError:
        return None


def login_link(public_origin: str, business_id: str, token: str) -> str:
    """The link `issue-link` prints: the token only in the fragment (module docstring)."""
    return f"{public_origin}{LOGIN_PATH}#b={business_id}&t={token}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.staff",
        description=(
            "Staff members, one-time login links, eval candidates and the hand-off purge"
            " (M8; owner; local, test and ci)."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="add a staff member (synthetic display name)")
    add.add_argument("--business", required=True, help="the business id")
    add.add_argument("--name", required=True, help="a synthetic display name, 1-80 characters")
    add.add_argument("--role", required=True, choices=[role.value for role in StaffRole])
    for name, text in (
        ("issue-link", "print a one-time login link for an enabled member"),
        ("disable", "disable a member (from their next request)"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--business", required=True, help="the business id")
        command.add_argument("--staff", required=True, help="the staff member's id (a uuid)")
    for name, text in (
        (
            "export-candidates",
            "write labels and review decisions as JSONL into evals/reports/tmp (synthetic only)",
        ),
        ("purge-handoffs", "NULL the text of expired hand-offs, keeping metadata and labels"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--business", required=True, help="the business id")
    return parser


def _now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], StaffCliSettings] = StaffCliSettings,
    url: Callable[[], str | None] = owner_url,
    run: Run = run_owner,
    git: Callable[[], GitInfo] = read_git,
    clock: Callable[[], datetime] = _now,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)
    action: str = arguments.command

    def refuse(message: str) -> int:
        print(f"staff {action} refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError as error:
        if any(e["loc"][:1] == ("environment",) for e in error.errors()):
            return refuse("set VECTAPILOT_ENVIRONMENT to local, test or ci")
        return refuse(
            "VECTAPILOT_PUBLIC_ORIGIN or VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS is not valid"
        )
    if cli_settings.environment not in STAFF_CLI_ENVIRONMENTS:
        return refuse("staff commands run only in local, test and ci (production login is M10's)")
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    if action == "export-candidates":
        return _export(business_id, cli_settings, url, run, git, clock, stdout, refuse)
    command: Command
    if action == "purge-handoffs":
        command = PurgeHandoffs(business_id)
    elif action == "add":
        try:
            display_name = _DISPLAY_NAME.validate_python(arguments.name)
        except ValidationError:
            return refuse(f"--name is one trimmed line of 1-{DISPLAY_NAME_MAX} characters")
        command = Add(business_id, display_name, StaffRole(arguments.role))
    else:
        try:
            staff_id = UUID(arguments.staff)
        except ValueError:
            return refuse("--staff is not a staff id (a uuid)")
        if action == "disable":
            command = Disable(business_id, staff_id)
        elif cli_settings.public_origin is None:
            return refuse("VECTAPILOT_PUBLIC_ORIGIN is not set: the link names the API's origin")
        else:
            command = IssueLink(
                business_id,
                staff_id,
                cli_settings.staff_link_lifetime_seconds,
                cli_settings.public_origin,
            )
    owner = url()
    if owner is None:
        return refuse("VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set")
    try:
        outcome = run(owner, command, cli_settings.environment)
    except PurgeRefused:
        return refuse("the purge ran outside its business's transaction")
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except (SQLAlchemyError, OSError) as error:
        print(f"staff {action} failed, nothing changed: {failed(error)}", file=stderr)
        return 1
    return _report(command, outcome, stdout, refuse)


def failed(error: Exception) -> str:
    """A database error's type and SQLSTATE only, never its text (a row's values could be in it)."""
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    return type(error).__name__ + (f" (SQLSTATE {state})" if state else "")


def _export(
    business_id: BusinessId,
    cli_settings: StaffCliSettings,
    url: Callable[[], str | None],
    run: Run,
    git: Callable[[], GitInfo],
    clock: Callable[[], datetime],
    stdout: TextIO,
    refuse: Callable[[str], int],
) -> int:
    """`export-candidates` (module docstring; `staff.export`): every refusal before the database,
    then one owner read, then one new file."""
    try:
        repository = git()
    except (GitError, OSError):
        return refuse("git cannot name a commit here: run inside the repository")
    corpus = cli_settings.corpus_dir or repository.root / SAMPLE_CORPUS
    if not is_synthetic(corpus, business_id):
        return refuse(
            'the business\'s corpus manifest does not say "synthetic": true; the export writes'
            " synthetic businesses only (Q4c)"
        )
    try:
        dataset = dataset_hashes(repository.root / DATASET_DIR)
    except ExportRefused as refusal:
        return refuse(str(refusal))
    owner = url()
    if owner is None:
        return refuse("VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set")
    try:
        candidates = run(owner, ExportCandidates(business_id), cli_settings.environment)
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except (SQLAlchemyError, OSError) as error:
        return refuse(f"the database could not be read, nothing written: {failed(error)}")
    if not isinstance(candidates, Candidates):  # pragma: no cover (run's contract)
        raise TypeError("the export read returned no candidates")
    exported_at = clock()
    provenance = Provenance(repository.commit, repository.uncommitted_changes, exported_at)
    export = build_export(business_id, candidates, dataset=dataset, provenance=provenance)
    path = export_path(repository.root, business_id, exported_at)
    try:
        write_export(path, export.lines)
    except OSError as error:
        return refuse(f"the file could not be written, nothing kept: {type(error).__name__}")
    print(
        f"staff export-candidates: {business_id}: {export.handoff_lines} hand-off label line(s),"
        f" {export.decision_lines} extraction decision line(s); {export.documents_hashed}"
        f" doc_extraction dataset document file(s) hashed, {export.excluded_extractions}"
        " extraction(s) left out (their file is one of them, by exact bytes)",
        file=stdout,
    )
    print(f"written to {path.relative_to(repository.root)} (git-ignored)", file=stdout)
    return 0


def _report(
    command: Command, outcome: Outcome, stdout: TextIO, refuse: Callable[[str], int]
) -> int:
    business = command.business_id
    if isinstance(command, Add) and isinstance(outcome, UUID):
        print(
            f"staff add: {business}: {outcome} ({command.role.value}); display names are"
            " synthetic only (rule 5)",
            file=stdout,
        )
        return 0
    if isinstance(command, IssueLink) and isinstance(outcome, IssuedLink):
        print(login_link(command.public_origin, business, outcome.token), file=stdout)
        print(
            f"single use, valid until {outcome.expires_at.isoformat()} (database clock);"
            " a bearer credential: open it, never paste it into a chat or a ticket",
            file=stdout,
        )
        return 0
    if isinstance(command, Disable) and outcome is True:
        print(f"staff disable: {business}: {command.staff_id} disabled", file=stdout)
        return 0
    if isinstance(command, PurgeHandoffs) and isinstance(outcome, int):
        print(
            f"staff purge-handoffs: {business}: {outcome} expired hand-off(s) had their text"
            " removed; metadata and labels kept, unexpired hand-offs untouched",
            file=stdout,
        )
        return 0
    # `issue-link` found no enabled member, or `disable` found none still enabled (`add` always
    # returns an id).
    return refuse("no enabled staff member with that id in this business")
