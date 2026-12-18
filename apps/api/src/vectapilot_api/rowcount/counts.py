"""The row counts' reads (ledger N7, zara's requirements from her runbook review, 2026-12-17): per
configured business, as the owner, how many rows each business table holds, plus how many of its
expired hand-offs still hold text. Counts only: no statement here returns a row's value.

**The tables are the canary's, found the canary's way, never listed** (ADR 0009): every relation
the shared catalog query `deploy.catalog.BUSINESS_RELATIONS` finds (every queryable relation with a
live `business_id` column) whose kind is in `deploy.catalog.TABLE_KINDS` (a table that holds rows).
That is the canary suite's own `tests/canary/catalog.all_business_tables`, owner-only tables
(`owner_audit`) and the registry (`businesses`) included: one query for the canary, the preflight
and these counts (tests/deploy/test_catalog.py pins the text; tests/rowcount/test_counts_db.py
compares the two lists on a real database). A table is found per node, so a table missing on one
node shows as missing.

**Read-only by construction, three times over:**
1. the engine (`row_count_engine`): `db.create_command_engine` (the URL's transport checked before
   any connection, the database's deployment marker on every connect), plus the preflight's
   `read_only_on_connect`: `default_transaction_read_only = on` and a `statement_timeout` for the
   session (`deploy.preflight.READ_ONLY_SESSION`; the owner role has no provisioned timeouts);
2. one transaction per business, `db.business_transaction(..., snapshot=True)`: `REPEATABLE READ
   READ ONLY` first, then `set_config('app.business_id', <id>, true)` (transaction-local), so every
   count of a business reads one snapshot and the setting ends with the transaction;
3. inside it, before any count, `require_scoped` reads the transaction's own settings back and
   refuses (`RowCountRefused`) unless it is read-only, repeatable read, and set to that business.

**Two fences on the business**, as the owner's purges: FORCE row-level security binds a deployed
owner (NOSUPERUSER, no BYPASSRLS: the business setting decides what it sees), and every count's own
`WHERE business_id = :business_id` keeps other businesses out where RLS does not bind (the local
and CI owner is the bootstrap superuser, ADR 0009 "Limit").

**Which node, and when** (`NodeResult`): the discovery connection also reads the server's `now()`
and the node's identity. The first node's `now()` is the instant both nodes count expiry against
(the purge's `expires_at < now()` is the server's clock too, never this machine's). The identity
(`NodeIdentity`) lets the command refuse two URLs that reach the same database under different
spellings (zara B1); it is compared, never printed.

**A table that cannot be counted** (an error inside its own savepoint, e.g. a statement timeout
57014 or a missing privilege 42501, or a name that is not a plain identifier) is reported as not
counted with its SQLSTATE, never a message, and the rest go on.
"""

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vectapilot_api.config import Environment
from vectapilot_api.db import business_transaction, create_command_engine
from vectapilot_api.deploy.catalog import BUSINESS_RELATIONS, TABLE_KINDS
from vectapilot_api.deploy.preflight import read_only_on_connect
from vectapilot_api.staff.purge import HELD_COLUMNS

ROW_COUNT_TIMEOUT_S: Final = 300.0
"""The whole run on one node, connecting included [proposal, not a measurement]. Each statement is
bounded by the preflight's session `statement_timeout`."""

HANDOFFS: Final = "handoffs"
EXPIRED_TEXT: Final = "handoffs: expired, text held"
"""The extra row per business (zara): expired hand-offs that still hold text, the queue's network
key counted as text (ledger N5, migration 0019: both purges blank it with the text, so a restore's
re-blank must reach it too). Not a table name: a plain identifier holds no colon or space, so it
never collides with one."""
HOLDS_TEXT: Final = "(" + " OR ".join(f"{column} IS NOT NULL" for column in HELD_COLUMNS) + ")"
"""The owner's hand-off purge's own filter (`staff.purge.HOLDS`, migration 0019's `HOLDS`: text or
the network key), built from the same columns; a test compares."""
EXPIRED_TEXT_COUNT: Final = text(
    f"SELECT count(*) FROM {HANDOFFS} WHERE business_id = :business_id"  # noqa: S608 (constants)
    f" AND expires_at < CAST(:as_of AS timestamptz) AND {HOLDS_TEXT}"
)
"""Expired as of one instant the command picks once (`as_of`), so both nodes answer for the same
moment, and the purge's `expires_at < now()` means the same rows."""

PLAIN_NAME: Final = re.compile(r"[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?")
"""A relation name as `oid::regclass::text` prints a plain one (schema-qualified only when it is
off the search path). Anything else would need quoting: it is not counted, never interpolated."""
_SCOPE: Final = text(
    "SELECT current_setting('transaction_read_only') AS read_only,"
    " current_setting('transaction_isolation') AS isolation,"
    " current_setting('app.business_id', true) AS business_id"
)
_RELATIONS: Final = text(BUSINESS_RELATIONS)
_NODE: Final = text(
    "SELECT now() AS now, current_database() AS database,"
    " host(inet_server_addr()) AS address, inet_server_port() AS port,"
    " pg_postmaster_start_time() AS started"
)
"""One statement on the discovery connection: the instant and the node's identity."""

SCOPE_REFUSED: Final = (
    "a row-count transaction was not read-only, repeatable read and set to its own business"
    " (db.business_transaction with snapshot): nothing was counted"
)
"""Fixed text: names the rule, never a value read."""


class RowCountRefused(RuntimeError):
    """A count would run outside its business's read-only snapshot. Fixed text."""


@dataclass(frozen=True)
class NotCounted:
    """A cell that could not be counted, and why: a SQLSTATE or a fixed reason, never a message."""

    reason: str


@dataclass(frozen=True, repr=False)
class NodeIdentity:
    """Who answered: the database's name, the server's address and port as this connection
    reached it, and when the server (postmaster) started. Compared, never printed (`repr` hides
    it). Not `system_identifier`: a point-in-time restore keeps it."""

    database: str
    address: str | None
    port: int | None
    started: datetime

    def same_node(self, other: "NodeIdentity") -> bool:
        """The same database on the same running server: the name and the postmaster's start
        time, to the microsecond. Address and port are read but not compared: they depend on the
        path (a public host, the provider's private VPC alias, a connection pool in front, a Unix
        socket), so one server can show two, while a restored node is a server of its own with
        its own start time."""
        return (self.database, self.started) == (other.database, other.started)

    def __repr__(self) -> str:
        return "NodeIdentity(<compared, never printed>)"


Count = int | NotCounted
BusinessCounts = Mapping[str, Count]
"""One business on one node: table (or `EXPIRED_TEXT`) -> its count."""
NodeCounts = Mapping[str, BusinessCounts]
"""One node: business id -> its counts, in the businesses' order."""


@dataclass(frozen=True)
class NodeResult:
    """One node's counts, the instant its expiry was counted against, and its identity."""

    identity: NodeIdentity
    as_of: datetime
    counts: NodeCounts


async def business_tables(connection: AsyncConnection) -> tuple[str, ...]:
    """The business tables that hold rows (module docstring), sorted as the catalog query sorts
    them."""
    rows = (await connection.execute(_RELATIONS)).all()
    return tuple(row.name for row in rows if row.kind in TABLE_KINDS)


def require_scoped(read_only: str, isolation: str, business: str | None, business_id: str) -> None:
    """Refuse (`RowCountRefused`) unless the transaction is read-only, repeatable read and set to
    `business_id` (module docstring, fence 3)."""
    if (read_only, isolation, business) != ("on", "repeatable read", business_id):
        raise RowCountRefused(SCOPE_REFUSED)


def sqlstate(error: DBAPIError) -> str:
    state = getattr(error.orig, "sqlstate", None)
    return f"SQLSTATE {state}" if isinstance(state, str) else type(error).__name__


async def count_one(
    connection: AsyncConnection, statement: str, params: Mapping[str, object]
) -> Count:
    """One count in its own savepoint, so a failure leaves the business's snapshot usable."""
    try:
        async with connection.begin_nested():
            return int(await connection.scalar(text(statement), params) or 0)
    except DBAPIError as error:
        return NotCounted(sqlstate(error))


async def count_business(
    connection: AsyncConnection,
    business_id: str,
    tables: Sequence[str],
    as_of: datetime,
) -> dict[str, Count]:
    """`business_id`'s counts on `connection`, which must already be its read-only snapshot
    (checked first). Each table, then `EXPIRED_TEXT` (not counted when the node has no
    `handoffs`)."""
    scope = (await connection.execute(_SCOPE)).one()
    require_scoped(scope.read_only, scope.isolation, scope.business_id, business_id)
    params: dict[str, object] = {"business_id": business_id}
    counts: dict[str, Count] = {}
    for table in tables:
        if PLAIN_NAME.fullmatch(table) is None:
            counts[table] = NotCounted("not a plain table name")
            continue
        statement = f"SELECT count(*) FROM {table} WHERE business_id = :business_id"  # noqa: S608 (a catalog name checked above, never input)
        counts[table] = await count_one(connection, statement, params)
    if HANDOFFS in tables:
        counts[EXPIRED_TEXT] = await count_one(
            connection, EXPIRED_TEXT_COUNT.text, params | {"as_of": as_of}
        )
    else:
        counts[EXPIRED_TEXT] = NotCounted(f"no {HANDOFFS} table")
    return counts


OpenBusiness = Callable[[str], AbstractAsyncContextManager[AsyncConnection]]
"""business id -> its transaction, yielding the connection (`db.business_transaction`)."""


async def read_node(connection: AsyncConnection) -> tuple[datetime, NodeIdentity]:
    """The server's `now()` and the node's identity (module docstring)."""
    row = (await connection.execute(_NODE)).one()
    identity = NodeIdentity(row.database, row.address, row.port, row.started)
    return row.now, identity


async def count_node(
    engine: AsyncEngine,
    businesses: Sequence[str],
    as_of: datetime | None,
    *,
    open_business: OpenBusiness | None = None,
) -> NodeResult:
    """Every business's counts on one node: the node's identity, its `now()` and the tables read
    once on a connection of their own, then one read-only snapshot transaction per business
    (`open_business`, by default `db.business_transaction(engine, business_id, snapshot=True)`).
    Expiry is counted as of `as_of`, or of this node's `now()` when None (the first node)."""

    def snapshot(business_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(engine, business_id, snapshot=True)

    opener = open_business or snapshot
    async with engine.connect() as connection:
        now, identity = await read_node(connection)
        tables = await business_tables(connection)
    instant = now if as_of is None else as_of
    counted: dict[str, dict[str, Count]] = {}
    for business_id in businesses:
        async with opener(business_id) as connection:
            counted[business_id] = await count_business(connection, business_id, tables, instant)
    return NodeResult(identity, instant, counted)


def row_count_engine(url: str, environment: Environment) -> AsyncEngine:
    """The command's engine for one node (module docstring, fence 1)."""
    engine = create_command_engine(url, environment=environment)
    event.listen(engine.sync_engine, "connect", read_only_on_connect)
    return engine


async def count_url(
    url: str, environment: Environment, businesses: Sequence[str], as_of: datetime | None
) -> NodeResult:
    """`count_node` on a fresh engine for `url`, within `ROW_COUNT_TIMEOUT_S`, disposed after."""
    engine = row_count_engine(url, environment)
    try:
        async with asyncio.timeout(ROW_COUNT_TIMEOUT_S):
            return await count_node(engine, businesses, as_of)
    finally:
        await engine.dispose()
