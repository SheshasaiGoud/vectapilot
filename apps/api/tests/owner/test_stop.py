"""`python -m vectapilot_api.owner paid-calls|tool-writes disable --all-configured`, the global
stop (ledger E5, decided by shesha 2026-12-23), without a database.

The CLI's `stop` seam runs the real loop (`owner.stop.stop_each`) on `FakeTransactions`, with a
scripted stand-in for `set_switch` and a fixed clock, so the audit rows each business gets are
visible; `test_stop_db.py` runs the real loop against Postgres. Also here: the argument rules
(exit 2), the refusals before any connection (exit 1), the report and its verdict, the database
out of reach (a local port nothing listens on), and the stop's list against every business the
API builds an agent for.
"""

import asyncio
import io
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, get_args

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.owner.fakes import FakeTransactions
from tests.tools.helpers import REPO_ROOT
from vectapilot_api.agent.profiles import business_types
from vectapilot_api.config import Settings
from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch, InsecureTransport
from vectapilot_api.deploy.preflight import MAX_MANIFEST_BYTES, manifest_businesses
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.switches import SwitchName
from vectapilot_api.owner import stop as owner_stop
from vectapilot_api.owner.cli import (
    CORPUS_DIR_ALONE,
    ENABLE_ALL_REFUSED,
    NO_BUSINESS,
    NO_CORPUS,
    STOP_TAKES_EFFECT,
    SWITCH_TAKES_EFFECT,
    OwnerCliSettings,
    corpus_label,
    main,
)
from vectapilot_api.owner.stop import (
    COMMAND_TIMEOUT_S,
    CONNECT_TIMEOUT_S,
    LAST_RUNG,
    LIMITS,
    NEXT_STEP,
    REFUSED_NEXT_STEP,
    BusinessStop,
    OnResult,
    StopRun,
    business_line,
    run_global_stop,
    stop_each,
    stop_with_owner,
    summary,
    verdict,
)
from vectapilot_api.owner.switches import SwitchRefused, SwitchSet
from vectapilot_api.tools.files import load_tools_dir
from vectapilot_api.transport import POSTGRES_VERIFY_FULL_REQUIRED

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
CORPUS: Final = REPO_ROOT / "data" / "sample"
SANDBOX: Final = REPO_ROOT / "data" / "sandbox"
MARKER: Final = "zqxmarker"
"""A value that must never be printed: it stands in for an error's message (a host, a value)."""
NOW: Final = datetime(2026, 12, 23, 10, 15, 2, 123456, tzinfo=UTC)
A: Final = "alpha-clinic"
B: Final = "bravo-shop"
C: Final = "charlie-vet"


def corpus(root: Path, *businesses: str) -> Path:
    """A corpus folder under `root` with a valid manifest per business (Paws & Co's, renamed)."""
    template = json.loads((CORPUS / "paws-and-co" / "manifest.json").read_text("utf-8"))
    folder = root / "corpus"
    for business in businesses:
        (folder / business).mkdir(parents=True)
        data = {**template, "business_id": business}
        (folder / business / "manifest.json").write_text(json.dumps(data), "utf-8")
    folder.mkdir(exist_ok=True)
    return folder


class Scripted:
    """The stand-in for `set_switch`: an outcome or an error per business (default `CHANGED`)."""

    def __init__(self, **script: SwitchSet | BaseException) -> None:
        self.script = {key.replace("_", "-"): value for key, value in script.items()}
        self.asked: list[str] = []

    async def __call__(self, connection: AsyncConnection, business_id: BusinessId) -> SwitchSet:
        self.asked.append(business_id)
        planned = self.script.get(business_id, SwitchSet.CHANGED)
        if isinstance(planned, BaseException):
            raise planned
        return planned


class Stand:
    """The CLI's `stop` seam: the real loop on fake transactions, a scripted body, a clock."""

    def __init__(
        self,
        apply: Scripted | None = None,
        *,
        transactions: FakeTransactions | None = None,
        clock: datetime | BaseException = NOW,
    ) -> None:
        self.apply = apply or Scripted()
        self.transactions = transactions or FakeTransactions()
        self.clock = clock
        self.calls: list[tuple[str, tuple[str, ...], str, str, str]] = []

    def __call__(
        self,
        url: str,
        businesses: Sequence[BusinessId],
        environment: Any,
        actor: str,
        name: SwitchName,
        on_result: OnResult,
    ) -> StopRun:
        self.calls.append((url, tuple(businesses), environment, actor, name))

        async def clock() -> datetime:
            if isinstance(self.clock, BaseException):
                raise self.clock
            return self.clock

        return asyncio.run(
            stop_each(
                self.transactions,
                businesses,
                actor=actor,
                name=name,
                clock=clock,
                apply=self.apply,
                on_result=on_result,
            )
        )

    def rows(self) -> list[tuple[str, str, str, str]]:
        """(business, command, outcome, actor) of every audit row, in order."""
        return [
            (row["business_id"], row["command"], row["outcome"], row["actor"])
            for row in self.transactions.audits()
        ]


def run(
    *argv: str,
    environment: str | None = "local",
    url: str | None = OWNER,
    stand: Any = None,
    cwd: Path = REPO_ROOT,
    **fields: Any,
) -> tuple[int, str, str, Any]:
    seam = stand if stand is not None else Stand()
    values: dict[str, Any] = dict(fields)
    if environment is not None:
        values["environment"] = environment
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: OwnerCliSettings.model_validate(values),
        url=lambda: url,
        stop=seam,
        cwd=lambda: cwd,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), seam


def stop(group: str, folder: Path, **kwargs: Any) -> tuple[int, str, str, Any]:
    return run(group, "disable", "--all-configured", "--corpus-dir", str(folder), **kwargs)


def header(group: str, folder: Path, count: int) -> str:
    """The first line. `tmp_path` is in no git checkout; the repository's corpus is."""
    where = (
        f"data/sample (checkout folder {REPO_ROOT.name})"
        if folder.resolve() == CORPUS.resolve()
        else f"{folder.name} (not in a git checkout)"
    )
    return (
        f"{group} disable --all-configured: {count} configured businesses, from the manifests in"
        f" {where}"
    )


def resume(group: str, *businesses: str) -> list[str]:
    return [
        f"  uv run python -m vectapilot_api.owner {group} enable --business {b}" for b in businesses
    ]


# ── The arguments (exit 2, nothing run) ──────────────────────────────────────────────────────


@pytest.mark.parametrize("group", ["paid-calls", "tool-writes"])
@pytest.mark.parametrize(
    "argv",
    [
        ("disable", "--business", A, "--all-configured"),
        ("disable",),
        ("enable", "--business", A, "--all-configured"),
        ("enable",),
        ("enable", "--business", A, "--corpus-dir", "x"),
    ],
    ids=["both", "neither", "enable with both", "enable with neither", "enable with a corpus"],
)
def test_exactly_one_target_is_required(
    group: str, argv: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    stand = Stand()
    with pytest.raises(SystemExit) as exited:
        run(group, *argv, stand=stand)
    assert exited.value.code == 2
    assert stand.calls == [] and stand.transactions.opened == 0
    assert capsys.readouterr().err  # argparse says why


@pytest.mark.parametrize("group", ["paid-calls", "tool-writes"])
def test_enable_all_configured_is_refused_with_the_reason(
    group: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Q-E5-3 (a): a resume that reaches too far spends money; one business at a time.
    stand = Stand()
    with pytest.raises(SystemExit) as exited:
        run(group, "enable", "--all-configured", stand=stand)
    assert exited.value.code == 2
    assert stand.calls == []
    assert capsys.readouterr().err.endswith(f"error: {ENABLE_ALL_REFUSED}\n")


def test_a_corpus_folder_without_all_configured_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exited:
        run("paid-calls", "disable", "--business", A, "--corpus-dir", str(CORPUS))
    assert exited.value.code == 2
    assert capsys.readouterr().err.endswith(f"error: {CORPUS_DIR_ALONE}\n")


# ── Refused before any connection (exit 1) ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"environment": None}, "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or"),
        ({"environment": "demo"}, "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or"),
        ({"environment": "staging"}, "set VECTAPILOT_OWNER_ACTOR on a deployed environment"),
        ({"environment": "production"}, "set VECTAPILOT_OWNER_ACTOR on a deployed environment"),
        (
            {"environment": "production", "owner_actor": "local"},
            "set VECTAPILOT_OWNER_ACTOR on a deployed environment",
        ),
        ({"url": None}, "VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set"),
        ({"url": None, "environment": "staging"}, "set VECTAPILOT_OWNER_ACTOR"),  # actor first
    ],
    ids=[
        "no environment",
        "unknown environment",
        "staging without an actor",
        "production without an actor",
        "production as local",
        "no owner url",
        "the actor before the url",
    ],
)
def test_the_environment_actor_and_url_are_refused_before_any_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fields: dict[str, Any], message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    arguments: dict[str, Any] = {"environment": "local", **fields}
    code, out, err, stand = run(
        "paid-calls", "disable", "--all-configured", "--corpus-dir", str(CORPUS), **arguments
    )
    assert (code, out, stand.calls) == (1, "", [])
    assert err.startswith(f"paid-calls disable refused: {message}")


def test_without_any_corpus_folder_the_stop_is_refused(tmp_path: Path) -> None:
    code, out, err, stand = run("paid-calls", "disable", "--all-configured", cwd=tmp_path)
    assert (code, out, stand.calls) == (1, "", [])
    assert err == f"paid-calls disable refused: {NO_CORPUS}\n"


def test_a_corpus_without_any_business_is_refused(tmp_path: Path) -> None:
    folder = corpus(tmp_path)
    (folder / "README.md").write_text("not a business", "utf-8")
    (folder / "no-manifest").mkdir()
    code, out, err, stand = stop("tool-writes", folder)
    assert (code, out, stand.calls) == (1, "", [])
    assert err == f"tool-writes disable refused: {NO_BUSINESS}\n"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"{not json", "zz-broken/manifest.json is not a valid corpus manifest"),
        (b"\xff\xfe not utf-8", "the corpus folder cannot be read (UnicodeDecodeError)"),
        (b"x" * (MAX_MANIFEST_BYTES + 1), "zz-broken/manifest.json is larger than"),
    ],
    ids=["not json", "not utf-8", "too large"],
)
def test_a_manifest_that_cannot_be_read_refuses_the_whole_stop(
    tmp_path: Path, content: bytes, message: str
) -> None:
    folder = corpus(tmp_path, A)
    (folder / "zz-broken").mkdir()
    (folder / "zz-broken" / "manifest.json").write_bytes(content)
    code, out, err, stand = stop("paid-calls", folder)
    assert (code, out, stand.calls) == (1, "", [])
    assert err.startswith(f"paid-calls disable refused: {message}")


def test_a_manifest_naming_another_business_refuses_the_whole_stop(tmp_path: Path) -> None:
    folder = corpus(tmp_path, A)
    (folder / A).rename(folder / "elsewhere")
    code, _, err, stand = stop("paid-calls", folder)
    assert (code, stand.calls) == (1, [])
    assert err == (
        "paid-calls disable refused: elsewhere/manifest.json names another business than its"
        " folder\n"
    )


def test_a_corpus_path_that_is_not_a_folder_is_refused(tmp_path: Path) -> None:
    code, _, err, stand = stop("paid-calls", tmp_path / "missing")
    assert (code, stand.calls) == (1, [])
    assert err == (
        "paid-calls disable refused: the corpus folder (VECTAPILOT_CORPUS_DIR) is missing\n"
    )


# ── Which businesses ────────────────────────────────────────────────────────────────────────


def test_every_business_of_the_manifests_is_stopped_in_sorted_order(tmp_path: Path) -> None:
    folder = corpus(tmp_path, C, A, B)
    code, out, err, stand = stop(
        "paid-calls", folder, environment="production", owner_actor="shesha"
    )

    assert (code, err) == (0, "")
    assert stand.calls == [(OWNER, (A, B, C), "production", "shesha", "paid_calls")]
    assert stand.apply.asked == [A, B, C]
    assert stand.rows() == [
        (A, "paid-calls-disable", "ok", "shesha"),
        (B, "paid-calls-disable", "ok", "shesha"),
        (C, "paid-calls-disable", "ok", "shesha"),
    ]
    assert out.splitlines()[0] == header("paid-calls", folder, 3)


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
def test_the_stop_runs_on_every_environment(environment: str, tmp_path: Path) -> None:
    code, _, _, stand = stop(
        "tool-writes", corpus(tmp_path, A), environment=environment, owner_actor="shesha"
    )
    assert code == 0
    assert stand.calls[0][2:] == (environment, "shesha", "tool_writes")


def test_local_runs_are_audited_as_local(tmp_path: Path) -> None:
    _, _, _, stand = stop("paid-calls", corpus(tmp_path, A))
    assert stand.rows() == [(A, "paid-calls-disable", "ok", "local")]


def test_the_corpus_folder_setting_and_then_the_checkout_are_read(tmp_path: Path) -> None:
    folder = corpus(tmp_path, B)
    _, _, _, stand = run("paid-calls", "disable", "--all-configured", corpus_dir=folder)
    assert stand.calls[0][1] == (B,)
    _, out, _, stand = run("paid-calls", "disable", "--all-configured")  # data/sample from cwd
    assert stand.calls[0][1] == manifest_businesses(CORPUS)
    assert out.splitlines()[0] == header("paid-calls", CORPUS, len(manifest_businesses(CORPUS)))


def test_the_corpus_option_wins_over_the_setting(tmp_path: Path) -> None:
    chosen = corpus(tmp_path / "chosen", A)
    _, _, _, stand = stop("paid-calls", chosen, corpus_dir=corpus(tmp_path / "set", B))
    assert stand.calls[0][1] == (A,)


def test_every_business_the_api_builds_an_agent_for_is_in_the_stops_list() -> None:
    """The stop covers every business that can make a paid call (§3 of the plan's E5 section):
    `create_app` builds an agent only for a business `business_types` accepts over the tools
    folder and the corpus. If the API ever picks its businesses another way, this fails instead
    of leaving one outside the stop."""
    _, _, _, stand = run("paid-calls", "disable", "--all-configured", "--corpus-dir", str(CORPUS))
    served = set(business_types(load_tools_dir(SANDBOX), CORPUS))
    assert served  # the positive control: the sample stack serves businesses
    assert served <= set(stand.calls[0][1])


# ── The report, the resume block and the verdict ────────────────────────────────────────────


def test_a_full_stop_prints_each_business_the_time_the_resume_block_and_the_verdict(
    tmp_path: Path,
) -> None:
    folder = corpus(tmp_path, A, B, C)
    apply = Scripted(bravo_shop=SwitchSet.UNCHANGED, charlie_vet=SwitchSet.UNREGISTERED)
    code, out, err, stand = stop("paid-calls", folder, stand=Stand(apply))

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        header("paid-calls", folder, 3),
        f"paid-calls disable: {A}: now disabled (owner_audit row written)",
        f"paid-calls disable: {B}: already disabled, nothing changed (owner_audit row written)",
        f"paid-calls disable: {C}: not registered: it cannot serve, nothing to stop (owner_audit"
        " refused row written)",
        STOP_TAKES_EFFECT["paid_calls"],
        "database time after the last commit: 2026-12-23T10:15:02.123+00:00",
        "To resume paid_calls: one business at a time, only those you mean to resume (this run"
        " changed them; keep this list):",
        *resume("paid-calls", A),
        "Already disabled before this run: leave them off, unless an earlier run of the stop"
        " listed them to resume:",
        f"  {B}",
        "global stop: paid_calls disabled for every configured business (3: 1 changed, 1 already,"
        " 1 not registered)",
    ]
    assert stand.rows() == [
        (A, "paid-calls-disable", "ok", "local"),
        (B, "paid-calls-disable", "ok", "local"),
        (C, "paid-calls-disable", "refused", "local"),
    ]


def test_a_repeat_changes_nothing_and_has_nothing_to_resume(tmp_path: Path) -> None:
    apply = Scripted(alpha_clinic=SwitchSet.UNCHANGED, bravo_shop=SwitchSet.UNCHANGED)
    code, out, _, _ = stop("tool-writes", corpus(tmp_path, A, B), stand=Stand(apply))
    lines = out.splitlines()
    assert code == 0
    assert (
        "To resume tool_writes: nothing to resume from this run (it changed no business)" in lines
    )
    assert not any("enable --business" in line for line in lines)
    assert lines[-1] == (
        "global stop: tool_writes disabled for every configured business (2: 0 changed, 2 already,"
        " 0 not registered)"
    )


def test_the_tool_writes_stop_audits_and_resumes_its_own_switch(tmp_path: Path) -> None:
    code, out, _, stand = stop("tool-writes", corpus(tmp_path, A, B))
    assert code == 0
    assert [row[1] for row in stand.rows()] == ["tool-writes-disable", "tool-writes-disable"]
    assert STOP_TAKES_EFFECT["tool_writes"] in out.splitlines()
    assert resume("tool-writes", A, B) == [
        line for line in out.splitlines() if line.startswith("  uv run")
    ]


@pytest.mark.parametrize(
    ("group", "name"), [("paid-calls", "paid_calls"), ("tool-writes", "tool_writes")]
)
def test_a_run_where_no_business_is_registered_stopped_nothing_and_exits_1(
    tmp_path: Path, group: str, name: SwitchName
) -> None:
    """zara's B1 (Q-B1 (a)): the wrong --corpus-dir (a fixture folder) or the wrong database
    finds no registered business: it must never read as a complete stop."""
    apply = Scripted(alpha_clinic=SwitchSet.UNREGISTERED, bravo_shop=SwitchSet.UNREGISTERED)
    code, out, err, stand = stop(group, corpus(tmp_path, A, B), stand=Stand(apply))
    lines = out.splitlines()

    assert (code, err) == (1, "")
    assert STOP_TAKES_EFFECT[name] not in lines  # nothing was stopped, so nothing acts
    assert lines[-1] == (
        "global stop: NOTHING STOPPED: none of the 2 configured businesses is registered in this"
        f" database (wrong --corpus-dir or database?); {LAST_RUNG[name]}"
    )
    assert [row[2] for row in stand.rows()] == ["refused", "refused"]


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_on_a_deployed_environment_a_complete_verdict_names_the_unregistered(
    tmp_path: Path, environment: str
) -> None:
    apply = Scripted(bravo_shop=SwitchSet.UNREGISTERED, charlie_vet=SwitchSet.UNREGISTERED)
    code, out, _, _ = stop(
        "paid-calls",
        corpus(tmp_path, A, B, C),
        stand=Stand(apply),
        environment=environment,
        owner_actor="shesha",
    )
    assert code == 0
    assert out.splitlines()[-1] == (
        "global stop: paid_calls disabled for every configured business (3: 1 changed, 0 already,"
        f" 2 not registered: {B}, {C})"
    )


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_locally_a_complete_verdict_counts_the_unregistered_only(
    tmp_path: Path, environment: str
) -> None:
    apply = Scripted(bravo_shop=SwitchSet.UNREGISTERED)
    code, out, _, _ = stop(
        "paid-calls", corpus(tmp_path, A, B), stand=Stand(apply), environment=environment
    )
    assert code == 0
    assert out.splitlines()[-1].endswith("(2: 1 changed, 0 already, 1 not registered)")


# ── Failures: one business never hides the others ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("error", "line", "outcome"),
    [
        (
            OperationalError("UPDATE", {}, OSError(MARKER)),
            "failed: OperationalError (a re-run shows its state)",
            "failed",
        ),
        (OSError(MARKER), "failed: OSError (a re-run shows its state)", "failed"),
        (RuntimeError(MARKER), "failed: RuntimeError (a re-run shows its state)", "failed"),
        (
            SwitchRefused("the switch is set inside its own business's transaction"),
            "failed: the switch is set inside its own business's transaction (a re-run shows its"
            " state)",
            "refused",
        ),
    ],
    ids=["database error", "os error", "any other error", "its own guard"],
)
def test_a_failed_business_is_reported_and_the_loop_goes_on(
    tmp_path: Path, error: BaseException, line: str, outcome: str
) -> None:
    folder = corpus(tmp_path, A, B, C)
    code, out, err, stand = stop("paid-calls", folder, stand=Stand(Scripted(bravo_shop=error)))
    lines = out.splitlines()

    assert (code, err) == (1, "")
    assert stand.apply.asked == [A, B, C]  # the loop went on
    assert lines[2] == f"paid-calls disable: {B}: {line}"
    assert [row[:3] for row in stand.rows()] == [
        (A, "paid-calls-disable", "ok"),
        (B, "paid-calls-disable", outcome),
        (C, "paid-calls-disable", "ok"),
    ]
    assert resume("paid-calls", A, C) == [line for line in lines if line.startswith("  uv run")]
    assert lines[-1] == (
        "global stop: INCOMPLETE: paid_calls not disabled for 1 of 3 configured businesses; re-run"
        " it, then deactivate the keys (runbook 7.4)"
    )
    assert MARKER not in out


def test_a_failure_whose_row_cannot_be_written_says_so(tmp_path: Path) -> None:
    # B's own transaction is the 2nd; its failed row's transaction the 3rd, whose insert fails.
    transactions = FakeTransactions(fail_inserts={3: OSError(MARKER)})
    stand = Stand(
        Scripted(bravo_shop=OperationalError("UPDATE", {}, OSError(MARKER))),
        transactions=transactions,
    )
    code, out, _, _ = stop("tool-writes", corpus(tmp_path, A, B), stand=stand)
    lines = out.splitlines()
    assert code == 1
    assert lines[2] == (
        f"tool-writes disable: {B}: failed: OperationalError, and the failed row could not be"
        " written to owner_audit: OSError (a re-run shows its state)"
    )
    assert lines[-1] == (
        "global stop: INCOMPLETE: tool_writes not disabled for 1 of 2 configured businesses;"
        f" {NEXT_STEP['tool_writes']}"
    )
    assert MARKER not in out


def test_another_environments_database_ends_the_loop_unaudited(tmp_path: Path) -> None:
    folder = corpus(tmp_path, A, B)
    stand = Stand(Scripted(alpha_clinic=DeploymentMismatch(DEPLOYMENT_MISMATCH)))
    code, out, err, _ = stop("paid-calls", folder, stand=stand)

    assert (code, err) == (1, "")
    assert stand.apply.asked == [A]  # never B
    assert stand.rows() == []  # not this command's database: never audited
    assert out.splitlines() == [
        header("paid-calls", folder, 2),
        f"paid-calls disable refused: {DEPLOYMENT_MISMATCH}",
        f"paid-calls disable: {A}: not attempted, nothing changed",
        f"paid-calls disable: {B}: not attempted, nothing changed",
        "To resume paid_calls: nothing to resume from this run (it changed no business)",
        "global stop: INCOMPLETE: paid_calls not disabled for 2 of 2 configured businesses; fix"
        " what the refusal names, then re-run; else deactivate the keys (runbook 7.4)",
    ]


def test_a_mismatch_after_a_change_keeps_the_change_in_the_report(tmp_path: Path) -> None:
    stand = Stand(Scripted(bravo_shop=DeploymentMismatch(DEPLOYMENT_MISMATCH)))
    code, out, _, _ = stop("paid-calls", corpus(tmp_path, A, B, C), stand=stand)
    lines = out.splitlines()
    assert code == 1
    assert lines[1:5] == [
        f"paid-calls disable: {A}: now disabled (owner_audit row written)",
        f"paid-calls disable refused: {DEPLOYMENT_MISMATCH}",
        f"paid-calls disable: {B}: not attempted, nothing changed",
        f"paid-calls disable: {C}: not attempted, nothing changed",
    ]
    assert resume("paid-calls", A) == [line for line in lines if line.startswith("  uv run")]
    assert lines[-1].startswith("global stop: INCOMPLETE: paid_calls not disabled for 2 of 3")


def test_a_clock_that_cannot_be_read_changes_no_verdict(tmp_path: Path) -> None:
    stand = Stand(clock=OperationalError("SELECT", {}, OSError(MARKER)))
    code, out, _, _ = stop("paid-calls", corpus(tmp_path, A), stand=stand)
    assert code == 0
    assert "database time after the last commit: not read (OperationalError)" in out.splitlines()
    assert MARKER not in out


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            InsecureTransport(POSTGRES_VERIFY_FULL_REQUIRED),
            f"paid-calls disable refused: {POSTGRES_VERIFY_FULL_REQUIRED}; nothing was stopped:"
            " fix what the refusal names, then re-run; else runbook 7.4",
        ),
        (
            OSError(MARKER),
            "paid-calls disable failed: OSError; what was stopped is not known: re-run it",
        ),
    ],
    ids=["the transport", "anything else"],
)
def test_an_error_outside_the_loop_is_a_fixed_line_and_exit_1(
    tmp_path: Path, error: BaseException, expected: str
) -> None:
    def broken(*args: object) -> StopRun:
        raise error

    code, out, err, _ = stop("paid-calls", corpus(tmp_path, A), stand=broken)
    assert code == 1
    assert out.splitlines() == [header("paid-calls", tmp_path / "corpus", 1)]
    assert err == f"{expected}\n"
    assert MARKER not in err


def test_without_a_reachable_database_every_business_fails_and_the_stop_is_incomplete(
    tmp_path: Path,
) -> None:
    """§5's first failure mode, for real: the owner's URL names a local port nothing listens on,
    so each business's transaction and its failed row both fail to connect (`AuditUnwritten`),
    the loop goes on to the next, and the server's time is not read."""
    folder = corpus(tmp_path, A, B)
    code, out, err, _ = stop("paid-calls", folder, stand=run_global_stop)
    lines = out.splitlines()

    assert (code, err) == (1, "")
    for business, line in zip((A, B), lines[1:3], strict=True):
        assert line.startswith(f"paid-calls disable: {business}: failed: ")
        assert ", and the failed row could not be written to owner_audit: " in line
        assert line.endswith(" (a re-run shows its state)")
    assert lines[3].startswith("database time after the last commit: not read (")
    assert lines[-1] == (
        "global stop: INCOMPLETE: paid_calls not disabled for 2 of 2 configured businesses; re-run"
        " it, then deactivate the keys (runbook 7.4)"
    )
    assert "not-a-real-secret" not in out


def test_the_transport_is_checked_before_the_engine_exists() -> None:
    # Staging needs ssl=verify-full: refused before any connection, nothing attempted.
    url = "postgresql+asyncpg://owner:not-a-real-secret@db.invalid:25060/db"
    with pytest.raises(InsecureTransport) as refused:
        asyncio.run(stop_with_owner(url, [A], "staging", actor="shesha", name="paid_calls"))
    assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED


# ── The pieces ──────────────────────────────────────────────────────────────────────────────


def test_the_loop_sorts_and_names_each_business_once() -> None:
    apply = Scripted()
    found = asyncio.run(
        stop_each(
            FakeTransactions(),
            [B, A, B],
            actor="local",
            name="paid_calls",
            clock=_clock,
            apply=apply,
        )
    )
    assert apply.asked == [A, B]
    assert found.configured == (A, B)
    assert found.results == (BusinessStop(A, SwitchSet.CHANGED), BusinessStop(B, SwitchSet.CHANGED))
    assert (found.server_time, found.time_failure, found.refused) == (NOW, None, None)


async def _clock() -> datetime:
    return NOW


def test_the_default_body_is_set_switch_to_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str, str]] = []

    async def fake_set_switch(
        connection: object, business_id: str, name: str, value: str
    ) -> SwitchSet:
        asked.append((business_id, name, value))
        return SwitchSet.UNCHANGED

    monkeypatch.setattr("vectapilot_api.owner.stop.set_switch", fake_set_switch)
    found = asyncio.run(
        stop_each(FakeTransactions(), [A], actor="local", name="tool_writes", clock=_clock)
    )
    assert asked == [(A, "tool_writes", "disabled")]  # never "enabled"
    assert found.results == (BusinessStop(A, SwitchSet.UNCHANGED),)


UNREGISTERED_BOTH: Final = (
    BusinessStop(A, SwitchSet.UNREGISTERED),
    BusinessStop(B, SwitchSet.UNREGISTERED),
)


@pytest.mark.parametrize(
    ("results", "refused", "complete", "not_stopped", "last"),
    [
        (
            (BusinessStop(A, SwitchSet.CHANGED), BusinessStop(B, SwitchSet.UNREGISTERED)),
            None,
            True,
            0,
            "global stop: paid_calls disabled for every configured business",
        ),
        (
            (BusinessStop(A, SwitchSet.CHANGED), BusinessStop(B, None, "OSError")),
            None,
            False,
            1,
            "global stop: INCOMPLETE",
        ),
        ((BusinessStop(A, SwitchSet.CHANGED),), "refused", False, 1, "global stop: INCOMPLETE"),
        ((), "refused", False, 2, "global stop: INCOMPLETE"),
        # Never reached by the loop (a refusal leaves its own business unattempted), but a
        # refused run is never complete, whatever its results say.
        (
            (BusinessStop(A, SwitchSet.CHANGED), BusinessStop(B, SwitchSet.CHANGED)),
            "x",
            False,
            0,
            "global stop: INCOMPLETE",
        ),
        # Q-B1 (a): every business answered, none registered: nothing was stopped.
        (UNREGISTERED_BOTH, None, False, 0, "global stop: NOTHING STOPPED"),
        ((), None, False, 0, "global stop: NOTHING STOPPED"),
    ],
    ids=[
        "complete",
        "one failed",
        "one not attempted",
        "none attempted",
        "refused",
        "none registered",
        "none at all",
    ],
)
def test_complete_means_one_stopped_every_business_answered_and_no_refusal(
    results: tuple[BusinessStop, ...],
    refused: str | None,
    complete: bool,
    not_stopped: int,
    last: str,
) -> None:
    configured = (A, B) if results or refused else ()
    found = StopRun(configured, results, refused=refused)
    assert (found.complete(), found.not_stopped()) == (complete, not_stopped)
    assert verdict(found, name="paid_calls", deployed=False).startswith(last)


@pytest.mark.parametrize("name", get_args(SwitchName))
def test_each_verdicts_next_step_fits_its_switch(name: SwitchName) -> None:
    failed = StopRun((A,), (BusinessStop(A, None, "OSError"),))
    refused = StopRun((A,), (), refused="refused")
    nothing = StopRun((A,), (BusinessStop(A, SwitchSet.UNREGISTERED),))
    assert verdict(failed, name=name, deployed=True).endswith(NEXT_STEP[name])
    assert verdict(refused, name=name, deployed=True).endswith(REFUSED_NEXT_STEP[name])
    assert verdict(nothing, name=name, deployed=True).endswith(LAST_RUNG[name])


def test_the_key_advice_is_only_for_paid_calls() -> None:
    # Deactivating a key stops model calls; a confirm calls no model.
    for steps in (NEXT_STEP, REFUSED_NEXT_STEP, LAST_RUNG):
        assert "7.4" in steps["paid_calls"]
        assert "key" not in steps["tool_writes"] and "7.4" not in steps["tool_writes"]


def test_the_summary_never_carries_the_sentence_without_a_stopped_business() -> None:
    failed = StopRun((A,), (BusinessStop(A, None, "OSError"),), time_failure="OSError")
    lines = summary(
        failed, group="paid-calls", name="paid_calls", takes_effect="SENTENCE", deployed=False
    )
    assert "SENTENCE" not in lines
    assert business_line(failed.results[0], group="paid-calls") == (
        f"paid-calls disable: {A}: failed: OSError (a re-run shows its state)"
    )


def test_every_switch_has_its_next_step_and_its_sentences() -> None:
    names = set(get_args(SwitchName))
    assert set(NEXT_STEP) == set(REFUSED_NEXT_STEP) == set(LAST_RUNG) == names
    assert set(SWITCH_TAKES_EFFECT) == set(STOP_TAKES_EFFECT) == names


# ── zara's S5: the stop's own sentence ──────────────────────────────────────────────────────


def test_the_stops_sentence_names_both_settings_and_their_default_sum() -> None:
    sentence = STOP_TAKES_EFFECT["paid_calls"]
    assert sentence == (
        "Paid calls may still start until paid_calls_cache_seconds + widget_turn_bound_seconds"
        " after the time below (about 90 s with the defaults; arithmetic, not measured); calls"
        " already sent are billed."
    )
    fields = Settings.model_fields
    defaults = (
        fields["paid_calls_cache_seconds"].default,
        fields["widget_turn_bound_seconds"].default,
    )
    assert defaults == (30.0, 60.0) and sum(defaults) == 90  # the "about 90 s"; change together
    assert STOP_TAKES_EFFECT["tool_writes"] == SWITCH_TAKES_EFFECT["tool_writes"]
    assert SWITCH_TAKES_EFFECT["paid_calls"] != sentence  # the single command keeps its own


# ── zara's S2: limits, and each line as its business finishes ───────────────────────────────


def test_each_business_transaction_starts_with_its_lock_and_statement_limits() -> None:
    transactions = FakeTransactions()
    asyncio.run(
        stop_each(
            transactions, [A, B], actor="local", name="paid_calls", clock=_clock, apply=Scripted()
        )
    )
    limits = [str(limit) for limit in LIMITS]
    assert limits == ["SET LOCAL lock_timeout = '2s'", "SET LOCAL statement_timeout = '5s'"]
    for business in (A, B):
        begin = transactions.log.index(("begin", business))
        assert transactions.log[begin + 1 : begin + 3] == [("statement", sql) for sql in limits]


def test_the_stops_engine_bounds_each_connection_and_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, object]] = []

    class Built(Exception):
        pass

    def fake_engine(url: str, **options: object) -> object:
        built.append(options)
        raise Built

    monkeypatch.setattr(owner_stop, "create_command_engine", fake_engine)
    with pytest.raises(Built):
        asyncio.run(stop_with_owner(OWNER, [A], "local", actor="local", name="paid_calls"))
    assert built == [
        {
            "environment": "local",
            "connect_timeout_s": CONNECT_TIMEOUT_S,
            "command_timeout_s": COMMAND_TIMEOUT_S,
        }
    ]
    assert (CONNECT_TIMEOUT_S, COMMAND_TIMEOUT_S) == (5.0, 10.0)


@pytest.mark.parametrize(
    ("given", "connect_args"),
    [
        ({}, {}),  # every other command: the engine as before
        (
            {"connect_timeout_s": 5.0, "command_timeout_s": 10.0},
            {"timeout": 5.0, "command_timeout": 10.0},
        ),
    ],
    ids=["no limits", "the stop's limits"],
)
def test_the_command_engine_hands_the_limits_to_asyncpg(
    monkeypatch: pytest.MonkeyPatch, given: dict[str, float], connect_args: dict[str, float]
) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine as real

    from vectapilot_api.db import create_command_engine

    seen: list[object] = []

    def recording(url: str, **options: Any) -> Any:
        seen.append(options["connect_args"])
        return real(url, **options)

    monkeypatch.setattr("vectapilot_api.db.create_async_engine", recording)
    engine = create_command_engine(OWNER, environment="local", **given)
    asyncio.run(engine.dispose())
    assert seen == [connect_args]


def test_each_line_is_printed_as_its_business_finishes(tmp_path: Path) -> None:
    out = io.StringIO()
    printed_before: dict[str, str] = {}

    class Peeking(Scripted):
        async def __call__(self, connection: AsyncConnection, business_id: BusinessId) -> SwitchSet:
            printed_before[business_id] = out.getvalue()
            return await super().__call__(connection, business_id)

    stand = Stand(Peeking(bravo_shop=OSError(MARKER)))
    code = main(
        [
            "paid-calls",
            "disable",
            "--all-configured",
            "--corpus-dir",
            str(corpus(tmp_path, A, B, C)),
        ],
        settings=lambda: OwnerCliSettings.model_validate({"environment": "local"}),
        url=lambda: OWNER,
        stop=stand,
        out=out,
        err=io.StringIO(),
    )
    assert code == 1
    assert f"{A}: now disabled" not in printed_before[A]
    assert f"{A}: now disabled" in printed_before[B]  # A's line is out before B starts
    assert f"{B}: failed: OSError" in printed_before[C]  # a failure too


def test_a_closed_terminal_does_not_end_the_stop() -> None:
    told: list[str] = []

    def broken(result: BusinessStop) -> None:
        told.append(result.business_id)
        raise BrokenPipeError

    apply = Scripted()
    found = asyncio.run(
        stop_each(
            FakeTransactions(),
            [A, B],
            actor="local",
            name="paid_calls",
            clock=_clock,
            apply=apply,
            on_result=broken,
        )
    )
    assert (apply.asked, told) == ([A, B], [A, B])
    assert found.complete()


# ── zara's N1: the folder, never an absolute home path ──────────────────────────────────────


def test_the_folder_is_shown_relative_to_its_checkout(tmp_path: Path) -> None:
    assert corpus_label(CORPUS) == f"data/sample (checkout folder {REPO_ROOT.name})"
    worktree = tmp_path / "deployed-sha"
    (worktree / "data" / "sample").mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: elsewhere\n", "utf-8")  # a worktree's .git is a file
    assert corpus_label(worktree / "data" / "sample") == (
        "data/sample (checkout folder deployed-sha)"
    )
    loose = tmp_path / "loose" / "sample"
    loose.mkdir(parents=True)
    assert corpus_label(loose) == "sample (not in a git checkout)"
    for label in (corpus_label(CORPUS), corpus_label(loose)):
        assert str(Path.home()) not in label and str(tmp_path) not in label
