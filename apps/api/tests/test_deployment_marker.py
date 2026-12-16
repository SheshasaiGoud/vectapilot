"""M10 PR 5: the database names its environment (ADR 0021 decision 3; ananya B1), without a
database. The red proof against real Postgres is `test_deployment_marker_db.py` (integration).

Every expected answer is written out here, never read from `LOCAL_ENVIRONMENTS` or
`DEPLOYED_ENVIRONMENTS`: a test that reads the constant it checks passes whatever it says.
"""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy.engine.interfaces import AdaptedConnection

from vectapilot_api import db as db_module
from vectapilot_api import db_provision
from vectapilot_api.db import (
    DEPLOYMENT_MISMATCH,
    FOREIGN_COMMENT,
    MARKER_UNREAD,
    READ_DEPLOYMENT,
    DeploymentMismatch,
    ForeignComment,
    MarkerUnread,
    UnsafeDatabaseRole,
    check_deployment_on_connect,
    create_api_engine,
    create_command_engine,
    parse_marker,
    require_deployment,
    require_markers,
)
from vectapilot_api.db_provision import (
    DOWNGRADE_REFUSED,
    MARKED_FOR_ANOTHER,
    MigrationRefused,
    migration_guard,
    migration_problem,
    provision_problem,
)

URL = "postgresql+asyncpg://u:canary-pw-9c1e@127.0.0.1:1/db"


def comment(marker: str | None) -> str | None:
    """The database comment provisioning writes for `marker`, written out here (2026-12-11: the
    marker is the database comment); None and '' stay as they are (unmarked)."""
    return marker if marker in (None, "") else f"vectapilot.deployment={marker}"


FOREIGN: Final = ("Staging", "demo")
"""Markers whose comment `parse_marker` refuses as foreign (not exactly one of ours)."""


@pytest.mark.parametrize(
    ("marker", "environment", "allowed"),
    [
        (None, "local", True),
        (None, "test", True),
        (None, "ci", True),
        ("", "local", True),  # what an explicit RESET leaves: unmarked
        (None, "staging", False),  # a deployed process needs its marker
        (None, "production", False),
        ("staging", "staging", True),
        ("production", "production", True),
        ("staging", "local", False),  # the red proof's case: a local shell, a staging URL
        ("staging", "test", False),
        ("staging", "ci", False),
        ("staging", "production", False),
        ("production", "staging", False),
        ("local", "local", False),  # provisioning never writes a local marker: fail closed
        ("Staging", "staging", False),  # exact, never folded
        ("demo", "staging", False),
    ],
)
def test_the_marker_must_match_the_processs_environment(
    marker: str | None, environment: str, allowed: bool
) -> None:
    if allowed:
        require_deployment(comment(marker), environment)
        return
    with pytest.raises(DeploymentMismatch) as refused:
        require_deployment(comment(marker), environment)
    expected = FOREIGN_COMMENT if marker in FOREIGN else DEPLOYMENT_MISMATCH
    assert str(refused.value) == expected
    if marker in FOREIGN:  # words the fixed text cannot contain by chance
        assert marker not in str(refused.value)  # R7: never the marker


def test_a_mismatch_is_an_unsafe_database_for_every_caller_that_stops_on_one() -> None:
    assert issubclass(DeploymentMismatch, UnsafeDatabaseRole)
    assert "vectapilot.deployment" in DEPLOYMENT_MISMATCH  # names the setting
    assert "VECTAPILOT_ENVIRONMENT" in DEPLOYMENT_MISMATCH  # and the variable, no value
    assert READ_DEPLOYMENT == (
        "SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d"
        " WHERE d.datname = current_database()"
    )
    assert "current_setting" not in READ_DEPLOYMENT  # no session setting can mask it (Q7, N6)


class FakeDriver(AdaptedConnection):
    """The asyncpg adapter as the pool event sees it: `run_async` hands the raw connection to a
    coroutine function and returns its result."""

    def __init__(self, marker: str | None) -> None:
        self.marker = marker
        self.queries: list[str] = []

    async def fetchval(self, query: str) -> str | None:
        self.queries.append(query)
        return comment(self.marker)

    def run_async(self, fn: Callable[[Any], Awaitable[Any]]) -> Any:
        coroutine = fn(self)
        assert isinstance(coroutine, Coroutine)
        try:
            coroutine.send(None)
        except StopIteration as done:
            return done.value
        raise AssertionError("the fake never suspends")  # pragma: no cover


def connect_listener(environment: str) -> Callable[[object, object], None]:
    engine = create_api_engine(URL)
    captured: list[Callable[[object, object], None]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "vectapilot_api.db.event.listen",
            lambda target, name, fn: captured.append(fn) if name == "connect" else None,
        )
        check_deployment_on_connect(engine, environment)  # type: ignore[arg-type]
    [listener] = captured
    return listener


@pytest.mark.parametrize(("marker", "environment"), [(None, "local"), ("staging", "staging")])
def test_the_connect_listener_reads_the_marker_once_and_lets_a_match_through(
    marker: str | None, environment: str
) -> None:
    driver = FakeDriver(marker)

    connect_listener(environment)(driver, object())

    assert driver.queries == [READ_DEPLOYMENT]


@pytest.mark.parametrize(("marker", "environment"), [("staging", "local"), (None, "staging")])
def test_the_connect_listener_refuses_a_mismatch(marker: str | None, environment: str) -> None:
    with pytest.raises(DeploymentMismatch):
        connect_listener(environment)(FakeDriver(marker), object())


def test_the_connect_listener_needs_the_asyncio_driver() -> None:
    with pytest.raises(TypeError, match="asyncio driver"):
        connect_listener("local")(object(), object())


def listeners(engine: Any) -> tuple[Any, ...]:
    return tuple(engine.sync_engine.pool.dispatch.connect)


@pytest.mark.anyio
async def test_the_owner_and_api_engines_carry_the_check_and_only_with_an_environment() -> None:
    owner = create_command_engine(URL, environment="local")
    api = create_api_engine(URL, environment="local", pool_size=1, max_overflow=0)
    unchecked = create_api_engine(URL)  # evalrun's fenced call and tests: no environment
    try:
        names = {engine: [fn.__qualname__ for fn in listeners(engine)] for engine in (owner, api)}
        for found in names.values():
            assert [n for n in found if "check_deployment_on_connect" in n] != []
        assert not any(
            "check_deployment_on_connect" in fn.__qualname__ for fn in listeners(unchecked)
        )
        assert owner.sync_engine.pool.__class__.__name__ == "NullPool"
        assert owner.sync_engine.hide_parameters
    finally:
        for engine in (owner, api, unchecked):
            await engine.dispose()


# ── Provisioning (`db_provision`) ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("marker", "environment", "allowed"),
    [
        (None, "local", True),
        ("", "test", True),
        ("staging", "local", False),  # a local provision would reset staging's app password
        ("staging", "ci", False),
        (None, "staging", True),  # the first provision writes the marker
        ("staging", "staging", True),  # idempotent
        ("production", "staging", False),
        ("staging", "production", False),
        (None, "production", True),
        ("demo", "production", False),
    ],
)
def test_provisioning_refuses_a_database_marked_for_another_environment(
    marker: str | None, environment: str, allowed: bool
) -> None:
    refusal = FOREIGN_COMMENT if marker in FOREIGN else MARKED_FOR_ANOTHER
    assert provision_problem(comment(marker), environment) == (None if allowed else refusal)


def test_main_provisions_as_its_own_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "staging")
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", URL.replace("u:", "vectapilot:"))
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", URL.replace("u:", "vectapilot_app:"))
    seen: list[str] = []

    async def provision(
        owner: str,
        app: str,
        environment: str = "local",
        *,
        limits: object = None,
        purge_url: object = None,
        purge_limits: object = None,
    ) -> None:
        seen.append(environment)

    monkeypatch.setattr(db_provision, "provision", provision)
    db_provision.main()

    assert seen == ["staging"]
    assert (
        capsys.readouterr().out == "vectapilot_app: login enabled, password set; database marked\n"
    )


@pytest.mark.anyio
async def test_a_refused_provision_names_no_value() -> None:
    class Engine:
        def begin(self) -> Any:
            return Transaction()

    class Result:
        def scalar_one(self) -> str:
            return "vectapilot.deployment=staging"

    class Transaction:
        async def __aenter__(self) -> "Transaction":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def execute(self, *args: object, **kwargs: object) -> Result:
            return Result()

        async def exec_driver_sql(self, sql: str) -> None:  # pragma: no cover (never reached)
            raise AssertionError("no write may run on a database of another environment")

    with pytest.raises(db_provision.ProvisionError) as refused:
        await db_provision.provision_database(
            Engine(),  # type: ignore[arg-type]
            "vectapilot_app",
            "canary-pw-9c1e",
            "local",
        )
    assert str(refused.value) == MARKED_FOR_ANOTHER
    assert "canary-pw-9c1e" not in str(refused.value) and "staging" not in str(refused.value)


# ── zara's PR 5 review, S5: migrations follow provisioning's rule, and never go down when marked ─


@pytest.mark.parametrize(
    ("marker", "environment", "downgrade", "problem"),
    [
        (None, "local", False, None),
        (None, "local", True, None),  # `alembic downgrade 0005` on a local database still runs
        ("", "test", True, None),
        (None, "staging", False, None),  # a first deploy upgrades before provisioning marks it
        ("staging", "staging", False, None),
        ("staging", "staging", True, DOWNGRADE_REFUSED),
        ("production", "production", True, DOWNGRADE_REFUSED),
        ("staging", "local", False, MARKED_FOR_ANOTHER),  # a local shell, a staging URL
        ("staging", "local", True, MARKED_FOR_ANOTHER),
        ("production", "staging", False, MARKED_FOR_ANOTHER),
        ("local", "local", False, MARKED_FOR_ANOTHER),  # never written: fail closed
    ],
)
def test_the_migration_rule(
    marker: str | None, environment: str, downgrade: bool, problem: str | None
) -> None:
    assert migration_problem(comment(marker), environment, downgrade=downgrade) == problem


class FakeSyncConnection:
    """What `migration_guard` uses of a SQLAlchemy `Connection`: one read, then a rollback."""

    def __init__(self, marker: str | None) -> None:
        self.marker = marker
        self.calls: list[str] = []

    def exec_driver_sql(self, statement: str) -> "FakeSyncConnection":
        self.calls.append(statement)
        return self

    def scalar(self) -> str | None:
        return comment(self.marker)

    def rollback(self) -> None:
        self.calls.append("rollback")


@dataclass(frozen=True)
class Step:
    is_upgrade: bool


def guard_for(marker: str | None, environment: str) -> tuple[Any, FakeSyncConnection]:
    connection = FakeSyncConnection(marker)
    return migration_guard(connection, environment), connection  # type: ignore[arg-type]


def test_the_guard_reads_once_and_ends_its_read_transaction_before_alembic() -> None:
    _, connection = guard_for(None, "local")
    # alembic would take an open transaction as "external" and never commit the migrations.
    assert connection.calls == [READ_DEPLOYMENT, "rollback"]


def test_a_database_of_another_environment_is_refused_before_any_step() -> None:
    with pytest.raises(MigrationRefused) as refused:
        guard_for("staging", "local")
    assert str(refused.value) == MARKED_FOR_ANOTHER


@pytest.mark.parametrize("is_upgrade", [True, False])
def test_a_local_unmarked_database_upgrades_and_downgrades(is_upgrade: bool) -> None:
    guard, _ = guard_for(None, "local")
    guard(ctx=None, step=Step(is_upgrade), heads=set(), run_args={})


def test_a_marked_database_upgrades_but_never_downgrades() -> None:
    guard, _ = guard_for("staging", "staging")
    guard(ctx=None, step=Step(True), heads=set(), run_args={})
    with pytest.raises(MigrationRefused) as refused:
        guard(ctx=None, step=Step(False), heads=set(), run_args={})
    assert str(refused.value) == DOWNGRADE_REFUSED
    assert "staging" not in str(refused.value)  # R7


def test_env_py_runs_every_step_through_the_guard() -> None:
    env = (Path(__file__).resolve().parents[1] / "migrations" / "env.py").read_text("utf-8")
    assert "guard = migration_guard(connection, environment())" in env
    assert "on_version_apply=guard" in env
    assert "transaction_per_migration" not in env  # one transaction: a refusal rolls back all
    versions = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    assert not any("autocommit_block" in v.read_text("utf-8") for v in versions.glob("*.py"))


# ── zara's PR 5 review, N4: the entry check for evalrun lives in db.py ───────────────────────


def test_require_markers_passes_a_mismatch_through_and_skips_a_missing_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[tuple[str, ...], str, float]] = []

    async def mismatch(urls: tuple[str, ...], environment: str, *, timeout_s: float) -> None:
        seen.append((urls, environment, timeout_s))
        raise DeploymentMismatch(DEPLOYMENT_MISMATCH)

    monkeypatch.setattr(db_module, "require_marked_for", mismatch)
    with pytest.raises(DeploymentMismatch) as refused:
        require_markers((URL, None), "local", 0.5)
    assert str(refused.value) == DEPLOYMENT_MISMATCH
    assert seen == [((URL,), "local", 0.5)]


def test_an_unreadable_marker_is_a_refusal_naming_only_the_error_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError

    async def unreachable(urls: tuple[str, ...], environment: str, *, timeout_s: float) -> None:
        raise OperationalError("SELECT zq7canary", {}, OSError("zq7canary"))

    monkeypatch.setattr(db_module, "require_marked_for", unreachable)
    with pytest.raises(MarkerUnread) as refused:
        require_markers((URL,), "test", 0.5)
    assert str(refused.value) == f"{MARKER_UNREAD} (OperationalError)"
    assert "zq7canary" not in str(refused.value)
    assert issubclass(MarkerUnread, DeploymentMismatch)


# ── 2026-12-11 (shesha): the marker is the database comment, parsed in one place ─────────────


@pytest.mark.parametrize(
    ("text", "marker"),
    [
        (None, None),
        ("", None),
        ("vectapilot.deployment=staging", "staging"),
        ("vectapilot.deployment=production", "production"),
        ("vectapilot.deployment=local", "local"),  # parsed; `require_deployment` refuses it
    ],
)
def test_the_comment_parses_to_a_marker_or_unmarked(text: str | None, marker: str | None) -> None:
    assert parse_marker(text) == marker


@pytest.mark.parametrize(
    "text",
    [
        "Production database, do not touch",  # someone else's comment
        "vectapilot.deployment=",
        "vectapilot.deployment=Staging",  # exact: never case-folded
        "VECTAPILOT.DEPLOYMENT=staging",
        "vectapilot.deployment=staging ",  # never trimmed
        " vectapilot.deployment=staging",
        "vectapilot.deployment=staging\n",
        "vectapilot.deployment = staging",
        "vectapilot.deployment=demo",  # not an environment
        "vectapilot.deployment=staging;production",
    ],
)
def test_any_other_comment_is_foreign_and_never_unmarked(text: str) -> None:
    with pytest.raises(ForeignComment) as refused:
        parse_marker(text)
    assert str(refused.value) == FOREIGN_COMMENT
    assert issubclass(ForeignComment, DeploymentMismatch)  # every caller stops on it


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
def test_a_foreign_comment_is_refused_in_every_environment(environment: str) -> None:
    # Local, test and ci too: a foreign comment on a dev database is unexpected (fail closed).
    with pytest.raises(ForeignComment):
        require_deployment("a comment of someone else's", environment)
    assert provision_problem("a comment of someone else's", environment) == FOREIGN_COMMENT
    for downgrade in (False, True):
        problem = migration_problem("a comment of someone else's", environment, downgrade=downgrade)
        assert problem == FOREIGN_COMMENT


def test_the_listener_refuses_a_foreign_comment() -> None:
    class Foreign(FakeDriver):
        async def fetchval(self, query: str) -> str | None:
            self.queries.append(query)
            return "a comment of someone else's"

    with pytest.raises(ForeignComment):
        connect_listener("local")(Foreign(None), object())
