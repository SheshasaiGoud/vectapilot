"""M10 PR 6, zara's review S4: a deployed API refuses a database role without its two server-side
bounds (`statement_timeout`, `idle_in_transaction_session_timeout`), which provisioning sets
outside local, test and ci (D16 (a)).

Unit: the rule, `Database.verify_role` over a fake engine, and `create_app`'s wiring by
environment (an allowlist: `UNLIMITED_ROLE_ENVIRONMENTS`). Against real Postgres, before and after
provisioning: `test_hardening_db.py` (integration).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import TextClause
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import make_settings, trusted_proxy, without_owner_url
from tests.deployed import deployed_settings
from vectapilot_api.config import Settings
from vectapilot_api.db import (
    ROLE_TIMEOUTS,
    ROLE_TIMEOUTS_MISSING,
    Database,
    UnsafeDatabaseRole,
    require_role_timeouts,
)
from vectapilot_api.main import create_app


@pytest.fixture(autouse=True)
def no_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI's `api` job sets the owner URL for the whole job; a deployed API refuses it (R5). A
    deployed API also needs uvicorn's proxy trust named (M10 PR 9, `proxy`)."""
    without_owner_url(monkeypatch)
    trusted_proxy(monkeypatch)


SAFE_ROLE: Final = SimpleNamespace(
    rolsuper=False,
    rolbypassrls=False,
    member_of_privileged=False,
    owns_relations=False,
    session_business=None,
)


@pytest.mark.parametrize(
    ("statement", "idle", "refused"),
    [
        ("0", "0", True),
        ("0", "30s", True),
        ("10s", "0", True),
        ("10s", "30s", False),
        ("200ms", "1s", False),
    ],
)
def test_the_rule(statement: str, idle: str, refused: bool) -> None:
    if refused:
        with pytest.raises(UnsafeDatabaseRole) as error:
            require_role_timeouts(statement, idle)
        assert str(error.value) == ROLE_TIMEOUTS_MISSING
    else:
        require_role_timeouts(statement, idle)


class Result:
    def __init__(self, row: object) -> None:
        self.row = row

    def one(self) -> object:
        return self.row


class Engine:
    """Answers the role query with a safe role and the timeouts query with `timeouts`."""

    def __init__(self, timeouts: tuple[str, str]) -> None:
        self.timeouts = timeouts
        self.statements: list[TextClause] = []

    @asynccontextmanager
    async def connect(self) -> AsyncIterator["Engine"]:
        yield self

    async def execute(self, statement: TextClause) -> Result:
        self.statements.append(statement)
        if statement is ROLE_TIMEOUTS:
            statement_timeout, idle_timeout = self.timeouts
            return Result(
                SimpleNamespace(statement_timeout=statement_timeout, idle_timeout=idle_timeout)
            )
        return Result(SAFE_ROLE)


def database(timeouts: tuple[str, str], *, required: bool) -> tuple[Database, Engine]:
    engine = Engine(timeouts)
    return Database(cast(AsyncEngine, engine), require_role_timeouts=required), engine


@pytest.mark.anyio
@pytest.mark.parametrize("timeouts", [("0", "30s"), ("10s", "0"), ("0", "0")])
async def test_a_required_check_refuses_a_role_without_a_bound(timeouts: tuple[str, str]) -> None:
    checked, _ = database(timeouts, required=True)
    with pytest.raises(UnsafeDatabaseRole) as refused:
        await checked.verify_role()

    assert str(refused.value) == ROLE_TIMEOUTS_MISSING
    assert not checked.role_verified


@pytest.mark.anyio
async def test_a_required_check_passes_a_bounded_role() -> None:
    checked, engine = database(("10s", "30s"), required=True)
    await checked.verify_role()

    assert checked.role_verified
    assert ROLE_TIMEOUTS in engine.statements


@pytest.mark.anyio
async def test_without_the_requirement_the_timeouts_are_never_read() -> None:
    # Local, test and ci roles have no bounds (the suite's long transactions, D16 (a)).
    checked, engine = database(("0", "0"), required=False)
    await checked.verify_role()

    assert checked.role_verified
    assert ROLE_TIMEOUTS not in engine.statements


def test_the_default_does_not_require_the_bounds() -> None:
    # Every caller other than create_app (CLIs, harnesses, MCP) keeps PR 5's check.
    assert Database(cast(AsyncEngine, Engine(("0", "0"))))._require_role_timeouts is False


def started_database(settings: Settings) -> Any:
    with TestClient(create_app(settings)) as client:
        return client.app.state.database  # type: ignore[attr-defined]


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_create_app_does_not_require_the_bounds_on_local_test_and_ci(environment: str) -> None:
    assert started_database(make_settings(environment=environment))._require_role_timeouts is False


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_create_app_requires_the_bounds_when_deployed(environment: str) -> None:
    assert started_database(deployed_settings(environment))._require_role_timeouts is True
