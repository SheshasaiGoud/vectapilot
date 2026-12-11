"""`opsreport report --join FILE [--tags-out RUN_DIR]` (kenji 5, a PR 9 gate): unit, with the
database read, git and the clock replaced, and one end-to-end pass from a dry convoeval run on the
in-process fake widget. Synthetic rows and join lines only; nothing connects to Postgres.

`Repo` runs `main` with the stand-in that raises as H2's stub did (`pending_interval`: no
bootstrap in the refusal tests); the H2 test and the end-to-end pass run H2 itself
(`session_latency_interval`, written 2026-12-08), as the CLI does by default.
"""

import io
import json
import shlex
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.convoeval.fake_server import FakeWidget
from tests.convoeval.helpers import SUNRISE, every_tag, make_repo, write_sessions
from tests.opsreport.fixtures import (
    BUSINESS,
    OTHER_BUSINESS,
    Built,
    confirm,
    pending_costs,
    pending_interval,
    rows_of,
    session,
    trace_id,
    turn,
)
from vectapilot_api.convoeval import runs
from vectapilot_api.convoeval.cli import main as convoeval_main
from vectapilot_api.convoeval.summary import JOIN_FILE, RUN_FILE, RunInfo
from vectapilot_api.llm_cli import GitInfo
from vectapilot_api.opsreport import cli
from vectapilot_api.opsreport.cli import REPORT_DIR, OpsReportSettings, main
from vectapilot_api.opsreport.interval import session_latency_interval
from vectapilot_api.opsreport.join import parse_join, tag_join
from vectapilot_api.opsreport.report import (
    AT_LEAST_TEXT,
    INTERVAL_LABEL,
    TAG_FILE_JSON,
    TAG_FILE_MD,
    identifiers,
)
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow

APP_URL = "postgresql+asyncpg://vectapilot_app:app-password@127.0.0.1:5432/vectapilot"
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
RUN_SINCE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
RUN_ENDED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
WINDOW_ARGS = ["--since", "2026-12-01T09:00Z", "--until", "2026-12-01T09:31Z"]
RUN_NAME = "20261201T085900Z-live-sunrise-clinic"
TAGS = ["handoff_asked"] * 20 + ["confirm"]


def settings() -> OpsReportSettings:
    fields: dict[str, Any] = {"database_url": APP_URL}
    return OpsReportSettings(_env_file=None, **fields)


def run_info(**changes: Any) -> RunInfo:
    fields: dict[str, Any] = {
        "mode": "live",
        "dataset": "conversations",
        "version": "v0.1",
        "stage": "frozen",
        "scenarios_sha256": "a" * 64,
        "freeze_sha256": "b" * 64,
        "commit": "abc1234",
        "uncommitted_changes": False,
        "environment": "local",
        "base_url": "http://127.0.0.1:8000",
        "business_id": BUSINESS,
        "business_type": "clinic",
        "concurrency": 1,
        "pace_ms": 600,
        "warmup_rounds": 3,
        "max_usd": "0.50",
        "design_target": "router on",
        "scenario_ids": ("s-1",),
        "turns_planned": len(TAGS),
        "started_at": RUN_SINCE - timedelta(minutes=1),
        "window_since": RUN_SINCE,
        "ended_at": RUN_ENDED,
        "status": "complete",
    }
    return RunInfo(**(fields | changes))


def join_text(tags: list[str], business: str = BUSINESS) -> str:
    lines = [
        {
            "business_id": business,
            "scenario_id": "s-1",
            "step": "turn",
            "turn_index": 1 + i % 12,
            "tag": tag,
            "trace_id": trace_id(i + 1),
        }
        for i, tag in enumerate(tags)
    ]
    return "".join(json.dumps(x) + "\n" for x in lines)


def requests() -> list[Built]:
    built = [turn(i + 1, session_n=1 + i % 4, ms=float(100 + i)) for i in range(20)]
    return [*built, confirm(21, session_n=1, ms=15.0)]


class Repo:
    """A repository root with one live run folder, its join file, and `main` with fakes (the
    interval: the stand-in that raises as H2's stub did, unless a test passes H2 itself)."""

    def __init__(self, tmp_path: Path, info: RunInfo | None = None) -> None:
        self.root = tmp_path
        self.run_dir = tmp_path / runs.LIVE_DIR / "v0.1" / RUN_NAME
        self.run_dir.mkdir(parents=True)
        (self.run_dir / RUN_FILE).write_text((info or run_info()).model_dump_json(), "utf-8")
        self.join = runs.join_path(tmp_path, self.run_dir, live=True)
        self.join.parent.mkdir(parents=True)
        self.join.write_text(join_text(TAGS), "utf-8")
        self.rows = rows_of(requests())
        self.reads = 0
        self.out = io.StringIO()
        self.err = io.StringIO()

    def read(
        self, url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        self.reads += 1
        return self.rows

    def git(self) -> GitInfo:
        return GitInfo(root=self.root, commit="abc1234", uncommitted_changes=False)

    def args(self, *extra: str) -> list[str]:
        return [
            "report",
            "--business",
            BUSINESS,
            *WINDOW_ARGS,
            "--join",
            str(self.join),
            "--tags-out",
            str(self.run_dir),
            *extra,
        ]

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

    def tag_files(self) -> list[str]:
        return sorted(p.name for p in self.run_dir.iterdir() if p.name != RUN_FILE)

    def refused(self, argv: list[str] | None = None, **fakes: Any) -> str:
        assert self(argv or self.args(), **fakes) == 1
        assert self.tag_files() == []
        assert not (self.root / REPORT_DIR).exists()
        return self.err.getvalue()


def test_writes_the_aggregate_into_the_run_folder_and_the_table_into_the_summary(
    tmp_path: Path,
) -> None:
    repo = Repo(tmp_path)

    assert repo(repo.args()) == 0, repo.err.getvalue()

    assert repo.tag_files() == [TAG_FILE_JSON, TAG_FILE_MD]
    aggregate = json.loads((repo.run_dir / TAG_FILE_JSON).read_text("utf-8"))
    tags = {t["tag"]: t for t in aggregate["design_tags"]["tags"]}
    assert aggregate["synthetic"] is True and aggregate["business_id"] == BUSINESS
    assert tags["handoff_asked"]["cell"]["turns"] == 20
    assert tags["handoff_asked"]["cell"]["sessions"] == 4
    assert tags["handoff_asked"]["cell"]["latency"]["p95_ms"] is not None
    assert tags["handoff_asked"]["cell"]["interval"]["status"] == "pending_h2"  # the stand-in
    assert tags["confirm"]["found"] == {"turn": 0, "confirm": 1, "other_route": 0, "not_found": 0}
    assert tags["confirm"]["cell"]["latency"]["p95_ms"] is None  # n = 1 < 20
    summary = next((tmp_path / REPORT_DIR / BUSINESS).iterdir()) / "summary.md"
    assert "## Latency per scenario design tag" in summary.read_text("utf-8")
    assert f"wrote {repo.run_dir / TAG_FILE_MD} and {TAG_FILE_JSON}" in repo.out.getvalue()
    written = "".join(p.read_text("utf-8") for p in repo.run_dir.iterdir() if p.name != RUN_FILE)
    assert [n for n in range(1, 22) if trace_id(n) in written] == []
    assert str(session(1)) not in written and session(1).hex not in written
    assert APP_URL not in written


def test_with_h2_itself_the_aggregate_carries_each_tags_interval_and_the_bootstrap(
    tmp_path: Path,
) -> None:
    # Synthetic test values (`requests()`): 20 `handoff_asked` turns of 100..119 ms over sessions
    # 1-4 and one confirm request. H2's own result decides the numbers; this pins the wiring, not
    # the session order: four sessions of five turns give the same interval in any order, so the
    # id order is pinned by test_tags.py's 20-turn test and its positive control.
    repo = Repo(tmp_path)

    assert repo(repo.args(), interval=session_latency_interval) == 0, repo.err.getvalue()

    aggregate = json.loads((repo.run_dir / TAG_FILE_JSON).read_text("utf-8"))
    markdown = (repo.run_dir / TAG_FILE_MD).read_text("utf-8")
    tags = {t["tag"]: t for t in aggregate["design_tags"]["tags"]}
    by_session = [[100.0 + i for i in range(20) if i % 4 == k] for k in range(4)]
    expected = session_latency_interval(by_session)
    assert expected is not None and not expected.degenerate
    cell = tags["handoff_asked"]["cell"]
    assert (cell["turns"], cell["sessions"]) == (expected.turns, expected.sessions) == (20, 4)
    assert cell["latency"]["p95_ms"] == expected.p95_ms
    assert cell["interval"] == {
        "status": "computed",
        "low_ms": expected.low_ms,
        "high_ms": expected.high_ms,
    }
    assert tags["confirm"]["cell"]["interval"]["status"] == "below_min_n"  # n = 1
    bootstrap = {"seed": "20261201", "resamples": "2000", "confidence": "19/20"}
    assert aggregate["bootstrap"] == bootstrap
    assert INTERVAL_LABEL in aggregate["labels"]
    assert "Bootstrap: seed 20261201, resamples 2000, confidence 19/20." in markdown
    assert "undercovers at small n" in markdown
    interval = f"{expected.low_ms:.1f} ms to {expected.high_ms:.1f} ms"
    (row,) = [x for x in markdown.splitlines() if x.startswith("| handoff_asked |")]
    assert f"| {interval} |" in row and AT_LEAST_TEXT not in row  # no timeouts here
    (row,) = [x for x in markdown.splitlines() if x.startswith("| confirm |")]
    assert row.count("none (n < 20)") == 2  # the p95 and its interval
    written = markdown + (repo.run_dir / TAG_FILE_JSON).read_text("utf-8")
    assert "pending H2" not in written and "pending_h2" not in written
    assert "pending H2" not in repo.out.getvalue()
    # The leak check passed (exit 0: the interval's numbers are not ids), and it holds:
    rows = repo.rows
    join = tag_join(parse_join(repo.join.read_bytes(), BUSINESS))
    assert [i for i in identifiers(rows, join) if i in written] == []
    summary = next((tmp_path / REPORT_DIR / BUSINESS).iterdir()) / "summary.md"
    assert f"| {interval} |" in summary.read_text("utf-8")


def test_join_alone_adds_the_table_to_the_summary_and_writes_no_aggregate(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    argv = ["report", "--business", BUSINESS, *WINDOW_ARGS, "--join", str(repo.join)]

    assert repo(argv) == 0

    assert repo.tag_files() == []
    summary = next((tmp_path / REPORT_DIR / BUSINESS).iterdir()) / "summary.json"
    assert json.loads(summary.read_text("utf-8"))["design_tags"]["joined"] == 21


def test_tags_out_needs_join(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = Repo(tmp_path)
    argv = ["report", "--business", BUSINESS, *WINDOW_ARGS, "--tags-out", str(repo.run_dir)]

    with pytest.raises(SystemExit) as stopped:
        repo(argv)

    assert stopped.value.code == 2
    assert "--tags-out needs --join" in capsys.readouterr().err
    assert repo.reads == 0


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (join_text(TAGS, business=OTHER_BUSINESS), "line 1 is for another business"),
        (join_text(TAGS[:3]) + '{"planted": "text"}\n', "line 4 is not a join line"),
        ("", "has no line"),
    ],
)
def test_red_proof_a_bad_join_file_is_refused_before_any_read(
    tmp_path: Path, text: str, message: str
) -> None:
    repo = Repo(tmp_path)
    repo.join.write_text(text, "utf-8")

    error = repo.refused()

    assert message in error
    assert "planted" not in error and OTHER_BUSINESS not in error
    assert repo.reads == 0


def write_info(repo: Repo, info: RunInfo) -> None:
    (repo.run_dir / RUN_FILE).write_text(info.model_dump_json(), "utf-8")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"business_id": OTHER_BUSINESS}, "a run of another business"),
        ({"status": "running", "ended_at": None}, "has not finished"),
        ({"status": "running"}, "has not finished"),  # an end time alone is not enough (M30)
        ({"window_since": RUN_SINCE - timedelta(seconds=1)}, "must hold the run's own window"),
        ({"ended_at": RUN_ENDED + timedelta(minutes=1)}, "must hold the run's own window"),
        ({"mode": "dry"}, "does not match where the folder is"),  # a dry record, live place
        ({"version": "v0.2"}, "does not match where the folder is"),  # another version's folder
    ],
)
def test_a_run_folder_that_does_not_match_is_refused_before_any_read(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    repo = Repo(tmp_path)
    write_info(repo, run_info(**change))

    assert message in repo.refused()
    assert repo.reads == 0


def test_a_folder_outside_the_run_folders_or_without_run_json_is_refused(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    elsewhere = tmp_path / "evals" / "reports" / "elsewhere"
    elsewhere.mkdir(parents=True)
    argv = repo.args()
    argv[argv.index("--tags-out") + 1] = str(elsewhere)

    assert "must be a convoeval run folder" in repo.refused(argv)

    (repo.run_dir / RUN_FILE).write_text("{}", "utf-8")
    assert f"has no readable {RUN_FILE}" in repo.refused()


@pytest.mark.parametrize("where", ["deeper", "another_repository"])
def test_a_folder_off_the_drivers_layout_is_refused(tmp_path: Path, where: str) -> None:
    """Under the live folder but one level too deep, or a run folder of another repository below
    this one: not where the driver lays out this repository's runs (diego 5)."""
    repo = Repo(tmp_path)
    folder = {
        "deeper": repo.run_dir.parent / "extra" / RUN_NAME,
        "another_repository": tmp_path / "nested" / runs.LIVE_DIR / "v0.1" / RUN_NAME,
    }[where]
    folder.mkdir(parents=True)
    (folder / RUN_FILE).write_text(run_info().model_dump_json(), "utf-8")
    argv = repo.args()
    argv[argv.index("--tags-out") + 1] = str(folder)

    assert "must be a convoeval run folder" in repo.refused(argv)
    assert sorted(p.name for p in folder.iterdir()) == [RUN_FILE]


def test_red_proof_a_dry_record_under_the_committed_folder_never_writes_there(
    tmp_path: Path,
) -> None:
    """A dry run's `run.json` and its in-folder join placed under the committed live folder: the
    join check alone passes it, the place check refuses (diego 5). A live record under the dry
    folder is refused the same way."""
    repo = Repo(tmp_path, run_info(mode="dry"))
    in_folder = runs.join_path(tmp_path, repo.run_dir, live=False)
    in_folder.write_text(join_text(TAGS), "utf-8")
    argv = repo.args()
    argv[argv.index("--join") + 1] = str(in_folder)

    assert repo(argv) == 1
    assert "does not match where the folder is" in repo.err.getvalue()
    assert repo.tag_files() == [JOIN_FILE] and repo.reads == 0
    in_folder.unlink()

    dry_dir = tmp_path / runs.DRY_DIR / RUN_NAME
    dry_dir.mkdir(parents=True)
    (dry_dir / RUN_FILE).write_text(run_info().model_dump_json(), "utf-8")
    argv = repo.args()
    argv[argv.index("--tags-out") + 1] = str(dry_dir)
    assert "does not match where the folder is" in repo.refused(argv)
    assert sorted(p.name for p in dry_dir.iterdir()) == [RUN_FILE]


def test_another_runs_join_file_is_refused(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    other = repo.join.with_name(f"20261201T080000Z-live-sunrise-clinic.{JOIN_FILE}")
    other.write_text(join_text(TAGS), "utf-8")
    argv = repo.args()
    argv[argv.index("--join") + 1] = str(other)

    assert "not that run's own trace-join.jsonl" in repo.refused(argv)


def test_an_aggregate_is_never_overwritten(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    (repo.run_dir / TAG_FILE_MD).write_text("kept", "utf-8")

    assert repo(repo.args()) == 1

    assert "already holds" in repo.err.getvalue()
    assert (repo.run_dir / TAG_FILE_MD).read_text("utf-8") == "kept"
    assert not (repo.run_dir / TAG_FILE_JSON).exists()
    assert repo.reads == 0  # the pre-check refuses before the database read (mutation M29)
    assert not (repo.root / REPORT_DIR).exists()


def test_an_aggregate_written_after_the_check_is_still_never_overwritten(tmp_path: Path) -> None:
    """The pre-check passes; another writer creates the file before this run writes its own:
    the exclusive create refuses and keeps the other file (mutation M28)."""
    repo = Repo(tmp_path)

    def read_then_race(
        url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        (repo.run_dir / TAG_FILE_MD).write_text("kept", "utf-8")
        return repo.read(url, business_id, window, environment)

    assert repo(repo.args(), read=read_then_race) == 1

    assert repo.reads == 1
    assert "already holds" in repo.err.getvalue()
    assert (repo.run_dir / TAG_FILE_MD).read_text("utf-8") == "kept"
    assert not (repo.run_dir / TAG_FILE_JSON).exists()


def test_a_second_file_written_after_the_check_leaves_neither_of_this_runs(
    tmp_path: Path,
) -> None:
    """The race on the second file: this run's `tag-latency.md` is created, its `.json` is not;
    the `.md` is removed again, so a later run is not stuck on a half-written pair (diego 4)."""
    repo = Repo(tmp_path)

    def read_then_race(
        url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        (repo.run_dir / TAG_FILE_JSON).write_text("kept", "utf-8")
        return repo.read(url, business_id, window, environment)

    assert repo(repo.args(), read=read_then_race) == 1

    assert "already holds" in repo.err.getvalue()
    assert repo.tag_files() == [TAG_FILE_JSON]
    assert (repo.run_dir / TAG_FILE_JSON).read_text("utf-8") == "kept"


def test_a_relative_run_folder_is_written_where_it_was_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--tags-out` and `--join` as relative paths through a symlink that is repointed after the
    check: the files land in the resolved folder that was checked, never in the new target
    (diego 4)."""
    repo = Repo(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(repo.run_dir.parent, target_is_directory=True)
    decoy = tmp_path / "decoy" / RUN_NAME
    decoy.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    argv = repo.args()
    argv[argv.index("--tags-out") + 1] = str(Path("link") / RUN_NAME)
    argv[argv.index("--join") + 1] = str(repo.join.relative_to(tmp_path))

    def read_then_repoint(
        url: str, business_id: str, window: ReportWindow, environment: str
    ) -> ReportRows:
        link.unlink()
        link.symlink_to(decoy.parent, target_is_directory=True)
        return repo.read(url, business_id, window, environment)

    assert repo(argv, read=read_then_repoint) == 0, repo.err.getvalue()

    assert repo.tag_files() == [TAG_FILE_JSON, TAG_FILE_MD]
    assert list(decoy.iterdir()) == []
    assert f"wrote {repo.run_dir.resolve() / TAG_FILE_MD}" in repo.out.getvalue()


def test_red_proof_an_id_in_the_aggregate_stops_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def leaking(aggregate: Any) -> str:
        return f"turn {trace_id(3)}\n"

    monkeypatch.setattr(cli, "render_tag_markdown", leaking)
    repo = Repo(tmp_path)

    assert "an id would reach the per-tag aggregate" in repo.refused()
    assert trace_id(3) not in repo.err.getvalue()

    # the check is what stops it: without it, the id reaches the committed folder
    monkeypatch.setattr(cli, "leaked", lambda texts, ids: False)
    assert repo(repo.args()) == 0
    assert trace_id(3) in (repo.run_dir / TAG_FILE_MD).read_text("utf-8")


def test_red_proof_a_join_only_trace_id_in_the_aggregate_stops_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A joined trace no row holds (not found: outside the window, purged or never stored): the
    CLI's own check takes the join's ids too (mutation N04)."""
    repo = Repo(tmp_path)
    repo.join.write_text(join_text([*TAGS, "answer"]), "utf-8")
    only_joined = trace_id(len(TAGS) + 1)
    assert only_joined not in identifiers(repo.rows)
    monkeypatch.setattr(cli, "render_tag_markdown", lambda aggregate: f"x {only_joined}\n")

    assert "an id would reach the per-tag aggregate" in repo.refused()
    assert only_joined not in repo.err.getvalue()


@pytest.mark.parametrize("planted", ["session", "session_hex", "span", "join_only"])
def test_leaked_finds_each_kind_of_id(planted: str) -> None:
    rows = rows_of(requests())
    join = tag_join(parse_join(join_text([*TAGS, "reply"]).encode(), BUSINESS))
    text = {
        "session": f"x {session(2)} y",
        "session_hex": f"x{session(2).hex}y",
        "span": f"x {rows.spans[0].span_id} y",
        "join_only": f"x {trace_id(len(TAGS) + 1)} y",  # in the join, in no row
    }[planted]

    assert cli.leaked([text], identifiers(rows, join))
    assert not cli.leaked(["nothing here"], identifiers(rows, join))


# ── End to end: a dry convoeval run, then the command it prints ───────────────────────────────


def _clock() -> Iterator[datetime]:
    moment = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    while True:
        moment += timedelta(seconds=1)
        yield moment


async def _no_sleep(_: float) -> None:
    return None


def test_a_dry_runs_printed_command_writes_its_aggregate(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [every_tag("s-sun", SUNRISE)])
    root = dataset_dir.parents[3]
    fake = FakeWidget(unique_traces=True)
    clock = _clock()
    driver_io = runs.Io(
        git=lambda: GitInfo(root=root, commit="c0ffee" * 6 + "abcd", uncommitted_changes=False),
        now=lambda: next(clock),
        environment=lambda: "local",
        transport=fake.transport,
        sleep=_no_sleep,
    )
    out = io.StringIO()
    assert convoeval_main(["run", "--business", SUNRISE], out=out, io=driver_io) == 0
    (printed,) = [x for x in out.getvalue().splitlines() if "per design tag" in x]
    argv = shlex.split(printed.split("weekly purge: ", 1)[1])
    argv = argv[argv.index("report") :]
    run_dir = Path(argv[argv.index("--tags-out") + 1])
    join = Path(argv[argv.index("--join") + 1])
    assert join == run_dir / JOIN_FILE  # a dry run keeps its join inside its own folder
    entries = [json.loads(x) for x in join.read_text("utf-8").splitlines()]
    assert {e["business_id"] for e in entries} == {SUNRISE}
    # the stored traces, as the server would have written them (synthetic)
    built = [
        confirm(int(e["trace_id"], 16), session_n=1, ms=10.0)
        if e["tag"] == "confirm"
        else turn(int(e["trace_id"], 16), session_n=1, ms=50.0)
        for e in entries
    ]
    rows = rows_of(built)

    report_out = io.StringIO()
    code = main(
        argv,
        settings=settings,
        read=lambda url, business, window, environment: rows,
        git=lambda: GitInfo(root=root, commit="abc1234", uncommitted_changes=False),
        clock=lambda: NOW,
        costs=pending_costs,
        interval=session_latency_interval,  # H2 itself; every tag here is below 20 turns
        out=report_out,
        err=report_out,
    )

    assert code == 0, report_out.getvalue()
    aggregate = json.loads((run_dir / TAG_FILE_JSON).read_text("utf-8"))
    found = {t["tag"]: t["found"] for t in aggregate["design_tags"]["tags"]}
    assert found["answer"] == {"turn": 1, "confirm": 0, "other_route": 0, "not_found": 0}
    assert found["confirm"] == {"turn": 0, "confirm": 1, "other_route": 0, "not_found": 0}
    assert aggregate["design_tags"]["joined"] == len(entries) == 7  # the button sends no trace
    written = (run_dir / TAG_FILE_JSON).read_text("utf-8") + (run_dir / TAG_FILE_MD).read_text()
    assert [t for t in fake.traces if t in written] == []
    cells = [t["cell"] for t in aggregate["design_tags"]["tags"] if t["cell"]]
    statuses = {cell["interval"]["status"] for cell in cells}
    assert statuses == {"below_min_n"} and "pending H2" not in written
