"""`python -m vectapilot_api.deploy preflight` without a database (M10 PR 7): its refusals before
any connection, its report, its exit codes, and that nothing it prints names a URL or password."""

import io
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from vectapilot_api.deploy.checks import Finding, Status
from vectapilot_api.deploy.cli import PreflightSettings, Urls, main, report
from vectapilot_api.deploy.preflight import PreflightError, Target
from vectapilot_api.evalset.corpus import CorpusError

OWNER = "postgresql+asyncpg://vectapilot:owner-secret@db.example:5432/vectapilot?ssl=verify-full"
APP = "postgresql+asyncpg://vectapilot_app:app-secret@db.example:5432/vectapilot?ssl=verify-full"
PLAIN_OWNER = OWNER.removesuffix("?ssl=verify-full")
PLAIN_APP = APP.removesuffix("?ssl=verify-full")
SECRETS = ("owner-secret", "app-secret", "db.example")


def settings(**fields: object) -> Callable[[], PreflightSettings]:
    values: dict[str, object] = {"environment": "staging"} | fields
    return lambda: PreflightSettings(_env_file=None, **values)  # type: ignore[arg-type]


def no_environment() -> PreflightSettings:
    return PreflightSettings(_env_file=None)


def run_cli(
    argv: list[str],
    *,
    cli_settings: Callable[[], PreflightSettings] | None = None,
    urls: Urls | None = (OWNER, APP),
    findings: list[Finding] | Exception | None = None,
) -> tuple[int, str, str, list[Target]]:
    out, err = io.StringIO(), io.StringIO()
    targets: list[Target] = []

    def run(owner_url: str, app_url: str, target: Target) -> list[Finding]:
        assert (owner_url, app_url) == urls
        targets.append(target)
        if isinstance(findings, Exception):
            raise findings
        return findings or [Finding("server version", Status.OK, "PostgreSQL major 18")]

    code = main(
        argv,
        settings=cli_settings or settings(),
        urls=lambda: urls,
        run=run,
        out=out,
        err=err,
    )
    text = out.getvalue() + err.getvalue()
    for secret in SECRETS:
        assert secret not in text
    return code, out.getvalue(), err.getvalue(), targets


def test_no_environment_is_refused_before_any_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT")  # tests/conftest.py sets it for every test
    code, _, err, targets = run_cli(["preflight"], cli_settings=no_environment)

    assert (code, targets) == (1, [])
    assert err.startswith("preflight refused: set VECTAPILOT_ENVIRONMENT")


def test_the_settings_need_an_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT")
    with pytest.raises(ValidationError):
        no_environment()


def test_missing_urls_are_refused() -> None:
    code, _, err, targets = run_cli(["preflight"], urls=None)

    assert (code, targets) == (1, [])
    assert "VECTAPILOT_DATABASE_URL" in err


@pytest.mark.parametrize(
    ("app", "problem"),
    [
        (OWNER, "VECTAPILOT_DATABASE_URL must log in as vectapilot_app"),
        (
            APP.replace("/vectapilot?", "/other?"),
            "both database URLs must point to the same",
        ),
    ],
)
def test_an_api_url_for_another_role_or_database_is_refused(app: str, problem: str) -> None:
    code, _, err, targets = run_cli(["preflight"], urls=(OWNER, app))

    assert (code, targets) == (1, [])
    assert problem in err


@pytest.mark.parametrize(
    ("environment", "urls"),
    [
        ("staging", (PLAIN_OWNER, PLAIN_APP)),  # no TLS on a deployed target
        ("production", (OWNER.replace("verify-full", "require"), APP)),  # TLS, not verified
        ("local", (PLAIN_OWNER, PLAIN_APP)),  # a remote host from a local shell (N3)
    ],
)
def test_the_transport_rule_refuses_before_any_connection(
    environment: str, urls: tuple[str, str]
) -> None:
    """M10 PR 6 (D15 (a')): the preflight carries the owner URL like provisioning does, so the
    same rule applies first: verify-full outside local, test and ci; a local host inside."""
    code, _, err, targets = run_cli(
        ["preflight"], cli_settings=settings(environment=environment), urls=urls
    )

    assert (code, targets) == (1, [])
    assert err.startswith("preflight refused: ")


def test_an_embedding_model_the_catalog_refuses_is_refused() -> None:
    code, _, err, targets = run_cli(
        ["preflight"], cli_settings=settings(embeddings_model="no-such-model")
    )

    assert (code, targets) == (1, [])
    assert "embeddings_model" in err


def test_the_target_carries_mode_stage_model_and_corpus(tmp_path: Path) -> None:
    code, _, _, [target] = run_cli(
        ["preflight", "--mode", "rollback", "--after-migrate"],
        cli_settings=settings(environment="production", corpus_dir=tmp_path),
    )

    assert code == 0
    assert (target.environment, target.mode, target.after_migrate) == (
        "production",
        "rollback",
        True,
    )
    assert target.corpus_dir == tmp_path
    assert target.model  # the catalog's default for the fake provider


def test_the_mode_defaults_to_deploy() -> None:
    _, _, _, [target] = run_cli(["preflight"])
    assert (target.mode, target.after_migrate) == ("deploy", False)


def test_an_unknown_mode_is_an_argument_error() -> None:
    with pytest.raises(SystemExit) as exited:
        run_cli(["preflight", "--mode", "forward"])
    assert exited.value.code == 2


@pytest.mark.parametrize(
    ("statuses", "code"),
    [
        ([Status.OK, Status.INFO], 0),
        ([Status.OK, Status.WARN, Status.PENDING], 0),
        ([Status.OK, Status.MISS], 1),
    ],
)
def test_any_miss_exits_1_and_the_status_line_says_why(statuses: list[Status], code: int) -> None:
    findings = [Finding(f"check {i}", status, "detail") for i, status in enumerate(statuses)]

    got, out, _, _ = run_cli(["preflight"], findings=findings)

    assert got == code
    *lines, last = out.splitlines()
    assert lines[0] == "preflight: staging, mode deploy"
    assert last.startswith("preflight refused:" if code else "preflight passed:")


@pytest.mark.parametrize(
    "error",
    [CorpusError("paws/manifest.json is not valid"), PreflightError("could not log in")],
)
def test_a_corpus_or_preflight_error_is_a_refusal(error: Exception) -> None:
    code, out, err, _ = run_cli(["preflight"], findings=error)

    assert (code, out) == (1, "")
    assert err == f"preflight refused: {error}\n"


def test_a_database_error_prints_its_class_and_sqlstate_only() -> None:
    orig = type("Orig", (Exception,), {"sqlstate": "57014"})("statement text owner-secret")
    error = OperationalError("SELECT secret", {}, orig)

    code, out, err, _ = run_cli(["preflight"], findings=error)

    assert (code, out) == (1, "")
    assert err == "preflight failed, nothing changed: OperationalError (SQLSTATE 57014)\n"


def test_the_report_counts_and_asks_for_a_second_run_when_pending() -> None:
    findings = [
        Finding("a", Status.MISS, "x"),
        Finding("b", Status.WARN, "y"),
        Finding("c", Status.PENDING, "z"),
    ]

    text = report(findings, "staging", "deploy", after=False)

    assert text.splitlines() == [
        "preflight: staging, mode deploy",
        "miss    a: x",
        "warn    b: y",
        "pending c: z",
        "preflight refused: 1 miss(es), 1 warning(s), 1 pending; run again with --after-migrate"
        " after the upgrade",
    ]
    assert report([], "production", "rollback", after=True).splitlines() == [
        "preflight: production, mode rollback, after migrate",
        "preflight passed: 0 miss(es), 0 warning(s), 0 pending",
    ]


def test_the_module_entry_point_runs_main() -> None:
    entry = Path(__file__).resolve().parents[2] / "src" / "vectapilot_api" / "deploy"
    assert "from vectapilot_api.deploy.cli import main" in (entry / "__main__.py").read_text()
