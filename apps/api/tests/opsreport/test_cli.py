"""`python -m vectapilot_api.opsreport report` (M9 PR 4, `opsreport.cli`): unit, with the database
read, git and the clock replaced. Nothing here connects to Postgres or reads a `.env` file.
"""

import asyncio
import inspect
import io
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from tests.opsreport.fixtures import (
    BUSINESS,
    OTHER_BUSINESS,
    pending_costs,
    pending_interval,
    rows_of,
    trace_id,
    turn,
)
from vectapilot_api.config import Settings
from vectapilot_api.db import UnsafeDatabaseRole
from vectapilot_api.llm_cli import GitError, GitInfo
from vectapilot_api.opsreport import cli
from vectapilot_api.opsreport.cli import CONFIG_KEYS, REPORT_DIR, OpsReportSettings, main
from vectapilot_api.opsreport.conversation import conversation_costs
from vectapilot_api.opsreport.interval import session_latency_interval
from vectapilot_api.opsreport.reader import (
    DEFAULT_ROW_CAP,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    RowCapExceeded,
)
from vectapilot_api.opsreport.rows import ConfirmedTraceRow, ReportRows, ReportWindow, RowShapeError

APP_URL = "postgresql+asyncpg://vectapilot_app:app-password@127.0.0.1:5432/vectapilot"
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
ARGS = ["report", "--business", BUSINESS, "--since", "2026-12-01T00:00Z"]


def settings() -> OpsReportSettings:
    fields: dict[str, Any] = {"database_url": APP_URL}
    return OpsReportSettings(_env_file=None, **fields)


class Run:
    """`main` with fakes, and what it printed and was asked."""

    def __init__(self, tmp_path: Path, rows: ReportRows | None = None) -> None:
        self.root = tmp_path
        self.rows = rows if rows is not None else rows_of([turn(1, session_n=1, ms=50.0)])
        self.reads: list[tuple[str, str, ReportWindow]] = []
        self.environments: list[str] = []
        self.out = io.StringIO()
        self.err = io.StringIO()

    def read(
        self, url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        self.reads.append((url, business_id, window))
        self.environments.append(environment)
        return self.rows

    def git(self) -> GitInfo:
        return GitInfo(root=self.root, commit="abc1234", uncommitted_changes=False)

    def __call__(self, argv: list[str], **fakes: Any) -> int:
        options: dict[str, Any] = {
            "settings": settings,
            "read": self.read,
            "git": self.git,
            "clock": lambda: NOW,
            "costs": pending_costs,
            "interval": pending_interval,
            "out": self.out,
            "err": self.err,
        } | fakes
        return main(argv, **options)


def folder(tmp_path: Path) -> Path:
    return tmp_path / REPORT_DIR / BUSINESS / "20261202T100000Z"


def test_writes_both_files_into_the_git_ignored_folder(tmp_path: Path) -> None:
    run = Run(tmp_path)

    assert run(ARGS) == 0

    written = folder(tmp_path)
    assert sorted(p.name for p in written.iterdir()) == ["summary.json", "summary.md"]
    assert str(REPORT_DIR) == "evals/reports/tmp/opsreport"
    data = json.loads((written / "summary.json").read_text("utf-8"))
    assert data["header"]["business_id"] == BUSINESS
    assert data["header"]["report_commit"] == "abc1234"
    assert data["header"]["configuration"]["rag_retrieval_mode"] == "vector"
    assert "pending H1" in (written / "summary.md").read_text("utf-8")
    assert "cost per conversation is pending H1" in run.out.getvalue()
    assert run.err.getvalue() == ""


def test_reads_as_the_app_role_for_the_window_until_now_by_default(tmp_path: Path) -> None:
    run = Run(tmp_path)

    run(ARGS)

    ((url, business_id, window),) = run.reads
    assert (url, business_id) == (APP_URL, BUSINESS)
    assert (window.since, window.until) == (datetime(2026, 12, 1, tzinfo=UTC), NOW)


def test_an_explicit_until_is_used(tmp_path: Path) -> None:
    run = Run(tmp_path)

    run([*ARGS, "--until", "2026-12-01T12:00+05:30"])

    assert run.reads[0][2].until == datetime(2026, 12, 1, 6, 30, tzinfo=UTC)


def test_says_when_the_intervals_are_pending_h2(tmp_path: Path) -> None:
    # A stand-in that raises as H2's stub did (H2 is written since 2026-12-08: the next test).
    run = Run(tmp_path, rows_of([turn(i, session_n=i, ms=float(i)) for i in range(1, 21)]))

    assert run(ARGS) == 0

    assert "intervals are pending H2" in run.out.getvalue()


def test_with_h2_itself_the_intervals_are_written_and_nothing_is_pending_h2(
    tmp_path: Path,
) -> None:
    # Synthetic test values: twenty turns of 1..20 ms, one session each.
    run = Run(tmp_path, rows_of([turn(i, session_n=i, ms=float(i)) for i in range(1, 21)]))

    assert run(ARGS, interval=session_latency_interval) == 0

    written = folder(tmp_path)
    data = json.loads((written / "summary.json").read_text("utf-8"))
    markdown = (written / "summary.md").read_text("utf-8")
    first = data["latency"]["cells"][0]
    assert (first["dimension"], first["interval"]["status"]) == ("all", "computed")
    assert data["header"]["bootstrap"] == {
        "seed": "20261201",
        "resamples": "2000",
        "confidence": "19/20",
    }
    assert "undercovers at small n" in markdown and "pending H2" not in markdown
    assert "pending H2" not in run.out.getvalue()


def test_the_files_hold_no_trace_or_session_id(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run(ARGS)

    written = "".join(p.read_text("utf-8") for p in folder(tmp_path).iterdir())

    assert trace_id(1) not in written
    assert "00000000-0000-0000-0000-000000000001" not in written


def refused(run: Run, argv: list[str], **fakes: Any) -> str:
    assert run(argv, **fakes) == 1
    assert run.out.getvalue() == ""
    return run.err.getvalue()


def no_url() -> OpsReportSettings:
    raise ValidationError.from_exception_data("OpsReportSettings", [])


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["report", "--business", "Not Valid", "--since", "2026-12-01T00:00Z"], "not a valid"),
        (["report", "--business", BUSINESS, "--since", "2026-12-01T00:00"], "UTC offset"),
        (["report", "--business", BUSINESS, "--since", "yesterday"], "UTC offset"),
        ([*ARGS, "--until", "2026-11-30T00:00Z"], "end after it starts"),
    ],
)
def test_bad_arguments_are_refused_before_any_read(
    tmp_path: Path, argv: list[str], message: str
) -> None:
    run = Run(tmp_path)

    assert message in refused(run, argv)
    assert run.reads == []


def test_without_the_app_url_it_refuses(tmp_path: Path) -> None:
    run = Run(tmp_path)

    assert "VECTAPILOT_DATABASE_URL" in refused(run, ARGS, settings=no_url)
    assert run.reads == []


def test_outside_a_repository_it_refuses(tmp_path: Path) -> None:
    def no_git() -> GitInfo:
        raise GitError("no repository")

    run = Run(tmp_path)

    assert "inside the repository" in refused(run, ARGS, git=no_git)
    assert run.reads == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (UnsafeDatabaseRole("superuser"), "connect as vectapilot_app"),
        (RowCapExceeded("trace_spans: more than 2 rows in the window"), "trace_spans: more than"),
        (RowShapeError("llm_calls.cost_usd: not a finite Decimal"), "llm_calls.cost_usd"),
    ],
)
def test_read_failures_are_refused_with_their_own_words(
    tmp_path: Path, error: Exception, message: str
) -> None:
    def failing(url: str, business_id: str, window: ReportWindow, environment: str) -> ReportRows:
        raise error

    assert message in refused(Run(tmp_path), ARGS, read=failing)


def test_a_database_marked_for_another_environment_is_refused(tmp_path: Path) -> None:
    # M10 PR 5: the reader's engine reads the deployment marker on connect.
    from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch

    def marked(url: str, business_id: str, window: ReportWindow, environment: str) -> ReportRows:
        raise DeploymentMismatch(DEPLOYMENT_MISMATCH)

    assert (
        refused(Run(tmp_path), ARGS, read=marked) == f"opsreport refused: {DEPLOYMENT_MISMATCH}\n"
    )
    assert not (tmp_path / REPORT_DIR).exists()


def test_the_read_runs_for_the_settings_environment(tmp_path: Path) -> None:
    run = Run(tmp_path)
    assert run(ARGS) == 0, run.err.getvalue()
    assert run.environments == [settings().environment]


class DriverError(Exception):
    sqlstate = "57014"


def test_a_database_error_prints_its_type_and_sqlstate_never_its_text(tmp_path: Path) -> None:
    def failing(url: str, business_id: str, window: ReportWindow, environment: str) -> ReportRows:
        raise OperationalError("SELECT secret-statement", {}, DriverError("secret-detail"))

    message = refused(Run(tmp_path), ARGS, read=failing)

    assert "OperationalError (SQLSTATE 57014)" in message
    assert "secret" not in message and APP_URL not in message


def test_rows_of_another_business_are_refused(tmp_path: Path) -> None:
    run = Run(tmp_path, rows_of([turn(1, session_n=1, ms=1.0, business=OTHER_BUSINESS)]))

    assert "another business" in refused(run, ARGS)
    assert not (tmp_path / REPORT_DIR).exists()


def test_an_existing_folder_is_never_overwritten(tmp_path: Path) -> None:
    folder(tmp_path).mkdir(parents=True)

    assert "already exists" in refused(Run(tmp_path), ARGS)
    assert list(folder(tmp_path).iterdir()) == []


@pytest.mark.anyio
async def test_the_read_opens_the_app_engine_and_disposes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class Engine:
        disposed = False

        async def dispose(self) -> None:
            Engine.disposed = True

    def engine(url: str, **options: object) -> Engine:
        seen["engine"] = (url, options)
        return Engine()

    async def read(database: Any, business_id: str, window: ReportWindow, **kw: Any) -> ReportRows:
        seen["read"] = (type(database).__name__, business_id, kw)
        return ReportRows()

    monkeypatch.setattr(cli, "create_api_engine", engine)
    monkeypatch.setattr(cli, "read_report_rows", read)
    window = ReportWindow(since=datetime(2026, 12, 1, tzinfo=UTC), until=NOW)

    assert await cli._read_async(APP_URL, BUSINESS, window, "local") == ReportRows()

    # M10 PR 5: the engine reads the database's marker for the command's own environment.
    assert seen["engine"] == (
        APP_URL,
        {"environment": "local", "pool_size": 1, "max_overflow": 0},
    )
    assert seen["read"] == (
        "Database",
        BUSINESS,
        {
            "include_cost": True,  # the owner CLI reads cost; PR 6's route does not (zara 4)
            "row_cap": DEFAULT_ROW_CAP,
            "statement_timeout_ms": DEFAULT_STATEMENT_TIMEOUT_MS,
        },
    )
    assert Engine.disposed


@pytest.mark.anyio
async def test_a_read_past_its_backstop_stops_and_still_disposes_the_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disposed: list[bool] = []

    class Engine:
        async def dispose(self) -> None:
            disposed.append(True)

    async def hanging(*args: Any, **kw: Any) -> ReportRows:
        await asyncio.sleep(5)
        return ReportRows()

    monkeypatch.setattr(cli, "create_api_engine", lambda url, **options: Engine())
    monkeypatch.setattr(cli, "read_report_rows", hanging)
    monkeypatch.setattr(cli, "READ_TIMEOUT_S", 0.01)
    window = ReportWindow(since=datetime(2026, 12, 1, tzinfo=UTC), until=NOW)

    with pytest.raises(TimeoutError):
        await cli._read_async(APP_URL, BUSINESS, window, "local")

    assert disposed == [True]


def test_a_read_past_its_backstop_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    def slow(url: str, business_id: str, window: ReportWindow, environment: str) -> ReportRows:
        raise TimeoutError

    message = refused(Run(tmp_path), ARGS, read=slow)

    assert message == "opsreport refused: the read took longer than 300 s: narrow the window\n"
    assert not (tmp_path / REPORT_DIR).exists()


def test_the_settings_read_the_environment_with_the_apis_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no `.env` here
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", APP_URL)
    for key in CONFIG_KEYS:
        monkeypatch.delenv(f"VECTAPILOT_{key.upper()}", raising=False)

    configuration = OpsReportSettings().configuration()

    assert configuration == {key: str(Settings.model_fields[key].default) for key in CONFIG_KEYS}


def test_the_module_runs_as_a_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "vectapilot_api.opsreport", "report", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0
    assert "--since" in done.stdout


def test_the_sync_read_runs_the_async_one(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read(
        url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        return ReportRows(confirmed_traces=(ConfirmedTraceRow(business_id, url),))

    monkeypatch.setattr(cli, "_read_async", read)
    window = ReportWindow(since=datetime(2026, 12, 1, tzinfo=UTC), until=NOW)

    assert cli.read_rows(APP_URL, BUSINESS, window, "local").confirmed_traces == (
        ConfirmedTraceRow(BUSINESS, APP_URL),
    )
    assert cli._now().tzinfo is UTC


def test_the_real_hand_writes_are_the_default() -> None:
    defaults = inspect.signature(main).parameters
    assert defaults["costs"].default is conversation_costs
    assert defaults["interval"].default is session_latency_interval
