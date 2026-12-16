"""`uv run python -m vectapilot_api.opsreport report --business <id> --since <t> [--until <t>]
[--join FILE [--tags-out RUN_DIR]]` (M9 PR 4; D5-D8, D20 (a), O2, zara Z6, Z12; kenji 5).

The owner's latency and cost report for one business and one window, read **as the app role**
(`VECTAPILOT_DATABASE_URL`, never the owner URL) inside `business_transaction`, under RLS, in one
read-only snapshot (`reader.read_report_rows`). Connected as the owner, it refuses: the role check
(ADR 0009) runs before the first read.

- **Times** are ISO 8601 with a UTC offset (`2026-12-01T00:00Z`); `--until` defaults to now. The
  window is `[since, until)`, over traces whose root started in it.
- **Output:** `summary.md` and `summary.json` in a new folder under the git-ignored
  `evals/reports/tmp/opsreport/<business>/<UTC time>/` (never overwritten). They hold aggregates,
  codes and versions only: never a session, trace or action id, never text (zara Z12). A live
  scenario run's folder is committed by PR 5's driver with its inputs, not by this command.
- **Its two hand-writes:** cost per conversation is H1 (`conversation_costs`, shesha's) and the
  p95's interval is H2 (`session_latency_interval`, written by Claude at shesha's request,
  2026-12-08). While H1 is a stub the report says "pending H1" in its place and everything else
  is reported (an interval stub would say "pending H2" the same way). The bootstrap runs here only
  (D8): each cell of at least 20 turns shows its p95's interval, "degenerate (zero width)" when its
  two ends are equal, and the header says the interval undercovers at small n (n: sessions).
- **Refused** (exit 1, before any connection): no `VECTAPILOT_DATABASE_URL`, an invalid business
  id, a time without a UTC offset or a window that does not end after it starts, no git
  repository. After connecting: an unsafe role, a table over the row cap (narrow the window), a
  row of an unexpected shape, a read past its time limit (each statement's `statement_timeout`,
  then `READ_TIMEOUT_S` for the whole read: diego 3). A database error prints its type and SQLSTATE
  only, never its text.
- **Per design tag** (kenji 5, a PR 9 gate before the first live conversation run): `--join` takes
  the convoeval driver's git-ignored `trace-join.jsonl` (read as untrusted: `join.read_join`, at
  most `MAX_JOIN_BYTES`, every line for `--business`, refused naming a line number only) and adds
  a latency table per design tag to both files. `--tags-out RUN_DIR` (with `--join`) also writes
  `tag-latency.md` and `tag-latency.json` into the run's folder (`evals/reports/conversations/
  <version>/<run>/` for a live run, committed; a dry run's under `evals/reports/tmp/`): aggregates
  only, with the window's trace completeness beside the table. Refused unless the folder is a
  convoeval run folder of this repository, laid out as the driver lays it (a live run under its
  version's folder, a dry one under the dry folder, as its `run.json` says), whose `run.json`
  names `--business` and a finished window inside `[--since, --until)`, `--join` is that run's own
  join file, and neither file exists yet; and, last, if any id the rows or the join hold appears
  in what would be written (nothing is written then; both files or neither). Spans are purged
  weekly: run it before.
  Exit codes: 0 written · 1 refused or failed · 2 invalid arguments.
- **The database names its environment** (M10 PR 5): the engine reads the database's marker on
  connect and refuses a database marked for another environment than `VECTAPILOT_ENVIRONMENT`
  (default `local`, as the API's: an unmarked database). Which environments may run the report
  at all is PR 8's (D11).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal, TextIO

from pydantic import PostgresDsn, Secret, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.config import Environment, Settings, VectaPilotSettings
from vectapilot_api.convoeval.runs import DRY_DIR, LIVE_DIR, join_path, root_of_run
from vectapilot_api.convoeval.summary import RUN_FILE, RunInfo
from vectapilot_api.db import (
    Database,
    DeploymentMismatch,
    InvalidBusinessId,
    UnsafeDatabaseRole,
    create_api_engine,
    parse_business_id,
)
from vectapilot_api.llm_cli import DRY_RUN_REPORTS_DIR, GitError, GitInfo, read_git
from vectapilot_api.opsreport.conversation import conversation_costs
from vectapilot_api.opsreport.cost import CostsFn
from vectapilot_api.opsreport.interval import session_latency_interval
from vectapilot_api.opsreport.join import JoinFileError, read_join, tag_join
from vectapilot_api.opsreport.latency import IntervalFn
from vectapilot_api.opsreport.reader import (
    DEFAULT_ROW_CAP,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    RowCapExceeded,
    read_report_rows,
)
from vectapilot_api.opsreport.report import (
    TAG_FILE_JSON,
    TAG_FILE_MD,
    ReportContext,
    build_report,
    identifiers,
    render_json,
    render_markdown,
    render_tag_json,
    render_tag_markdown,
    tag_file,
)
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow, RowShapeError
from vectapilot_api.opsreport.traffic import ReportInputError
from vectapilot_api.retrieval.types import RetrievalMode

REPORT_DIR: Final = DRY_RUN_REPORTS_DIR / "opsreport"
"""Relative to the repository root: git-ignored (`evals/reports/tmp/`)."""
SUMMARY_MD: Final = "summary.md"
SUMMARY_JSON: Final = "summary.json"
CONFIG_KEYS: Final = (
    "rag_retrieval_mode",
    "rag_context_k",
    "rag_min_score",
    "agent_router",
    "trace_store",
)
"""The settings the header names (O9: mode, `context_k`, `min_score` provisional, the router and
whether tracing was on), with `Settings`' own defaults."""
READ_TIMEOUT_S: Final = 300.0
"""The whole read's backstop (diego 3) [proposal; configuration, not a measurement]: above the
seven statements' own limits together, so Postgres normally ends a slow one first."""


def _default(name: str) -> object:
    return Settings.model_fields[name].default


class OpsReportSettings(VectaPilotSettings):
    """The app role's URL, and the settings the header names (same names and defaults as
    `Settings`; the server does not store its settings in rows, so this is the report process's
    reading, and the header says so)."""

    environment: Environment = "local"
    """The environment the database's marker must match (M10 PR 5); not a header setting."""
    database_url: Secret[PostgresDsn]
    rag_retrieval_mode: RetrievalMode = _default("rag_retrieval_mode")  # type: ignore[assignment]
    rag_context_k: int = _default("rag_context_k")  # type: ignore[assignment]
    rag_min_score: float = _default("rag_min_score")  # type: ignore[assignment]
    agent_router: Literal["off", "on"] = _default("agent_router")  # type: ignore[assignment]
    trace_store: Literal["off", "on"] = _default("trace_store")  # type: ignore[assignment]

    def configuration(self) -> dict[str, str]:
        return {key: str(getattr(self, key)) for key in CONFIG_KEYS}


Read = Callable[[str, str, ReportWindow, Environment], ReportRows]
"""(the app role's URL, the business, the window, the environment) -> the rows."""


async def _read_async(
    url: str, business_id: str, window: ReportWindow, environment: Environment
) -> ReportRows:
    # M10 PR 6: outside local, test and ci the URL must say ssl=verify-full (`db.require_tls`,
    # in `create_api_engine`); refused as a DeploymentMismatch before any connection.
    engine = create_api_engine(url, environment=environment, pool_size=1, max_overflow=0)
    try:
        async with asyncio.timeout(READ_TIMEOUT_S):
            return await read_report_rows(
                Database(engine),
                business_id,
                window,
                include_cost=True,  # the owner CLI (D20 (a))
                row_cap=DEFAULT_ROW_CAP,
                statement_timeout_ms=DEFAULT_STATEMENT_TIMEOUT_MS,
            )
    finally:
        await engine.dispose()


def read_rows(
    url: str, business_id: str, window: ReportWindow, environment: Environment
) -> ReportRows:
    return asyncio.run(_read_async(url, business_id, window, environment))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.opsreport",
        description=(
            "Latency and cost per business and per conversation (M9; the app role, under RLS;"
            " synthetic data)."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="write summary.md and summary.json for a window")
    report.add_argument("--business", required=True, help="the business id")
    report.add_argument("--since", required=True, help="the window's start, ISO 8601 with offset")
    report.add_argument("--until", help="the window's end, ISO 8601 with offset (default: now)")
    report.add_argument(
        "--join", type=Path, help="a convoeval run's trace-join.jsonl: latency per design tag"
    )
    report.add_argument(
        "--tags-out",
        type=Path,
        metavar="RUN_DIR",
        help=f"with --join: also write {TAG_FILE_MD} and {TAG_FILE_JSON} into this run folder",
    )
    return parser


def _now() -> datetime:
    return datetime.now(UTC)


def _time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], OpsReportSettings] = OpsReportSettings,
    read: Read = read_rows,
    git: Callable[[], GitInfo] = read_git,
    clock: Callable[[], datetime] = _now,
    costs: CostsFn = conversation_costs,
    interval: IntervalFn = session_latency_interval,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.tags_out is not None and arguments.join is None:
        parser.error("--tags-out needs --join (the run's trace-join.jsonl)")

    def refuse(message: str) -> int:
        print(f"opsreport refused: {message}", file=stderr)
        return 1

    try:
        report_settings = settings()
    except ValidationError:
        return refuse("set VECTAPILOT_DATABASE_URL (the app role, vectapilot_app)")
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    now = clock()
    since = _time(arguments.since)
    until = now if arguments.until is None else _time(arguments.until)
    if since is None or until is None:
        return refuse("--since and --until need ISO 8601 times with a UTC offset")
    try:
        window = ReportWindow(since=since, until=until)
    except ValueError:
        return refuse("the window must end after it starts")
    try:
        info = git()
    except GitError:
        return refuse("run inside the repository (git names the report's code)")
    join = None
    if arguments.join is not None:
        try:
            join = tag_join(read_join(arguments.join, business_id))
        except JoinFileError as error:
            return refuse(str(error))
    run_folder = None if arguments.tags_out is None else arguments.tags_out.resolve()
    if run_folder is not None:
        problem = _run_folder_problem(run_folder, arguments.join, info.root, business_id, window)
        if problem is not None:
            return refuse(problem)

    url = str(report_settings.database_url.get_secret_value())
    try:
        rows = read(url, business_id, window, report_settings.environment)
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except UnsafeDatabaseRole:
        return refuse("the database role can skip row-level security: connect as vectapilot_app")
    except (RowCapExceeded, RowShapeError) as error:
        return refuse(str(error))
    except TimeoutError:
        return refuse(f"the read took longer than {READ_TIMEOUT_S:g} s: narrow the window")
    except SQLAlchemyError as error:
        code = getattr(getattr(error, "orig", None), "sqlstate", None)
        return refuse(f"database error {type(error).__name__} (SQLSTATE {code or 'unknown'})")

    try:
        report = build_report(
            rows,
            business_id=business_id,
            window=window,
            context=ReportContext(
                report_commit=info.commit,
                uncommitted_changes=info.uncommitted_changes,
                configuration=report_settings.configuration(),
            ),
            interval=interval,
            costs=costs,
            join=join,
        )
    except ReportInputError as error:
        return refuse(str(error))

    tag_files: dict[str, str] = {}
    if run_folder is not None:
        aggregate = tag_file(report)
        tag_files = {
            TAG_FILE_MD: render_tag_markdown(aggregate),
            TAG_FILE_JSON: render_tag_json(aggregate),
        }
        if leaked(tag_files.values(), identifiers(rows, join)):
            return refuse("an id would reach the per-tag aggregate; nothing was written")
    folder = info.root / REPORT_DIR / business_id / now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        _write(folder, render_markdown(report), render_json(report))
    except FileExistsError:
        return refuse("the report folder already exists; run again in a second")
    print(f"opsreport: wrote {folder / SUMMARY_MD} and {SUMMARY_JSON}", file=stdout)
    if run_folder is not None:
        try:
            _write_new(run_folder, tag_files)
        except FileExistsError:
            return refuse(f"the run folder already holds {TAG_FILE_MD} or {TAG_FILE_JSON}")
        print(f"opsreport: wrote {run_folder / TAG_FILE_MD} and {TAG_FILE_JSON}", file=stdout)
    cost = report.cost
    if cost is not None and cost.conversations.status == "pending_h1":
        print("opsreport: cost per conversation is pending H1 (conversation_costs)", file=stdout)
    if any(cell.interval.status == "pending_h2" for cell in report.latency.cells):
        print("opsreport: the p95 intervals are pending H2 (session_latency_interval)", file=stdout)
    return 0


def leaked(texts: Iterable[str], ids: frozenset[str]) -> bool:
    """Whether any id appears in any text (the per-tag aggregate's last check, zara Z12)."""
    return any(identifier in text for text in texts for identifier in ids)


def _run_folder_problem(
    folder: Path, join: Path, root: Path, business_id: str, window: ReportWindow
) -> str | None:
    """Why `--tags-out` cannot be written into `folder` (resolved), or None (module docstring).
    The folder must sit where the driver lays a run out (`runs.root_of_run`), and its `run.json`
    must agree with that place: a live run under `LIVE_DIR/<its version>/`, a dry one under
    `DRY_DIR` (diego 5: a dry run's record placed under the committed folder is refused)."""
    top = root.resolve()
    if root_of_run(folder) != top:
        return "--tags-out must be a convoeval run folder of this repository"
    try:
        info = RunInfo.model_validate_json((folder / RUN_FILE).read_bytes())
    except (OSError, ValidationError):
        return f"--tags-out has no readable {RUN_FILE}"
    place = top / LIVE_DIR / info.version if info.mode == "live" else top / DRY_DIR
    if folder.parent != place:
        return f"--tags-out's {RUN_FILE} does not match where the folder is (live or dry, version)"
    if info.business_id != business_id:
        return "--tags-out is a run of another business than --business"
    if info.status != "complete" or info.window_since is None or info.ended_at is None:
        return "--tags-out is a run that has not finished"
    if not (window.since <= info.window_since and info.ended_at < window.until):
        return "the window must hold the run's own window (the command `summarize` prints)"
    expected = join_path(top, folder, live=info.mode == "live")
    if join.resolve() != expected.resolve():
        return "--join is not that run's own trace-join.jsonl"
    if any((folder / name).exists() for name in (TAG_FILE_MD, TAG_FILE_JSON)):
        return f"the run folder already holds {TAG_FILE_MD} or {TAG_FILE_JSON}"
    return None


def _write_new(folder: Path, files: dict[str, str]) -> None:
    """Each file created, never overwritten (`FileExistsError`); all or none: when one cannot be
    created, the ones this call created are removed again (diego 4), never another writer's."""
    created: list[Path] = []
    try:
        for name, text in files.items():
            path = folder / name
            with path.open("x", encoding="utf-8") as handle:
                created.append(path)
                handle.write(text)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _write(folder: Path, markdown: str, as_json: str) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    (folder / SUMMARY_MD).write_text(markdown, encoding="utf-8")
    (folder / SUMMARY_JSON).write_text(as_json, encoding="utf-8")
