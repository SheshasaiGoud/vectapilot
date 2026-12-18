"""The queue's fair order by network in Python (ledger N5; Q-N5-2 (a)):
`staff.handoffs.group_place`, `queue_order` and `group_count`, without a database. The same rule
in SQL is evaluated against Postgres, item for item on the same seeds, by
`tests/canary/test_queue_grouping.py`.

- **I2:** a real urgent item r whose key no older unresolved urgent item shares is placed at 1 +
  the distinct keys among the older unresolved urgent items (a key-less item counted per item):
  2nd behind a 1,000-item flood from one network, 50th (page 1) behind 49 networks, 51st (page 2)
  behind 50; under the flood's own key, it is placed as the flood's items are.
- **The S1 trade-off** (zara S1, accepted by shesha 2026-12-18): a network's second item sorts
  behind every newer network's first. Two items from one clinic Wi-Fi at 09:00 and 09:05, then
  60 other networks from 09:10: the 09:05 item is 2nd in the previous order and 62nd (page 2)
  in this one; the 09:00 item stays 1st with `group_size` 2, which the dashboard's "1 more from
  the same network" and Show all reach it by.
- **I5:** one key for all, or none, gives the previous order (rank, `created_at`, id) item for
  item, resolved rows included.
- **I1:** every row is kept (the order is a permutation), and each network's oldest item of a
  rank comes before any network's second.
"""

import random
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

import pytest

from vectapilot_api.staff.handoffs import (
    PAGE_DEFAULT,
    RANK_MAX,
    URGENT_RANK,
    Placed,
    group_count,
    group_place,
    queue_order,
)

T0: Final = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
SEEDS: Final = range(20)


def urgent(n: int, key: str | None, *, resolved: bool = False, rank: int = URGENT_RANK) -> Placed:
    """The n-th item (its age and its id both grow with n)."""
    return Placed(UUID(int=n + 1), rank, T0 + timedelta(seconds=n), resolved, key)


def place(rows: list[Placed], row: Placed) -> int:
    """`row`'s 1-based place in the queue's order."""
    return queue_order(rows).index(row) + 1


def distinct_ahead(rows: list[Placed], row: Placed) -> int:
    """I2's count: distinct keys among the older unresolved items of `row`'s rank, a key-less
    item counted on its own."""
    older = [
        other
        for other in rows
        if not other.resolved
        and other.rank == row.rank
        and (other.created_at, other.id) < (row.created_at, row.id)
    ]
    return group_count(older)


def random_rows(seed: int, *, keys: int = 6, count: int = 60, start: datetime = T0) -> list[Placed]:
    """A seeded mix of ranks, ages (ties included), ids, statuses and keys (None among them),
    from `start` (Postgres's side passes a recent one: a row must not expire before CI runs)."""
    generator = random.Random(seed)  # noqa: S311 (a seeded test fixture, not a secret)
    choices: list[str | None] = [f"{n:016x}" for n in range(keys)] + [None]
    rows = []
    for _ in range(count):
        moment = start + timedelta(seconds=generator.randrange(count // 2))  # ties on purpose
        rows.append(
            Placed(
                UUID(int=generator.getrandbits(128)),
                generator.randrange(RANK_MAX + 1),
                moment,
                generator.random() < 0.25,
                generator.choice(choices),
            )
        )
    return rows


# ── I2 ───────────────────────────────────────────────────────────────────────────────────────


def test_behind_a_1000_item_flood_from_one_network_a_real_item_is_second() -> None:
    flood = [urgent(n, "a" * 16) for n in range(1_000)]
    real = urgent(1_000, "b" * 16)

    assert place([*flood, real], real) == 2
    assert group_place(real, [*flood, real]) == (1, 1)
    assert group_place(flood[-1], [*flood, real]) == (1_000, 1_000)


@pytest.mark.parametrize(("networks", "expected"), [(49, 50), (50, 51)])
def test_a_real_item_is_on_page_1_behind_49_networks_and_on_page_2_behind_50(
    networks: int, expected: int
) -> None:
    # Each network holds three older urgent items: only its oldest is ahead of the real one.
    flood = [urgent(n * 3 + i, f"{n:016x}") for n in range(networks) for i in range(3)]
    real = urgent(len(flood), "f" * 16)

    found = place([*flood, real], real)

    assert found == expected == 1 + distinct_ahead([*flood, real], real)
    assert (found <= PAGE_DEFAULT) is (networks < PAGE_DEFAULT)  # page 1 exactly while < 50


def test_a_real_item_under_the_floods_own_key_is_placed_as_the_floods_items_are() -> None:
    # Stated, not hidden (I2's last sentence): it shares the network, so it is its 1,001st.
    flood = [urgent(n, "a" * 16) for n in range(1_000)]
    others = [urgent(1_000 + n, f"{n + 1:016x}") for n in range(3)]
    real = urgent(2_000, "a" * 16)
    rows = [*flood, *others, real]

    assert group_place(real, rows) == (1_001, 1_001)
    assert place(rows, real) == len(rows)  # after every other network's (fewer) items


def previous_place(rows: list[Placed], row: Placed) -> int:
    """`row`'s 1-based place in the order before N5 (rank, `created_at`, id)."""
    live = [other for other in rows if not other.resolved]
    return sorted(live, key=lambda other: (other.rank, other.created_at, other.id)).index(row) + 1


def test_the_accepted_trade_off_a_networks_second_item_sorts_behind_newer_networks_first() -> None:
    # zara S1, accepted by shesha 2026-12-18 and stated (module docstring of staff.handoffs).
    clinic = "c" * 16
    first = Placed(UUID(int=1), URGENT_RANK, T0, False, clinic)  # 09:00
    second = Placed(UUID(int=2), URGENT_RANK, T0 + timedelta(minutes=5), False, clinic)  # 09:05
    others = [
        Placed(
            UUID(int=100 + n),
            URGENT_RANK,
            T0 + timedelta(minutes=10, seconds=n),
            False,
            f"{n:016x}",
        )
        for n in range(60)
    ]
    rows = [first, second, *others]

    assert (previous_place(rows, second), place(rows, second)) == (2, 62)
    assert place(rows, second) > PAGE_DEFAULT  # page 2: no longer on page 1
    # What reaches it: its network's first item, 1st on page 1, says its group holds 2.
    assert (place(rows, first), group_place(first, rows)) == (1, (1, 2))
    assert group_place(second, rows) == (2, 2)


def test_a_key_less_item_counts_once_per_item_and_is_a_group_of_one() -> None:
    rows = [urgent(0, None), urgent(1, None), urgent(2, "a" * 16), urgent(3, "a" * 16)]
    real = urgent(4, "b" * 16)

    assert place([*rows, real], real) == 4  # two key-less items and one network ahead
    assert [group_place(row, rows)[0] for row in rows] == [1, 1, 1, 2]
    assert group_count(rows) == 3


@pytest.mark.parametrize("seed", SEEDS)
def test_i2_holds_for_every_new_network_item_on_random_queues(seed: int) -> None:
    rows = random_rows(seed)
    checked = 0
    for row in rows:
        if row.resolved or row.rank != URGENT_RANK:
            continue
        older_same = [
            other
            for other in rows
            if not other.resolved
            and other.rank == URGENT_RANK
            and other.client_group is not None
            and other.client_group == row.client_group
            and (other.created_at, other.id) < (row.created_at, row.id)
        ]
        if older_same:
            continue
        # In the working queue (no resolved rows shown): 1 + the distinct networks ahead.
        working = [other for other in rows if not other.resolved]
        assert place(working, row) == 1 + distinct_ahead(rows, row), row
        checked += 1
    assert checked > 0  # positive control: the seed held such items


# ── I5 and I1 ────────────────────────────────────────────────────────────────────────────────


def previous_order(rows: list[Placed]) -> list[Placed]:
    """The order before N5 (`v2`): rank, `created_at`, id."""
    return sorted(rows, key=lambda row: (row.rank, row.created_at, row.id))


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("key", [None, "0123456789abcdef"], ids=["no key", "one key for all"])
def test_one_key_for_all_or_none_gives_the_previous_order_item_for_item(
    seed: int, key: str | None
) -> None:
    rows = [
        Placed(row.id, row.rank, row.created_at, row.resolved, key) for row in random_rows(seed)
    ]

    assert queue_order(rows) == previous_order(rows)  # resolved rows included
    working = [row for row in rows if not row.resolved]
    assert queue_order(working) == previous_order(working)


@pytest.mark.parametrize("seed", SEEDS)
def test_every_row_is_kept_and_each_networks_oldest_comes_before_any_second(seed: int) -> None:
    rows = random_rows(seed)
    ordered = queue_order(rows)

    assert sorted(ordered, key=lambda row: row.id) == sorted(rows, key=lambda row: row.id)
    for rank in range(RANK_MAX + 1):
        positions = [group_place(row, rows)[0] for row in ordered if row.rank == rank]
        assert positions == sorted(positions), rank  # within a rank, by position first
    for row in rows:
        position, size = group_place(row, rows)
        assert position >= 1
        assert (size is None) is row.resolved
        if size is not None:
            assert position <= size
            assert (row.client_group is None) <= (size == 1)


def test_a_resolved_item_orders_after_its_networks_older_unresolved_items_and_has_no_size() -> None:
    first, second = urgent(0, "a" * 16), urgent(1, "a" * 16)
    resolved = urgent(2, "a" * 16, resolved=True)
    rows = [first, second, resolved]

    assert group_place(resolved, rows) == (3, None)
    assert group_place(second, rows) == (2, 2)  # a resolved mate is not counted


def test_a_group_is_one_rank_s() -> None:
    # A network's normal items never push its urgent item back (I2 is about urgent items only).
    normal = [urgent(n, "a" * 16, rank=3) for n in range(5)]
    real = urgent(5, "a" * 16)

    assert group_place(real, [*normal, real]) == (1, 1)
    assert group_place(normal[-1], [*normal, real]) == (5, 5)
