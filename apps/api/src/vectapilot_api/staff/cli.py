"""`uv run python -m vectapilot_api.staff add|issue-link|disable|export-candidates|purge-handoffs`
(M8 PR 1 and PR 3; S5, S11, D4 (a); M10 PR 8, D11 (a)).

The owner's commands for staff access and staff data, as the owner
(`VECTAPILOT_MIGRATION_DATABASE_URL`, as Alembic and `python -m vectapilot_api.tools`), one
transaction each (`staff.owner`, `staff.export`, `staff.purge`), each audited in `owner_audit`
(`owner.audit`, migration 0015):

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
  keeps their metadata and labels (`staff.purge`). With `VECTAPILOT_RETENTION_CONFIG_DIR` set, a
  business in an open M11 window is refused before any connection (M10 PR 11, zara Q4;
  `retention.config.hold_refusal`); since ledger N10 a business whose database hold is open
  (migration 0020) is refused inside its transaction, before the statement, with a refused row.

**Where** (M10 PR 8, D11 (a)): `add`, `issue-link` and `disable` run on every environment of
`OWNER_COMMAND_ENVIRONMENTS`, staging and production included, from shesha's machine with
`VECTAPILOT_ENVIRONMENT=<target>` and the owner URL typed in (`read -s`, a terminal without an
agent). The link is created on that machine and never leaves its terminal: the database stores only
the token's SHA-256 and the audit row only `{"links": 1}`. `export-candidates` and `purge-handoffs`
run only in local, test and ci (`STAFF_DATA_ENVIRONMENTS`): a deployed stack's texts may hold real
personal data (R11), and its hand-off purge is the scheduled purge's (D13, E3b: `retention.purge`
blanks expired hand-offs' text as `vectapilot_purge`). On a deployed environment they are refused,
and the refusal is audited when the owner URL can name the database.

**The audit** (`owner.audit`): a success row in the command's transaction (`{"members": 1}`,
`{"links": 1}`, `{"handoffs": n, "decisions": m}`, `{"handoffs": n}`); a refused row in its own
transaction after the rollback when the database answered no; a failed row after any other error.
If that row cannot be written, the command says so and fails (exit 1). The actor is
`VECTAPILOT_OWNER_ACTOR`, self-asserted, required on a deployed environment (`local` otherwise).

**Refused** (exit 1, before any connection): an environment outside `OWNER_COMMAND_ENVIRONMENTS`,
or none (`VECTAPILOT_ENVIRONMENT` has no default here: this command holds the owner's credential,
as the sandbox reset); no actor on a deployed environment; no owner URL; a business id, staff id or
name that is not valid; `issue-link` without `VECTAPILOT_PUBLIC_ORIGIN`, or, on a deployed
environment, with one that is not the committed `deploy/env/<environment>.env`'s
`VECTAPILOT_STAFF_PUBLIC_ORIGIN` (none is committed yet: refused until PR 14 writes it); and, after
the database answered, a member that is missing, disabled (for `issue-link`) or already disabled. A
database error prints its type and SQLSTATE only, never its text. Exit codes: 0 done · 1 refused or
failed · 2 invalid arguments.

**The database names its environment** (M10 PR 5): the owner engine reads the database's marker on
connect and refuses, before any statement, a database marked for another environment than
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
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.auth.origins import Origin
from vectapilot_api.auth.store import DISPLAY_NAME_MAX, MAX_LINK_LIFETIME_S, StaffRole
from vectapilot_api.config import (
    LOCAL_ENVIRONMENTS,
    OWNER_COMMAND_ENVIRONMENTS,
    Environment,
    MigrationSettings,
)
from vectapilot_api.db import (
    DeploymentMismatch,
    InvalidBusinessId,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.deploy.envtemplate import (
    STAFF_PUBLIC_ORIGIN,
    TemplateError,
    committed_template,
    parse_template,
    template_path,
)
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.llm_cli import GitError, GitInfo, read_git
from vectapilot_api.owner.audit import (
    ACTOR_INVALID,
    ACTOR_REQUIRED,
    AuditCommand,
    AuditUnwritten,
    Done,
    OwnerActorSettings,
    RecordRefusal,
    Refused,
    audited,
    error_name,
    invalid_fields,
    record_refusal_now,
    transactions,
)
from vectapilot_api.retention.config import hold_refusal
from vectapilot_api.retention.hold import HeldInDatabase, refuse_open_hold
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

STAFF_DATA_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""Where `export-candidates` and `purge-handoffs` run (M10 PR 8, D11 (a), R11; the hand-off purge on
a deployed stack is the scheduled purge's, D13 and E3b). `add`, `issue-link` and `disable` run on
every environment of `config.OWNER_COMMAND_ENVIRONMENTS`."""
DATA_COMMANDS: Final[dict[str, str]] = {
    "export-candidates": (
        "export-candidates runs only in local, test and ci: a deployed stack's texts may hold"
        " real personal data (R11), which the export would pull toward the repository"
    ),
    "purge-handoffs": (
        "purge-handoffs runs only in local, test and ci: on a deployed environment the scheduled"
        " purge blanks expired hand-offs' text (python -m vectapilot_api.retention purge, E3b)"
    ),
}
"""The two data commands and their refusal on a deployed environment (fixed text)."""
ENVIRONMENT_REFUSED: Final = "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production"
HTTPS: Final = "https://"
LOGIN_PATH: Final = "/staff/login"
"""The dashboard's login page (PR 5), served by the API under D2 (a)."""
SAMPLE_CORPUS: Final = Path("data", "sample")
"""The corpus manifests' default folder, relative to the repository root."""

_DISPLAY_NAME: Final = TypeAdapter(Annotated[SingleLine, Field(max_length=DISPLAY_NAME_MAX)])


class StaffCliSettings(OwnerActorSettings):
    """What the command reads besides the owner URL: the environment (required), the actor, the
    API's public origin (for the link) and the link's lifetime."""

    public_origin: Origin | None = None
    staff_link_lifetime_seconds: int = Field(default=900, gt=0, le=MAX_LINK_LIFETIME_S)
    corpus_dir: Path | None = None
    """`export-candidates`: where each business's corpus manifest is (default: `data/sample`)."""
    retention_config_dir: Path | None = None
    """`purge-handoffs` (M10 PR 11, zara Q4): when set, a business in an open M11 window is refused
    (`retention.config.hold_refusal`, with `corpus_dir`)."""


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
AUDIT_COMMANDS: Final[dict[str, AuditCommand]] = {
    "add": "staff-add",
    "issue-link": "staff-issue-link",
    "disable": "staff-disable",
    "export-candidates": "staff-export-candidates",
    "purge-handoffs": "staff-purge-handoffs",
}
"""Each subcommand's `owner_audit.command`."""


def audit_command(command: Command) -> AuditCommand:
    if isinstance(command, Add):
        return AUDIT_COMMANDS["add"]
    if isinstance(command, IssueLink):
        return AUDIT_COMMANDS["issue-link"]
    if isinstance(command, ExportCandidates):
        return AUDIT_COMMANDS["export-candidates"]
    if isinstance(command, PurgeHandoffs):
        return AUDIT_COMMANDS["purge-handoffs"]
    return AUDIT_COMMANDS["disable"]


async def run_command(
    connection: AsyncConnection, command: Command
) -> Done[Outcome] | Refused[Outcome]:
    """`command`'s statements on `connection`, inside its business's transaction: `Done` with
    what to count (never a name, id, token or hash), or `Refused` when the database said no."""
    business_id = command.business_id
    if isinstance(command, Add):
        staff_id = await add_member(connection, business_id, command.display_name, command.role)
        return Done(staff_id, {"members": 1})
    if isinstance(command, IssueLink):
        link = await issue_link(
            connection, business_id, command.staff_id, lifetime_s=command.lifetime_s
        )
        return Refused(None) if link is None else Done(link, {"links": 1})
    if isinstance(command, ExportCandidates):
        found = await read_candidates(connection, business_id)
        return Done(found, {"handoffs": len(found.handoffs), "decisions": len(found.decisions)})
    if isinstance(command, PurgeHandoffs):
        await refuse_open_hold(connection, business_id)  # ledger N10: before the statement
        purged = await purge_expired_handoffs(connection, business_id)
        return Done(purged, {"handoffs": purged})
    disabled = await disable_member(connection, business_id, command.staff_id)
    return Done(True, {"members": 1}) if disabled else Refused(False)


async def run_with_owner(
    url: str, command: Command, environment: Environment, *, actor: str
) -> Outcome:
    """`command` in one owner transaction of its business (committed on success), audited
    (`owner.audit.audited`), on an engine that checks the URL's transport and refuses a database
    marked for another environment (M10 PR 5, PR 6)."""
    engine = create_command_engine(url, environment=environment)

    async def body(connection: AsyncConnection) -> Done[Outcome] | Refused[Outcome]:
        return await run_command(connection, command)

    try:
        return await audited(
            transactions(engine),
            business_id=command.business_id,
            command=audit_command(command),
            actor=actor,
            body=body,
            refusals=(PurgeRefused, HeldInDatabase),  # its own guards: audited as refused
        )
    finally:
        await engine.dispose()


Run = Callable[[str, Command, Environment, str], Outcome]
"""(the owner's URL, the command, the command's own environment, the actor) -> its outcome."""


def run_owner(url: str, command: Command, environment: Environment, actor: str) -> Outcome:
    return asyncio.run(run_with_owner(url, command, environment, actor=actor))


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
            " (M8, M10; owner; audited; export and purge in local, test and ci only)."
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
    refusal: RecordRefusal = record_refusal_now,
    git: Callable[[], GitInfo] = read_git,
    template: Callable[[str], bytes | None] = committed_template,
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
        fields = invalid_fields(error)
        if "environment" in fields:
            return refuse(ENVIRONMENT_REFUSED)
        if "owner_actor" in fields:
            return refuse(ACTOR_INVALID)
        return refuse(
            "VECTAPILOT_PUBLIC_ORIGIN or VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS is not valid"
        )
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
    if action in DATA_COMMANDS and environment not in STAFF_DATA_ENVIRONMENTS:
        return _refused_here(action, business_id, environment, actor, url, refusal, refuse)
    if action == "export-candidates":
        return _export(business_id, cli_settings, actor, url, run, git, clock, stdout, refuse)
    command: Command
    if action == "purge-handoffs":
        held = hold_refusal(cli_settings.retention_config_dir, cli_settings.corpus_dir, business_id)
        if held is not None:
            return refuse(held)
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
        elif environment not in LOCAL_ENVIRONMENTS and (
            problem := origin_refusal(environment, cli_settings.public_origin, template)
        ):
            return refuse(problem)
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
        outcome = run(owner, command, environment, actor)
    except PurgeRefused:
        return refuse("the purge ran outside its business's transaction")
    except HeldInDatabase as held_here:
        return refuse(f"{held_here} (owner_audit row written)")
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except AuditUnwritten as unwritten:
        print(f"staff {action} failed, nothing changed: {unwritten}", file=stderr)
        return 1
    except (SQLAlchemyError, OSError) as error:
        print(f"staff {action} failed, nothing changed: {error_name(error)}", file=stderr)
        return 1
    return _report(command, outcome, stdout, refuse)


def origin_refusal(
    environment: Environment, origin: str, template: Callable[[str], bytes | None]
) -> str | None:
    """Why `issue-link` may not name `origin` on a deployed environment, or None (zara's PR 8
    review, S6): the environment's committed template must set `VECTAPILOT_STAFF_PUBLIC_ORIGIN`
    to an https origin, and the shell's `VECTAPILOT_PUBLIC_ORIGIN` must equal it, so a typo or a
    stale shell can never send a member a link to another host. No template sets it yet (PR 14
    writes it), so this refuses on every deployed environment until then."""
    where = str(template_path(environment))
    data = template(environment)
    if data is None:
        return f"no committed {where} at HEAD: a deployed link's origin comes from its template"
    try:
        committed = parse_template(data, environment=environment).values.get(STAFF_PUBLIC_ORIGIN)
    except TemplateError as error:
        return str(error)
    if committed is None:
        return (
            f"{where} sets no {STAFF_PUBLIC_ORIGIN} yet (PR 14 writes it): no login link on this"
            " environment until then"
        )
    if not committed.startswith(HTTPS):
        return f"{where}'s {STAFF_PUBLIC_ORIGIN} must be an https origin"
    if origin != committed:
        return f"VECTAPILOT_PUBLIC_ORIGIN differs from {where}'s {STAFF_PUBLIC_ORIGIN}"
    return None


def _refused_here(
    action: str,
    business_id: BusinessId,
    environment: Environment,
    actor: str,
    url: Callable[[], str | None],
    refusal: RecordRefusal,
    refuse: Callable[[str], int],
) -> int:
    """A data command on a deployed environment: refused, and audited as refused when the owner
    URL names a database this environment may write (its transport and marker checked first)."""
    message = DATA_COMMANDS[action]
    owner = url()
    if owner is None:
        return refuse(f"{message}; not audited: VECTAPILOT_MIGRATION_DATABASE_URL is not set")
    try:
        refusal(owner, environment, business_id, AUDIT_COMMANDS[action], actor)
    except DeploymentMismatch as mismatch:
        return refuse(f"{message}; not audited: {mismatch}")
    except AuditUnwritten as unwritten:
        return refuse(f"{message}; and {unwritten}")
    return refuse(f"{message} (owner_audit row written)")


def _export(
    business_id: BusinessId,
    cli_settings: StaffCliSettings,
    actor: str,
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
        candidates = run(owner, ExportCandidates(business_id), cli_settings.environment, actor)
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except AuditUnwritten as unwritten:
        return refuse(f"the database could not be read, nothing written: {unwritten}")
    except (SQLAlchemyError, OSError) as error:
        return refuse(f"the database could not be read, nothing written: {error_name(error)}")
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
