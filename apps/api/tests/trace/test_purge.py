"""M9 PR 2: the owner's purge, without a database (D4 (a), D22 (a), O12, zara Z6, Z16, leo 9).

What it deletes is a closed list, and never `tool_audit` or `pending_actions`; each statement
carries its own business clause; it refuses a connection set to another business before anything
else; the command refuses outside local, test and ci and prints counts and fixed text only. Against
Postgres (the purge's own clause, red without it): tests/canary/test_leakage.py and
tests/trace/test_store_db.py.
"""

import io
import re
import runpy
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy import TextClause
from sqlalchemy.exc import DBAPIError

from tests.retention.helpers import corpus_copy, retention_copy, retention_file
from vectapilot_api.db import create_command_engine
from vectapilot_api.extraction import purge as extraction_purge
from vectapilot_api.retention.config import HELD, INCOMPLETE
from vectapilot_api.staff import purge as handoff_purge
from vectapilot_api.trace import cli, purge
from vectapilot_api.trace.cli import TraceCliSettings, main, report
from vectapilot_api.trace.purge import (
    EXTRACTIONS,
    HANDOFFS,
    PURGE_ENVIRONMENTS,
    PURGE_REFUSED,
    PURGE_STATEMENTS,
    PURGED,
    PurgeRefused,
    purge_expired_rows,
)

pytestmark = pytest.mark.anyio
OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
BUSINESS: Final = "paws-and-co"
CLOSED_LIST: Final = (
    "trace_spans",
    "llm_calls",
    "embedding_calls",
    "trace_drops",
    "turn_feedback",
    "widget_turns",
)
_TARGET: Final = re.compile(r"^(?:DELETE FROM|UPDATE) ([a-z_]+)\b")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# ── The closed list (O12, leo 9) ─────────────────────────────────────────────────────────────


def target(statement: TextClause) -> str:
    match = _TARGET.match(statement.text)
    assert match is not None, statement.text
    return match[1]


def test_the_purges_targets_are_exactly_the_closed_list_and_never_tool_audit() -> None:
    targets = [target(statement) for _, statement in PURGE_STATEMENTS]

    assert tuple(targets) == CLOSED_LIST == tuple(table for table, _ in PURGE_STATEMENTS)
    # The two purges it calls touch their own tables only.
    assert target(extraction_purge.PURGE) == "extractions"
    assert target(handoff_purge.PURGE_HANDOFFS) == "handoffs"
    every = {*targets, "extractions", "handoffs"}
    assert not every & {"tool_audit", "owner_audit", "pending_actions", "sessions", "staff_users"}
    assert (*CLOSED_LIST, EXTRACTIONS, HANDOFFS) == PURGED


def test_each_statement_has_its_own_business_clause_and_only_expired_rows() -> None:
    for table, statement in PURGE_STATEMENTS:
        text = statement.text
        assert "business_id = :business_id AND " in text, table
        assert "expires_at < now()" in text, table
    # A rating goes with its expired turn, of its own business only.
    feedback = dict(PURGE_STATEMENTS)["turn_feedback"].text
    assert "t.business_id = f.business_id" in feedback and "t.expires_at < now()" in feedback


def top_level_words(sql: str) -> list[str]:
    """The words of `sql` outside any parentheses (and outside quotes)."""
    words: list[str] = []
    depth, word, quoted = 0, "", False
    for char in sql + " ":
        if char == "'":
            quoted = not quoted
        if quoted:
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if depth == 0 and (char.isalnum() or char == "_"):
            word += char
            continue
        if word:
            words.append(word.upper())
            word = ""
    return words


def test_no_purge_statement_has_an_or_outside_parentheses() -> None:
    # Mutation P2: `f.business_id = :b AND f.expires_at < now() OR EXISTS (...)` keeps every
    # substring the clause test looks for, yet AND binds tighter than OR: purging one business
    # would delete every business's ratings of expired turns. An OR is only ever inside a group.
    for table, statement in PURGE_STATEMENTS:
        assert "OR" not in top_level_words(statement.text), table
    assert "OR" in top_level_words("DELETE FROM t WHERE a = 1 AND b < 2 OR c")  # the probe's own
    assert "OR" not in top_level_words("DELETE FROM t WHERE a = 1 AND (b < 2 OR c)")


def test_the_purge_runs_where_the_extraction_purge_runs() -> None:
    assert PURGE_ENVIRONMENTS == extraction_purge.PURGE_ENVIRONMENTS == {"local", "test", "ci"}


# ── The function: refuses another business, counts each table ───────────────────────────────


@dataclass
class Result:
    rowcount: int


@dataclass
class FakeConnection:
    business: str | None
    counts: Mapping[str, int] = field(default_factory=dict)
    executed: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def scalar(self, statement: Any) -> str | None:
        return self.business

    async def execute(self, statement: Any, params: dict[str, Any]) -> Result:
        self.executed.append((statement.text, params))
        match = _TARGET.match(statement.text)
        return Result(self.counts.get("" if match is None else match[1], 0))


async def test_the_purge_sends_its_statements_in_order_then_the_two_purges() -> None:
    connection = FakeConnection(
        BUSINESS, {"trace_spans": 7, "trace_drops": 3, "widget_turns": 2, "handoffs": 1}
    )

    purged = await purge_expired_rows(connection, BUSINESS)  # type: ignore[arg-type]

    assert purged == {
        "trace_spans": 7,
        "llm_calls": 0,
        "embedding_calls": 0,
        "trace_drops": 3,
        "turn_feedback": 0,
        "widget_turns": 2,
        "extractions": 0,
        "handoffs": 1,
    }
    assert [text for text, _ in connection.executed] == [
        *(statement.text for _, statement in PURGE_STATEMENTS),
        extraction_purge.PURGE.text,
        handoff_purge.PURGE_HANDOFFS.text,
    ]
    assert {params["business_id"] for _, params in connection.executed} == {BUSINESS}


@pytest.mark.parametrize("business", ["sunrise-clinic", None, ""])
async def test_a_connection_set_to_another_business_or_none_is_refused_first(
    business: str | None,
) -> None:
    connection = FakeConnection(business)

    with pytest.raises(PurgeRefused, match=PURGE_REFUSED):
        await purge_expired_rows(connection, BUSINESS)  # type: ignore[arg-type]

    assert connection.executed == []


# ── The command ─────────────────────────────────────────────────────────────────────────────

PURGED_COUNTS: Final = dict.fromkeys(PURGED, 0) | {"trace_spans": 12, "handoffs": 1}


class Recorder:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, bool]] = []
        self.environments: list[str] = []
        self.error = error

    def __call__(
        self, url: str, business_id: str, dry_run: bool, environment: str
    ) -> Mapping[str, int]:
        self.calls.append((url, business_id, dry_run))
        self.environments.append(environment)
        if self.error is not None:
            raise self.error
        return PURGED_COUNTS


def run(
    *args: str,
    environment: str | None = "local",
    url: str | None = OWNER,
    purge: Recorder | None = None,
) -> tuple[int, str, str, Recorder]:
    recorder = purge or Recorder()
    out, err = io.StringIO(), io.StringIO()

    def settings() -> TraceCliSettings:
        return TraceCliSettings.model_validate({"environment": environment})

    code = main(
        ["purge", *args], settings=settings, url=lambda: url, purge=recorder, out=out, err=err
    )
    return code, out.getvalue(), err.getvalue(), recorder


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_a_purge_reports_counts_and_fixed_text_only(environment: str) -> None:
    code, out, err, recorder = run("--business", BUSINESS, environment=environment)

    assert (code, err) == (0, "")
    assert recorder.calls == [(OWNER, BUSINESS, False)]
    assert recorder.environments == [environment]  # M10 PR 5: the engine checks the marker
    assert out == report(BUSINESS, PURGED_COUNTS, dry_run=False) + "\n"
    assert out.startswith(
        "trace purge: paws-and-co: expired rows deleted: trace_spans 12, llm_calls 0,"
        " embedding_calls 0, trace_drops 0, turn_feedback 0, widget_turns 0\n"
    )
    assert "expired hand-offs whose text was removed (metadata and labels kept): 1" in out
    assert "tool_audit and pending actions never touched" in out and "dry run" not in out


def test_a_dry_run_says_what_would_go_and_that_it_rolled_back() -> None:
    code, out, err, recorder = run("--business", BUSINESS, "--dry-run")

    assert (code, err, recorder.calls) == (0, "", [(OWNER, BUSINESS, True)])
    assert "expired rows a purge would delete: trace_spans 12," in out
    assert "expired hand-offs whose text a purge would remove" in out
    assert out.rstrip().endswith("dry run: rolled back, nothing changed")


@pytest.mark.parametrize(
    ("environment", "args", "url", "message"),
    [
        (
            "production",
            ("--business", BUSINESS),
            OWNER,
            "the purge runs only in local, test and ci",
        ),
        (None, ("--business", BUSINESS), OWNER, "set VECTAPILOT_ENVIRONMENT to local, test or ci"),
        (
            "staging",  # M10 PR 5: a real environment now, refused all the same
            ("--business", BUSINESS),
            OWNER,
            "the purge runs only in local, test and ci",
        ),
        ("local", ("--business", "Paws & Co"), OWNER, "--business is not a valid business id"),
        (
            "local",
            ("--business", BUSINESS),
            None,
            "VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not set",
        ),
    ],
)
def test_every_refusal_comes_before_any_connection(
    environment: str | None, args: tuple[str, ...], url: str | None, message: str
) -> None:
    code, out, err, recorder = run(*args, environment=environment, url=url)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"trace purge refused: {message}\n"


def test_a_refused_purge_and_a_database_error_print_no_value() -> None:
    code, _, err, _ = run("--business", BUSINESS, purge=Recorder(PurgeRefused(PURGE_REFUSED)))
    assert (code, err) == (1, f"trace purge refused: {PURGE_REFUSED}\n")

    class Orig(Exception):
        sqlstate = "40P01"

    error = DBAPIError("DELETE ... zq9tracecanary", {"b": "zq9tracecanary"}, Orig("zq9tracecanary"))
    code, out, err, _ = run("--business", BUSINESS, purge=Recorder(error))
    assert (code, out) == (1, "")
    assert err == "trace purge failed, nothing changed: DBAPIError (SQLSTATE 40P01)\n"
    code, _, err, _ = run("--business", BUSINESS, purge=Recorder(OSError("zq9tracecanary")))
    assert err == "trace purge failed, nothing changed: OSError\n"


def test_missing_arguments_are_exit_2() -> None:
    with pytest.raises(SystemExit) as exited:
        run()
    assert exited.value.code == 2


def test_the_owner_url_is_read_from_migration_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER)
    assert cli.owner_url() == OWNER
    monkeypatch.delenv("VECTAPILOT_MIGRATION_DATABASE_URL")
    monkeypatch.chdir("/")  # no `.env` here
    assert cli.owner_url() is None


async def test_a_dry_run_rolls_back_and_a_purge_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, bool]] = []

    class Transaction:
        def __init__(self, engine: Any, business_id: str) -> None:
            self.business_id = business_id

        async def __aenter__(self) -> str:
            return self.business_id

        async def __aexit__(self, kind: Any, error: Any, tb: Any) -> None:
            seen.append((self.business_id, kind is None))  # committed only without an exception

    async def purged(connection: Any, business_id: str) -> Mapping[str, int]:
        return {"trace_spans": 3}

    asked: list[str] = []

    async def not_held(connection: Any, business_id: str) -> None:
        asked.append(business_id)  # ledger N10: the database hold, read first

    monkeypatch.setattr(cli, "business_transaction", Transaction)
    monkeypatch.setattr(cli, "purge_expired_rows", purged)
    monkeypatch.setattr(cli, "refuse_open_hold", not_held)

    engines: list[str] = []
    real_engine = create_command_engine

    def owner_engine(url: str, *, environment: str) -> Any:
        engines.append(environment)
        return real_engine(url, environment=environment)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "create_command_engine", owner_engine)

    for dry_run in (True, False):
        counts = await cli.purge_with_owner(OWNER, BUSINESS, dry_run=dry_run, environment="local")
        assert counts == {"trace_spans": 3}
    assert engines == ["local", "local"]  # M10 PR 5: the marker, for the command's environment
    assert seen == [(BUSINESS, False), (BUSINESS, True)]
    assert asked == [BUSINESS, BUSINESS]


def test_run_purge_runs_the_purge_to_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    async def purged(
        url: str, business_id: str, *, dry_run: bool, environment: str
    ) -> Mapping[str, int]:
        return {environment: int(dry_run)}

    monkeypatch.setattr(cli, "purge_with_owner", purged)
    assert cli.run_purge(OWNER, BUSINESS, True, "ci") == {"ci": 1}


def test_python_m_runs_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["python -m vectapilot_api.trace", "purge"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("vectapilot_api.trace", run_name="__main__")
    assert exited.value.code == 2  # `--business` is required
    assert purge.PURGE_REFUSED == PURGE_REFUSED


# ── M10 PR 11 (zara Q4): the M11 hold, when a retention folder is set ────────────────────────


def run_with_folder(folder: Path | None, corpus: Path | None) -> tuple[int, str, str, Recorder]:
    recorder = Recorder()
    out, err = io.StringIO(), io.StringIO()
    values = {"environment": "local", "retention_config_dir": folder, "corpus_dir": corpus}

    code = main(
        ["purge", "--business", BUSINESS],
        settings=lambda: TraceCliSettings.model_validate(values),
        url=lambda: OWNER,
        purge=recorder,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recorder


def test_a_held_business_is_refused_before_any_connection(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    held = retention_copy(
        tmp_path / "held",
        {
            "paws-and-co": retention_file("paws-and-co", m11_window_open=True),
            "sunrise-clinic": retention_file("sunrise-clinic"),
        },
    )

    code, out, err, recorder = run_with_folder(held, corpus)
    open_code, _, _, open_recorder = run_with_folder(retention_copy(tmp_path / "open"), corpus)
    bare_code, _, _, bare_recorder = run_with_folder(None, None)  # no folder: as in M9

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"trace purge refused: {HELD}\n"
    assert (open_code, len(open_recorder.calls)) == (0, 1)
    assert (bare_code, len(bare_recorder.calls)) == (0, 1)


def test_an_incomplete_folder_refuses_the_owners_purge_too(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(tmp_path / "r", {"paws-and-co": retention_file("paws-and-co")})

    code, _, err, recorder = run_with_folder(folder, corpus)

    assert (code, recorder.calls) == (1, [])
    assert err == f"trace purge refused: {INCOMPLETE.format(count=1)}\n"
