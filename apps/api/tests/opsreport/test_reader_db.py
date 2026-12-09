"""PR 4's merge gate against Postgres (M9 PR 4, review round 2026-12-07: zara 1 (a)-(d), diego 1;
merge-gate round: diego 1-3, zara F3 and the mutation pass's data gaps). Integration only (`make
up`, migrations at head, 0012 included). The red-proof cases and their pin are in `red_proofs.py`
and `test_reader.py` (diego 4: they need no database). The canary suite runs the reader too ("ops
report reader", zara F1), so the hard gate's own count covers it.

The reader (`opsreport.reader`) against the real migration 0012, with two fictional businesses
registered by the owner (the bootstrap superuser locally and in CI, as tests/test_rls.py) and
removed afterwards. Both get the same rows **on the same trace ids** (the canary suite's shared
bait): a statement that lost its business clause then meets the other business's rows instead of
missing them by chance.

- **(a) One business:** each business's report, read as the app role, holds its own rows only,
  exactly the window's, and every table has some (the positive control); the report, built as the
  CLI builds it (H1 and H2 passed in), never names the other business, a trace, span or session id.
- **The window's edges:** a root and a call row at exactly `since` are read, at exactly `until`
  are not; a drop is read when it overlaps the window (crossing either edge, covering it, or
  ending at `since`), not when it starts at `until`; two identical call rows are both read (never
  plain `UNION`).
- **The bounds:** past the row cap the read is refused, naming the table; exactly at it, it is
  not. The reader's transaction is REPEATABLE READ READ ONLY with its statement timeout, and the
  pooled connection keeps no timeout afterwards.
- **(b) Expired rows hidden:** a row past its retention in each expiring table the reader reads is
  hidden from the app role (0012's restrictive policy), and the same read as the owner, which skips
  RLS, returns it: the window and predicates would have found it.
- **(c) Owner refused:** `read_report_rows` on the owner's connection (a superuser, owning every
  table) is `UnsafeDatabaseRole` for its role, with or without cost.
- **(d) A red proof per statement** (the `extraction/purge.py` pattern): as the owner, where RLS
  never applies, the real `read_rows_in_transaction` with every statement intact returns the
  business's own rows and only them; with one outer business clause removed (each, in turn; and
  all of them, the subquery's too) it returns the other business's rows, and `collect_traffic`
  refuses them.
- **diego 1:** a cost or turn row created in the window but on an older trace (time arm only), one
  on a window trace created after the window (trace arm only) and one matching both are each read
  exactly once; a row matching neither is not read.
"""

import secrets
from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import integration
from tests.opsreport.red_proofs import (
    FIELDS,
    RED_CASES,
    TABLES,
    red_case_id,
    statement_text,
    without_clause,
)
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import Database, UnsafeDatabaseRole, business_transaction
from vectapilot_api.opsreport import reader
from vectapilot_api.opsreport.conversation import conversation_costs
from vectapilot_api.opsreport.interval import session_latency_interval
from vectapilot_api.opsreport.reader import (
    DEFAULT_ROW_CAP,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    RowCapExceeded,
    read_report_rows,
    read_rows_in_transaction,
)
from vectapilot_api.opsreport.report import (
    ReportContext,
    build_report,
    render_json,
    render_markdown,
)
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow
from vectapilot_api.opsreport.traffic import ReportInputError, collect_traffic

pytestmark = [integration, pytest.mark.anyio]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def app() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(app_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


# ── The seed: the same rows, on the same trace ids, in both businesses ───────────────────────

T_IN: Final = "0a5e0000000000000000000000000001"
"""A window trace: its root started in the window."""
T_IN2: Final = "0a5e0000000000000000000000000002"
"""A second window trace (`widget_turns` holds one turn per trace)."""
T_OLD: Final = "0a5e0000000000000000000000000003"
"""A trace whose root started before the window."""
T_OLD2: Final = "0a5e0000000000000000000000000004"
"""Another trace before the window, for the rows that match neither arm."""
T_EXPIRED: Final = "0a5e0000000000000000000000000005"
"""A trace whose root is past the spans' 14-day retention."""
T_SINCE: Final = "0a5e0000000000000000000000000006"
"""A trace whose root started at exactly `since`: one of the window's (`[since, until)`)."""
T_UNTIL: Final = "0a5e0000000000000000000000000007"
"""A trace whose root started at exactly `until`: not one of the window's."""
ROOT_SPAN: Final = {
    T_IN: "a000000000000001",
    T_IN2: "a000000000000002",
    T_SINCE: "a000000000000006",
}
OTHER_ROOTS: Final = {
    T_OLD: "a000000000000003",
    T_OLD2: "a000000000000004",
    T_EXPIRED: "a000000000000005",
    T_UNTIL: "a000000000000007",
}
CHILD_SPAN: Final = "b000000000000001"
CUSTOMER_REF: Final = "gate-customer"

ARMS: Final = {"arm-time": T_OLD, "arm-trace": T_IN, "arm-both": T_IN2, "arm-none": T_OLD2}
"""diego 1's rows, by the trace they name: created in the window on an older trace (time arm
only), on a window trace created after the window (trace arm only), both, neither."""
READ_ARMS: Final = ("arm-both", "arm-time", "arm-trace")
EXPIRED: Final = "expired-row"
TWIN: Final = "cache-twin"
"""Two `llm_calls` rows equal in every column read (two cache hits written in one batch):
`UNION ALL` reads both, plain `UNION` would merge them (the reader's docstring)."""
EDGE_SINCE: Final = "edge-since"
EDGE_UNTIL: Final = "edge-until"
"""Untraced `llm_calls` rows created at exactly `since` (read) and `until` (not read): only the
time arm could read them, so its bounds alone decide."""

DROP_ROWS: Final = {
    "inside": ("queue_full", "in-10min", "in"),
    "before": ("write_failed", "before", "before"),
    "after": ("write_timeout", "after", "after"),
    "expired": ("records_dropped", "calls_expired", "calls_expired"),
    "crosses since": ("write_failed", "before", "in"),
    "crosses until": ("write_timeout", "in", "after"),
    "covers": ("writer_not_running", "before", "after"),
    "ends at since": ("queue_full", "before", "since"),
    "starts at until": ("queue_full", "until", "after"),
}
"""Each drop the seed makes: `(reason, first_at, last_at)` by `times` key. Its `count` is its
position plus one, the one column read that tells two drops of a reason apart (`drop_name`). A drop
is the window's when `[first_at, last_at]` overlaps `[since, until)` (noah F2 (c))."""
READ_DROPS: Final = ("covers", "crosses since", "crosses until", "ends at since", "inside")


def drop_name(count: int) -> str:
    return list(DROP_ROWS)[count - 1]


@dataclass(frozen=True, slots=True)
class Seeded:
    a: str
    b: str
    sessions: Mapping[str, UUID]
    """Each business's session id (its in-window roots and its turns name it)."""
    window: ReportWindow
    """`[now - 3 h, now - 1 h)`."""
    wide: ReportWindow
    """`[now - 100 days, now)`: holds every expired row."""


SESSION: Final = text(
    "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, expires_at)"
    " VALUES (:b, 'customer', :sha256, 'web', 'en', now() + interval '1 hour') RETURNING id"
)
ROOT: Final = text(
    "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
    " session_id, started_at, start_offset_ms, duration_ms, status, created_at)"
    " VALUES (:b, :t, :s, NULL, 'http.request', 0, :session, :at, 0, 40, 'ok', :at)"
)
CHILD: Final = text(
    "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
    " started_at, start_offset_ms, duration_ms, status, created_at)"
    " VALUES (:b, :t, :s, :parent, 'turn', 1, :at, 1, 30, 'ok', :at)"
)
LLM_CALL: Final = text(
    "INSERT INTO llm_calls (business_id, record_version, alias, catalog_version, outcome,"
    " attempts, retries, repairs, attempt_timeouts, input_tokens, output_tokens,"
    " cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, cost_usd,"
    " cost_complete, cache_hit, latency_ms, trace_id, operation, created_at)"
    " VALUES (:b, 1, 'small', 'v1', 'ok', 1, 0, 0, 0, 10, 10, 0, 0, 0, 0.0001, true, false, 5,"
    " :t, :operation, :at)"
)
EMBEDDING_CALL: Final = text(
    "INSERT INTO embedding_calls (business_id, operation, input_type, model_requested,"
    " outcome, inputs, token_estimate, reported_tokens, attempts, retries, latency_ms,"
    " trace_id, cost_usd, cost_complete, created_at)"
    " VALUES (:b, :operation, 'query', 'fake-embedding-1024', 'ok', 1, 10, 10, 1, 0, 1,"
    " :t, 0, true, :at)"
)
TURN: Final = text(
    "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, channel, ui_language,"
    " server_latency_ms, created_at) VALUES (:b, :session, :t, 'reply', 'web', 'en', 40, :at)"
)
AUDIT: Final = text(
    "INSERT INTO tool_audit (business_id, tool, kind, phase, outcome, duration_ms, trace_id)"
    " VALUES (:b, 'book', 'write', :phase, :outcome, 1, :t)"
)
ACTION: Final = text(
    "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
    " confirm_token_sha256, status, trace_id, expires_at, confirmed_at, confirm_trace_id,"
    " finished_at, result)"
    " VALUES (:b, 'book', '{}', :customer, :sha256, :status, :t,"
    " now() + interval '30 minutes', :done, :confirm, :done, CAST(:result AS jsonb))"
)
DROP: Final = text(
    "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, created_at)"
    " VALUES (:b, :reason, :count, :first, :last, :last)"
)
UPROOT: Final = tuple(
    text(f"DELETE FROM {table} WHERE business_id = :b")  # noqa: S608 (constants only)
    for table in (
        "widget_turns",
        "tool_audit",
        "pending_actions",
        "trace_spans",
        "embedding_calls",
        "llm_calls",
        "trace_drops",
        "sessions",
        "businesses",
    )
)


async def seed(connection: AsyncConnection, business: str, times: Mapping[str, datetime]) -> UUID:
    """One business's rows (module docstring); returns its session id. Every timestamp is set by
    the owner: the app role could not choose `created_at`."""
    b = {"b": business}
    await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), b)
    session = await connection.scalar(SESSION, b | {"sha256": secrets.token_hex(32)})
    assert isinstance(session, UUID)
    starts = {T_IN: times["in"], T_IN2: times["in"], T_OLD: times["before"]}
    starts |= {T_OLD2: times["before"], T_EXPIRED: times["spans_expired"]}
    starts |= {T_SINCE: times["since"], T_UNTIL: times["until"]}
    for trace, span in (ROOT_SPAN | OTHER_ROOTS).items():
        in_window = trace in ROOT_SPAN
        values = {"t": trace, "s": span, "at": starts[trace]}
        await connection.execute(ROOT, b | values | {"session": session if in_window else None})
    await connection.execute(
        CHILD, b | {"t": T_IN, "s": CHILD_SPAN, "parent": ROOT_SPAN[T_IN], "at": times["in"]}
    )
    # A request that began before the window and was still running in it: its child starts in the
    # window, its root does not, so it is not one of the window's traces (only roots count).
    await connection.execute(
        CHILD, b | {"t": T_OLD, "s": CHILD_SPAN, "parent": OTHER_ROOTS[T_OLD], "at": times["in"]}
    )
    created = {
        "arm-time": times["in"],
        "arm-trace": times["after"],
        "arm-both": times["in"],
        "arm-none": times["before"],
    }
    for operation, trace in ARMS.items():
        values = {"t": trace, "operation": operation, "at": created[operation]}
        await connection.execute(LLM_CALL, b | values)
        await connection.execute(EMBEDDING_CALL, b | values)
        await connection.execute(TURN, b | values | {"session": session})
    # A call outside any request (no trace), created in the window: the time arm alone reads it,
    # and `trace_id IN (...)` is NULL for it, so the trace arm never does.
    untraced = {"t": None, "operation": "arm-untraced", "at": times["in"]}
    await connection.execute(LLM_CALL, b | untraced)
    for operation, at in ((EDGE_SINCE, times["since"]), (EDGE_UNTIL, times["until"])):
        await connection.execute(LLM_CALL, b | {"t": None, "operation": operation, "at": at})
    for _ in range(2):
        await connection.execute(LLM_CALL, b | {"t": T_IN2, "operation": TWIN, "at": times["in"]})
    expired = {"t": T_EXPIRED, "operation": EXPIRED, "at": times["calls_expired"]}
    await connection.execute(LLM_CALL, b | expired)
    await connection.execute(EMBEDDING_CALL, b | expired)
    await connection.execute(TURN, b | expired | {"session": session})
    for phase, outcome, trace in (
        ("confirm", "in_window", T_IN),
        ("confirm", "old_trace", T_OLD),
        ("run", "run_phase", T_IN),
    ):
        await connection.execute(AUDIT, b | {"phase": phase, "outcome": outcome, "t": trace})
    for status, confirm in (("executed", T_IN), ("executed", T_OLD), ("pending", None)):
        done = None if confirm is None else times["in"]
        values = {"sha256": secrets.token_hex(32), "status": status, "t": T_OLD2, "done": done}
        result = None if confirm is None else "{}"
        values |= {"confirm": confirm, "result": result, "customer": CUSTOMER_REF}
        await connection.execute(ACTION, b | values)
    for count, (reason, first, last) in enumerate(DROP_ROWS.values(), start=1):
        values = {"reason": reason, "count": count, "first": times[first], "last": times[last]}
        await connection.execute(DROP, b | values)
    return session


@pytest.fixture
async def seeded(owner: AsyncEngine) -> AsyncIterator[Seeded]:
    now = datetime.now(UTC)
    window = ReportWindow(since=now - timedelta(hours=3), until=now - timedelta(hours=1))
    times = {
        "before": now - timedelta(hours=5),
        "since": window.since,
        "in-10min": now - timedelta(hours=2, minutes=10),
        "in": now - timedelta(hours=2),
        "until": window.until,
        "after": now - timedelta(minutes=30),
        "spans_expired": now - timedelta(days=15),
        "calls_expired": now - timedelta(days=91),
    }
    made = [f"opsreport-{letter}-{secrets.token_hex(4)}" for letter in "ab"]
    sessions: dict[str, UUID] = {}
    try:
        for business in made:
            async with business_transaction(owner, business) as connection:
                sessions[business] = await seed(connection, business, times)
        yield Seeded(
            a=made[0],
            b=made[1],
            sessions=sessions,
            window=window,
            wide=ReportWindow(since=now - timedelta(days=100), until=now),
        )
    finally:
        for business in made:
            async with business_transaction(owner, business) as connection:
                for statement in UPROOT:
                    await connection.execute(statement, {"b": business})


# ── Reading the reads ────────────────────────────────────────────────────────────────────────


def businesses(rows: ReportRows) -> dict[str, set[str]]:
    """Each field's business ids."""
    return {field: {row.business_id for row in getattr(rows, field)} for field in FIELDS.values()}


def markers(rows: ReportRows) -> dict[str, Sequence[object]]:
    """What identifies each row the seed made, sorted with repeats kept (a row read twice shows
    twice)."""
    return {
        "spans": sorted((row.trace_id, row.name) for row in rows.spans),
        "llm_calls": sorted(str(row.operation) for row in rows.llm_calls),
        "embedding_calls": sorted(row.operation for row in rows.embedding_calls),
        "turns": sorted(row.trace_id for row in rows.turns),
        "confirm_audits": sorted((row.trace_id, row.outcome) for row in rows.confirm_audits),
        "confirmed_traces": sorted(row.trace_id for row in rows.confirmed_traces),
        "drops": sorted(drop_name(row.count) for row in rows.drops),
    }


WINDOW_MARKERS: Final[Mapping[str, Sequence[object]]] = {
    "spans": sorted(
        [(T_IN, "http.request"), (T_IN, "turn"), (T_IN2, "http.request"), (T_SINCE, "http.request")]
    ),
    "llm_calls": sorted([*READ_ARMS, "arm-untraced", EDGE_SINCE, TWIN, TWIN]),
    "embedding_calls": sorted(READ_ARMS),
    "turns": sorted(ARMS[arm] for arm in READ_ARMS),
    "confirm_audits": [(T_IN, "in_window")],
    "confirmed_traces": [T_IN],
    "drops": sorted(READ_DROPS),
}
"""Exactly what the window `[now - 3 h, now - 1 h)` holds, in each business."""
EXPIRED_MARKERS: Final[Mapping[str, object]] = {
    "spans": (T_EXPIRED, "http.request"),
    "llm_calls": EXPIRED,
    "embedding_calls": EXPIRED,
    "turns": T_EXPIRED,
    "drops": "expired",
}
"""One expired row per expiring table the reader reads (`tool_audit` and `pending_actions` have
no retention)."""


async def read_as_owner(owner: AsyncEngine, business: str, window: ReportWindow) -> ReportRows:
    """The reader's own `read_rows_in_transaction`, on the owner's connection inside `business`'s
    snapshot: no RLS, so only each statement's own clause keeps the other business out."""
    async with business_transaction(owner, business, snapshot=True) as connection:
        superuser = await connection.scalar(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        )
        assert superuser, "needs an owner that skips RLS"
        return await read_rows_in_transaction(
            connection,
            business,
            window,
            include_cost=True,
            row_cap=DEFAULT_ROW_CAP,
            statement_timeout_ms=DEFAULT_STATEMENT_TIMEOUT_MS,
        )


async def read_as_app(app: AsyncEngine, seeded: Seeded) -> dict[str, Sequence[object]]:
    """Business a's window, read as the app role, as markers."""
    return markers(
        await read_report_rows(Database(app), seeded.a, seeded.window, include_cost=True)
    )


# ── (a) one business, as the app role ────────────────────────────────────────────────────────


@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_a_report_holds_only_its_own_businesss_rows_when_both_have_rows_in_the_window(
    app: AsyncEngine, seeded: Seeded, me: int
) -> None:
    mine, other = (seeded.a, seeded.b)[me], (seeded.a, seeded.b)[1 - me]

    rows = await read_report_rows(Database(app), mine, seeded.window, include_cost=True)
    # Built as the CLI builds it (zara F3): H1's costs and H2's interval passed in, so the cost
    # section renders from the driver's own Decimals and labels (H1's stub shows "pending").
    report = build_report(
        rows,
        business_id=mine,
        window=seeded.window,
        context=ReportContext(),
        interval=session_latency_interval,
        costs=conversation_costs,
    )
    shown = render_json(report) + render_markdown(report)

    # Every table has rows (the positive control), all of them this business's...
    assert businesses(rows) == {field: {mine} for field in FIELDS.values()}
    # ...exactly the window's, the other business's rows on the same trace ids left out...
    assert markers(rows) == WINDOW_MARKERS
    # ...and the report built from the real driver's rows, its cost section included, names its
    # own business only: never the other one, a trace, span or session id, or a customer (Z12).
    assert report.cost is not None
    assert mine in shown
    ids = [other, *ROOT_SPAN, *OTHER_ROOTS, *ROOT_SPAN.values(), *OTHER_ROOTS.values()]
    ids += [CHILD_SPAN, *map(str, seeded.sessions.values()), CUSTOMER_REF]
    assert [found for found in ids if found in shown] == []


async def test_without_cost_neither_cost_table_is_read(app: AsyncEngine, seeded: Seeded) -> None:
    rows = await read_report_rows(Database(app), seeded.a, seeded.window, include_cost=False)

    assert (rows.llm_calls, rows.embedding_calls) == ((), ())
    assert markers(rows)["turns"] == WINDOW_MARKERS["turns"]  # the rest is still read


# ── diego 1: each cost and turn row read once, by one arm or both ────────────────────────────


@pytest.mark.parametrize("field", ["llm_calls", "embedding_calls", "turns"])
async def test_a_row_of_either_arm_or_both_is_read_exactly_once(
    app: AsyncEngine, seeded: Seeded, field: str
) -> None:
    read = Counter((await read_as_app(app, seeded))[field])

    by_arm = {arm: read[ARMS[arm] if field == "turns" else arm] for arm in ARMS}
    assert by_arm == {"arm-time": 1, "arm-trace": 1, "arm-both": 1, "arm-none": 0}


# ── The window's edges (diego 1 of the merge-gate round; mutation pass M10, M12, M13, M16, M27) ─


async def test_the_window_is_half_open_and_equal_rows_are_each_read(
    app: AsyncEngine, seeded: Seeded
) -> None:
    rows = await read_report_rows(Database(app), seeded.a, seeded.window, include_cost=True)
    found, traces = markers(rows), {span.trace_id for span in rows.spans}

    # A root at exactly `since` makes a window trace; one at exactly `until` does not.
    assert (T_SINCE in traces, T_UNTIL in traces) == (True, False)
    # An untraced call row at exactly `since` is read, one at exactly `until` is not.
    assert (EDGE_SINCE in found["llm_calls"], EDGE_UNTIL in found["llm_calls"]) == (True, False)
    # Two equal rows are two rows (`UNION ALL`, never `UNION`).
    assert Counter(found["llm_calls"])[TWIN] == 2


async def test_a_drop_is_read_when_it_overlaps_the_window(app: AsyncEngine, seeded: Seeded) -> None:
    found = (await read_as_app(app, seeded))["drops"]

    assert {name: name in found for name in DROP_ROWS} == {
        name: name in READ_DROPS for name in DROP_ROWS
    }


# ── The bounds: the row cap and the transaction (diego 2; mutation pass M18-M22) ─────────────


async def test_one_row_past_the_cap_refuses_the_read_and_exactly_the_cap_does_not(
    app: AsyncEngine, seeded: Seeded
) -> None:
    # `llm_calls` holds the most window rows, so a cap one below its count is passed there first,
    # and only there: every table read before it (spans) is within that cap. Its two arms together
    # pass the cap, so the LIMIT must count the whole union.
    cap = len(WINDOW_MARKERS["llm_calls"])
    assert all(len(rows) < cap for field, rows in WINDOW_MARKERS.items() if field != "llm_calls")

    with pytest.raises(RowCapExceeded, match=f"^llm_calls: more than {cap - 1} rows"):
        await read_report_rows(
            Database(app), seeded.a, seeded.window, include_cost=True, row_cap=cap - 1
        )
    at_cap = await read_report_rows(
        Database(app), seeded.a, seeded.window, include_cost=True, row_cap=cap
    )

    assert markers(at_cap) == WINDOW_MARKERS  # exactly at the cap: read, nothing cut


SETTINGS: Final = text(
    "SELECT pg_backend_pid(), current_setting('transaction_isolation'),"
    " current_setting('transaction_read_only'), current_setting('statement_timeout')"
)


async def test_the_read_is_one_read_only_snapshot_whose_timeout_ends_with_it(
    seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One pooled connection reused by every checkout, reset by SQLAlchemy's rollback only: a
    # session-level timeout (`set_config(..., false)`) would still be set on the next checkout.
    engine = create_async_engine(app_url(), pool_size=1, max_overflow=0)
    seen: list[tuple[object, ...]] = []
    real = reader.read_rows_in_transaction

    async def observed(
        connection: AsyncConnection,
        business_id: str,
        window: ReportWindow,
        *,
        include_cost: bool,
        row_cap: int,
        statement_timeout_ms: int,
    ) -> ReportRows:
        rows = await real(
            connection,
            business_id,
            window,
            include_cost=include_cost,
            row_cap=row_cap,
            statement_timeout_ms=statement_timeout_ms,
        )
        seen.append(tuple((await connection.execute(SETTINGS)).one()))
        return rows

    try:
        async with engine.connect() as connection:
            before = tuple((await connection.execute(SETTINGS)).one())
        monkeypatch.setattr(reader, "read_rows_in_transaction", observed)
        await read_report_rows(Database(engine), seeded.a, seeded.window, include_cost=False)
        async with engine.connect() as connection:
            after = tuple((await connection.execute(SETTINGS)).one())
    finally:
        await engine.dispose()

    (inside,) = seen
    assert before[0] == inside[0] == after[0], "not the same pooled connection"
    assert inside[1:] == ("repeatable read", "on", f"{DEFAULT_STATEMENT_TIMEOUT_MS // 1000}s")
    assert after[3] == before[3]  # the role's own timeout again (D19 (b): none for the app role)
    assert before[3] != inside[3]  # the check can fail: the reader's timeout is not the default


# ── (b) expired rows hidden ──────────────────────────────────────────────────────────────────


async def test_an_expired_row_is_hidden_from_the_report_and_the_owner_still_sees_it(
    app: AsyncEngine, owner: AsyncEngine, seeded: Seeded
) -> None:
    as_app = markers(
        await read_report_rows(Database(app), seeded.a, seeded.wide, include_cost=True)
    )
    as_owner = markers(await read_as_owner(owner, seeded.a, seeded.wide))

    # The positive control: the wide window and each statement find every expired row...
    assert {field: marker in as_owner[field] for field, marker in EXPIRED_MARKERS.items()} == (
        dict.fromkeys(EXPIRED_MARKERS, True)
    )
    # ...and the app role, under 0012's restrictive expiry policy, sees none of them...
    assert {field: marker in as_app[field] for field, marker in EXPIRED_MARKERS.items()} == (
        dict.fromkeys(EXPIRED_MARKERS, False)
    )
    # ...while it still reads the window's live rows inside the wide window.
    assert set(WINDOW_MARKERS["llm_calls"]) <= set(as_app["llm_calls"])


# ── (c) the owner is refused ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("include_cost", [True, False], ids=["with cost", "without cost"])
async def test_the_owners_connection_is_refused(
    owner: AsyncEngine, seeded: Seeded, include_cost: bool
) -> None:
    # Refused for its role (diego 3): `require_no_default_business` raises the same type for
    # another reason, which would pass a bare `raises` for the wrong one.
    with pytest.raises(UnsafeDatabaseRole, match="row-level security would not apply"):
        await read_report_rows(Database(owner), seeded.a, seeded.window, include_cost=include_cost)


# ── (d) a red proof per statement, as the owner (RLS cannot help) ────────────────────────────


@pytest.mark.parametrize(("name", "which"), RED_CASES, ids=[red_case_id(*c) for c in RED_CASES])
async def test_red_proof_a_statement_without_its_business_clause_is_caught_as_the_owner(
    owner: AsyncEngine,
    seeded: Seeded,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    which: int | None,
) -> None:
    a, b = seeded.a, seeded.b
    field = FIELDS[name]
    intact = await read_as_owner(owner, a, seeded.window)
    # The positive control: as the owner, with its clause, the statement reads a's rows, only a's.
    assert businesses(intact)[field] == {a}
    collect_traffic(intact, a)  # and the report's own check accepts them

    broken = without_clause(statement_text(name), which)
    assert broken != statement_text(name)
    # `read_rows_in_transaction` reads each statement by name at call time.
    monkeypatch.setattr(reader, name, text(broken))
    leaked = await read_as_owner(owner, a, seeded.window)

    # Without the clause, b's rows on the shared trace ids (or in the window) come back...
    assert b in businesses(leaked)[field]
    # ...and the report's second fence refuses them, naming the table.
    with pytest.raises(ReportInputError, match=f"^{TABLES[field]}: "):
        collect_traffic(leaked, a)
