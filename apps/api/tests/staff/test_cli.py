"""M8 PR 1: `python -m vectapilot_api.staff add|issue-link|disable`, without a database (S5,
D4 (a), rule 5). The owner's transaction is replaced by a recorder; `test_cli_db.py` runs the real
one against Postgres. M10 PR 8 (D11 (a)): the three run on staging and production too, with a
self-asserted actor for `owner_audit` (required there)."""

import io
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from tests.auth.fakes import STAFF_ID
from vectapilot_api.auth.store import StaffRole
from vectapilot_api.auth.tokens import parse_token
from vectapilot_api.staff.cli import (
    LOGIN_PATH,
    Add,
    Command,
    Disable,
    IssueLink,
    Outcome,
    StaffCliSettings,
    login_link,
    main,
    owner_url,
)
from vectapilot_api.staff.owner import IssuedLink

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
ORIGIN: Final = "https://api.vectapilot.example"
BUSINESS: Final = "paws-and-co"
LINK_TOKEN: Final = f"{BUSINESS}.{'Q' * 21}{'z' * 21}-"
"""A synthetic link token in the exact form (43 base64url characters)."""
EXPIRES: Final = datetime(2026, 11, 24, 10, 15, tzinfo=UTC)
MARKER: Final = "zqxmarker"


class Recorder:
    def __init__(self, outcome: Outcome = None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, Command]] = []
        self.environments: list[str] = []
        self.actors: list[str] = []
        self.outcome = outcome
        self.error = error

    def __call__(self, url: str, command: Command, environment: str, actor: str) -> Outcome:
        self.calls.append((url, command))
        self.environments.append(environment)
        self.actors.append(actor)
        if self.error is not None:
            raise self.error
        return self.outcome


class Refusals:
    """Stands in for `owner.audit.record_refusal_now` (the real one: `test_audit_db.py`)."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []
        self.error = error

    def __call__(self, url: str, environment: str, business: str, command: str, actor: str) -> None:
        self.calls.append((url, environment, business, command, actor))
        if self.error is not None:
            raise self.error


def run(
    *argv: str,
    environment: str | None = "local",
    public_origin: str | None = ORIGIN,
    url: str | None = OWNER,
    recorder: Recorder | None = None,
    refusals: Refusals | None = None,
    template: Callable[[str], bytes | None] | None = None,
    **fields: Any,
) -> tuple[int, str, str, Recorder]:
    recording = recorder or Recorder()
    values: dict[str, Any] = {"public_origin": public_origin, **fields}
    if environment is not None:
        values["environment"] = environment
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: StaffCliSettings.model_validate(values),
        url=lambda: url,
        run=recording,
        refusal=refusals or Refusals(),
        template=template or with_origin(ORIGIN),
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recording


def with_origin(origin: str | None) -> Callable[[str], bytes | None]:
    """A committed template per environment naming `origin` as the staff origin (none: no line)."""

    def template(environment: str) -> bytes:
        line = f"VECTAPILOT_STAFF_PUBLIC_ORIGIN={origin}\n" if origin is not None else ""
        return f"VECTAPILOT_ENVIRONMENT={environment}\n{line}".encode()

    return template


ADD: Final = ("add", "--business", BUSINESS, "--name", "Synthetic Reviewer", "--role", "reviewer")
ISSUE: Final = ("issue-link", "--business", BUSINESS, "--staff", str(STAFF_ID))
DISABLE: Final = ("disable", "--business", BUSINESS, "--staff", str(STAFF_ID))


# ── add ──────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_add_creates_a_member_and_prints_its_id(environment: str) -> None:
    code, out, err, recorder = run(*ADD, environment=environment, recorder=Recorder(STAFF_ID))

    assert (code, err) == (0, "")
    assert out == (
        f"staff add: {BUSINESS}: {STAFF_ID} (reviewer); display names are synthetic only (rule 5)\n"
    )
    assert recorder.calls == [(OWNER, Add(BUSINESS, "Synthetic Reviewer", StaffRole.REVIEWER))]


@pytest.mark.parametrize("name", ["", "  padded  ", f"two\nlines {MARKER}", "x" * 81])
def test_add_refuses_a_display_name_out_of_form(name: str) -> None:
    code, out, err, recorder = run("add", "--business", BUSINESS, "--name", name, "--role", "admin")

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == "staff add refused: --name is one trimmed line of 1-80 characters\n"


def test_add_refuses_a_role_outside_the_two() -> None:
    with pytest.raises(SystemExit) as exited:
        run("add", "--business", BUSINESS, "--name", "X", "--role", "owner")

    assert exited.value.code == 2  # argparse's invalid arguments


# ── issue-link ───────────────────────────────────────────────────────────────────────────────


def test_issue_link_prints_the_token_only_in_the_fragment() -> None:
    recorder = Recorder(IssuedLink(LINK_TOKEN, EXPIRES))

    code, out, err, _ = run(*ISSUE, recorder=recorder, staff_link_lifetime_seconds=600)

    assert (code, err) == (0, "")
    link, notice = out.splitlines()
    assert link == f"{ORIGIN}{LOGIN_PATH}#b={BUSINESS}&t={LINK_TOKEN}"
    parts = urlsplit(link)
    # The fragment never reaches a server log or a Referer (D4 (a), S3): no query at all.
    assert (parts.scheme + "://" + parts.netloc, parts.path, parts.query) == (
        ORIGIN,
        "/staff/login",
        "",
    )
    assert parse_qs(parts.fragment) == {"b": [BUSINESS], "t": [LINK_TOKEN]}
    assert LINK_TOKEN not in link.partition("#")[0]
    assert notice == (
        "single use, valid until 2026-11-24T10:15:00+00:00 (database clock); a bearer credential:"
        " open it, never paste it into a chat or a ticket"
    )
    assert recorder.calls == [(OWNER, IssueLink(BUSINESS, STAFF_ID, 600, ORIGIN))]


def test_the_links_token_is_a_session_tokens_form_for_its_business() -> None:
    assert parse_token(LINK_TOKEN).business_id == BUSINESS
    assert login_link("http://localhost:8000", BUSINESS, LINK_TOKEN).startswith(
        "http://localhost:8000/staff/login#"
    )


def test_issue_link_needs_the_public_origin() -> None:
    code, out, err, recorder = run(*ISSUE, public_origin=None)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == (
        "staff issue-link refused: VECTAPILOT_PUBLIC_ORIGIN is not set: the link names the API's"
        " origin\n"
    )


def test_issue_link_for_no_enabled_member_is_refused_after_the_database_answered() -> None:
    code, out, err, recorder = run(*ISSUE, recorder=Recorder(None))

    assert (code, out) == (1, "")
    assert (
        err == "staff issue-link refused: no enabled staff member with that id in this business\n"
    )
    assert len(recorder.calls) == 1


def test_an_issued_links_repr_never_shows_its_token() -> None:
    assert LINK_TOKEN not in repr(IssuedLink(LINK_TOKEN, EXPIRES))


# ── disable ──────────────────────────────────────────────────────────────────────────────────


def test_disable_prints_what_it_disabled() -> None:
    code, out, err, recorder = run(*DISABLE, recorder=Recorder(True))

    assert (code, err) == (0, "")
    assert out == f"staff disable: {BUSINESS}: {STAFF_ID} disabled\n"
    assert recorder.calls == [(OWNER, Disable(BUSINESS, STAFF_ID))]


def test_disable_of_no_enabled_member_is_refused() -> None:
    code, _, err, _ = run(*DISABLE, recorder=Recorder(False))

    assert code == 1
    assert "no enabled staff member with that id in this business" in err


# ── Deployed environments (M10 PR 8, D11 (a)) ────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    ("argv", "outcome"),
    [(ADD, STAFF_ID), (ISSUE, IssuedLink(LINK_TOKEN, EXPIRES)), (DISABLE, True)],
    ids=["add", "issue-link", "disable"],
)
def test_member_commands_run_on_a_deployed_environment_with_an_actor(
    argv: tuple[str, ...], outcome: Outcome, environment: str
) -> None:
    code, _, err, recorder = run(
        *argv, environment=environment, owner_actor="shesha", recorder=Recorder(outcome)
    )

    assert (code, err) == (0, "")
    assert (recorder.environments, recorder.actors) == ([environment], ["shesha"])


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_requires_the_actor(environment: str) -> None:
    code, out, err, recorder = run(*ADD, environment=environment)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err.startswith("staff add refused: set VECTAPILOT_OWNER_ACTOR on a deployed environment")


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_environments_audit_as_local_unless_an_actor_is_set(environment: str) -> None:
    assert run(*ADD, environment=environment, recorder=(r := Recorder(STAFF_ID)))[0] == 0
    assert r.actors == ["local"]
    assert run(*ADD, environment=environment, owner_actor="ci-bot", recorder=(r := Recorder()))[0]
    assert r.actors == ["ci-bot"]


@pytest.mark.parametrize(
    "actor", ["q", f"{MARKER}@example.com", MARKER.upper(), f"two {MARKER}", MARKER * 5]
)
def test_an_actor_that_is_not_a_slug_is_refused_without_its_value(actor: str) -> None:
    # Never an e-mail (rule: no e-mails in owner_audit): the label is a lowercase slug.
    code, _, err, recorder = run(*ADD, owner_actor=actor)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "staff add refused: VECTAPILOT_OWNER_ACTOR is 2-40 lowercase letters, digits and single"
        " hyphens (never an e-mail)\n"
    )
    assert MARKER not in err.lower()


STAGING_TEMPLATE: Final = "deploy/env/staging.env"


@pytest.mark.parametrize(
    ("template", "origin", "message"),
    [
        (
            lambda environment: None,
            ORIGIN,
            f"no committed {STAGING_TEMPLATE} at HEAD: a deployed link's origin comes from its"
            " template",
        ),
        (
            with_origin(None),
            ORIGIN,
            f"{STAGING_TEMPLATE} sets no VECTAPILOT_STAFF_PUBLIC_ORIGIN yet (PR 14 writes it): no"
            " login link on this environment until then",
        ),
        (
            with_origin("http://staff.vectapilot.example"),
            ORIGIN,
            f"{STAGING_TEMPLATE}'s VECTAPILOT_STAFF_PUBLIC_ORIGIN must be an https origin",
        ),
        (
            with_origin("https://staff.vectapilot.example"),
            ORIGIN,
            f"VECTAPILOT_PUBLIC_ORIGIN differs from {STAGING_TEMPLATE}'s"
            " VECTAPILOT_STAFF_PUBLIC_ORIGIN",
        ),
        (
            lambda environment: b"VECTAPILOT_ENVIRONMENT=production\n",
            ORIGIN,
            f"{STAGING_TEMPLATE}: VECTAPILOT_ENVIRONMENT must name this file's environment",
        ),
    ],
    ids=["no template", "no origin in it", "http in it", "shell differs", "invalid template"],
)
def test_a_deployed_link_names_only_the_committed_staff_origin(
    template: Callable[[str], bytes | None], origin: str, message: str
) -> None:
    # zara's PR 8 review, S6: a typo or a stale shell can never send a member to another host.
    code, out, err, recorder = run(
        *ISSUE,
        environment="staging",
        owner_actor="shesha",
        public_origin=origin,
        template=template,
    )

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"staff issue-link refused: {message}\n"


def test_the_committed_staging_template_names_no_staff_origin_yet() -> None:
    # No real hostname is invented: on staging a link is refused until PR 14 writes the origin.
    from tests.tools.helpers import REPO_ROOT

    committed = (REPO_ROOT / STAGING_TEMPLATE).read_bytes()
    code, _, err, recorder = run(
        *ISSUE, environment="staging", owner_actor="shesha", template=lambda env: committed
    )

    assert (code, recorder.calls) == (1, [])
    assert "sets no VECTAPILOT_STAFF_PUBLIC_ORIGIN yet" in err


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_links_never_read_a_template(environment: str) -> None:
    code, _, err, _ = run(
        *ISSUE,
        environment=environment,
        recorder=Recorder(IssuedLink(LINK_TOKEN, EXPIRES)),
        template=lambda env: pytest.fail("read a template"),
    )

    assert (code, err) == (0, "")


def test_a_deployed_actor_named_local_is_refused() -> None:
    # zara's PR 8 review, N3: a deployed row must name someone, not the local default.
    code, _, err, recorder = run(*ADD, environment="production", owner_actor="local")

    assert (code, recorder.calls) == (1, [])
    assert err.startswith("staff add refused: set VECTAPILOT_OWNER_ACTOR on a deployed environment")


def test_a_failed_command_whose_audit_row_is_missing_fails_closed() -> None:
    from vectapilot_api.owner.audit import AuditUnwritten

    unwritten = AuditUnwritten("OSError, and the failed row could not be written to owner_audit")
    code, out, err, _ = run(*ADD, recorder=Recorder(error=unwritten))

    assert (code, out) == (1, "")
    assert err == f"staff add failed, nothing changed: {unwritten}\n"


# ── Refusals before any connection ───────────────────────────────────────────────────────────


def test_a_missing_environment_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # No default (as the sandbox reset): this command holds the owner's credential.
    monkeypatch.chdir(tmp_path)  # no `.env` here
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)

    code, _, err, recorder = run(*ADD, environment=None)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "staff add refused: set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production\n"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"public_origin": f"https://{MARKER}.example/path"},
        {"staff_link_lifetime_seconds": 3_601},
        {"staff_link_lifetime_seconds": 0},
    ],
    ids=["an origin with a path", "a lifetime over an hour", "no lifetime"],
)
def test_invalid_settings_are_refused_without_their_values(fields: dict[str, Any]) -> None:
    code, _, err, recorder = run(*ISSUE, **fields)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "staff issue-link refused: VECTAPILOT_PUBLIC_ORIGIN or"
        " VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS is not valid\n"
    )
    assert MARKER not in err


@pytest.mark.parametrize("business", ["Paws", "../etc", "x" * 41, MARKER.upper()])
def test_a_bad_business_id_is_refused(business: str) -> None:
    code, _, err, recorder = run("disable", "--business", business, "--staff", str(STAFF_ID))

    assert (code, recorder.calls) == (1, [])
    assert err == "staff disable refused: --business is not a valid business id\n"


@pytest.mark.parametrize("argv", [ISSUE, DISABLE], ids=["issue-link", "disable"])
def test_a_staff_id_that_is_not_a_uuid_is_refused(argv: tuple[str, ...]) -> None:
    code, _, err, recorder = run(*argv[:-1], MARKER)

    assert (code, recorder.calls) == (1, [])
    assert err.endswith("refused: --staff is not a staff id (a uuid)\n")
    assert MARKER not in err


def test_without_the_owners_url_nothing_runs() -> None:
    code, _, err, recorder = run(*ADD, url=None)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "staff add refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set\n"
    )


@pytest.mark.parametrize(
    "error",
    [
        DBAPIError("INSERT ... zqxmarker", {}, type("Orig", (Exception,), {"sqlstate": "23503"})()),
        OperationalError(f"SELECT {MARKER}", {}, OSError(MARKER)),
        OSError(MARKER),
    ],
    ids=["a foreign key", "a connection", "the network"],
)
def test_a_database_error_prints_its_type_and_sqlstate_only(error: BaseException) -> None:
    code, out, err, _ = run(*ADD, recorder=Recorder(error=error))

    assert (code, out) == (1, "")
    assert err.startswith("staff add failed, nothing changed: ")
    assert MARKER not in err
    if isinstance(error, DBAPIError) and not isinstance(error, OperationalError):
        assert err.endswith("DBAPIError (SQLSTATE 23503)\n")


# ── The process environment ──────────────────────────────────────────────────────────────────


def test_the_owner_url_comes_from_the_migration_setting_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no `.env` here
    monkeypatch.delenv("VECTAPILOT_MIGRATION_DATABASE_URL", raising=False)
    assert owner_url() is None

    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER)
    assert owner_url() == OWNER


def test_the_real_settings_read_the_process_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "ci")
    monkeypatch.setenv("VECTAPILOT_PUBLIC_ORIGIN", "http://localhost:8000")
    monkeypatch.delenv("VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS", raising=False)

    settings = StaffCliSettings()

    assert (settings.environment, settings.public_origin) == ("ci", "http://localhost:8000")
    assert settings.staff_link_lifetime_seconds == 900  # P1: 15 minutes


def test_the_module_runs_as_a_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "vectapilot_api.staff", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert "add" in done.stdout and "issue-link" in done.stdout and "disable" in done.stdout
