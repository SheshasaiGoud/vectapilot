"""`python -m vectapilot_api.retention purge` without a database (M10 PR 11): the refusals before
any connection, the report (counts and fixed text only) and the exit codes. The run itself is
replaced; tests/canary/test_purge_role.py runs it under the real role."""

import io
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import Secret

from tests.retention.helpers import corpus_copy, retention_copy, retention_file
from vectapilot_api.config import Environment
from vectapilot_api.db import DeploymentMismatch
from vectapilot_api.retention import cli
from vectapilot_api.retention.cli import PurgeJobSettings, main
from vectapilot_api.retention.purge import (
    COUNTED_TABLES,
    PURGE_ROLE_TABLES,
    ROLE_REFUSED,
    BusinessResult,
    Hold,
    Outcome,
    PurgeRoleRefused,
    PurgeTarget,
)

PURGE_URL: Final = "postgresql+asyncpg://vectapilot_purge:not-a-real-secret@127.0.0.1:1/vectapilot"
OWNER_URL: Final = "postgresql+asyncpg://vectapilot:not-a-real-secret@127.0.0.1:1/vectapilot"


@pytest.fixture(autouse=True)
def no_other_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests simulate a deployed job, which refuses the owner's and the app's URLs (zara's
    S2); CI's database jobs and a developer's shell export `VECTAPILOT_DATABASE_URL`, so each test
    starts without them and sets one only where it means to."""
    for name in [k for k in os.environ if k.upper() in cli.OTHER_URLS]:
        monkeypatch.delenv(name)


class Recorded:
    def __init__(self, results: Sequence[BusinessResult] | BaseException | None = None) -> None:
        self.results = results
        self.calls: list[tuple[str, tuple[PurgeTarget, ...], bool, str]] = []

    def __call__(
        self, url: str, targets: Sequence[PurgeTarget], dry_run: bool, environment: Environment
    ) -> tuple[BusinessResult, ...]:
        self.calls.append((url, tuple(targets), dry_run, environment))
        if isinstance(self.results, BaseException):
            raise self.results
        if self.results is None:
            return tuple(
                BusinessResult(t.business_id, Outcome.HELD, hold=Hold(None, file=True))
                if t.held
                else BusinessResult(
                    t.business_id,
                    Outcome.DRY_RUN if dry_run else Outcome.PURGED,
                    dict.fromkeys(COUNTED_TABLES, 1),
                )
                for t in targets
            )
        return tuple(self.results)


def job(tmp_path: Path, **changes: Any) -> PurgeJobSettings:
    values: dict[str, Any] = {
        "environment": "staging",
        "purge_database_url": Secret(PURGE_URL),
        "corpus_dir": corpus_copy(tmp_path / "corpus"),
        "retention_config_dir": retention_copy(tmp_path / "retention"),
    } | changes
    return PurgeJobSettings.model_construct(**values)


def run(
    tmp_path: Path,
    argv: Sequence[str] = ("purge",),
    recorded: Recorded | None = None,
    **changes: Any,
) -> tuple[int, str, str, Recorded]:
    out, err = io.StringIO(), io.StringIO()
    recorded = recorded or Recorded()
    settings = job(tmp_path, **changes)
    code = main(list(argv), settings=lambda: settings, run=recorded, out=out, err=err)
    return code, out.getvalue(), err.getvalue(), recorded


def test_a_purge_runs_every_configured_business_as_the_purge_role(tmp_path: Path) -> None:
    code, out, err, recorded = run(tmp_path)

    assert (code, err) == (0, "")
    [(url, targets, dry_run, environment)] = recorded.calls
    assert (url, dry_run, environment) == (PURGE_URL, False, "staging")
    assert targets == (PurgeTarget("paws-and-co"), PurgeTarget("sunrise-clinic"))
    lines = out.splitlines()
    assert lines[0] == "retention purge (as vectapilot_purge): 2 configured business(es)"
    assert lines[1].startswith("paws-and-co: expired rows deleted: trace_spans 1, ")
    # E3b: the deletes, then the hand-offs whose text was blanked (never deleted).
    assert lines[1].endswith(", extractions 1; expired hand-offs' text blanked: handoffs 1")
    assert lines[-1] == (
        "extractions go with their fields and review decisions; hand-offs keep every column but"
        " their text; unexpired rows untouched; tool_audit and owner_audit never touched"
    )
    assert "not-a-real-secret" not in out


def test_a_dry_run_says_so(tmp_path: Path) -> None:
    code, out, _, recorded = run(tmp_path, ("purge", "--dry-run"))

    assert code == 0
    assert recorded.calls[0][2] is True
    assert "paws-and-co: expired rows a purge would delete: " in out
    assert "; expired hand-offs' text a purge would blank: handoffs 1" in out
    assert out.splitlines()[-1] == "dry run: rolled back, nothing changed"


def file_held_folder(tmp_path: Path) -> Path:
    return retention_copy(
        tmp_path / "held",
        {
            "paws-and-co": retention_file("paws-and-co", m11_window_open=True),
            "sunrise-clinic": retention_file("sunrise-clinic"),
        },
    )


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_a_file_held_business_is_reported_and_exit_stays_0_locally(
    tmp_path: Path, environment: str
) -> None:
    code, out, _, recorded = run(
        tmp_path, retention_config_dir=file_held_folder(tmp_path), environment=environment
    )

    assert code == 0
    assert recorded.calls[0][1][0] == PurgeTarget("paws-and-co", held=True)
    assert "paws-and-co: held, an M11 window is open (retention file): nothing sent" in out


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_business_held_by_its_file_only_exits_1_until_the_database_holds_it(
    tmp_path: Path, environment: str
) -> None:
    # Ledger N10, Q-N10-3 (a), a deliberate change from PR 11 (which exited 0 here): the file's
    # hold does not bind an older image's purge, so the alert fires until the owner opens the
    # database hold. Still held: nothing is sent.
    code, out, err, _ = run(
        tmp_path, retention_config_dir=file_held_folder(tmp_path), environment=environment
    )

    assert (code, err) == (1, "")
    assert (
        "paws-and-co: held by the retention file only: not rollback-safe; run owner m11-hold"
        " open --business paws-and-co: nothing sent"
    ) in out.splitlines()
    assert "sunrise-clinic: expired rows deleted: " in out  # the other business still purged


@pytest.mark.parametrize(
    ("hold", "line"),
    [
        (Hold(3, file=False), "held, an M11 window is open (database hold, 3 days): nothing sent"),
        (Hold(1, file=False), "held, an M11 window is open (database hold, 1 day): nothing sent"),
        (
            Hold(0, file=True),
            "held, an M11 window is open (database hold, 0 days, and retention file): nothing sent",
        ),
        (
            Hold(30, file=False),
            "held, an M11 window is open (database hold, 30 days): nothing sent",
        ),
        (
            Hold(31, file=True),
            "held, an M11 window is open (database hold, 31 days, and retention file): nothing"
            " sent; open longer than 30 days: review it (runbook 8.3)",
        ),
    ],
    ids=["database", "one-day", "both", "at-30", "past-30"],
)
@pytest.mark.parametrize("environment", ["local", "staging", "production"])
def test_a_database_hold_names_its_source_and_age_and_exits_0(
    tmp_path: Path, hold: Hold, line: str, environment: str
) -> None:
    results = (
        BusinessResult("paws-and-co", Outcome.HELD, hold=hold),
        BusinessResult("sunrise-clinic", Outcome.PURGED, dict.fromkeys(COUNTED_TABLES, 0)),
    )

    code, out, _, _ = run(tmp_path, recorded=Recorded(results), environment=environment)

    assert code == 0  # Q-N10-5 (a): no cap; the age is reported, never a failure
    assert f"paws-and-co: {line}" in out.splitlines()


def test_a_held_result_without_its_source_fails_closed_when_deployed(tmp_path: Path) -> None:
    held = (BusinessResult("paws-and-co", Outcome.HELD),)

    deployed, out, _, _ = run(tmp_path / "deployed", recorded=Recorded(held))
    local, local_out, _, _ = run(tmp_path / "local", recorded=Recorded(held), environment="local")

    assert (deployed, local) == (1, 0)
    assert "held by the retention file only" in out
    assert "(retention file): nothing sent" in local_out


def test_a_dry_run_reports_a_hold_the_same_way(tmp_path: Path) -> None:
    results = (BusinessResult("paws-and-co", Outcome.HELD, hold=Hold(2, file=False)),)

    code, out, _, _ = run(tmp_path, ("purge", "--dry-run"), recorded=Recorded(results))

    assert code == 0
    assert "paws-and-co: held, an M11 window is open (database hold, 2 days): nothing sent" in out
    assert out.splitlines()[-1] == "dry run: rolled back, nothing changed"


def test_a_failed_business_is_reported_with_its_class_and_exits_1(tmp_path: Path) -> None:
    results = (
        BusinessResult("paws-and-co", Outcome.FAILED, failure="OperationalError (SQLSTATE 57014)"),
        BusinessResult("sunrise-clinic", Outcome.PURGED, dict.fromkeys(PURGE_ROLE_TABLES, 0)),
    )

    code, out, _, _ = run(tmp_path, recorded=Recorded(results))

    assert code == 1
    assert "paws-and-co: failed, rolled back: OperationalError (SQLSTATE 57014)" in out
    assert "sunrise-clinic: expired rows deleted: trace_spans 0" in out
    # a result without a hand-off count reads 0, never a missing key
    assert "sunrise-clinic: expired rows deleted: " in out and "blanked: handoffs 0" in out


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"environment": "development"}, "does not run in this environment"),
        ({"purge_database_url": None}, "VECTAPILOT_PURGE_DATABASE_URL (the purge role's URL)"),
        ({"purge_database_url": Secret(OWNER_URL)}, "must log in as vectapilot_purge"),
        ({"corpus_dir": None}, "VECTAPILOT_CORPUS_DIR"),
        ({"retention_config_dir": None}, "a purge needs the retention configuration folder"),
    ],
    ids=["environment", "no-url", "owner-url", "no-corpus", "no-retention"],
)
def test_refusals_come_before_any_connection(
    tmp_path: Path, changes: dict[str, Any], expected: str
) -> None:
    code, out, err, recorded = run(tmp_path, **changes)

    assert (code, out, recorded.calls) == (1, "", [])
    assert err.startswith("retention purge refused: ")
    assert expected in err
    assert "not-a-real-secret" not in err


@pytest.mark.parametrize(
    "refusal",
    [PurgeRoleRefused(ROLE_REFUSED), DeploymentMismatch("marked for another environment")],
    ids=["role", "marker"],
)
def test_a_refusal_after_connecting_exits_1_without_a_report(
    tmp_path: Path, refusal: BaseException
) -> None:
    code, out, err, _ = run(tmp_path, recorded=Recorded(refusal))

    assert (code, out) == (1, "")
    assert str(refusal) in err


def test_settings_that_do_not_validate_are_refused_with_fixed_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "nowhere")
    out, err = io.StringIO(), io.StringIO()

    code = main(["purge"], run=Recorded(), out=out, err=err)

    assert (code, out.getvalue()) == (1, "")
    assert "set VECTAPILOT_ENVIRONMENT" in err.getvalue()


def test_the_settings_read_the_purge_url_never_the_owners(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "ci")
    monkeypatch.setenv("VECTAPILOT_PURGE_DATABASE_URL", PURGE_URL)
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER_URL)

    settings = PurgeJobSettings()

    assert settings.purge_database_url is not None
    assert str(settings.purge_database_url.get_secret_value()) == PURGE_URL
    assert "migration_database_url" not in PurgeJobSettings.model_fields
    assert "database_url" not in PurgeJobSettings.model_fields


def test_invalid_arguments_exit_2() -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["purge", "--everything"], run=Recorded())

    assert stopped.value.code == 2


def test_the_real_run_disposes_its_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed: list[bool] = []

    class Engine:
        def connect(self) -> object:  # pragma: no cover (the check is replaced)
            raise AssertionError

        async def dispose(self) -> None:
            disposed.append(True)

    def fake_engine(url: str, *, environment: str) -> Engine:
        assert (url, environment) == (PURGE_URL, "staging")
        return Engine()

    async def fake_purge(
        transactions: Any, targets: Any, *, dry_run: bool, timeouts: bool
    ) -> tuple[BusinessResult, ...]:
        assert (dry_run, timeouts) == (True, True)  # staging has bounds
        return ()

    checked: list[tuple[object, bool]] = []

    async def fake_check(connect: object, *, timeouts: bool) -> None:
        checked.append((connect, timeouts))

    monkeypatch.setattr(cli, "create_command_engine", fake_engine)
    monkeypatch.setattr(cli, "purge_businesses", fake_purge)
    monkeypatch.setattr(cli, "check_role_once", fake_check)

    assert cli.run_purge(PURGE_URL, (), True, "staging") == ()
    assert disposed == [True]
    assert len(checked) == 1 and checked[0][1] is True  # once, before the loop (zara N4)


def test_a_refused_role_check_disposes_and_purges_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed: list[bool] = []
    purged: list[object] = []

    class Engine:
        def connect(self) -> object:  # pragma: no cover (the check is replaced)
            raise AssertionError

        async def dispose(self) -> None:
            disposed.append(True)

    async def refused(connect: object, *, timeouts: bool) -> None:
        raise PurgeRoleRefused(ROLE_REFUSED)

    async def fake_purge(*args: object, **kwargs: object) -> tuple[BusinessResult, ...]:
        purged.append(args)  # pragma: no cover (never reached)
        return ()  # pragma: no cover

    monkeypatch.setattr(cli, "create_command_engine", lambda url, environment: Engine())
    monkeypatch.setattr(cli, "check_role_once", refused)
    monkeypatch.setattr(cli, "purge_businesses", fake_purge)

    with pytest.raises(PurgeRoleRefused):
        cli.run_purge(PURGE_URL, (PurgeTarget("paws-and-co"),), False, "staging")
    assert (disposed, purged) == ([True], [])


# ── zara S2: no owner or app URL in a deployed purge job's environment ───────────────────────


@pytest.mark.parametrize(
    "name",
    [
        "VECTAPILOT_MIGRATION_DATABASE_URL",
        "vectapilot_migration_database_url",
        "VECTAPILOT_DATABASE_URL",
        "Vectapilot_Database_Url",
        "VECTAPILOT_RESTORED_DATABASE_URL",  # ledger N7: the row count's second owner URL
        "vectapilot_restored_database_url",
    ],
)
@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_job_refuses_the_owners_or_the_apps_url_before_connecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, environment: str
) -> None:
    for other in [k for k in os.environ if k.upper() in cli.OTHER_URLS]:
        monkeypatch.delenv(other)
    code, _, _, recorded = run(tmp_path / "control", environment=environment)
    assert code == 0  # positive control: without them the job runs
    monkeypatch.setenv(name, OWNER_URL)

    code, out, err, recorded = run(tmp_path / "refused", environment=environment)

    assert (code, out, recorded.calls) == (1, "", [])
    assert err == f"retention purge refused: {cli.OTHER_URLS_REFUSED}\n"
    assert "not-a-real-secret" not in err


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_locally_the_other_urls_may_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER_URL)

    code, _, _, recorded = run(tmp_path, environment=environment)

    assert code == 0 and len(recorded.calls) == 1
