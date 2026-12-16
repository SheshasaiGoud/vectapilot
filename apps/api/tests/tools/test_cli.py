"""M5 PR 1: `python -m vectapilot_api.tools sandbox reset`, without a database.

The reset itself is replaced by a recorder; `test_sandbox_reset.py` runs the real one.
"""

import io
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy.exc import DBAPIError

from tests.tools.helpers import REPO_ROOT, SANDBOX_DIR, copy_sandbox
from vectapilot_api.tools.cli import ToolsCliSettings, find_sandbox_dir, main
from vectapilot_api.tools.config import SEED_FILE
from vectapilot_api.tools.sandbox import ResetCounts, SandboxRefused, SandboxSeed

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"


class Recorder:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, SandboxSeed]] = []
        self.environments: list[str] = []
        self.actors: list[str] = []
        self.error = error

    def __call__(self, url: str, seed: SandboxSeed, environment: str, actor: str) -> ResetCounts:
        self.calls.append((url, seed))
        self.environments.append(environment)
        self.actors.append(actor)
        if self.error is not None:
            raise self.error
        return ResetCounts(len(seed.slots), len(seed.bookings), len(seed.orders))


class Refusals:
    """Stands in for `owner.audit.record_refusal_now` (the real one: tests/owner)."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []
        self.error = error

    def __call__(self, url: str, environment: str, business: str, command: str, actor: str) -> None:
        self.calls.append((url, environment, business, command, actor))
        if self.error is not None:
            raise self.error


def run(
    *args: str,
    environment: str = "local",
    config_dir: Path | None = None,
    url: str | None = OWNER,
    reset: Recorder | None = None,
    refusals: Refusals | None = None,
    cwd: Path = SANDBOX_DIR,
    actor: str | None = None,
) -> tuple[int, str, str, Recorder]:
    recorder = reset or Recorder()
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["sandbox", "reset", *args],
        settings=lambda: ToolsCliSettings.model_validate(
            {"environment": environment, "tools_config_dir": config_dir, "owner_actor": actor}
        ),
        url=lambda: url,
        reset=recorder,
        refusal=refusals if refusals is not None else Refusals(),
        cwd=lambda: cwd,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recorder


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging"])
def test_a_reset_seeds_the_named_business(environment: str) -> None:
    code, out, err, recorder = run(
        "--business", "paws-and-co", environment=environment, actor="shesha"
    )

    assert (code, err) == (0, "")
    assert out == (
        "sandbox reset: paws-and-co: 12 slots, 3 bookings, 4 orders (synthetic seed);"
        " tool_audit untouched\n"
    )
    [(url, seed)] = recorder.calls
    assert url == OWNER and seed.business_id == "paws-and-co"
    # M10 PR 5: the engine reads the database's marker for the command's own environment.
    assert recorder.environments == [environment]
    assert recorder.actors == ["shesha"]  # M10 PR 8: written to owner_audit


def test_staging_requires_the_actor() -> None:
    code, out, err, recorder = run("--business", "paws-and-co", environment="staging")

    assert (code, out, recorder.calls) == (1, "", [])
    assert err.startswith("sandbox reset refused: set VECTAPILOT_OWNER_ACTOR")


def test_local_resets_are_audited_as_local() -> None:
    assert run("--business", "paws-and-co", reset=(recorder := Recorder()))[0] == 0
    assert recorder.actors == ["local"]


RESET_REFUSED: Final = "the sandbox reset runs only in local, test, ci and staging"


def test_production_is_refused_before_the_reset_and_the_refusal_audited() -> None:
    # D34 (a): no production seed. The refusal is one owner_audit row (M10 PR 8, D11 (a)).
    refusals = Refusals()
    code, out, err, recorder = run(
        "--business", "paws-and-co", environment="production", actor="shesha", refusals=refusals
    )

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"sandbox reset refused: {RESET_REFUSED} (owner_audit row written)\n"
    assert refusals.calls == [(OWNER, "production", "paws-and-co", "sandbox-reset", "shesha")]


@pytest.mark.parametrize(
    ("options", "tail"),
    [
        ({"url": None}, "; not audited: VECTAPILOT_MIGRATION_DATABASE_URL is not set"),
        ({}, "; not audited: MISMATCH"),
        ({}, "; and UNWRITTEN"),
    ],
    ids=["no owner url", "another environment's database", "the row cannot be written"],
)
def test_a_production_refusal_that_cannot_be_audited_says_so(
    options: dict[str, Any], tail: str
) -> None:
    from vectapilot_api.db import DeploymentMismatch
    from vectapilot_api.owner.audit import AuditUnwritten

    error = {"MISMATCH": DeploymentMismatch("MISMATCH"), "UNWRITTEN": AuditUnwritten("UNWRITTEN")}
    refusals = Refusals(next((e for k, e in error.items() if k in tail), None))
    code, out, err, recorder = run(
        "--business",
        "paws-and-co",
        environment="production",
        actor="shesha",
        refusals=refusals,
        **options,
    )

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"sandbox reset refused: {RESET_REFUSED}{tail}\n"


def test_a_database_marked_for_another_environment_is_refused() -> None:
    # M10 PR 5: `DeploymentMismatch` from the owner engine's connect check (the real one runs
    # against Postgres in tests/test_deployment_marker_db.py), printed as a refusal.
    from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch

    code, out, err, _ = run(
        "--business", "paws-and-co", reset=Recorder(DeploymentMismatch(DEPLOYMENT_MISMATCH))
    )

    assert (code, out) == (1, "")
    assert err == f"sandbox reset refused: {DEPLOYMENT_MISMATCH}\n"


def run_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environment: str | None
) -> tuple[int, str, list[str], Recorder]:
    """`main` with the real settings factory, in a folder without a `.env`: the guard reads the
    process environment itself (no injected settings)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VECTAPILOT_TOOLS_CONFIG_DIR", raising=False)
    if environment is None:
        monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", environment)
    asked: list[str] = []
    recorder = Recorder()
    err = io.StringIO()

    def url() -> str:
        asked.append("url")
        return OWNER

    code = main(
        ["sandbox", "reset", "--business", "paws-and-co", "--config-dir", str(SANDBOX_DIR)],
        url=url,
        reset=recorder,
        refusal=Refusals(),
        out=io.StringIO(),
        err=err,
    )
    return code, err.getvalue(), asked, recorder


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        # Production without an actor stops at the actor, before the owner URL is asked for.
        ("production", "set VECTAPILOT_OWNER_ACTOR on a deployed environment"),
        (None, "set VECTAPILOT_ENVIRONMENT to local, test, ci or staging"),  # fail closed
        ("demo", "set VECTAPILOT_ENVIRONMENT to local, test, ci or staging"),
    ],
)
def test_the_environment_guard_reads_the_real_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environment: str | None, message: str
) -> None:
    monkeypatch.delenv("VECTAPILOT_OWNER_ACTOR", raising=False)
    code, err, asked, recorder = run_from_the_environment(monkeypatch, tmp_path, environment)

    assert (code, asked, recorder.calls) == (1, [], [])
    assert err.startswith(f"sandbox reset refused: {message}")


def test_the_real_environment_lets_local_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The positive control for the guard above: the same path runs once the variable says local.
    code, err, asked, recorder = run_from_the_environment(monkeypatch, tmp_path, "local")

    assert (code, err, asked, len(recorder.calls)) == (0, "", ["url"], 1)
    assert ToolsCliSettings().environment == "local"


def test_an_invalid_config_dir_setting_is_refused() -> None:
    err = io.StringIO()
    code = main(
        ["sandbox", "reset", "--business", "paws-and-co"],
        settings=lambda: ToolsCliSettings.model_validate(
            {"environment": "local", "tools_config_dir": 5}
        ),
        url=lambda: OWNER,
        reset=Recorder(),
        refusal=Refusals(),
        err=err,
    )

    assert (code, err.getvalue()) == (
        1,
        "sandbox reset refused: VECTAPILOT_TOOLS_CONFIG_DIR is not valid\n",
    )


@pytest.mark.parametrize(
    ("args", "options", "message"),
    [
        (["--business", "Not A Business"], {}, "--business is not a valid business id"),
        (
            ["--business", "northwind-shop"],
            {},
            "northwind-shop has no sandbox in the tool configuration folder",
        ),
        (
            ["--business", "paws-and-co"],
            {"url": None},
            "VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set",
        ),
    ],
)
def test_refusals_name_the_rule(args: list[str], options: dict[str, Any], message: str) -> None:
    code, out, err, recorder = run(*args, **options)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"sandbox reset refused: {message}\n"


def test_an_invalid_folder_is_refused_whole(tmp_path: Path) -> None:
    folder = copy_sandbox(tmp_path / "sandbox")
    (folder / "sunrise-clinic" / SEED_FILE).unlink()  # another business's file

    code, _, err, recorder = run("--business", "paws-and-co", "--config-dir", str(folder))

    assert (code, recorder.calls) == (1, [])
    assert err == "sandbox reset refused: sunrise-clinic: missing seed.json\n"


def test_the_folder_comes_from_the_flag_then_the_setting_then_the_repository(
    tmp_path: Path,
) -> None:
    renamed = copy_sandbox(tmp_path / "a", {"paws-and-co": "paws-copy"})
    other = copy_sandbox(tmp_path / "b", {"paws-and-co": "paws-other"})

    assert run("--business", "paws-copy", "--config-dir", str(renamed), config_dir=other)[0] == 0
    assert run("--business", "paws-other", config_dir=other)[0] == 0
    assert run("--business", "paws-and-co", cwd=tmp_path)[0] == 1  # no data/sandbox above
    assert find_sandbox_dir(SANDBOX_DIR / "paws-and-co") == SANDBOX_DIR
    assert find_sandbox_dir(REPO_ROOT) == SANDBOX_DIR  # the folder itself, not only its parents
    assert find_sandbox_dir(tmp_path) is None


def test_a_database_error_prints_its_type_and_sqlstate_never_its_text() -> None:
    class Orig(Exception):
        sqlstate = "23505"

    error = DBAPIError("INSERT ...", {"label": "secret-row-value"}, Orig("Key (id)=(S-17)"))
    code, out, err, _ = run("--business", "paws-and-co", reset=Recorder(error))

    assert (code, out) == (1, "")
    assert err == "sandbox reset failed, nothing changed: DBAPIError (SQLSTATE 23505)\n"


def test_a_connection_error_is_reported_without_a_traceback() -> None:
    # The database is down: asyncpg raises an OSError, not an SQLAlchemyError.
    code, out, err, _ = run("--business", "paws-and-co", reset=Recorder(ConnectionRefusedError()))

    assert (code, out) == (1, "")
    assert err == "sandbox reset failed, nothing changed: ConnectionRefusedError\n"


def test_an_invalid_actor_is_refused_by_name() -> None:
    code, _, err, recorder = run("--business", "paws-and-co", actor="shesha@example.com")

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "sandbox reset refused: VECTAPILOT_OWNER_ACTOR is 2-40 lowercase letters, digits and"
        " single hyphens (never an e-mail)\n"
    )


def test_a_reset_whose_failed_row_cannot_be_written_fails_closed() -> None:
    from vectapilot_api.owner.audit import AuditUnwritten

    unwritten = AuditUnwritten("OSError, and the failed row could not be written to owner_audit")
    code, out, err, _ = run("--business", "paws-and-co", reset=Recorder(unwritten))

    assert (code, out) == (1, "")
    assert err == f"sandbox reset failed, nothing changed: {unwritten}\n"


def test_a_refusal_from_the_reset_itself_is_reported() -> None:
    code, _, err, _ = run("--business", "paws-and-co", reset=Recorder(SandboxRefused("fixed")))

    assert (code, err) == (1, "sandbox reset refused: fixed\n")


def test_arguments_are_required() -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["sandbox", "reset"], err=io.StringIO())
    assert exit_.value.code == 2
