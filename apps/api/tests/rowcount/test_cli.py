"""`python -m vectapilot_api.rowcount count` without a database (ledger N7): its refusals before
any connection, one and two nodes with a fake counter, the summary file, its exit codes, and that
nothing it prints names a URL, a host or a password."""

import io
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from tests.conftest import without_owner_url
from tests.retention.helpers import SAMPLE_BUSINESSES, corpus_copy
from vectapilot_api.config import Environment
from vectapilot_api.db import DeploymentMismatch
from vectapilot_api.rowcount import cli
from vectapilot_api.rowcount.cli import RowCountSettings, main
from vectapilot_api.rowcount.counts import (
    EXPIRED_TEXT,
    SCOPE_REFUSED,
    NodeCounts,
    NodeIdentity,
    NodeResult,
    RowCountRefused,
)

SOURCE: Final = (
    "postgresql+asyncpg://vectapilot:source-secret@source.example:25060/vectapilot?ssl=verify-full"
)
RESTORED: Final = (
    "postgresql+asyncpg://vectapilot:restored-secret@restored.example:25060/vectapilot"
    "?ssl=verify-full"
)
SECRETS: Final = ("source-secret", "restored-secret", "source.example", "restored.example")
AS_OF: Final = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)
"""The source server's `now()` in these fakes: the instant both nodes count expiry against."""
STARTED: Final = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
IDENTITIES: Final = (
    NodeIdentity("vectapilot", "203.0.113.7", 25060, STARTED),
    NodeIdentity("vectapilot", "203.0.113.9", 25060, STARTED.replace(day=18)),
)
"""The source's and a restored node's identities: another server, started later."""
LOCAL_SOURCE: Final = "postgresql+asyncpg://vectapilot:source-secret@127.0.0.1:5432/vectapilot"
LOCAL_RESTORED: Final = LOCAL_SOURCE.replace("/vectapilot", "/vectapilot_restored")
KEY_LOG: Final = "keylog-canary-path.log"
"""Never written: the refusal comes before any connection."""
A, B = SAMPLE_BUSINESSES


@pytest.fixture(autouse=True)
def no_key_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    return corpus_copy(tmp_path / "corpus")


def settings(
    corpus: Path | None, restored: str | None = RESTORED, environment: str = "staging"
) -> Callable[[], RowCountSettings]:
    values: dict[str, object] = {"environment": environment, "corpus_dir": corpus}
    if restored is not None:
        values["restored_database_url"] = restored
    return lambda: RowCountSettings(_env_file=None, **values)  # type: ignore[arg-type]


def counts(chunks: int = 12) -> NodeCounts:
    one = {"businesses": 1, "chunks": chunks, "handoffs": 2, EXPIRED_TEXT: 0}
    return {A: dict(one), B: dict(one)}


Calls = list[tuple[str, Environment, tuple[str, ...], datetime | None]]
Answer = NodeResult | NodeCounts | Exception
"""What the fake counter does for a node: a result, counts (wrapped with that node's identity
from `IDENTITIES` and the instant), or an error raised."""


def run_cli(
    argv: list[str],
    *,
    cli_settings: Callable[[], RowCountSettings],
    source: str | None = SOURCE,
    answers: Sequence[Answer] = (),
    cwd: Path | None = None,
    during: Callable[[], None] | None = None,
) -> tuple[int, str, str, Calls]:
    out, err = io.StringIO(), io.StringIO()
    calls: Calls = []
    pending = list(answers)

    def count(
        url: str, environment: Environment, businesses: Sequence[str], as_of: datetime | None
    ) -> NodeResult:
        calls.append((url, environment, tuple(businesses), as_of))
        if during is not None:
            during()
        answer = pending.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, NodeResult):
            return answer
        return NodeResult(IDENTITIES[len(calls) - 1], AS_OF if as_of is None else as_of, answer)

    code = main(
        argv,
        settings=cli_settings,
        source=lambda: source,
        count=count,
        cwd=lambda: cwd or Path("/nonexistent-cwd"),
        out=out,
        err=err,
    )
    text = out.getvalue() + err.getvalue()
    for secret in SECRETS:
        assert secret not in text
    return code, out.getvalue(), err.getvalue(), calls


# ── Refused before any connection ────────────────────────────────────────────────────────────


def test_no_environment_is_refused(monkeypatch: pytest.MonkeyPatch, corpus: Path) -> None:
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT")  # tests/conftest.py sets it for every test

    def no_environment() -> RowCountSettings:
        return RowCountSettings(_env_file=None)

    code, _, err, calls = run_cli(["count"], cli_settings=no_environment)

    assert (code, calls) == (1, [])
    assert err.startswith("row counts refused: set VECTAPILOT_ENVIRONMENT")
    with pytest.raises(ValidationError):
        no_environment()


def test_an_unreadable_restored_url_is_refused_without_echoing_it(corpus: Path) -> None:
    code, _, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored="not a url restored-secret")
    )

    assert (code, calls) == (1, [])
    assert "VECTAPILOT_RESTORED_DATABASE_URL" in err


def test_no_owner_url_is_refused(corpus: Path) -> None:
    code, _, err, calls = run_cli(["count"], cli_settings=settings(corpus), source=None)

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.OWNER_URL_REQUIRED}\n"


@pytest.mark.parametrize("role", ["vectapilot_app", "vectapilot_purge"])
@pytest.mark.parametrize("which", ["source", "restored"])
def test_a_url_of_the_app_or_purge_role_is_refused(corpus: Path, role: str, which: str) -> None:
    source = SOURCE.replace("//vectapilot:", f"//{role}:") if which == "source" else SOURCE
    restored = RESTORED.replace("//vectapilot:", f"//{role}:") if which == "restored" else RESTORED

    code, _, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=restored), source=source
    )

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.OWNER_ROLE_REQUIRED}\n"


@pytest.mark.parametrize(
    "restored",
    [
        SOURCE.replace("source-secret", "restored-secret"),  # another password, same database
        SOURCE.replace("vectapilot:source-secret", "other:restored-secret"),  # another user
        SOURCE,  # the very same URL
    ],
)
def test_two_urls_naming_the_same_database_are_refused(corpus: Path, restored: str) -> None:
    code, _, err, calls = run_cli(["count"], cli_settings=settings(corpus, restored=restored))

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.SAME_DATABASE}\n"


def test_the_default_port_is_the_same_port() -> None:
    explicit = SOURCE.replace(":25060", ":5432")
    implicit = SOURCE.replace(":25060", "")

    assert cli.database_of(explicit)[:3] == cli.database_of(implicit)[:3]


@pytest.mark.parametrize(
    "restored",
    [
        RESTORED.replace("restored.example:25060", "source.example:25061"),  # another port
        SOURCE.replace("/vectapilot?", "/vectapilot_restored?"),  # another database
    ],
)
def test_another_port_or_database_is_another_node(corpus: Path, restored: str) -> None:
    code, _, _, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=restored), answers=[counts(), counts()]
    )

    assert (code, len(calls)) == (0, 2)


@pytest.mark.parametrize("which", ["source", "restored"])
def test_a_url_without_verify_full_is_refused_on_staging(corpus: Path, which: str) -> None:
    plain = (SOURCE if which == "source" else RESTORED).removesuffix("?ssl=verify-full")
    source = plain if which == "source" else SOURCE
    restored = plain if which == "restored" else RESTORED

    code, _, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=restored), source=source
    )

    assert (code, calls) == (1, [])
    assert err.startswith("row counts refused: ")
    assert "verify-full" in err


def test_a_key_log_is_refused_on_staging(corpus: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSLKEYLOGFILE", KEY_LOG)

    code, _, err, calls = run_cli(["count"], cli_settings=settings(corpus))

    assert (code, calls) == (1, [])
    assert "SSLKEYLOGFILE" in err
    assert KEY_LOG not in err


def test_a_remote_host_is_refused_locally(corpus: Path) -> None:
    code, _, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=None, environment="local")
    )

    assert (code, calls) == (1, [])
    assert err.startswith("row counts refused: ")


def test_no_corpus_folder_is_refused(tmp_path: Path) -> None:
    code, _, err, calls = run_cli(["count"], cli_settings=settings(None), cwd=tmp_path)

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.NO_CORPUS}\n"


def test_a_missing_corpus_folder_is_refused(tmp_path: Path) -> None:
    code, _, err, calls = run_cli(["count"], cli_settings=settings(tmp_path / "missing"))

    assert (code, calls) == (1, [])
    assert "VECTAPILOT_CORPUS_DIR" in err


def test_a_corpus_without_a_business_is_refused(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()

    code, _, err, calls = run_cli(["count"], cli_settings=settings(tmp_path / "empty"))

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.NO_BUSINESS}\n"


def test_an_unreadable_manifest_is_refused(corpus: Path) -> None:
    (corpus / A / "manifest.json").write_text("{not json", "utf-8")

    code, _, err, calls = run_cli(["count"], cli_settings=settings(corpus))

    assert (code, calls) == (1, [])
    assert f"{A}/manifest.json" in err


def test_a_manifest_naming_another_business_is_refused(corpus: Path) -> None:
    (corpus / A).rename(corpus / "renamed-biz")

    code, _, err, calls = run_cli(["count"], cli_settings=settings(corpus))

    assert (code, calls) == (1, [])
    assert "names another business than its folder" in err


def test_an_existing_summary_is_never_overwritten(corpus: Path, tmp_path: Path) -> None:
    summary = tmp_path / "t.txt"
    summary.write_text("the reading at T\n", "utf-8")

    code, _, err, calls = run_cli(
        ["count", "--summary", str(summary)], cli_settings=settings(corpus)
    )

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.SUMMARY_EXISTS}\n"
    assert summary.read_text("utf-8") == "the reading at T\n"


def test_a_summary_in_a_missing_folder_is_refused(corpus: Path, tmp_path: Path) -> None:
    code, _, err, calls = run_cli(
        ["count", "--summary", str(tmp_path / "no" / "t.txt")], cli_settings=settings(corpus)
    )

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.SUMMARY_FOLDER}\n"


@pytest.mark.parametrize("argv", [[], ["compare"], ["count", "--nodes", "2"]])
def test_invalid_arguments_exit_2(argv: list[str], corpus: Path) -> None:
    with pytest.raises(SystemExit) as exited:
        run_cli(argv, cli_settings=settings(corpus))
    assert exited.value.code == 2


# ── Counting ─────────────────────────────────────────────────────────────────────────────────


def test_one_node_prints_its_counts_and_exits_0(corpus: Path) -> None:
    code, out, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=None), answers=[counts()]
    )

    assert (code, err) == (0, "")
    assert calls == [(SOURCE, "staging", (A, B), None)]  # expiry as of the server's now()
    lines = out.splitlines()
    assert "one node" in lines[0]
    assert lines[0].endswith(f"expired as of {AS_OF.isoformat()}")
    assert lines[1] == "source: VECTAPILOT_MIGRATION_DATABASE_URL"
    assert lines[-1] == "row counts: counted (2 businesses, 3 tables; one node, nothing compared)"


def test_two_equal_nodes_exit_0_with_one_instant_for_both(corpus: Path) -> None:
    code, out, _, calls = run_cli(
        ["count"], cli_settings=settings(corpus), answers=[counts(), counts()]
    )

    assert code == 0
    # The source counts as of its server's now(); the restored node as of that same instant
    # (zara N4: never an instant of its own).
    assert calls == [
        (SOURCE, "staging", (A, B), None),
        (RESTORED, "staging", (A, B), AS_OF),
    ]
    lines = out.splitlines()
    assert lines[1:3] == [
        "source: VECTAPILOT_MIGRATION_DATABASE_URL",
        "restored: VECTAPILOT_RESTORED_DATABASE_URL",
    ]
    assert lines[-1] == "row counts: equal (2 businesses, 3 tables)"


def test_a_difference_exits_1(corpus: Path) -> None:
    code, out, _, _ = run_cli(
        ["count"], cli_settings=settings(corpus), answers=[counts(), counts(chunks=13)]
    )

    assert code == 1
    assert out.splitlines()[-1] == "row counts: DIFFER (2 cells)"
    assert out.count("<- differs") == 2


def test_the_corpus_folder_argument_wins(corpus: Path, tmp_path: Path) -> None:
    only_a = corpus_copy(tmp_path / "only-a", drop=B)

    code, _, _, calls = run_cli(
        ["count", "--corpus-dir", str(only_a)],
        cli_settings=settings(corpus, restored=None),
        answers=[{A: counts()[A]}],
    )

    assert code == 0
    assert calls[0][2] == (A,)


def test_without_a_setting_the_checkouts_sample_corpus_is_used(tmp_path: Path) -> None:
    corpus_copy(tmp_path / "data" / "sample")
    inside = tmp_path / "apps" / "api"
    inside.mkdir(parents=True)

    code, _, _, calls = run_cli(
        ["count"], cli_settings=settings(None, restored=None), cwd=inside, answers=[counts()]
    )

    assert (code, calls[0][2]) == (0, (A, B))


def test_the_summary_is_the_report(corpus: Path, tmp_path: Path) -> None:
    summary = tmp_path / "t.txt"

    code, out, _, _ = run_cli(
        ["count", "--summary", str(summary)],
        cli_settings=settings(corpus),
        answers=[counts(), counts()],
    )

    assert code == 0
    assert summary.read_text("utf-8") == out


@pytest.mark.parametrize("node", [0, 1])
@pytest.mark.parametrize(
    "refusal", [RowCountRefused(SCOPE_REFUSED), DeploymentMismatch("marker text")]
)
def test_a_refusal_on_either_node_exits_1(corpus: Path, node: int, refusal: Exception) -> None:
    answers: list[NodeCounts | Exception] = [counts(), counts()]
    answers[node] = refusal

    code, out, err, calls = run_cli(["count"], cli_settings=settings(corpus), answers=answers)

    name = ("source", "restored")[node]
    assert (code, out, len(calls)) == (1, "", node + 1)  # the restored node waits for the source
    assert err == f"row counts refused: {name} node: {refusal}\n"


def test_a_database_error_cannot_run_and_names_its_sqlstate_only(corpus: Path) -> None:
    class Orig(Exception):
        sqlstate = "28P01"

    failure = OperationalError("SELECT 1", None, Orig("password authentication: source-secret"))

    code, out, err, _ = run_cli(
        ["count"], cli_settings=settings(corpus), answers=[counts(), failure]
    )

    assert (code, out) == (2, "")
    assert err == (
        "row counts failed on the restored node, nothing changed:"
        f" OperationalError (SQLSTATE 28P01){cli.RERUN}\n"
    )
    assert "re-run" in cli.RERUN


@pytest.mark.parametrize("failure", [TimeoutError(), OSError("connect to source.example failed")])
def test_a_timeout_or_network_error_cannot_run(corpus: Path, failure: Exception) -> None:
    code, _, err, _ = run_cli(["count"], cli_settings=settings(corpus), answers=[failure])

    assert code == 2
    assert err == (
        f"row counts failed on the source node, nothing changed: {type(failure).__name__}\n"
    )


def test_the_module_runs_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    monkeypatch.setattr("sys.argv", ["python -m vectapilot_api.rowcount"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("vectapilot_api.rowcount", run_name="__main__", alter_sys=False)
    assert exited.value.code == 2  # no subcommand: argparse's own exit


# ── The real readers, without a database ─────────────────────────────────────────────────────


def test_the_source_url_is_the_owners_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    without_owner_url(monkeypatch)
    assert cli.source_url() is None

    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", SOURCE)
    assert cli.source_url() == SOURCE


def test_an_unreadable_url_is_refused_without_echoing_it() -> None:
    assert cli.url_refusal(["::source-secret"], "test") == cli.URL_UNREADABLE


def test_run_count_runs_one_node_in_its_own_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str, tuple[str, ...], datetime | None]] = []
    result = NodeResult(IDENTITIES[0], AS_OF, counts())

    async def fake_count_url(
        url: str, environment: str, businesses: Sequence[str], as_of: datetime | None
    ) -> NodeResult:
        seen.append((url, environment, tuple(businesses), as_of))
        return result

    monkeypatch.setattr(cli, "count_url", fake_count_url)

    assert cli.run_count(SOURCE, "staging", (A, B), None) is result
    assert seen == [(SOURCE, "staging", (A, B), None)]


# ── zara B1: one database under two spellings ────────────────────────────────────────────────


DEFAULT_PORT_SOURCE: Final = SOURCE.replace(":25060", "")


@pytest.mark.parametrize(
    ("source", "restored"),
    [
        (SOURCE, SOURCE.replace("@source.example", "@SOURCE.Example")),  # PostgresDsn keeps case
        (SOURCE, SOURCE.replace("@source.example:", "@source.example.:")),  # a trailing dot
        (SOURCE, SOURCE.replace("/vectapilot?", "?")),  # no database name: the user's (libpq)
        (DEFAULT_PORT_SOURCE, SOURCE.replace("@source.example:25060", "@Source.Example.:5432")),
    ],
)
def test_one_database_spelled_differently_is_refused_before_connecting(
    corpus: Path, source: str, restored: str
) -> None:
    code, _, err, calls = run_cli(
        ["count"], cli_settings=settings(corpus, restored=restored), source=source
    )

    assert (code, calls) == (1, [])
    assert err == f"row counts refused: {cli.SAME_DATABASE}\n"


def test_the_spelling_is_read_as_a_server_reads_it() -> None:
    url = "postgresql+asyncpg://vectapilot:pw@DB.Example.:25060?ssl=verify-full"

    assert cli.database_of(url) == ("db.example", 25060, "vectapilot", "vectapilot")


@pytest.mark.parametrize(
    "restored_identity",
    [
        NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED),  # the private VPC alias
        NodeIdentity("vectapilot", None, 5432, STARTED),  # a pool in front of the same server
    ],
)
def test_one_server_reached_two_ways_is_refused_after_connecting(
    corpus: Path, tmp_path: Path, restored_identity: NodeIdentity
) -> None:
    # Spellings no string rule can tell apart: the nodes' identities can (never printed).
    restored = RESTORED.replace(
        "restored.example:25060/vectapilot", "private-source.example:25061/vectapilot-pool"
    )
    summary = tmp_path / "t.txt"

    code, out, err, calls = run_cli(
        ["count", "--summary", str(summary)],
        cli_settings=settings(corpus, restored=restored),
        answers=[
            NodeResult(IDENTITIES[0], AS_OF, counts()),
            NodeResult(restored_identity, AS_OF, counts()),
        ],
    )

    assert (code, out, len(calls)) == (1, "", 2)
    assert err == f"row counts refused: {cli.SAME_DATABASE}\n"
    assert not summary.exists()
    for shown in ("10.0.0.5", "203.0.113.7", "2026-12-01"):
        assert shown not in err


# ── zara S4: unregistered businesses ─────────────────────────────────────────────────────────


def unregistered_counts() -> NodeCounts:
    empty = {"businesses": 0, "chunks": 0, "handoffs": 0, EXPIRED_TEXT: 0}
    return {A: dict(empty), B: dict(empty)}


def test_two_empty_deployed_nodes_are_not_green(corpus: Path) -> None:
    code, out, _, _ = run_cli(
        ["count"],
        cli_settings=settings(corpus),
        answers=[unregistered_counts(), unregistered_counts()],
    )

    assert code == 1
    lines = out.splitlines()
    assert f"{A}: not registered on the restored node" in lines
    assert lines[-1] == "row counts: UNREGISTERED (2 businesses not registered on a node)"


def test_locally_an_unregistered_business_is_a_warning_line(corpus: Path) -> None:
    code, out, _, _ = run_cli(
        ["count"],
        cli_settings=settings(corpus, restored=LOCAL_RESTORED, environment="test"),
        source=LOCAL_SOURCE,
        answers=[counts(), {**counts(), B: {**counts()[B], "businesses": 0, "chunks": 12}}],
    )

    lines = out.splitlines()
    assert f"{B}: not registered on the restored node" in lines
    assert lines[-1].startswith("row counts: DIFFER")  # the registry cell itself differs
    assert code == 1


def test_locally_two_empty_nodes_warn_and_stay_equal(corpus: Path) -> None:
    code, out, _, _ = run_cli(
        ["count"],
        cli_settings=settings(corpus, restored=LOCAL_RESTORED, environment="test"),
        source=LOCAL_SOURCE,
        answers=[unregistered_counts(), unregistered_counts()],
    )

    assert code == 0
    assert out.count("not registered on the") == 4
    assert out.splitlines()[-1] == "row counts: equal (2 businesses, 3 tables)"


# ── zara N1, N2, N4, N6 ──────────────────────────────────────────────────────────────────────


def test_a_raw_driver_error_cannot_run_and_names_its_type_only(corpus: Path) -> None:
    class InvalidCatalogNameError(Exception):  # as asyncpg raises it from a connect event
        sqlstate = "3D000"

    code, out, err, _ = run_cli(
        ["count"],
        cli_settings=settings(corpus),
        answers=[InvalidCatalogNameError('database "vectapilot" at source.example')],
    )

    assert (code, out) == (2, "")
    assert err == "row counts failed on the source node, nothing changed: InvalidCatalogNameError\n"


def test_a_summary_created_meanwhile_is_never_overwritten(corpus: Path, tmp_path: Path) -> None:
    summary = tmp_path / "t.txt"

    def someone_writes_it() -> None:
        summary.write_text("written meanwhile\n", "utf-8")

    code, out, err, _ = run_cli(
        ["count", "--summary", str(summary)],
        cli_settings=settings(corpus),
        answers=[counts(), counts()],
        during=someone_writes_it,
    )

    assert code == 2
    assert out.splitlines()[-1] == "row counts: equal (2 businesses, 3 tables)"  # printed first
    assert err == f"{cli.SUMMARY_NOT_WRITTEN}\n"
    assert summary.read_text("utf-8") == "written meanwhile\n"


def test_only_a_failure_after_the_source_was_counted_says_re_run(corpus: Path) -> None:
    _, _, source_failed, _ = run_cli(["count"], cli_settings=settings(corpus), answers=[OSError()])
    _, _, restored_failed, _ = run_cli(
        ["count"], cli_settings=settings(corpus), answers=[counts(), OSError()]
    )

    assert "re-run" not in source_failed
    assert restored_failed.endswith(f"OSError{cli.RERUN}\n")
