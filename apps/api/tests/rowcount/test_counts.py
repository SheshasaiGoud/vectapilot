"""The row counts' reads without a database (ledger N7): the table list is the canary's shared
catalog query, the scope check, each count in its own savepoint, a failure reported by SQLSTATE
only, the expired-text filter is the purge's, and the engine is the command engine made read-only.
The same reads against real Postgres: test_counts_db.py."""

import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from tests.canary import catalog as canary_catalog
from tests.canary.checks import TABLE_KINDS as CANARY_TABLE_KINDS
from vectapilot_api import db
from vectapilot_api.db import InsecureTransport
from vectapilot_api.deploy import catalog as deploy_catalog
from vectapilot_api.deploy.preflight import read_only_on_connect
from vectapilot_api.rowcount import counts
from vectapilot_api.rowcount.counts import (
    EXPIRED_TEXT,
    HOLDS_TEXT,
    SCOPE_REFUSED,
    NodeIdentity,
    NodeResult,
    NotCounted,
    RowCountRefused,
    count_business,
    count_node,
    require_scoped,
    row_count_engine,
)
from vectapilot_api.staff import purge as staff_purge

AS_OF: Final = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)
SERVER_NOW: Final = datetime(2026, 12, 18, 9, 31, 7, tzinfo=UTC)
STARTED: Final = datetime(2026, 12, 1, 4, 0, 0, 123456, tzinfo=UTC)
LOCAL_URL: Final = "postgresql+asyncpg://vectapilot:pw@127.0.0.1:5432/vectapilot"
FROM: Final = re.compile(r"FROM (\S+)")

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Orig(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("server text that must never be printed: canary-row-value")
        self.sqlstate = sqlstate


class FakeConnection:
    """Answers the scope query, the catalog query and counts by table; records every statement
    and every savepoint."""

    def __init__(
        self,
        *,
        scope: tuple[str, str, str | None] = ("on", "repeatable read", "a-biz"),
        relations: tuple[tuple[str, str], ...] = (),
        counts: Mapping[str, int] | None = None,
        failing: Mapping[str, str] | None = None,
    ) -> None:
        self.scope = scope
        self.relations = relations
        self.counts = dict(counts or {})
        self.failing = dict(failing or {})
        self.statements: list[tuple[str, dict[str, Any]]] = []
        self.savepoints = 0
        self.open_savepoints = 0

    async def execute(self, statement: Any, params: Any = None) -> SimpleNamespace:
        self.statements.append((str(statement), dict(params or {})))
        if "pg_postmaster_start_time()" in str(statement):
            node = SimpleNamespace(
                now=SERVER_NOW,
                database="vectapilot",
                address="10.0.0.5",
                port=25060,
                started=STARTED,
            )
            return SimpleNamespace(one=lambda: node)
        if "current_setting('transaction_read_only')" in str(statement):
            read_only, isolation, business = self.scope
            row = SimpleNamespace(read_only=read_only, isolation=isolation, business_id=business)
            return SimpleNamespace(one=lambda: row)
        rows = [SimpleNamespace(name=name, kind=kind) for name, kind in self.relations]
        return SimpleNamespace(all=lambda: rows)

    async def scalar(self, statement: Any, params: Any = None) -> int:
        assert self.open_savepoints == 1  # every count inside its own savepoint
        self.statements.append((str(statement), dict(params or {})))
        match = FROM.search(str(statement))
        assert match is not None
        table = match.group(1)
        if table in self.failing:
            raise DBAPIError(str(statement), None, Orig(self.failing[table]))
        key = EXPIRED_TEXT if "expires_at" in str(statement) else table
        return self.counts.get(key, 0)

    def begin_nested(self) -> Any:
        @asynccontextmanager
        async def savepoint() -> AsyncIterator[None]:
            self.savepoints += 1
            self.open_savepoints += 1
            try:
                yield
            finally:
                self.open_savepoints -= 1

        return savepoint()


def as_connection(fake: FakeConnection) -> AsyncConnection:
    return cast(AsyncConnection, fake)


# ── The table list is the canary's ───────────────────────────────────────────────────────────


def test_the_tables_come_from_the_canarys_own_catalog_query() -> None:
    # One query for the canary suite, the preflight and these counts: imported, never copied
    # (tests/deploy/test_catalog.py pins the text and that the canary runs it).
    assert counts._RELATIONS.text is deploy_catalog.BUSINESS_RELATIONS
    assert counts._RELATIONS.text == canary_catalog._RELATIONS.text
    imported = vars(counts)["TABLE_KINDS"]  # a name the module imports, not its own
    assert imported is deploy_catalog.TABLE_KINDS
    assert imported == CANARY_TABLE_KINDS


async def test_the_tables_are_the_relations_that_hold_rows_as_the_canary_filters_them() -> None:
    relations = (
        ("businesses", "r"),
        ("chunks", "r"),
        ("a_view", "v"),
        ("a_matview", "m"),
        ("a_foreign", "f"),
        ("a_partitioned", "p"),
        ("owner_audit", "r"),
    )
    fake = FakeConnection(relations=relations)

    found = await counts.business_tables(as_connection(fake))

    # The canary's `all_business_tables`: kind r or p, owner-only tables included.
    assert found == ("businesses", "chunks", "a_partitioned", "owner_audit")


# ── The scope check ──────────────────────────────────────────────────────────────────────────


def test_a_read_only_repeatable_read_transaction_of_the_business_passes() -> None:
    require_scoped("on", "repeatable read", "a-biz", "a-biz")


@pytest.mark.parametrize(
    "scope",
    [
        ("off", "repeatable read", "a-biz"),  # writable
        ("on", "read committed", "a-biz"),  # no snapshot: counts from different moments
        ("on", "serializable", "a-biz"),
        ("on", "repeatable read", "b-biz"),  # another business
        ("on", "repeatable read", None),  # none: a deployed owner would count zeros
        ("on", "repeatable read", ""),
    ],
)
def test_anything_else_is_refused_with_fixed_text(scope: tuple[str, str, str | None]) -> None:
    with pytest.raises(RowCountRefused) as refused:
        require_scoped(*scope, "a-biz")
    assert str(refused.value) == SCOPE_REFUSED


async def test_the_scope_is_checked_before_any_count() -> None:
    fake = FakeConnection(scope=("on", "read committed", "a-biz"))

    with pytest.raises(RowCountRefused):
        await count_business(as_connection(fake), "a-biz", ("chunks",), AS_OF)

    assert len(fake.statements) == 1  # the scope query only: nothing counted


# ── The counts ───────────────────────────────────────────────────────────────────────────────


async def test_each_table_is_counted_for_its_business_in_its_own_savepoint() -> None:
    fake = FakeConnection(counts={"chunks": 12, "handoffs": 3, EXPIRED_TEXT: 1})

    counted = await count_business(
        as_connection(fake), "a-biz", ("businesses", "chunks", "handoffs"), AS_OF
    )

    assert counted == {"businesses": 0, "chunks": 12, "handoffs": 3, EXPIRED_TEXT: 1}
    assert fake.savepoints == 4
    sql = [statement for statement, _ in fake.statements[1:]]
    assert sql[:3] == [
        f"SELECT count(*) FROM {table} WHERE business_id = :business_id"  # noqa: S608 (expected text)
        for table in ("businesses", "chunks", "handoffs")
    ]
    assert sql[3] == counts.EXPIRED_TEXT_COUNT.text
    assert [params for _, params in fake.statements[1:4]] == [{"business_id": "a-biz"}] * 3
    assert fake.statements[4][1] == {"business_id": "a-biz", "as_of": AS_OF}


async def test_a_failing_table_is_not_counted_by_sqlstate_and_the_rest_go_on() -> None:
    fake = FakeConnection(counts={"handoffs": 3}, failing={"chunks": "57014"})

    counted = await count_business(
        as_connection(fake), "a-biz", ("chunks", "handoffs", "owner_audit"), AS_OF
    )

    assert counted["chunks"] == NotCounted("SQLSTATE 57014")
    assert (counted["handoffs"], counted["owner_audit"]) == (3, 0)
    assert "canary-row-value" not in repr(counted)  # the server's text is never kept


async def test_a_failure_without_a_sqlstate_names_its_type_only() -> None:
    fake = FakeConnection(failing={"chunks": cast(str, None)})

    counted = await count_business(as_connection(fake), "a-biz", ("chunks",), AS_OF)

    assert counted["chunks"] == NotCounted("DBAPIError")


@pytest.mark.parametrize(
    "name",
    ['"Odd Table"', "chunks; DROP TABLE businesses", "Chunks", "a.b.c", "1table"],
)
async def test_a_name_that_is_not_plain_is_never_interpolated(name: str) -> None:
    fake = FakeConnection()

    counted = await count_business(as_connection(fake), "a-biz", (name,), AS_OF)

    assert counted[name] == NotCounted("not a plain table name")
    assert all(name not in statement for statement, _ in fake.statements)


@pytest.mark.parametrize("name", ["chunks", "public.chunks", "tool_audit", "_x1"])
def test_plain_names_are_counted(name: str) -> None:
    assert counts.PLAIN_NAME.fullmatch(name) is not None


async def test_without_a_handoffs_table_the_expired_row_is_not_counted() -> None:
    fake = FakeConnection()

    counted = await count_business(as_connection(fake), "a-biz", ("chunks",), AS_OF)

    assert counted[EXPIRED_TEXT] == NotCounted("no handoffs table")


def test_the_expired_text_filter_is_the_owners_purges_own() -> None:
    # "Still holding text" means what the hand-off purge blanks (staff.purge, migrations 0018 and
    # 0019): since ledger N5 the network key counts as text (a restore's re-blank NULLs it too).
    assert staff_purge.PURGE_HANDOFFS.text.endswith(f" AND {HOLDS_TEXT}")
    assert counts.EXPIRED_TEXT_COUNT.text == (
        "SELECT count(*) FROM handoffs WHERE business_id = :business_id"
        " AND expires_at < CAST(:as_of AS timestamptz)"
        " AND (message_masked IS NOT NULL OR guidance_shown IS NOT NULL OR reply IS NOT NULL"
        " OR client_group IS NOT NULL)"
    )
    assert EXPIRED_TEXT not in counts.PLAIN_NAME.pattern  # never a table name
    assert counts.PLAIN_NAME.fullmatch(EXPIRED_TEXT) is None


# ── One node ─────────────────────────────────────────────────────────────────────────────────


class FakeEngine:
    def __init__(self, discovery: FakeConnection) -> None:
        self.discovery = discovery
        self.connects = 0

    def connect(self) -> Any:
        @asynccontextmanager
        async def connection() -> AsyncIterator[FakeConnection]:
            self.connects += 1
            yield self.discovery

        return connection()


async def test_a_node_finds_its_tables_once_then_opens_one_transaction_per_business() -> None:
    engine = FakeEngine(FakeConnection(relations=(("chunks", "r"), ("handoffs", "r"))))
    opened: list[str] = []

    def open_business(business_id: str) -> Any:
        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection]:
            opened.append(business_id)
            scope = ("on", "repeatable read", business_id)
            yield as_connection(FakeConnection(scope=scope, counts={"chunks": len(business_id)}))

        return transaction()

    result = await count_node(
        cast(AsyncEngine, engine), ("ab-c", "de-fg"), AS_OF, open_business=open_business
    )
    counted = result.counts

    assert engine.connects == 1
    assert opened == ["ab-c", "de-fg"]
    assert list(counted) == ["ab-c", "de-fg"]
    assert (counted["ab-c"]["chunks"], counted["de-fg"]["chunks"]) == (4, 5)
    assert result.as_of == AS_OF  # the instant given (the source's), never this node's own
    assert result.identity == NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED)
    statements = [statement for statement, _ in engine.discovery.statements]
    assert "pg_postmaster_start_time()" in statements[0]  # on the discovery connection, first


async def test_the_first_node_counts_expiry_as_of_its_servers_now() -> None:
    # zara N3: the server's clock, as the purge's `expires_at < now()`, never this machine's.
    engine = FakeEngine(FakeConnection(relations=(("handoffs", "r"),)))
    seen: list[object] = []

    def open_business(business_id: str) -> Any:
        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection]:
            fake = FakeConnection(scope=("on", "repeatable read", business_id))
            yield as_connection(fake)
            seen.extend(params.get("as_of") for _, params in fake.statements)

        return transaction()

    result = await count_node(
        cast(AsyncEngine, engine), ("ab-c",), None, open_business=open_business
    )

    assert result.as_of == SERVER_NOW
    assert SERVER_NOW in seen


def test_two_spellings_of_one_server_are_one_node() -> None:
    source = NodeIdentity("vectapilot", "203.0.113.7", 25060, STARTED)
    for other in (
        NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED),  # the private VPC alias
        NodeIdentity("vectapilot", None, 5432, STARTED),  # a pool in front, over a socket
    ):
        assert source.same_node(other)


def test_a_restored_node_or_another_database_is_another_node() -> None:
    source = NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED)

    assert not source.same_node(
        NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED.replace(microsecond=123457))
    )
    assert not source.same_node(NodeIdentity("vectapilot_two", "10.0.0.5", 25060, STARTED))


def test_an_identity_is_never_printed() -> None:
    identity = NodeIdentity("vectapilot", "10.0.0.5", 25060, STARTED)

    shown = repr(identity) + str(identity) + repr(NodeResult(identity, AS_OF, {}))
    assert "10.0.0.5" not in shown
    assert "vectapilot" not in shown.replace("vectapilot_api", "")
    assert "2026-12-01" not in shown


async def test_by_default_each_business_is_its_own_snapshot_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara: one READ ONLY transaction per business, set with set_config(..., true):
    # `db.business_transaction(..., snapshot=True)` (its tests pin the statements).
    engine = FakeEngine(FakeConnection(relations=(("chunks", "r"),)))
    calls: list[tuple[object, str, dict[str, object]]] = []

    @asynccontextmanager
    async def recording(
        given: object, business_id: str, **options: object
    ) -> AsyncIterator[AsyncConnection]:
        calls.append((given, business_id, options))
        yield as_connection(FakeConnection(scope=("on", "repeatable read", business_id)))

    monkeypatch.setattr(counts, "business_transaction", recording)

    await count_node(cast(AsyncEngine, engine), ("ab-c", "de-fg"), AS_OF)

    assert calls == [
        (engine, "ab-c", {"snapshot": True}),
        (engine, "de-fg", {"snapshot": True}),
    ]


def test_the_business_is_set_for_the_transaction_only() -> None:
    # zara: `set_config(..., true)`, so the setting ends with each business's transaction and a
    # connection never carries one business into the next (the database proof, with one pooled
    # connection reused: test_counts_db.py).
    set_business = vars(db)["_SET_BUSINESS"]
    assert set_business.text == "SELECT set_config('app.business_id', :business_id, true)"


async def test_a_refused_scope_stops_the_node() -> None:
    engine = FakeEngine(FakeConnection(relations=(("chunks", "r"),)))

    def wrong_business(business_id: str) -> Any:
        @asynccontextmanager
        async def transaction() -> AsyncIterator[AsyncConnection]:
            yield as_connection(FakeConnection(scope=("on", "repeatable read", "other-biz")))

        return transaction()

    with pytest.raises(RowCountRefused):
        await count_node(cast(AsyncEngine, engine), ("ab-c",), AS_OF, open_business=wrong_business)


# ── The engine and the run ───────────────────────────────────────────────────────────────────


async def test_the_engine_is_the_command_engine_made_read_only() -> None:
    engine = row_count_engine(LOCAL_URL, "test")
    try:
        assert event.contains(engine.sync_engine, "connect", read_only_on_connect)
        assert engine.sync_engine.hide_parameters
    finally:
        await engine.dispose()


def test_the_engine_checks_the_transport_before_any_connection() -> None:
    with pytest.raises(InsecureTransport):  # db.create_command_engine's require_tls
        row_count_engine(LOCAL_URL, "staging")


async def test_a_run_counts_one_node_and_disposes_its_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disposed: list[bool] = []

    class Disposable:
        async def dispose(self) -> None:
            disposed.append(True)

    built = Disposable()
    seen: list[tuple[object, tuple[str, ...], datetime | None]] = []
    identity = NodeIdentity("vectapilot", None, None, STARTED)

    async def fake_count_node(
        engine: object, businesses: tuple[str, ...], as_of: datetime | None
    ) -> NodeResult:
        seen.append((engine, businesses, as_of))
        return NodeResult(identity, SERVER_NOW, {b: {"chunks": 1} for b in businesses})

    monkeypatch.setattr(counts, "row_count_engine", lambda url, environment: built)
    monkeypatch.setattr(counts, "count_node", fake_count_node)

    result = await counts.count_url(LOCAL_URL, "test", ("ab-c",), None)

    assert result == NodeResult(identity, SERVER_NOW, {"ab-c": {"chunks": 1}})
    assert seen == [(built, ("ab-c",), None)]
    assert disposed == [True]


async def test_a_failed_run_still_disposes_its_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed: list[bool] = []

    class Disposable:
        async def dispose(self) -> None:
            disposed.append(True)

    async def failing(*_: object) -> None:
        raise RowCountRefused(SCOPE_REFUSED)

    monkeypatch.setattr(counts, "row_count_engine", lambda url, environment: Disposable())
    monkeypatch.setattr(counts, "count_node", failing)

    with pytest.raises(RowCountRefused):
        await counts.count_url(LOCAL_URL, "test", ("ab-c",), AS_OF)
    assert disposed == [True]
