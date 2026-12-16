"""The image's migration history and the API's startup schema check (M10 PR 7; D9 (a), R4).

Without a database: the history is Alembic's chain, each revision state is decided as the plan
says, and `create_app` stops on a database behind head. With `RUN_INTEGRATION=1` (migrations at
head): the app role reads the revision through 0014's grant, and the red proofs on a real
connection, each rolled back.
"""

import json
import logging
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration, make_settings
from tests.test_migrations import owner_rolled_back
from vectapilot_api.config import Settings
from vectapilot_api.db import APP_ROLE, Database, UnsafeDatabaseRole
from vectapilot_api.deploy import schema
from vectapilot_api.deploy.schema import (
    SCHEMA_AHEAD,
    SCHEMA_BEHIND,
    SCHEMA_BRANCHED,
    SCHEMA_HEAD,
    SCHEMA_HISTORY,
    SchemaBehind,
    SchemaReading,
    SchemaState,
    read_schema_revision,
    require_schema_head,
    schema_state,
)
from vectapilot_api.main import create_app

API_ROOT = Path(__file__).resolve().parents[2]


def alembic_chain() -> list[str]:
    scripts = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    newest_first = [script.revision for script in scripts.walk_revisions("base", "heads")]
    return list(reversed(newest_first))


def test_the_history_is_alembics_chain_oldest_first() -> None:
    # A new migration fails here until it is appended to SCHEMA_HISTORY.
    assert list(SCHEMA_HISTORY) == alembic_chain()
    assert SCHEMA_HEAD == SCHEMA_HISTORY[-1] == "0016"


HISTORY = ("0001", "0002", "0003")


@pytest.mark.parametrize(
    ("revisions", "state"),
    [
        (("0003",), SchemaState.AT_HEAD),
        (("0002",), SchemaState.BEHIND),
        (("0001",), SchemaState.BEHIND),
        ((), SchemaState.BEHIND),  # the table, but no row
        (None, SchemaState.BEHIND),  # no table, or no grant to read it (before 0014)
        (("0004",), SchemaState.AHEAD),  # a newer release migrated it: the rollback case
        (("zz-unknown",), SchemaState.AHEAD),
        (("0003", "0002"), SchemaState.BRANCHED),
        (("0003", "0003"), SchemaState.BRANCHED),
    ],
)
def test_each_revision_state(revisions: Sequence[str] | None, state: SchemaState) -> None:
    assert schema_state(revisions, HISTORY) is state


class FakeResult:
    def __init__(self, rows: Sequence[str]) -> None:
        self.rows = rows

    def scalars(self) -> "FakeResult":
        return self

    def all(self) -> Sequence[str]:
        return self.rows


class FakeConnection:
    """Answers `READ_REVISION` with rows, or raises a DBAPIError with a SQLSTATE."""

    def __init__(self, rows: Sequence[str] = (), sqlstate: str | None = None) -> None:
        self.rows = rows
        self.sqlstate = sqlstate
        self.rolled_back = False

    async def execute(self, statement: Any) -> FakeResult:
        assert str(statement) == schema.READ_REVISION
        if self.sqlstate is not None:
            orig = type("Orig", (Exception,), {"sqlstate": self.sqlstate})()
            raise DBAPIError("SELECT", {}, orig)
        return FakeResult(self.rows)

    async def rollback(self) -> None:
        self.rolled_back = True


def as_connection(fake: FakeConnection) -> AsyncConnection:
    return fake  # type: ignore[return-value]


@pytest.mark.anyio
@pytest.mark.parametrize("sqlstate", ["42501", "42P01"])
async def test_no_grant_or_no_table_reads_as_unreadable_and_ends_the_failed_transaction(
    sqlstate: str,
) -> None:
    fake = FakeConnection(sqlstate=sqlstate)

    assert await read_schema_revision(as_connection(fake)) == SchemaReading(None)
    assert fake.rolled_back is True


@pytest.mark.anyio
async def test_any_other_database_error_propagates() -> None:
    # A database that is down or slow is not "behind": the caller defers or fails.
    with pytest.raises(DBAPIError):
        await read_schema_revision(as_connection(FakeConnection(sqlstate="57014")))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("rows", "sqlstate", "refusal"),
    [
        ((SCHEMA_HISTORY[-2],), None, SCHEMA_BEHIND),
        ((), None, SCHEMA_BEHIND),
        ((), "42501", SCHEMA_BEHIND),
        ((SCHEMA_HEAD, SCHEMA_HISTORY[-2]), None, SCHEMA_BRANCHED),
    ],
)
async def test_the_startup_check_refuses_a_database_behind_head_or_branched(
    rows: Sequence[str], sqlstate: str | None, refusal: str
) -> None:
    with pytest.raises(SchemaBehind) as refused:
        await require_schema_head(as_connection(FakeConnection(rows, sqlstate)))

    assert str(refused.value) == refusal
    assert isinstance(refused.value, UnsafeDatabaseRole)  # every unsafe-database stop applies


@pytest.mark.anyio
async def test_the_startup_check_serves_at_head_quietly(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="vectapilot_api.deploy"):
        await require_schema_head(as_connection(FakeConnection((SCHEMA_HEAD,))))

    assert caplog.records == []


@pytest.mark.anyio
async def test_the_startup_check_serves_ahead_with_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="vectapilot_api.deploy"):
        await require_schema_head(as_connection(FakeConnection(("9999-newer",))))

    [record] = caplog.records
    assert (record.levelname, record.getMessage()) == ("WARNING", SCHEMA_AHEAD)
    assert record.__dict__["image_head"] == SCHEMA_HEAD
    assert "9999-newer" not in str(record.__dict__)  # never the database's value (R7)


def test_the_refusals_name_only_this_images_head() -> None:
    for refusal in (SCHEMA_BEHIND, SCHEMA_BRANCHED):
        assert SCHEMA_HEAD in refusal
        assert "alembic upgrade head" in refusal or "branched" in refusal


def test_create_app_hands_the_api_database_the_schema_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[Database] = []
    original = Database.__init__

    def spy(self: Database, engine: AsyncEngine, **kwargs: Any) -> None:
        original(self, engine, **kwargs)
        built.append(self)

    monkeypatch.setattr(Database, "__init__", spy)
    app = create_app(make_settings())
    with TestClient(app):
        pass

    api = [database for database in built if database is app.state.database]
    assert len(api) == 1
    assert api[0]._schema_check is require_schema_head


@pytest.mark.anyio
async def test_a_database_without_a_schema_check_runs_the_role_check_alone() -> None:
    # Every other caller (owner commands, harnesses, the trace writer): unchanged.
    engine = create_async_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x")
    try:
        assert Database(engine)._schema_check is None
    finally:
        await engine.dispose()


# ── Against Postgres (migrations at head) ───────────────────────────────────────────────────


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
async def app_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(app_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@integration
@pytest.mark.anyio
async def test_the_app_role_reads_this_images_head(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as connection:
        assert await connection.scalar(text("SELECT current_user")) == APP_ROLE
        assert await read_schema_revision(connection) == SchemaReading((SCHEMA_HEAD,))


@integration
@pytest.mark.anyio
async def test_the_api_database_verifies_at_head(app_engine: AsyncEngine) -> None:
    database = Database(app_engine, schema_check=require_schema_head)

    await database.verify_role()

    assert database.role_verified is True


@integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    "setup",
    [
        "UPDATE alembic_version SET version_num = '0014'",  # SCHEMA_HISTORY[-2], written out
        "REVOKE SELECT ON alembic_version FROM vectapilot_app",  # as before 0014
        "DELETE FROM alembic_version",
    ],
    ids=["older revision", "no grant", "no row"],
)
async def test_red_a_database_behind_head_refuses_the_app_role(setup: str) -> None:
    # Red proof: the owner moves the database behind head in a transaction it rolls back; the
    # app role, in that same transaction, gets SchemaBehind.
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(setup)
        await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        with pytest.raises(SchemaBehind):
            await require_schema_head(connection)


@integration
@pytest.mark.anyio
async def test_red_startup_stops_on_a_database_behind_this_images_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Red proof, through create_app: an image whose head is one past the database's.
    monkeypatch.setattr(schema, "SCHEMA_HISTORY", (*SCHEMA_HISTORY, "9999"))
    app = create_app(make_settings(database_url=app_url(), readiness_timeout_seconds=5))

    with pytest.raises(SchemaBehind):
        async with app.router.lifespan_context(app):
            pytest.fail("startup must not complete")


@integration
@pytest.mark.anyio
async def test_startup_serves_a_database_ahead_of_this_image_and_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The rollback case: an image whose head is older than the database's.
    older = SCHEMA_HISTORY[:-1]
    monkeypatch.setattr(schema, "SCHEMA_HISTORY", older)
    app = create_app(make_settings(database_url=app_url(), readiness_timeout_seconds=5))

    async with app.router.lifespan_context(app):
        assert app.state.database.role_verified is True

    # create_app's JSON handler writes to stdout (tests/guards/test_settings.py's `warnings`).
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    ours = [line for line in lines if line["logger"] == "vectapilot_api.deploy"]
    assert ours == [
        {
            "time": ours[0]["time"],
            "level": "WARNING",
            "logger": "vectapilot_api.deploy",
            "message": SCHEMA_AHEAD,
            "image_head": older[-1],
        }
    ]
