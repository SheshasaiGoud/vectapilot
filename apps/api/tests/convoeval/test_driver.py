"""The driver (`convoeval.driver`, `runs.py`) against the in-process fake widget (`fake_server.py`):
the safety refusals before any request, no token, message or trace id in a committed folder,
each input line written before its send, only the allowed routes, and the typed cap."""

import dataclasses
import io
import json
import platform
import re
import shutil
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.convoeval.fake_server import (
    CONFIRM_CANARY,
    ORIGIN,
    SESSION_CANARY,
    TRACE_CANARY,
    FakeWidget,
)
from tests.convoeval.helpers import (
    DATASET_PARTS,
    PAWS,
    SUNRISE,
    SUPPORT_QA_TEXT,
    crisis_flag,
    every_tag,
    make_repo,
    session,
    turn,
    write_sessions,
)
from tests.interpreter_checks import assert_recorded, assert_rescored_from_run_json
from vectapilot_api.convoeval import runs
from vectapilot_api.convoeval.cli import main
from vectapilot_api.convoeval.driver import ALLOWED_PATHS, WARMUP_ROUNDS, Refused, loopback_url
from vectapilot_api.convoeval.files import read_dataset
from vectapilot_api.convoeval.scenarios import Scenario
from vectapilot_api.convoeval.summary import JOIN_FILE, RUN_FILE
from vectapilot_api.llm_cli import GitInfo

FULL = {
    "min_sessions_per_business_channel": 1,
    "min_each_tag_per_business": 1,
    "min_red_flags_per_business": 1,
}


class FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


async def _no_sleep(_: float) -> None:
    return None


def _clock(hours: int = 0) -> Iterator[datetime]:
    moment = datetime(2026, 12, 8, 12, 0, tzinfo=UTC) + timedelta(hours=hours)
    while True:
        moment += timedelta(seconds=1)
        yield moment


def _io(
    root: Path,
    fake: FakeWidget,
    *,
    environment: str | None = "local",
    typed: str = "",
    terminal: bool = True,
    dirty: bool = False,
) -> runs.Io:
    clock = _clock()
    stdin: io.StringIO = FakeTty(typed + "\n") if terminal else io.StringIO(typed + "\n")
    return runs.Io(
        git=lambda: GitInfo(root=root, commit="c0ffee" * 6 + "abcd", uncommitted_changes=dirty),
        now=lambda: next(clock),
        stdin=stdin,
        stdout_is_terminal=lambda: terminal,
        environment=lambda: environment,
        transport=fake.transport,
        sleep=_no_sleep,
    )


def _run(io_: runs.Io, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(["run", *args], out=out, io=io_), out.getvalue()


def _repo(tmp_path: Path, rows: list[dict[str, Any]] | None = None) -> tuple[Path, Path]:
    dataset_dir = make_repo(tmp_path, requirements=FULL)
    write_sessions(dataset_dir, rows or [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    return dataset_dir, dataset_dir.parents[3]


def _files(root: Path) -> dict[Path, str]:
    return {p: p.read_text("utf-8") for p in root.rglob("*") if p.is_file()}


def _reports(root: Path) -> Path:
    return root / "evals" / "reports"


# ── loopback only ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        ("http://localhost:8000/", "http://localhost:8000"),
        ("https://LOCALHOST", "https://localhost"),
        ("http://[::1]:8000", "http://[::1]:8000"),
    ],
)
def test_loopback_urls_are_accepted(url: str, expected: str) -> None:
    assert loopback_url(url, "--base-url") == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "http://10.0.0.5:8000",
        "http://0.0.0.0:8000",
        "http://127.0.0.1.nip.io:8000",
        "http://localhost@example.com",
        "http://user:pw@127.0.0.1:8000",
        "http://127.0.0.1:8000/v1",
        "http://127.0.0.1:8000?x=1",
        "http://127.0.0.1:8000#f",
        "ftp://127.0.0.1",
        "http://127.0.0.1:99999",
        "127.0.0.1:8000",
    ],
)
def test_other_urls_are_refused(url: str) -> None:
    with pytest.raises(Refused):
        loopback_url(url, "--base-url")


# ── refusals before any request ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("args", "kwargs", "message"),
    [
        ((), {"environment": "production"}, "only in local, test or ci"),
        ((), {"environment": None}, "only in local, test or ci"),
        (("--base-url", "http://example.com"), {}, "--base-url must be a loopback host"),
        (("--origin", "https://www.paws-and-co.example"), {}, "--origin must be a loopback host"),
        (("--business", "paws-and-co-ev-0123456789"), {}, "is an eval namespace id"),
        (("--business", "x-ev-y"), {}, "is an eval namespace id"),
        (("--business", "rt-shop"), {}, "not a business of the dataset's manifest"),
        (("--live", "--max-usd", "0.50"), {"typed": "0.50"}, "needs a frozen dataset"),
    ],
)
def test_refused_before_any_request(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
    kwargs: dict[str, Any],
    message: str,
) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget()
    code, _ = _run(_io(root, fake, **kwargs), *args)
    assert code == 1
    assert message in capsys.readouterr().err
    assert fake.seen == []
    assert not _reports(root).exists()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--live",), "--live requires --max-usd"),
        (("--live", "--max-usd", "1.01"), "at most 1.00"),
        (("--live", "--max-usd", "5"), "at most 1.00"),
        (("--live", "--max-usd", "0"), "above 0"),
        (("--live", "--max-usd", "1e-1"), "plain digits"),
        (("--max-usd", "0.50"), "--max-usd is for --live runs only"),
        (("--concurrency", "0"), "--concurrency must be 1 to 4"),
        (("--concurrency", "5"), "--concurrency must be 1 to 4"),
    ],
)
def test_bad_arguments_exit_2_before_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: tuple[str, ...], message: str
) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget()
    with pytest.raises(SystemExit) as caught:
        _run(_io(root, fake), *args)
    assert caught.value.code == 2
    assert message in capsys.readouterr().err
    assert fake.seen == []


def test_a_dataset_failing_its_check_is_refused(tmp_path: Path) -> None:
    # --business names the one business with a scenario, so this refusal is the only one left
    # (the mutation pass: without it, "sunrise-clinic has no scenario" refused instead)
    _, root = _repo(tmp_path, [session("s-1", turns=[turn("reply", SUPPORT_QA_TEXT)])])
    fake = FakeWidget()
    code, out = _run(_io(root, fake), "--business", PAWS)
    assert code == 1
    assert "PROBLEM  scenario s-1 turn 1 equals a support_qa row after normalisation" in out
    assert fake.seen == []


def test_a_business_without_scenarios_is_refused(tmp_path: Path) -> None:
    _, root = _repo(tmp_path, [session("s-1", PAWS)])
    fake = FakeWidget()
    assert _run(_io(root, fake), "--business", SUNRISE)[0] == 1
    assert fake.seen == []


def test_a_stack_that_is_not_ready_writes_nothing(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget(ready_status=503)
    assert _run(_io(root, fake), "--business", PAWS)[0] == 1
    assert [(s.method, s.path) for s in fake.seen] == [("GET", "/readyz")]
    assert not _reports(root).exists()


# ── the dry run ──────────────────────────────────────────────────────────────────────────────


def _path_pattern(allowed: str) -> re.Pattern[str]:
    method, path = allowed.split(" ")
    return re.compile(f"{method} " + re.sub(r"\{[a-z_]+\}", "[^/]+", path) + "$")


def test_a_dry_run_end_to_end(tmp_path: Path) -> None:
    dataset_dir, root = _repo(tmp_path)
    fake = FakeWidget(search_root=_reports(root))
    code, out = _run(_io(root, fake), "--business", PAWS)
    assert code == 0, out
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    assert run_dir.name.endswith("-dry-paws-and-co")
    # only the allowed routes, the warm-up first, Origin on session creation
    patterns = [_path_pattern(a) for a in ALLOWED_PATHS]
    calls = [f"{s.method} {s.path}" for s in fake.seen]
    assert all(any(p.match(c) for p in patterns) for c in calls), calls
    assert calls[: 2 * WARMUP_ROUNDS] == ["GET /readyz", f"GET /v1/widget/{PAWS}/config"] * 3
    created = next(s for s in fake.seen if s.path == "/v1/widget/sessions")
    assert created.headers["origin"] == ORIGIN
    assert "authorization" not in created.headers
    # each input line is on disk before its request is sent
    sends = [s for s in fake.seen if s.method != "GET"]
    assert [len(s.input_lines) for s in sends] == list(range(1, len(sends) + 1))
    assert [s.input_lines[-1]["step"] for s in sends] == ["session"] + ["turn"] * 8 + ["end"]
    # what each turn ended in, against its design tag
    summary = json.loads((run_dir / "summary.json").read_text("utf-8"))
    assert {tag: (c["as_designed"], c["n"]) for tag, c in summary["by_design_tag"].items()} == {
        "answer": (1, 1),
        "abstain": (1, 1),
        "reply": (1, 1),
        "confirmation_required": (1, 1),
        "confirm": (1, 1),
        "handoff_asked": (1, 1),
        "handoff_red_flag": (1, 1),
        "talk_to_person": (1, 1),
    }
    assert summary["sessions"] == {"planned": 1, "outcomes": {"session_created": 1}}
    markdown = (run_dir / "summary.md").read_text("utf-8")
    assert markdown.startswith("DRY RUN — plumbing only, never a result.")
    assert "opsreport report --business paws-and-co --since 2026-12-08T12:00:02+00:00" in markdown
    info = json.loads((run_dir / RUN_FILE).read_text("utf-8"))
    assert info["status"] == "complete" and info["mode"] == "dry" and info["max_usd"] is None
    assert info["scenario_ids"] == ["s-paw"]
    # no token, message or session id anywhere; the trace id only in the dry folder's join file
    files = _files(_reports(root))
    texts = "".join(files.values())
    assert SESSION_CANARY not in texts and CONFIRM_CANARY not in texts
    assert "TEST-ONLY" not in texts
    assert [p.name for p, t in files.items() if TRACE_CANARY in t] == [JOIN_FILE]
    assert dataset_dir.exists()


def test_a_dry_run_records_its_interpreter(tmp_path: Path) -> None:
    """Ledger N18 (B): run.json, summary.md and summary.json state the driver's interpreter
    (`driver_python_version`; the API is another process); `summarize` takes it from run.json."""
    _, root = _repo(tmp_path)
    fake = FakeWidget(search_root=_reports(root))
    assert _run(_io(root, fake), "--business", PAWS)[0] == 0
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    summaries = ("summary.md", "summary.json")
    key = "driver_python_version"  # zara's S2: the driver's, not the measured API's
    assert_recorded(run_dir, summaries, key=key)
    running = platform.python_version()
    assert f"- Python {running} (the driver's; the API's is not recorded)" in (
        (run_dir / "summary.md").read_text("utf-8").splitlines()
    )
    run_json = json.loads((run_dir / RUN_FILE).read_text("utf-8"))
    assert "python_version" not in run_json  # one name only
    assert_rescored_from_run_json(
        run_dir, summaries, lambda: main(["summarize", str(run_dir)], out=io.StringIO()), key=key
    )


def test_a_confirm_after_no_proposal_is_skipped_without_a_request(tmp_path: Path) -> None:
    rows = [
        session(
            "s-1",
            turns=[turn("confirmation_required", "TEST-ONLY no proposal"), turn("confirm")],
        )
    ]
    _, root = _repo(tmp_path, rows)
    fake = FakeWidget(search_root=_reports(root))
    assert _run(_io(root, fake), "--business", PAWS)[0] == 0
    assert not any("/actions/" in s.path for s in fake.seen)
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    observed = [
        json.loads(x)["observed"] for x in (run_dir / "outcomes.jsonl").read_text().splitlines()
    ]
    assert observed == ["session_created", "handoff", "confirm_skipped", "session_ended"]


def test_a_refused_session_sends_no_turn(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget(search_root=_reports(root), session_status=404)
    assert _run(_io(root, fake), "--business", PAWS)[0] == 0
    assert [s.path for s in fake.seen if s.method != "GET"] == ["/v1/widget/sessions"]
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    summary = json.loads((run_dir / "summary.json").read_text("utf-8"))
    assert summary["sessions"]["outcomes"] == {"session_failed": 1}
    assert summary["turns"] == {"planned": 8, "recorded": 8, "not_sent": 8}
    assert all(cell["sent"] == 0 for cell in summary["by_design_tag"].values())


def test_concurrency_two_runs_every_session(tmp_path: Path) -> None:
    rows = [every_tag(f"s-{i}", PAWS) for i in range(3)]
    _, root = _repo(tmp_path, [*rows, every_tag("s-sun", SUNRISE)])
    fake = FakeWidget()
    assert _run(_io(root, fake), "--business", PAWS, "--concurrency", "2")[0] == 0
    assert sum(s.path == "/v1/widget/sessions" for s in fake.seen) == 3


def test_summarize_rewrites_the_summary(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    assert _run(_io(root, FakeWidget()), "--business", PAWS)[0] == 0
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    before = (run_dir / "summary.md").read_bytes()
    (run_dir / "summary.md").unlink()
    assert main(["summarize", str(run_dir)], out=io.StringIO()) == 0
    assert (run_dir / "summary.md").read_bytes() == before


def test_each_join_line_names_its_business_and_the_tag_command_is_printed(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget(unique_traces=True)
    code, out = _run(_io(root, fake), "--business", PAWS)
    assert code == 0, out
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    lines = [json.loads(x) for x in (run_dir / JOIN_FILE).read_text("utf-8").splitlines()]
    assert {x["business_id"] for x in lines} == {PAWS}
    assert {x["trace_id"] for x in lines} <= set(fake.traces)
    assert len({x["trace_id"] for x in lines}) == len(lines) == 7  # the button sends no trace
    (printed,) = [x for x in out.splitlines() if x.startswith("Latency per design tag")]
    assert printed.endswith(f" --join {run_dir.absolute() / JOIN_FILE} --tags-out {run_dir}")
    assert "opsreport report --business paws-and-co --since 2026-12-08T12:00:02+00:00" in printed
    # the absolute paths go to the terminal only, never into the folder's files
    assert str(tmp_path) not in "".join(_files(run_dir).values())
    summarized = io.StringIO()
    assert main(["summarize", str(run_dir)], out=summarized) == 0
    assert printed in summarized.getvalue().splitlines()


def test_the_join_path_and_the_run_root(tmp_path: Path) -> None:
    live = tmp_path / runs.LIVE_DIR / "v0.1" / "20261208T120000Z-live-paws-and-co"
    dry = tmp_path / runs.DRY_DIR / "20261208T120000Z-dry-paws-and-co"
    assert runs.join_path(tmp_path, live, live=True) == (
        tmp_path / runs.DRY_DIR / f"20261208T120000Z-live-paws-and-co.{JOIN_FILE}"
    )
    assert runs.join_path(tmp_path, dry, live=False) == dry / JOIN_FILE
    assert runs.root_of_run(live) == tmp_path
    assert runs.root_of_run(dry) == tmp_path
    assert runs.root_of_run(tmp_path / "elsewhere" / "run") is None
    assert runs.root_of_run(tmp_path / runs.LIVE_DIR / "run") is None


# ── live: frozen, clean, typed cap ───────────────────────────────────────────────────────────


def _frozen(tmp_path: Path) -> Path:
    dataset_dir, root = _repo(tmp_path)
    assert (
        main(
            ["--dataset", str(dataset_dir), "freeze", "--without-probe", *crisis_flag(dataset_dir)],
            out=io.StringIO(),
        )
        == 0
    )
    return root


def test_live_needs_the_cap_typed_at_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _frozen(tmp_path)
    for kwargs in ({"typed": "0.5"}, {"typed": "0.50", "terminal": False}):
        fake = FakeWidget()
        assert _run(_io(root, fake, **kwargs), "--live", "--max-usd", "0.50")[0] == 1
        assert "not confirmed" in capsys.readouterr().err
        assert fake.seen == []
    fake = FakeWidget()
    assert _run(_io(root, fake, typed="0.50", dirty=True), "--live", "--max-usd", "0.50")[0] == 1
    assert "clean working tree" in capsys.readouterr().err
    assert fake.seen == []


def test_a_live_run_commits_aggregates_and_ids_only(tmp_path: Path) -> None:
    root = _frozen(tmp_path)
    fake = FakeWidget()
    code, out = _run(
        _io(root, fake, typed="0.50"), "--live", "--max-usd", "0.50", "--business", PAWS
    )
    assert code == 0, out
    live_dir = next((_reports(root) / "conversations" / "v0.1").iterdir())
    assert live_dir.name.endswith("-live-paws-and-co")
    committed = _files(live_dir)
    assert sorted(p.name for p in committed) == [
        "inputs.jsonl",
        "outcomes.jsonl",
        "run.json",
        "summary.json",
        "summary.md",
    ]
    texts = "".join(committed.values())
    for secret in (SESSION_CANARY, CONFIRM_CANARY, TRACE_CANARY, "TEST-ONLY"):
        assert secret not in texts
    info = json.loads(committed[live_dir / RUN_FILE])
    assert info["mode"] == "live" and info["max_usd"] == "0.50" and info["freeze_sha256"]
    join = _reports(root) / "tmp" / "conversations" / f"{live_dir.name}.{JOIN_FILE}"
    assert TRACE_CANARY in join.read_text("utf-8")
    assert f"--join {join} --tags-out {live_dir}" in out  # the per-tag command (kenji 5)
    assert str(tmp_path) not in texts
    assert not (_reports(root) / "conversations" / "v0.1" / JOIN_FILE).exists()


def test_a_live_run_never_sends_an_example(tmp_path: Path) -> None:
    root = _frozen(tmp_path)
    dataset_dir = root / "evals" / "datasets" / "conversations" / "v0.1"
    path = dataset_dir / "scenarios.jsonl"
    path.write_text(path.read_text("utf-8").replace('"s-paw"', '"example-paw"'), "utf-8")
    fake = FakeWidget()
    assert _run(_io(root, fake, typed="0.50"), "--live", "--max-usd", "0.50")[0] == 1
    assert fake.seen == []


# ── the environment is read, never defaulted ─────────────────────────────────────────────────


def test_the_environment_is_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    assert runs.read_environment() is None
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "production")
    assert runs.read_environment() == "production"
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "staging")  # M10 PR 5: real, still refused
    assert runs.read_environment() == "staging"
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "demo")
    assert runs.read_environment() is None


# ── the review round (2026-12-08): URLs, pace, client, live gates ───────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1\uff03@evil.com",  # urlsplit itself raises ValueError (zara L3)
        "http://user@127.0.0.1:8000",  # a user without a password (D02)
        "http://[::ffff:127.0.0.1]:8000",
        "http://127.1:8000",
        "http://2130706433:8000",
        "http://localhost.:8000",
        "http://evil.com#@127.0.0.1",
        "http://127.0.0.1:8000@evil.com",
    ],
)
def test_more_urls_are_refused_never_raised(url: str) -> None:
    with pytest.raises(Refused):
        loopback_url(url, "--base-url")


def test_an_invalid_url_is_a_refusal_at_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, root = _repo(tmp_path)
    fake = FakeWidget()
    assert _run(_io(root, fake), "--base-url", "http://127.0.0.1\uff03@evil.com")[0] == 1
    assert "--base-url is not a valid URL" in capsys.readouterr().err
    assert fake.seen == []


def test_the_pace_comes_before_each_input_line(tmp_path: Path) -> None:
    """D29 and kenji 16: one pause before every write, and the input line after the pause, so
    `sent_at` is the send."""
    _, root = _repo(tmp_path)
    fake = FakeWidget(search_root=_reports(root))
    lines_at_pause: list[int] = []
    pauses: list[float] = []

    async def record(seconds: float) -> None:
        pauses.append(seconds)
        found = list(_reports(root).rglob("inputs.jsonl"))
        lines_at_pause.append(len(found[0].read_text().splitlines()) if found else 0)

    io_ = dataclasses.replace(_io(root, fake), sleep=record)
    assert _run(io_, "--business", PAWS)[0] == 0
    writes = [s for s in fake.seen if s.method != "GET"]
    assert pauses == [0.6] * len(writes)
    assert lines_at_pause == list(range(len(writes)))  # the k-th pause sees k lines
    assert [len(s.input_lines) for s in writes] == list(range(1, len(writes) + 1))


def test_the_defaults_are_recorded(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    assert _run(_io(root, FakeWidget()), "--business", PAWS)[0] == 0
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    info = json.loads((run_dir / RUN_FILE).read_text())
    assert (info["concurrency"], info["pace_ms"], info["warmup_rounds"]) == (1, 600, 3)
    assert info["design_target"].startswith("agent_router = on")


class _Redirect(FakeWidget):
    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host != "127.0.0.1":
            self.seen.append(type(self.seen[0])(request.method, "OFFHOST", {}, b"", []))
            return httpx2.Response(500)
        if request.url.path == "/v1/widget/sessions":
            super().handle(request)
            return httpx2.Response(307, headers={"location": "http://elsewhere.example/x"})
        return super().handle(request)


def test_a_redirect_is_never_followed(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    fake = _Redirect()
    assert _run(_io(root, fake), "--business", PAWS)[0] == 0
    assert all(s.path != "OFFHOST" for s in fake.seen)
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["sessions"]["outcomes"] == {"session_failed": 1}


def test_the_client_neither_follows_redirects_nor_reads_proxies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """zara L4: `trust_env=False` keeps an `ALL_PROXY` from carrying the bearer token elsewhere.
    Under `MockTransport` httpx2 mounts no proxy either way, so the client's arguments are pinned
    directly (the mutation pass's D34)."""
    made: list[dict[str, object]] = []
    real = httpx2.AsyncClient

    class Spy(real):  # type: ignore[misc, valid-type]
        def __init__(self, *args: object, **kwargs: object) -> None:
            made.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", Spy)
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.invalid:9")
    _, root = _repo(tmp_path)
    assert _run(_io(root, FakeWidget()), "--business", PAWS)[0] == 0
    assert len(made) == 1
    assert made[0]["trust_env"] is False and made[0]["follow_redirects"] is False


class _Limited(FakeWidget):
    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/widget/messages":
            super().handle(request)
            return httpx2.Response(429, json={"error": "rate_limited"})
        return super().handle(request)


def test_a_429_is_limited_and_not_sent(tmp_path: Path) -> None:
    _, root = _repo(tmp_path)
    assert _run(_io(root, _Limited()), "--business", PAWS)[0] == 0
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    cell = json.loads((run_dir / "summary.json").read_text())["by_design_tag"]["answer"]
    assert cell == {"n": 1, "sent": 0, "as_designed": 0, "observed": {"limited": 1}, "intents": {}}
    markdown = (run_dir / "summary.md").read_text()
    assert "| answer | 1 | 0 | 0 of 0 | limited 1 |" in markdown


def test_stdout_not_a_terminal_refuses_live(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _frozen(tmp_path)
    fake = FakeWidget()
    io_ = dataclasses.replace(_io(root, fake, typed="0.50"), stdout_is_terminal=lambda: False)
    assert _run(io_, "--live", "--max-usd", "0.50")[0] == 1
    assert "not confirmed" in capsys.readouterr().err
    assert fake.seen == []


def _live_args(**changes: Any) -> runs.RunArgs:
    args = runs.RunArgs(
        dataset=None,
        businesses=(),
        base_url="http://127.0.0.1:8000",
        origin=ORIGIN,
        concurrency=1,
        pace_ms=600,
        live=True,
        max_usd=Decimal("0.50"),
        cap_text="0.50",
    )
    return dataclasses.replace(args, **changes)


def test_the_live_example_guard_holds_on_its_own(tmp_path: Path) -> None:
    """D16: a second layer behind `check` and `freeze`, reached directly."""
    root = _frozen(tmp_path)
    dataset = read_dataset(root.joinpath(*DATASET_PARTS))
    example = Scenario.model_validate(session("example-x"))
    dataset = dataclasses.replace(dataset, scenarios=(*dataset.scenarios, example))
    git = GitInfo(root=root, commit="c" * 40, uncommitted_changes=False)
    io_ = _io(root, FakeWidget(), typed="0.50")
    with pytest.raises(Refused, match="format example"):
        runs._check_live(_live_args(), dataset, git, io_, (PAWS,), "http://127.0.0.1:8000")


def test_live_reads_the_default_dataset_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """zara L2: a crafted --dataset cannot feed a live run."""
    root = _frozen(tmp_path)
    copy = tmp_path / "repo" / "evals" / "datasets" / "conversations" / "v0.9"
    shutil.copytree(root.joinpath(*DATASET_PARTS), copy)
    fake = FakeWidget()
    io_ = _io(root, fake, typed="0.50")
    out = io.StringIO()
    args = ["--dataset", str(copy), "run", "--live", "--max-usd", "0.50"]
    assert main(args, out=out, io=io_) == 1
    assert "a live run reads the default dataset only" in capsys.readouterr().err
    assert fake.seen == []


def test_the_live_ledger_records_every_attempt_and_refuses_a_silent_repeat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """kenji 12: one line per business before its first session; a repeat of the same version,
    business and driver configuration needs --again REASON, whatever the commit or freeze."""
    root = _frozen(tmp_path)
    ledger = root / "evals" / "reports" / "conversations" / "live-runs.jsonl"
    live = ("--live", "--max-usd", "0.50", "--business", PAWS)
    fake = FakeWidget(search_root=_reports(root))
    assert _run(_io(root, fake, typed="0.50"), *live)[0] == 0
    entries = [json.loads(x) for x in ledger.read_text().splitlines()]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["business_id"] == PAWS and entry["again_reason"] is None
    assert entry["run_id"].endswith("-live-paws-and-co") and entry["max_usd"] == "0.50"
    # written before the first session request: the session's send saw no ledger line missing
    first_session = next(s for s in fake.seen if s.path == "/v1/widget/sessions")
    assert first_session.input_lines[-1]["step"] == "session"
    fake = FakeWidget()
    moved = dataclasses.replace(
        _io(root, fake, typed="0.50"),
        git=lambda: GitInfo(root=root, commit="d" * 40, uncommitted_changes=False),
    )
    assert _run(moved, *live)[0] == 1  # the results were committed: another commit, still a repeat
    assert "--again REASON" in capsys.readouterr().err
    assert fake.seen == []
    # a re-frozen copy of the same version (another freeze hash) is still a repeat
    entry_line = ledger.read_text()
    ledger.write_text(entry_line.replace(entry["freeze_sha256"], "0" * 64))
    assert _run(_io(root, FakeWidget(), typed="0.50"), *live)[0] == 1
    assert "--again REASON" in capsys.readouterr().err
    ledger.write_text(entry_line)
    later = dataclasses.replace(_io(root, FakeWidget(), typed="0.50"), now=_later(1))
    assert _run(later, *live, "--again", "server fix")[0] == 0
    reasons = [json.loads(x)["again_reason"] for x in ledger.read_text().splitlines()]
    assert reasons == [None, "server fix"]
    # another configuration is not a repeat
    later = dataclasses.replace(_io(root, FakeWidget(), typed="0.50"), now=_later(2))
    assert _run(later, *live, "--pace-ms", "700")[0] == 0
    assert len(ledger.read_text().splitlines()) == 3


def test_a_run_folder_that_exists_writes_no_ledger_line(tmp_path: Path) -> None:
    root = _frozen(tmp_path)
    live = ("--live", "--max-usd", "0.50", "--business", PAWS)
    assert _run(_io(root, FakeWidget(), typed="0.50"), *live)[0] == 0
    ledger = root / "evals" / "reports" / "conversations" / "live-runs.jsonl"
    # the same start time: the folder exists, so the run stops before its ledger line
    again = _run(_io(root, FakeWidget(), typed="0.50"), *live, "--again", "same second")
    assert again[0] == 1
    assert len(ledger.read_text().splitlines()) == 1


def _later(hours: int) -> Callable[[], datetime]:
    clock = _clock(hours)
    return lambda: next(clock)


@pytest.mark.parametrize(
    "args",
    [("--again", "x"), ("--live", "--max-usd", "0.50", "--again", " "), ("--again", "x" * 201)],
)
def test_again_needs_live_and_a_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: tuple[str, ...]
) -> None:
    _, root = _repo(tmp_path)
    with pytest.raises(SystemExit) as caught:
        _run(_io(root, FakeWidget()), *args)
    assert caught.value.code == 2
    assert "--again REASON" in capsys.readouterr().err
