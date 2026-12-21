"""Ledger N5 against Postgres: the queue's fair order by network, as the app role under RLS
(`RUN_INTEGRATION=1`, migrations at head), each test in one owner transaction that is rolled back.

- **The SQL is the Python rule** (`staff.handoffs.group_place`, `queue_order`): on the same seeds
  as `tests/staff/test_grouping.py`, every page walk under every filter gives the order, the
  `group_position` and the `group_size` the rule gives, item for item.
- **I2 on Postgres:** behind 1,000 urgent items from one network a real one is 2nd; behind 49
  networks it is 50th (page 1), behind 50 it is 51st (page 2).
- **I5 on Postgres:** one key for all, or none, gives the previous order (rank, `created_at`, id).
- **I1, I3, I4:** every filter lists every unresolved urgent and unscreened item; the counts are
  the rows', and the marks are the first `AHEAD_MAX` of them in the queue's order.
- **I6:** `group_of` lists the anchor's network's unresolved items of its rank, and another
  business's id or an expired one is `Refusal.NOT_FOUND`, the route's one 404.
- **The S1 trade-off** (zara S1, accepted by shesha 2026-12-18): one clinic network's 09:05 item
  behind 60 newer networks is 62nd, page 2; its 09:00 item is 1st with `group_size` 2.
- **S3:** `urgent_recent` counts a row raised to urgent now, though created 2 hours ago.
- **The cost's fallback** (N5's cost redesign, shesha 2026-12-19): a page read in arrival order
  (`budget=0`, or a fair read Postgres cancels at its budget) is the previous order under every
  filter, with exact counts in the same transaction; a walk that changes order between pages
  never skips an item.
"""

import asyncio
import itertools
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.read_paths import plant_keyed_urgent_handoff
from tests.canary.sessions import SESSION_UPROOT
from tests.canary.test_sessions import app_url, owner_url
from tests.conftest import integration
from tests.staff.test_grouping import SEEDS, random_rows
from tests.test_migrations import STAFF, as_app, new_business, owner_rolled_back
from vectapilot_api.db import business_transaction
from vectapilot_api.handoffs.store import HandoffStatus
from vectapilot_api.staff import handoffs
from vectapilot_api.staff.handoffs import (
    AHEAD_MAX,
    FAIR_BUDGET_DEFAULT_SECONDS,
    PAGE_DEFAULT,
    UNSCREENED_RANK,
    URGENT_RANK,
    PageRow,
    Placed,
    QueueCursor,
    QueueOrder,
    QueuePage,
    Refusal,
    group_page,
    group_place,
    queue_order,
    queue_page,
)

pytestmark = [integration, pytest.mark.anyio]

KINDS: Final = {
    0: ("urgent", "safety"),
    1: ("high", "guard_error"),  # unscreened below urgent
    2: ("high", "other"),
    3: ("normal", "other"),
}
"""A rank → a (priority, reason) that has it (`staff.handoffs.queue_rank`). A resolved one is
labelled `needed` unless its reason is a system one (`guard_error`: 0009's and 0010's CHECKs)."""
SESSIONS: Final = text(
    "INSERT INTO sessions (business_id, id, kind, token_sha256, channel, ui_language, expires_at)"
    " SELECT :b, sid, 'customer', encode(sha256(convert_to(CAST(sid AS text), 'UTF8')), 'hex'),"
    " 'web', 'en', now() + interval '1 hour' FROM unnest(CAST(:sids AS uuid[])) AS sid"
)
HANDOFFS: Final = text(
    "INSERT INTO handoffs (business_id, id, session_id, trace_id, origin, reason, priority,"
    " channel, ui_language, retention_days, created_at, client_group, status, resolved_at,"
    " resolved_by, staff_label)"
    " SELECT :b, t.id, t.sid, md5(CAST(t.id AS text)), 'turn', t.reason, t.priority, 'web', 'en',"
    " t.days, t.created_at, t.client_group,"
    " CASE WHEN t.resolved THEN 'resolved' ELSE 'open' END,"
    " CASE WHEN t.resolved THEN t.created_at + interval '1 second' END,"
    " CASE WHEN t.resolved THEN CAST(:staff AS uuid) END,"
    " CASE WHEN t.resolved AND t.reason <> 'guard_error' THEN 'needed' END"
    " FROM unnest(CAST(:ids AS uuid[]), CAST(:sids AS uuid[]), CAST(:reasons AS text[]),"
    " CAST(:priorities AS text[]), CAST(:created AS timestamptz[]), CAST(:keys AS text[]),"
    " CAST(:resolved AS boolean[]), CAST(:days AS integer[]))"
    " AS t(id, sid, reason, priority, created_at, client_group, resolved, days)"
)
FILTERS: Final = [
    (status, system) for status in (None, *HandoffStatus) for system in (None, True, False)
]


def recent() -> datetime:
    """A start an hour ago: rows are planted in the past, never past their expiry."""
    return datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)


async def plant(
    connection: AsyncConnection, business: str, rows: Sequence[Placed], *, days: int = 30
) -> None:
    """As the owner: `rows` as `business`'s hand-offs, each on a session of its own."""
    staff = await connection.scalar(STAFF, {"b": business})
    sids = [uuid4() for _ in rows]
    await connection.execute(SESSIONS, {"b": business, "sids": sids})
    await connection.execute(
        HANDOFFS,
        {
            "b": business,
            "staff": staff,
            "ids": [row.id for row in rows],
            "sids": sids,
            "reasons": [KINDS[row.rank][1] for row in rows],
            "priorities": [KINDS[row.rank][0] for row in rows],
            "created": [row.created_at for row in rows],
            "keys": [row.client_group for row in rows],
            "resolved": [row.resolved for row in rows],
            "days": [days] * len(rows),
        },
    )


WALK_PAGES_MAX: Final = 2_000
"""More pages than any seed here fills at 7 items a page."""


async def walk(
    connection: AsyncConnection,
    business: str,
    *,
    status: HandoffStatus | None = None,
    system: bool | None = None,
    group_of: UUID | None = None,
    limit: int = 7,
    budget: float = FAIR_BUDGET_DEFAULT_SECONDS,
    after: QueueCursor | None = None,
) -> tuple[list[PageRow], QueuePage]:
    """Every page of one filter, in order, from `after`; and the first page (its counts and
    marks). `budget` 0: every page in arrival order. A walk whose cursors never end fails."""
    found: list[PageRow] = []
    first: QueuePage | None = None
    for _ in range(WALK_PAGES_MAX):
        if group_of is None:
            page = await queue_page(
                connection,
                business,
                status=status,
                system=system,
                after=after,
                limit=limit,
                budget=budget,
            )
        else:
            grouped = await group_page(
                connection,
                business,
                group_of,
                status=status,
                system=system,
                after=after,
                limit=limit,
                budget=budget,
            )
            assert isinstance(grouped, QueuePage)
            page = grouped
        first = first or page
        # An arrival cursor stays arrival (zara's re-review S1); otherwise the budget decides.
        arrival = budget == 0 or (after is not None and after.position == 0)
        assert page.order is (QueueOrder.ARRIVAL if arrival else QueueOrder.FAIR)
        found.extend(page.rows)
        if page.next_cursor is None:
            return found, first
        after = page.next_cursor
    raise AssertionError("the walk did not end: a cursor that does not move on")


def arrival_order(rows: Sequence[Placed]) -> list[Placed]:
    """The previous order, which an arrival page keeps: rank, then age, then id."""
    return sorted(rows, key=lambda row: (row.rank, row.created_at, row.id))


def shown(rows: Sequence[Placed], status: HandoffStatus | None, system: bool | None) -> set[UUID]:
    """The ids a filter shows (`staff.handoffs.QUEUE`): its statuses, and every unresolved urgent
    or unscreened item whatever the filters; `system=True` keeps ranks 0 and 1 only, since of
    `KINDS`' reasons only `guard_error` is a system one (and rank 1's), and `False` keeps all."""
    statuses = {"open", "claimed"} if status is None else {status.value}
    found = set()
    for row in rows:
        listed = ("resolved" if row.resolved else "open") in statuses
        always = not row.resolved and row.rank <= UNSCREENED_RANK
        if (listed or always) and (system is not True or row.rank <= UNSCREENED_RANK):
            found.add(row.id)
    return found


async def test_the_sql_is_the_python_rule_under_every_filter_on_every_seed() -> None:
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        seeded = {seed: random_rows(seed, start=recent()) for seed in SEEDS[:6]}
        by_seed: dict[int, str] = {}
        for seed, rows in seeded.items():
            by_seed[seed] = await new_business(connection) if seed else business
            await plant(connection, by_seed[seed], rows)
        await as_app(connection, business)
        results = {}
        for seed in seeded:
            await connection.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": by_seed[seed]}
            )
            for status, system in FILTERS:
                pages, first = await walk(connection, by_seed[seed], status=status, system=system)
                results[(seed, status, system)] = (pages, first)

    for (seed, status, system), (pages, first) in results.items():
        rows = seeded[seed]
        expected = [row for row in queue_order(rows) if row.id in shown(rows, status, system)]
        label = f"seed {seed}, status {status}, system {system}"
        assert [row.item.id for row in pages] == [row.id for row in expected], label
        for page_row, row in zip(pages, expected, strict=True):
            assert (page_row.position, page_row.group_size) == group_place(row, rows), label
        # I1: every unresolved urgent and unscreened item, under every filter.
        always = {row.id for row in rows if not row.resolved and row.rank <= UNSCREENED_RANK}
        assert always <= {row.item.id for row in pages}, label
        # I3: the counts are the rows'; I4: the marks are the first of them in the queue's order.
        assert first.urgent_open == sum(
            1 for row in rows if not row.resolved and row.rank == URGENT_RANK
        )
        assert first.unscreened_open == sum(
            1 for row in rows if not row.resolved and row.rank == UNSCREENED_RANK
        )
        marked = [row.id for row in queue_order(rows) if row.id in always][:AHEAD_MAX]
        assert [mark.id for mark in first.ahead] == marked, label
        urgent = [row for row in rows if not row.resolved and row.rank == URGENT_RANK]
        keys = {row.client_group for row in urgent if row.client_group is not None}
        assert first.urgent_groups == len(keys) + sum(1 for r in urgent if r.client_group is None)
        assert first.urgent_recent == 0  # planted an hour ago


@pytest.mark.parametrize("key", [None, "0123456789abcdef"], ids=["no key", "one key for all"])
async def test_one_key_for_all_or_none_gives_the_previous_order_on_postgres(
    key: str | None,
) -> None:
    rows = [
        Placed(row.id, row.rank, row.created_at, row.resolved, key)
        for row in random_rows(7, start=recent())
    ]
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, rows)
        await as_app(connection, business)
        pages, _ = await walk(connection, business, status=HandoffStatus.RESOLVED)
        working, _ = await walk(connection, business)

    previous = sorted(rows, key=lambda row: (row.rank, row.created_at, row.id))
    resolved_view = shown(rows, HandoffStatus.RESOLVED, None)
    assert [row.item.id for row in pages] == [r.id for r in previous if r.id in resolved_view]
    assert [row.item.id for row in working] == [r.id for r in previous if not r.resolved]


def flood(networks: int, per_network: int, start: datetime) -> list[Placed]:
    moments = itertools.count()
    return [
        Placed(uuid4(), URGENT_RANK, start + timedelta(milliseconds=next(moments)), False, key)
        for key in (f"{n:016x}" for n in range(networks))
        for _ in range(per_network)
    ]


@pytest.mark.parametrize(
    ("networks", "per_network", "place", "page"),
    [(1, 1_000, 2, 1), (49, 3, 50, 1), (50, 3, 51, 2)],
    ids=["1,000 from one network", "49 networks", "50 networks"],
)
async def test_i2_a_real_item_from_another_network_on_postgres(
    networks: int, per_network: int, place: int, page: int
) -> None:
    start = recent()
    rows = flood(networks, per_network, start)
    real = Placed(uuid4(), URGENT_RANK, start + timedelta(minutes=30), False, "f" * 16)
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, [*rows, real])
        await as_app(connection, business)
        first, page_1 = await walk(connection, business, limit=PAGE_DEFAULT)

    ids = [row.item.id for row in first]
    assert ids.index(real.id) + 1 == place
    assert (ids.index(real.id) < PAGE_DEFAULT) is (page == 1)
    # I4: the marks are the first AHEAD_MAX of the same order, so the real item is marked while
    # fewer than AHEAD_MAX groups are ahead, though more than AHEAD_MAX older items are (each
    # case here holds 147 or more). In arrival order it would not be (the mutation pass's M2).
    assert len(rows) > AHEAD_MAX
    assert [mark.id for mark in page_1.ahead] == ids[:AHEAD_MAX]
    assert [mark.id for mark in page_1.ahead].index(real.id) + 1 == place


async def test_a_group_is_its_networks_unresolved_items_of_one_rank_and_one_business() -> None:
    start = recent()
    key = "a" * 16
    members = [
        Placed(uuid4(), URGENT_RANK, start + timedelta(seconds=n), False, key) for n in range(3)
    ]
    other_rank = Placed(uuid4(), 3, start, False, key)
    resolved = Placed(uuid4(), URGENT_RANK, start + timedelta(seconds=9), True, key)
    stranger = Placed(uuid4(), URGENT_RANK, start, False, "b" * 16)
    alone = Placed(uuid4(), URGENT_RANK, start, False, None)
    alone_too = Placed(uuid4(), URGENT_RANK, start + timedelta(seconds=1), False, None)
    async with owner_rolled_back() as connection:
        business, other = await new_business(connection), await new_business(connection)
        await plant(
            connection, business, [*members, other_rank, resolved, stranger, alone, alone_too]
        )
        expired = Placed(uuid4(), URGENT_RANK, start - timedelta(days=3), False, key)
        await plant(connection, business, [expired], days=1)
        foreign = Placed(uuid4(), URGENT_RANK, start, False, key)
        await plant(connection, other, [foreign])
        await as_app(connection, business)
        grouped, first = await walk(connection, business, group_of=members[1].id)
        by_resolved, _ = await walk(
            connection, business, group_of=resolved.id, status=HandoffStatus.RESOLVED
        )
        # The resolved filter still lists urgent unresolved items (the urgent bypass), so an
        # unresolved anchor's group shows there too; its resolved mate of the same key and rank
        # is not a member of it.
        under_resolved, _ = await walk(
            connection, business, group_of=members[1].id, status=HandoffStatus.RESOLVED
        )
        single, _ = await walk(connection, business, group_of=alone.id)
        refusals = [
            await group_page(connection, business, anchor)
            for anchor in (foreign.id, expired.id, uuid4())
        ]

    assert [row.item.id for row in grouped] == [row.id for row in members]
    assert [(row.position, row.group_size) for row in grouped] == [(1, 3), (2, 3), (3, 3)]
    assert first.urgent_open == 6  # the counts are the queue's, whatever the group
    # A resolved anchor is a group of itself; a key-less one too.
    assert [row.item.id for row in under_resolved] == [row.id for row in members]
    assert [row.item.id for row in by_resolved] == [resolved.id]
    assert [row.item.id for row in single] == [alone.id]  # never `alone_too`: NULL is no key
    assert refusals == [Refusal.NOT_FOUND] * 3  # another business's, expired, unknown


async def test_the_accepted_trade_off_on_postgres_a_networks_second_item_is_62nd() -> None:
    start = recent()
    clinic = "c" * 16
    first = Placed(uuid4(), URGENT_RANK, start, False, clinic)  # 09:00
    second = Placed(uuid4(), URGENT_RANK, start + timedelta(minutes=5), False, clinic)  # 09:05
    others = [
        Placed(uuid4(), URGENT_RANK, start + timedelta(minutes=10, seconds=n), False, f"{n:016x}")
        for n in range(60)
    ]
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, [first, second, *others])
        await as_app(connection, business)
        pages, _ = await walk(connection, business, limit=PAGE_DEFAULT)

    ids = [row.item.id for row in pages]
    assert ids.index(second.id) + 1 == 62  # 2nd in the previous order (stated, not hidden)
    assert ids.index(second.id) >= PAGE_DEFAULT  # page 2
    assert (ids.index(first.id), pages[0].position, pages[0].group_size) == (0, 1, 2)


RAISE_NOW: Final = text("UPDATE handoffs SET raised_at = now() WHERE business_id = :b AND id = :id")


async def test_urgent_recent_counts_a_row_raised_to_urgent_now_though_created_hours_ago() -> None:
    # zara S3: S17's raise keeps `created_at` (and the first key), so a flood of raises on rows
    # prepared hours before must still show as recent.
    now = datetime.now(UTC).replace(microsecond=0)
    raised = Placed(uuid4(), URGENT_RANK, now - timedelta(hours=2), False, "a" * 16)
    old = Placed(uuid4(), URGENT_RANK, now - timedelta(hours=2), False, "b" * 16)
    new = Placed(uuid4(), URGENT_RANK, now - timedelta(minutes=1), False, "c" * 16)
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, [raised, old, new])
        await connection.execute(RAISE_NOW, {"b": business, "id": raised.id})
        await as_app(connection, business)
        page = await queue_page(connection, business)

    assert (page.urgent_open, page.urgent_groups) == (3, 3)
    assert page.urgent_recent == 2  # the raised one and the new one; never the old one
    # The order is unchanged by a raise's time: still by `created_at` within the rank.
    assert [row.item.id for row in page.rows] == [
        r.id for r in sorted([raised, old, new], key=lambda r: (r.created_at, r.id))
    ]


async def test_the_plant_reaches_the_app_role_only_through_rls() -> None:
    # Positive control for the fixtures above: as the app role, set to a business, a bare read
    # sees that business's unexpired hand-offs only.
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        start = recent()
        await plant(connection, a, [Placed(uuid4(), 0, start, False, secrets.token_hex(8))])
        await plant(connection, b, [Placed(uuid4(), 0, start, False, None)])
        await as_app(connection, a)
        seen = set(await connection.scalars(text("SELECT business_id FROM handoffs")))

    assert seen == {a}


async def test_the_arrival_order_is_the_previous_order_under_every_filter_on_every_seed() -> None:
    # N5's cost redesign: the fallback page is today's order before N5, with no group fields, and
    # the same counts and (in arrival order) the same marked rows.
    async with owner_rolled_back() as connection:
        seeded = {seed: random_rows(seed, start=recent()) for seed in SEEDS[:4]}
        by_seed = {seed: await new_business(connection) for seed in seeded}
        for seed, rows in seeded.items():
            await plant(connection, by_seed[seed], rows)
        await as_app(connection, by_seed[SEEDS[0]])
        results = {}
        for seed in seeded:
            await connection.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": by_seed[seed]}
            )
            for status, system in FILTERS:
                arrival = await walk(
                    connection, by_seed[seed], status=status, system=system, budget=0
                )
                walked = await walk(connection, by_seed[seed], status=status, system=system)
                results[(seed, status, system)] = (arrival, walked)

    for (seed, status, system), ((pages, first), (_, fair)) in results.items():
        rows = seeded[seed]
        label = f"seed {seed}, status {status}, system {system}"
        expected = [row.id for row in arrival_order(rows) if row.id in shown(rows, status, system)]
        assert [row.item.id for row in pages] == expected, label
        assert all((row.position, row.group_size) == (None, None) for row in pages), label
        counts = (
            first.urgent_open,
            first.unscreened_open,
            first.urgent_groups,
            first.urgent_recent,
        )
        assert counts == (
            fair.urgent_open,
            fair.unscreened_open,
            fair.urgent_groups,
            fair.urgent_recent,
        ), label
        always = {row.id for row in rows if not row.resolved and row.rank <= UNSCREENED_RANK}
        marked = [row.id for row in arrival_order(rows) if row.id in always][:AHEAD_MAX]
        assert [mark.id for mark in first.ahead] == marked, label


@pytest.mark.parametrize("first_order", ["fair", "arrival"])
@pytest.mark.parametrize("pages_before", [1, 2, 3])
async def test_a_walk_that_changes_order_between_pages_skips_no_item(
    first_order: str, pages_before: int
) -> None:
    # A fair cursor (position 1 or more) read in arrival order starts again at its rank: items may
    # repeat, none is skipped. An arrival cursor (position 0) stays arrival (zara's re-review S1)
    # whatever the budget: `walk` checks each page's order.
    rows = [*flood(3, 4, recent()), *random_rows(11, start=recent())]
    budgets = {"fair": FAIR_BUDGET_DEFAULT_SECONDS, "arrival": 0.0}
    then = budgets["arrival" if first_order == "fair" else "fair"]
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, rows)
        await as_app(connection, business)
        shown_first: list[PageRow] = []
        after = None
        for _ in range(pages_before):
            page = await queue_page(
                connection, business, after=after, limit=3, budget=budgets[first_order]
            )
            shown_first.extend(page.rows)
            after = page.next_cursor
            assert after is not None
        rest, _ = await walk(connection, business, limit=3, budget=then, after=after)

    seen = {row.item.id for row in [*shown_first, *rest]}
    assert seen == {row.id for row in rows if not row.resolved}  # none skipped


async def test_a_fair_read_postgres_cancels_at_its_budget_falls_back_in_the_same_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The budget is Postgres's own statement_timeout, set in a savepoint: the cancel rolls back
    # only the savepoint, the arrival page and the counts are read in the same transaction, and
    # the transaction's own timeout is back afterwards.
    rows = random_rows(5, start=recent())
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, rows)
        await as_app(connection, business)
        fair = await queue_page(connection, business)
        before = await connection.scalar(text("SELECT current_setting('statement_timeout')"))
        monkeypatch.setattr(handoffs, "QUEUE", text("SELECT pg_sleep(5)"))
        page = await queue_page(connection, business, budget=0.2)
        after = await connection.scalar(text("SELECT current_setting('statement_timeout')"))
        jit = await connection.scalar(text("SELECT current_setting('jit')"))

    assert fair.order is QueueOrder.FAIR and page.order is QueueOrder.ARRIVAL
    expected = [row.id for row in arrival_order(rows) if row.id in shown(rows, None, None)]
    assert [row.item.id for row in page.rows] == expected[:PAGE_DEFAULT]
    assert (page.urgent_open, page.unscreened_open, page.urgent_groups) == (
        fair.urgent_open,
        fair.unscreened_open,
        fair.urgent_groups,
    )
    assert after == before
    assert jit == "off"  # NO_JIT: for the transaction, outside the savepoint


async def test_a_walk_whose_budget_alternates_ends_and_lists_every_row() -> None:
    # zara's re-review S1: pages alternating fair and arrival restarted rank 0 on every page (her
    # simulation: 50 of 120 items, then nothing new). An arrival walk stays arrival, so the walk
    # changes order once, ends, and lists every unresolved row within ceil(n / limit) + 1 pages.
    rows = [*flood(1, 40, recent()), *random_rows(3, start=recent())]
    limit = 7
    expected = shown(rows, None, None)
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, rows)
        await as_app(connection, business)
        seen: set[UUID] = set()
        orders: list[QueueOrder] = []
        after = None
        for number in itertools.count():
            assert number <= -(-len(expected) // limit), "the walk did not end in time"
            budget = FAIR_BUDGET_DEFAULT_SECONDS if number % 2 == 0 else 0.0
            page = await queue_page(connection, business, after=after, limit=limit, budget=budget)
            orders.append(page.order)
            seen |= {row.item.id for row in page.rows}
            after = page.next_cursor
            if after is None:
                break

    assert seen == expected
    assert orders[0] is QueueOrder.FAIR and set(orders[1:]) == {QueueOrder.ARRIVAL}


async def test_the_fair_read_never_loosens_the_timeout_already_in_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara's re-review N2: a budget above the role's (here the transaction's) statement_timeout
    # is cut to it, so a 5 s budget still falls back at 0.3 s, and the outer timeout is back.
    rows = random_rows(5, start=recent())
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await plant(connection, business, rows)
        await as_app(connection, business)
        await connection.execute(text("SET LOCAL statement_timeout = '300ms'"))
        monkeypatch.setattr(handoffs, "QUEUE", text("SELECT pg_sleep(2)"))
        began = time.monotonic()
        page = await queue_page(connection, business, budget=5.0)
        elapsed = time.monotonic() - began
        after = await connection.scalar(text("SELECT current_setting('statement_timeout')"))

    assert page.order is QueueOrder.ARRIVAL
    assert elapsed < 1.5, elapsed  # cut at 0.3 s, not run to its 2 s
    assert after == "300ms"


async def test_the_fallback_reads_the_same_snapshot_as_the_app_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # zara's re-review N4: in the route's own transaction (`business_transaction(snapshot=True)`,
    # the app role), an urgent hand-off committed by another connection while the fair read runs
    # is in none of the arrival page, its marks and the three counts, which all read the snapshot
    # taken before it.
    owner = create_async_engine(owner_url(), poolclass=NullPool)
    app = create_async_engine(app_url(), poolclass=NullPool)
    business = f"mig-{secrets.token_hex(4)}"
    try:
        async with business_transaction(owner, business) as connection:
            await connection.execute(
                text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business}
            )
        planted = [await plant_keyed_urgent_handoff(app, business) for _ in range(2)]
        monkeypatch.setattr(handoffs, "QUEUE", text("SELECT pg_sleep(5)"))

        async def read() -> QueuePage:
            async with business_transaction(app, business, snapshot=True) as connection:
                return await queue_page(connection, business, budget=3.0)

        reading = asyncio.create_task(read())
        await until_sleeping(owner)
        late = await plant_keyed_urgent_handoff(app, business)  # committed, after the snapshot
        page = await reading
    finally:
        async with business_transaction(owner, business) as connection:
            for statement in (
                *SESSION_UPROOT,
                text("DELETE FROM businesses WHERE business_id = :b"),
            ):
                await connection.execute(statement, {"b": business})
        await owner.dispose()
        await app.dispose()

    assert page.order is QueueOrder.ARRIVAL
    assert [row.item.id for row in page.rows] == planted
    assert [mark.id for mark in page.ahead] == planted
    assert late not in {row.item.id for row in page.rows}
    assert (page.urgent_open, page.unscreened_open, page.urgent_groups) == (2, 0, 1)


async def until_sleeping(owner: AsyncEngine) -> None:
    """Until a backend runs the stand-in fair read (so the reader's snapshot is taken); a fresh
    transaction per look, since one transaction sees one snapshot of `pg_stat_activity`."""
    for _ in range(200):
        async with owner.connect() as connection:
            found = await connection.scalar(
                text("SELECT count(*) FROM pg_stat_activity WHERE query = 'SELECT pg_sleep(5)'")
            )
        if found:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the fair read never started")
