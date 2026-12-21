"""The staff side of the hand-off store without a database (M8 PR 3, part 3a): the one system
classification, the unscreened set and the fixed readings, the label and reply rules (both
ways), the resolve's version check, the queue's rank (unscreened items below urgent before every
other item, shesha 2026-11-30), the urgent and unscreened counts, the keyset cursor (a retired one
refused), and each statement's
parameters and business clause, over `ScriptedConnection`. Against Postgres:
`tests/canary/test_staff_routes.py` and `tests/test_migrations.py`."""

import itertools
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import pytest
from sqlalchemy import TextClause
from sqlalchemy.exc import DBAPIError

from tests.auth.fakes import BUSINESS, STAFF_ID, ScriptedConnection, as_connection
from tests.auth.test_route_inventory import touches_pending_actions
from tests.staff.rows import (
    CREATED,
    HANDOFF_ID,
    OTHER_STAFF_ID,
    burst_row,
    cancelled_at_budget,
    detail_row,
    item_row,
    mark_row,
    page_item_row,
    state_row,
    unscreened_row,
    urgent_row,
)
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.config import Settings
from vectapilot_api.handoffs.store import HandoffStatus, Origin, invites_follow_up, rises
from vectapilot_api.intents.policy import Priority
from vectapilot_api.staff import actions as staff_actions
from vectapilot_api.staff import handoffs
from vectapilot_api.staff.handoffs import (
    ARRIVAL_MARKS,
    ARRIVAL_QUEUE,
    BUDGET,
    CLAIM,
    DETAIL,
    GROUP_ANCHOR,
    GUARD_ERROR_NOTICE,
    HANDOFF_STATE,
    LANGUAGE_NOTICE,
    NO_JIT,
    QUEUE,
    RESOLVE,
    SYSTEM_REASONS,
    UNSCREENED_OPEN,
    UNSCREENED_REASONS,
    URGENT_BURST,
    URGENT_OPEN,
    URGENT_SYSTEM_NOTICE,
    AheadMark,
    QueueCursor,
    QueueOrder,
    Refusal,
    RowState,
    StaffLabel,
    claim_handoff,
    group_page,
    handoff_detail,
    queue_page,
    queue_rank,
    resolve_handoff,
    resolve_refusal,
    takes_label,
    takes_reply,
    urgent_notice,
)
from vectapilot_api.tooleval.metrics import (
    DECISION_HANDOFF_REASONS,
    INFRASTRUCTURE_HANDOFF_REASONS,
)

pytestmark = pytest.mark.anyio

# ── One classification ───────────────────────────────────────────────────────────────────────


def test_the_system_set_is_tooleval_s_infrastructure_set() -> None:
    # The plan's pin (zara, noah): the dashboard's "system" is the metric's, exactly.
    assert {reason.value for reason in SYSTEM_REASONS} == INFRASTRUCTURE_HANDOFF_REASONS
    assert {reason.value for reason in HandoffReason} - INFRASTRUCTURE_HANDOFF_REASONS == (
        DECISION_HANDOFF_REASONS
    )


def test_the_system_sql_lists_exactly_the_system_set() -> None:
    listed = set(re.findall(r"'([a-z_]+)'", handoffs.IS_SYSTEM_SQL))
    assert listed == {reason.value for reason in SYSTEM_REASONS}
    assert set(re.findall(r"'([a-z_]+)'", handoffs.TAKES_LABEL_SQL)) == listed | {"turn"}


# ── Never hidden, never plain "system" ───────────────────────────────────────────────────────


def test_an_urgent_guard_error_reads_as_a_possible_emergency() -> None:
    assert urgent_notice(Priority.URGENT, HandoffReason.GUARD_ERROR) == GUARD_ERROR_NOTICE
    assert GUARD_ERROR_NOTICE == "Safety check could not run: treat as a possible emergency"


@pytest.mark.parametrize("reason", sorted(SYSTEM_REASONS - UNSCREENED_REASONS))
def test_any_other_urgent_system_item_reads_as_not_cleared(reason: HandoffReason) -> None:
    assert urgent_notice(Priority.URGENT, reason) == URGENT_SYSTEM_NOTICE
    assert URGENT_SYSTEM_NOTICE == "Urgent: the automatic safety step did not clear this message"


def test_the_unscreened_reasons_are_three_system_reasons() -> None:
    # zara's PR 3 review: a message the red-flag screen may never have read.
    assert {
        HandoffReason.GUARD_ERROR,
        HandoffReason.GUARDS_NOT_CONFIGURED,
        HandoffReason.NOT_COVERED_LANGUAGE,
    } == UNSCREENED_REASONS
    assert UNSCREENED_REASONS <= SYSTEM_REASONS  # they stay out of M11's precision
    listed = set(re.findall(r"'([a-z_]+)'", handoffs.UNSCREENED_SQL))
    assert listed == {reason.value for reason in UNSCREENED_REASONS}


@pytest.mark.parametrize("priority", list(Priority))
@pytest.mark.parametrize(
    ("reason", "notice"),
    [
        (HandoffReason.GUARD_ERROR, GUARD_ERROR_NOTICE),
        (HandoffReason.GUARDS_NOT_CONFIGURED, GUARD_ERROR_NOTICE),  # zara: no screen ran at all
        (HandoffReason.NOT_COVERED_LANGUAGE, LANGUAGE_NOTICE),
    ],
)
def test_an_unscreened_item_reads_as_a_possible_emergency_at_any_priority(
    priority: Priority, reason: HandoffReason, notice: str
) -> None:
    assert urgent_notice(priority, reason) == notice
    assert LANGUAGE_NOTICE == (
        "The safety check could not read this language: treat as a possible emergency"
    )


@pytest.mark.parametrize(("priority", "reason"), list(itertools.product(Priority, HandoffReason)))
def test_only_an_unscreened_or_an_urgent_system_item_carries_a_notice(
    priority: Priority, reason: HandoffReason
) -> None:
    has_notice = urgent_notice(priority, reason) is not None
    expected = reason in UNSCREENED_REASONS or (
        priority is Priority.URGENT and reason in SYSTEM_REASONS
    )
    assert has_notice == expected


def test_the_queue_statement_never_lets_a_filter_hide_an_unresolved_urgent_item() -> None:
    # Both filters carry the bypass: the status filter for an urgent or unscreened item nobody
    # closed (the unscreened one: zara's and noah's reviews of `m8/staff-unscreened`, so the list
    # agrees with `unscreened_open` under every filter), the system filter for every urgent and
    # every unscreened item. The SQL's semantics are checked against Postgres
    # (`test_staff_routes.py`, every filter combination).
    sql = QUEUE.text
    assert (
        " WHERE (status = ANY(CAST(:statuses AS text[]))"
        f" OR {handoffs.URGENT_OPEN_SQL} OR {handoffs.UNSCREENED_OPEN_SQL})"
    ) in sql
    assert (
        "(CAST(:system AS boolean) IS NULL OR priority = 'urgent'"
        f" OR {handoffs.UNSCREENED_SQL} OR {handoffs.IS_SYSTEM_SQL} = CAST(:system AS boolean))"
    ) in sql  # the system filter never hides an urgent item, nor an unscreened one (zara)
    assert handoffs.URGENT_OPEN_SQL == "(priority = 'urgent' AND status <> 'resolved')"


def test_the_urgent_count_ignores_the_cursor_and_both_filters() -> None:
    # zara's PR 3 review: paging can miss a row raised to urgent; the count beside it cannot.
    sql = URGENT_OPEN.text
    assert sql == (
        "SELECT count(*) AS urgent_open FROM handoffs WHERE business_id = :business_id"  # noqa: S608 (constants only)
        f" AND expires_at > now() AND {handoffs.URGENT_OPEN_SQL}"
    )
    for parameter in (":statuses", ":system", ":after_", ":limit"):
        assert parameter not in sql


def test_the_unscreened_count_takes_unresolved_unscreened_items_below_urgent_only() -> None:
    # shesha, 2026-11-30: "unresolved" exactly as `URGENT_OPEN` (not resolved, not expired), its
    # own business clause, and an urgent unscreened item counted in `urgent_open` alone.
    assert UNSCREENED_OPEN.text == (
        "SELECT count(*) AS unscreened_open FROM handoffs WHERE business_id = :business_id"  # noqa: S608 (constants only)
        f" AND expires_at > now() AND {handoffs.UNSCREENED_OPEN_SQL}"
    )
    assert (
        f"(priority <> 'urgent' AND status <> 'resolved' AND {handoffs.UNSCREENED_SQL})"
    ) == handoffs.UNSCREENED_OPEN_SQL
    for parameter in (":statuses", ":system", ":after_", ":limit"):
        assert parameter not in UNSCREENED_OPEN.text


def test_the_marks_are_exactly_the_counted_rows_in_the_queues_order() -> None:
    # M9 PR 6b (Z5): the rows `URGENT_OPEN` and `UNSCREENED_OPEN` count, by the same fragments,
    # in the queue's order, ignoring the cursor and both filters, bounded by `AHEAD_MAX`; ids and
    # numbers only. N5's cost redesign: read in `QUEUE` from its own grouped rows (one window for
    # the page and the marks), so their positions are the page's.
    assert f"({handoffs.URGENT_OPEN_SQL} OR {handoffs.UNSCREENED_OPEN_SQL})" == handoffs._MARKED
    marked = (
        " marked AS MATERIALIZED (SELECT business_id, id, queue_rank, group_position, created_at"  # noqa: S608
        f" FROM grouped WHERE {handoffs._MARKED} ORDER BY {handoffs.ORDER_SQL} LIMIT :ahead),"
    )
    assert marked in QUEUE.text
    for parameter in (":statuses", ":system", ":after_", ":group_of", ":limit"):
        assert parameter not in marked
    # A mark row reads its id, its numbers and its order's age; every other column is NULL.
    assert {"id", "priority", "reason", "handoff_count", "created_at"} == handoffs.MARK_NAMES
    assert (
        " UNION ALL SELECT 1, m.queue_rank, NULL, h.id, NULL, h.priority, h.reason, NULL, NULL,"
        " h.count AS handoff_count, NULL, NULL, h.created_at, NULL, NULL, NULL, NULL, NULL, NULL,"
        " m.group_position, NULL FROM marked m"
        " JOIN handoffs h ON h.business_id = m.business_id AND h.id = m.id"
        " ORDER BY part, queue_rank, group_position, created_at, id"
    ) in QUEUE.text
    assert handoffs.AHEAD_MAX == handoffs.PAGE_MAX  # [proposal] one page's bound


def test_the_arrival_statements_are_today_s_order_with_the_same_filters() -> None:
    # N5's cost redesign: the fallback is the order before N5, read in `handoffs_queue_arrival`'s
    # order (rank, age, id), with the same filters, group filter and marked rows; a fair cursor
    # (position 1 or more) starts again at its rank.
    assert ARRIVAL_QUEUE.text == (
        f"WITH ranked AS NOT MATERIALIZED (SELECT {handoffs.ITEM_COLUMNS}, client_group,"  # noqa: S608
        f" {handoffs.RANK_SQL} AS queue_rank FROM handoffs"
        " WHERE business_id = :business_id AND expires_at > now())"
        f" SELECT {handoffs.ITEM_NAMES} FROM ranked g WHERE{handoffs._FILTERS}"
        " AND (CAST(:after_rank AS integer) IS NULL OR (queue_rank, created_at, id) >"
        " (CAST(:after_rank AS integer), CASE WHEN CAST(:after_position AS bigint) = 0"
        " THEN CAST(:after_created_at AS timestamptz) ELSE '-infinity' END,"
        " CAST(:after_id AS uuid))) ORDER BY queue_rank, created_at, id LIMIT :limit"
    )
    assert "client_group" not in handoffs.ITEM_NAMES
    assert ARRIVAL_MARKS.text == (
        "SELECT id, count AS handoff_count, priority, reason FROM handoffs"  # noqa: S608
        f" WHERE business_id = :business_id AND expires_at > now() AND {handoffs._MARKED}"
        f" ORDER BY {handoffs.RANK_SQL}, created_at, id LIMIT :limit"
    )


@pytest.mark.parametrize(
    ("priority", "reason", "rank"),
    [
        ("urgent", "safety", 0),
        ("urgent", "guard_error", 0),
        ("high", "guard_error", 1),
        ("normal", "not_covered_language", 1),
        ("high", "guards_not_configured", 1),
    ],
)
def test_a_marks_rank_is_queue_rank(priority: str, reason: str, rank: int) -> None:
    row = mark_row(priority=priority, reason=reason, handoff_count=3)
    assert handoffs.ahead_mark(row) == AheadMark(HANDOFF_ID, 3, rank)


@pytest.mark.parametrize(("priority", "reason"), [("high", "safety"), ("normal", "routed")])
def test_a_mark_of_rank_2_or_3_is_a_bug(priority: str, reason: str) -> None:
    # The WHERE never returns one; a statement that drifted must not pass a high item as "ahead".
    with pytest.raises(ValueError):
        handoffs.ahead_mark(mark_row(priority=priority, reason=reason))


@pytest.mark.parametrize(
    ("priority", "reason", "status"),
    list(itertools.product(Priority, HandoffReason, HandoffStatus)),
)
def test_every_row_is_counted_by_at_most_one_count(
    priority: Priority, reason: HandoffReason, status: HandoffStatus
) -> None:
    # Evaluate both counts' predicates for every row: urgent and unscreened never overlap, and
    # each is exactly its rule (a resolved row in neither).
    row = {"priority": priority.value, "reason": reason.value, "status": status.value}
    urgent = sql_holds(handoffs.URGENT_OPEN_SQL, row)
    unscreened = sql_holds(handoffs.UNSCREENED_OPEN_SQL, row)
    unresolved = status is not HandoffStatus.RESOLVED
    assert urgent is (unresolved and priority is Priority.URGENT)
    assert unscreened is (
        unresolved and priority is not Priority.URGENT and reason in UNSCREENED_REASONS
    )
    assert not (urgent and unscreened)


@pytest.mark.parametrize(
    ("priority", "reason", "status"),
    list(itertools.product(Priority, HandoffReason, HandoffStatus)),
)
def test_the_status_filter_lets_exactly_the_unresolved_items_of_rank_0_and_1_through(
    priority: Priority, reason: HandoffReason, status: HandoffStatus
) -> None:
    # Whatever the `status` filter asks for, the bypass shows exactly the rows the two counts
    # count: unresolved, and urgent or unscreened (rank 0 or 1). A resolved one only under
    # `status=resolved`, as any other row.
    row = {"priority": priority.value, "reason": reason.value, "status": status.value}
    bypass = sql_holds(handoffs.URGENT_OPEN_SQL, row) or sql_holds(
        handoffs.UNSCREENED_OPEN_SQL, row
    )
    assert bypass is (status is not HandoffStatus.RESOLVED and queue_rank(priority, reason) <= 1)


def sql_holds(predicate: str, row: dict[str, str]) -> bool:
    """`predicate`, a conjunction of `column = 'v'`, `column <> 'v'` and `(reason IN (...))`, for
    `row` (each statement's own fragment, so the rule cannot drift without a database)."""
    body = predicate.removeprefix("(").removesuffix(")")
    parts = body.split(" AND ")
    held = True
    for part in parts:
        part = part.strip("()")
        if (match := re.fullmatch(r"(\w+) (=|<>) '([a-z_]+)'", part)) is not None:
            column, operator, value = match.groups()
            held &= (row[column] == value) is (operator == "=")
        else:
            match = re.fullmatch(r"(\w+) IN \((.*)", part)
            assert match is not None, part
            held &= row[match.group(1)] in re.findall(r"'([a-z_]+)'", match.group(2))
    return held


def rank_of(sql: str, row: dict[str, str]) -> int | None:
    """`RANK_SQL`'s CASE for `row`: the first WHEN that holds, as Postgres reads it."""
    assert sql.startswith("(CASE ") and sql.endswith(" END)"), sql
    whens = re.findall(r"WHEN (.+?) THEN ([0-9]+)", sql)
    assert " ".join(f"WHEN {c} THEN {r}" for c, r in whens) == sql[len("(CASE ") : -len(" END)")]
    for condition, rank in whens:
        if sql_holds(condition, row):
            return int(rank)
    return None


@pytest.mark.parametrize(("priority", "reason"), list(itertools.product(Priority, HandoffReason)))
def test_the_rank_sql_is_queue_rank(priority: Priority, reason: HandoffReason) -> None:
    # The cursor carries `queue_rank` (Python) and the keyset compares it with `RANK_SQL`: they
    # must agree on every row, or a walk repeats or skips one.
    row = {"priority": priority.value, "reason": reason.value}
    assert rank_of(handoffs.RANK_SQL, row) == queue_rank(priority, reason)


@pytest.mark.parametrize(("priority", "reason"), list(itertools.product(Priority, HandoffReason)))
def test_urgent_then_unscreened_then_high_then_normal(
    priority: Priority, reason: HandoffReason
) -> None:
    # shesha, 2026-11-30: an unscreened item below urgent reads "treat as a possible emergency",
    # so it sorts right after every urgent item and before every other high or normal item.
    expected = (
        0
        if priority is Priority.URGENT
        else 1
        if reason in UNSCREENED_REASONS
        else {Priority.HIGH: 2, Priority.NORMAL: 3}[priority]
    )
    assert queue_rank(priority, reason) == expected
    assert handoffs.URGENT_RANK <= expected <= handoffs.RANK_MAX == 3


def test_the_queue_pages_in_one_ascending_total_order() -> None:
    # Mutation probe H05/H06: ORDER BY and the keyset are the same tuple, ascending, and the
    # next page starts strictly after the cursor (`>=` would repeat the cursor's row). N5: the
    # tuple is the rank, `group_position`, the age and the id; the page's rows come out in it.
    order = "queue_rank, group_position, created_at, id"
    assert order == handoffs.ORDER_SQL
    assert f" ORDER BY {order} LIMIT :limit)," in QUEUE.text
    assert f" OR ({order}) > (CAST(:after_rank AS integer)," in QUEUE.text
    assert QUEUE.text.endswith(f" ORDER BY part, {order}")
    assert f"{handoffs.RANK_SQL} AS queue_rank" in QUEUE.text  # the rank is `queue_rank`'s


def test_the_keyset_is_exactly_the_order_tuple_after_the_cursor() -> None:
    # Mutation probe M02 (noah's pass on `m8/staff-unscreened`): anything after the tuple's first
    # element was unchecked, so `... CAST(:after_id AS uuid)) OR <unscreened>)` would bring every
    # unscreened row back on every page, and a walk would never end.
    order = handoffs.ORDER_SQL
    assert (
        f" FROM grouped g WHERE{handoffs._FILTERS} AND (CAST(:after_rank AS integer) IS NULL"
        f" OR ({order}) > (CAST(:after_rank AS integer), CAST(:after_position AS bigint),"
        " CAST(:after_created_at AS timestamptz), CAST(:after_id AS uuid)))"
        f" ORDER BY {order} LIMIT :limit), marked AS"
    ) in QUEUE.text


def test_the_queue_groups_before_any_filter_and_never_selects_the_key() -> None:
    # N5 (I1, I5): positions are computed over every unresolved row of the business (and the
    # resolved ones the status filter asks for) before the page's filters, so a filter never
    # changes an item's place; the key is read inside and never selected out. N5's cost
    # redesign: narrow rows in two branches (a view without resolved items reads none), grouped
    # once for the page, its marks and its sizes.
    assert QUEUE.text.startswith(
        "WITH ranked AS NOT MATERIALIZED (SELECT viewed.*,"  # noqa: S608
        f" {handoffs.RANK_SQL} AS queue_rank FROM (SELECT business_id, id, client_group,"
        " created_at, status, priority, reason, expires_at FROM handoffs"
        " WHERE status <> 'resolved' UNION ALL SELECT business_id, id, client_group, created_at,"
        " status, priority, reason, expires_at FROM handoffs WHERE status = 'resolved'"
        " AND 'resolved' = ANY(CAST(:statuses AS text[]))) viewed"
        " WHERE business_id = :business_id AND expires_at > now()),"
        f" grouped AS MATERIALIZED (SELECT ranked.*, {handoffs.GROUP_POSITION_SQL}"
        " AS group_position FROM ranked), page AS MATERIALIZED (SELECT business_id, id,"
        " client_group, queue_rank, created_at, status, group_position FROM grouped g WHERE"
    )
    assert handoffs._NARROW == "business_id, id, client_group, created_at, status, priority, reason"
    _, _, out = QUEUE.text.partition(f" sizes AS MATERIALIZED ({handoffs.GROUP_SIZE_SQL})")
    page_part, _, mark_part = out.partition(" UNION ALL ")
    assert page_part == (
        f" SELECT 0 AS part, p.queue_rank, {handoffs._ITEMS}, p.group_position,"  # noqa: S608
        " CASE WHEN p.status <> 'resolved' THEN coalesce(s.group_size, 1) END AS group_size"
        " FROM page p JOIN handoffs h ON h.business_id = p.business_id AND h.id = p.id"
        " LEFT JOIN sizes s ON s.client_group = p.client_group AND s.queue_rank = p.queue_rank"
    )
    for selected in (page_part.partition(" FROM ")[0], mark_part.partition(" FROM ")[0]):
        assert "client_group" not in selected and "*" not in selected
    assert ", ".join(f"h.{c}" for c in handoffs.ITEM_COLUMNS.split(", ")) == handoffs._ITEMS
    assert f" AND {handoffs.IN_GROUP_SQL} AND (CAST(:after_rank" in QUEUE.text
    assert QUEUE.text.count("business_id = :business_id") == 1  # `ranked`'s, once


def test_the_group_filter_is_the_anchor_and_its_networks_unresolved_items_of_its_rank() -> None:
    # zara S2: the anchor's (key, rank) by one uncorrelated subquery, never a correlated EXISTS
    # under OR (a rescan of the grouped rows per row). A NULL key or no anchor gives NULL there,
    # so only the anchor itself matches. N5's cost redesign: read from `ranked`, not materialized,
    # so the anchor is one row read by its key.
    assert handoffs.IN_GROUP_SQL == (
        "(CAST(:group_of AS uuid) IS NULL OR g.id = CAST(:group_of AS uuid)"
        " OR (g.status <> 'resolved' AND (g.client_group, g.queue_rank) ="
        " (SELECT a.client_group, a.queue_rank FROM ranked a"
        " WHERE a.id = CAST(:group_of AS uuid) AND a.status <> 'resolved')))"
    )
    assert "EXISTS" not in handoffs.IN_GROUP_SQL and "a.id = g.id" not in handoffs.IN_GROUP_SQL


def test_the_group_sql_is_the_python_rule_written_out() -> None:
    # N5: `group_place` is the rule; these are its SQL (evaluated against Postgres item for item
    # in tests/canary/test_queue_grouping.py). A key-less row is a group of one; only unresolved
    # rows are counted; the frame stops strictly before the row; a resolved row has no size; the
    # sizes are counted for the page's own groups only.
    assert handoffs.GROUP_POSITION_SQL == (
        "(CASE WHEN client_group IS NULL THEN 1 ELSE 1 + count(*) FILTER"
        " (WHERE status <> 'resolved') OVER (PARTITION BY client_group, queue_rank"
        " ORDER BY created_at, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) END)"
    )
    assert handoffs.GROUP_SIZE_SQL == (
        "SELECT client_group, queue_rank, count(*) AS group_size FROM grouped"
        " WHERE status <> 'resolved' AND (client_group, queue_rank) IN (SELECT client_group,"
        " queue_rank FROM page WHERE client_group IS NOT NULL AND status <> 'resolved')"
        " GROUP BY client_group, queue_rank"
    )


def test_the_fair_read_is_one_statement_under_a_local_timeout_and_no_jit() -> None:
    # N5's cost redesign: `SET LOCAL` by function (bind parameters), LOCAL (`true`), no table.
    assert handoffs.NO_JIT.text == "SELECT set_config('jit', 'off', true)"
    assert BUDGET.text == NOT_READS["BUDGET"]  # LOCAL, and the smaller of it and the one in force
    assert handoffs.QUERY_CANCELED == "57014"


def test_the_fair_budget_is_its_share_of_the_route_s_default_bound() -> None:
    # The default budget (tests, scripts) is the route's: its share of the setting's default.
    bound = Settings.model_fields["handoff_store_timeout_seconds"].default
    assert handoffs.FAIR_BUDGET_SHARE == 0.5  # [proposal] half for the fair read
    assert handoffs.FAIR_BUDGET_DEFAULT_SECONDS == handoffs.FAIR_BUDGET_SHARE * bound == 1.0


def test_the_burst_numbers_count_exactly_the_urgent_counts_rows() -> None:
    # N5 (I3): beside `urgent_open`, never instead; its own business clause; counts only.
    # `urgent_recent` by when an item became urgent: a raise counts as new (zara S3).
    assert URGENT_BURST.text == (
        "SELECT count(DISTINCT client_group) + count(*) FILTER (WHERE client_group IS NULL)"  # noqa: S608
        " AS urgent_groups, count(*) FILTER (WHERE coalesce(raised_at, created_at) > now()"
        " - make_interval(secs => 600)) AS urgent_recent FROM handoffs"
        " WHERE business_id = :business_id AND expires_at > now()"
        f" AND {handoffs.URGENT_OPEN_SQL}"
    )
    assert handoffs.URGENT_RECENT_SECONDS == 600  # [proposal] 10 minutes
    assert handoffs.URGENT_RECENT_LINE == 10  # [proposal] the dashboard's burst line


def test_the_group_anchor_is_one_of_the_businesss_unexpired_hand_offs_by_id() -> None:
    assert GROUP_ANCHOR.text == (
        "SELECT id FROM handoffs"
        " WHERE business_id = :business_id AND id = :handoff_id AND expires_at > now()"
    )


@pytest.mark.parametrize(
    ("priority", "reason", "new_reason"),
    list(itertools.product(Priority, sorted(UNSCREENED_REASONS), HandoffReason)),
)
def test_at_equal_priority_s17_moves_an_unscreened_row_out_of_rank_1_only_for_safety(
    priority: Priority, reason: HandoffReason, new_reason: HandoffReason
) -> None:
    # zara's and noah's reviews (2026-11-30, needs shesha, applied as recommended): S17 ranks an
    # unscreened reason above a decision, so a screened message at the same priority never
    # overwrites an unread one; only a red flag (`safety`) replaces it.
    raised = rises(priority, new_reason, over=(priority, reason))
    if priority is not Priority.URGENT:
        assert queue_rank(priority, reason) == handoffs.UNSCREENED_RANK
    assert raised is (new_reason is HandoffReason.SAFETY), new_reason
    for decision in (
        HandoffReason.CUSTOMER_ASKED,
        HandoffReason.OTHER,
        HandoffReason.ROUTED,
    ):  # zara's scenario A: an unscreened message after an open decision raises it
        assert rises(priority, reason, over=(priority, decision))


# ── The label rule and the reply rule, both ways ─────────────────────────────────────────────


@pytest.mark.parametrize(("origin", "reason"), list(itertools.product(Origin, HandoffReason)))
def test_a_label_belongs_exactly_on_a_decision_a_turn_made(
    origin: Origin, reason: HandoffReason
) -> None:
    expected = origin is Origin.TURN and reason.value in DECISION_HANDOFF_REASONS
    assert takes_label(origin, reason) is expected


@pytest.mark.parametrize(("priority", "reason"), list(itertools.product(Priority, HandoffReason)))
def test_a_reply_belongs_only_where_the_widget_polls(
    priority: Priority, reason: HandoffReason
) -> None:
    assert takes_reply(priority, reason) is invites_follow_up(priority, reason)


@pytest.mark.parametrize(("priority", "reason"), list(itertools.product(Priority, HandoffReason)))
def test_the_reply_sql_is_invites_follow_up(priority: Priority, reason: HandoffReason) -> None:
    # Mutation probe H18: evaluate TAKES_REPLY_SQL's comparisons for every row against D11's
    # rule, so the SQL fragment cannot drift from the Python one without a database.
    sql = handoffs.TAKES_REPLY_SQL
    clauses = re.findall(r"(priority|reason) <> '([a-z_]+)'", sql)
    assert sql == "(" + " AND ".join(f"{c} <> '{v}'" for c, v in clauses) + ")"
    row = {"priority": priority.value, "reason": reason.value}
    expected = invites_follow_up(priority, reason)
    assert all(row[column] != value for column, value in clauses) is expected


def state(**changes: object) -> RowState:
    row = state_row(**changes)
    return RowState(
        status=HandoffStatus(row.status),
        claimed_by=row.claimed_by,
        origin=Origin(row.origin),
        reason=HandoffReason(row.reason),
        priority=Priority(row.priority),
        count=row.handoff_count,
    )


@pytest.mark.parametrize(
    ("row", "label", "reply", "refusal"),
    [
        pytest.param(None, None, None, Refusal.NOT_FOUND, id="no such row"),
        pytest.param(state(status="open", claimed_by=None), None, None, Refusal.NOT_CLAIMED),
        pytest.param(
            state(claimed_by=OTHER_STAFF_ID), StaffLabel.NEEDED, None, Refusal.NOT_CLAIMED
        ),
        pytest.param(state(status="resolved"), StaffLabel.NEEDED, None, Refusal.NOT_CLAIMED),
        pytest.param(
            state(handoff_count=2), None, None, Refusal.CHANGED, id="raised since it was read"
        ),
        pytest.param(
            state(handoff_count=2, status="open", claimed_by=None),
            None,
            None,
            Refusal.NOT_CLAIMED,
            id="not claimed, whatever its count",
        ),
        pytest.param(state(), None, None, Refusal.LABEL_REQUIRED, id="decision without label"),
        pytest.param(
            state(reason="guard_error"), StaffLabel.NEEDED, None, Refusal.LABEL_REFUSED, id="system"
        ),
        pytest.param(
            state(origin="button"), StaffLabel.UNSURE, None, Refusal.LABEL_REFUSED, id="button"
        ),
        pytest.param(
            state(priority="urgent", reason="safety"),
            StaffLabel.NEEDED,
            "We are on it.",
            Refusal.REPLY_NOT_SHOWN,
            id="reply on urgent",
        ),
        pytest.param(
            state(reason="safety"), StaffLabel.NEEDED, "x", Refusal.REPLY_NOT_SHOWN, id="safety"
        ),
        pytest.param(state(), StaffLabel.NEEDED, "Thanks.", Refusal.CHANGED, id="all rules hold"),
    ],
)
def test_resolve_refusal_names_the_first_rule_the_row_breaks(
    row: RowState | None, label: StaffLabel | None, reply: str | None, refusal: Refusal
) -> None:
    assert resolve_refusal(row, STAFF_ID, label, reply, seen_count=1) is refusal


# ── The cursor ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("position", [7, 0])  # 0: an arrival page's cursor (N5's cost redesign)
@pytest.mark.parametrize("rank", range(handoffs.RANK_MAX + 1))
def test_a_cursor_round_trips_to_the_microsecond(rank: int, position: int) -> None:
    cursor = QueueCursor(rank, position, CREATED, HANDOFF_ID)

    encoded = cursor.encode()

    assert encoded.startswith(f"v3.{rank}.{position}.")
    assert re.fullmatch(handoffs.CURSOR_PATTERN, encoded)
    assert re.fullmatch(handoffs.QUERY_CURSOR_PATTERN, encoded)
    assert not re.fullmatch(handoffs.RETIRED_CURSOR_PATTERN, encoded)
    assert len(encoded) <= handoffs.CURSOR_MAX
    assert QueueCursor.parse(encoded) == cursor


def test_the_longest_cursor_fits_the_bound() -> None:
    longest = QueueCursor(
        handoffs.RANK_MAX, 10**10 - 1, datetime(5138, 1, 1, tzinfo=UTC), HANDOFF_ID
    )
    # 10 digits of position, 17 of microseconds.
    assert len(longest.encode()) == handoffs.CURSOR_MAX
    assert re.fullmatch(handoffs.CURSOR_PATTERN, longest.encode())
    assert QueueCursor.parse(longest.encode()) == longest


@pytest.mark.parametrize(
    "retired",
    [
        *(f"{rank}.1.{HANDOFF_ID.hex}" for rank in (1, 2, 3)),
        *(f"v2.{rank}.1795520520000000.{HANDOFF_ID.hex}" for rank in (0, 1, 2, 3)),
    ],
)
def test_a_retired_cursor_takes_the_route_s_form_and_is_refused(retired: str) -> None:
    # PR 3's first cursor (`<priority rank>.<micros>.<id>`) had no unscreened rank: read as
    # today's it would skip unscreened items nobody was shown. N5's `v2` had no network position:
    # read as today's it would skip a network's first items. The route still takes both forms (so
    # the answer is the typed `invalid_cursor`), and parsing refuses them.
    assert re.fullmatch(handoffs.QUERY_CURSOR_PATTERN, retired)
    assert re.fullmatch(handoffs.RETIRED_CURSOR_PATTERN, retired)
    assert not re.fullmatch(handoffs.CURSOR_PATTERN, retired)
    with pytest.raises(ValueError):
        QueueCursor.parse(retired)


def test_a_retired_cursor_has_at_most_17_digits() -> None:
    # Mutation probe M09: one more digit would take an 18-digit retired cursor (53 characters,
    # under `CURSOR_MAX`) to `parse`, and so the typed 422 instead of the closed one.
    assert re.fullmatch(handoffs.RETIRED_CURSOR_PATTERN, f"1.{'9' * 17}.{HANDOFF_ID.hex}")
    assert not re.search(handoffs.RETIRED_CURSOR_PATTERN, f"1.{'9' * 18}.{HANDOFF_ID.hex}")
    assert re.fullmatch(handoffs.RETIRED_CURSOR_PATTERN, f"v2.1.{'9' * 17}.{HANDOFF_ID.hex}")
    assert not re.search(handoffs.RETIRED_CURSOR_PATTERN, f"v2.1.{'9' * 18}.{HANDOFF_ID.hex}")


@pytest.mark.parametrize(
    "value",
    [
        f"v2.1.1.{HANDOFF_ID.hex}x",
        f"v2.1.1.{HANDOFF_ID.hex}.1",
        f"x.v2.1.1.{HANDOFF_ID.hex}",
        f"1.1.{HANDOFF_ID.hex}x",
        f"x1.1.{HANDOFF_ID.hex}",
        f"v3.1.1.1.{HANDOFF_ID.hex}x",
        f"x.v3.1.1.1.{HANDOFF_ID.hex}",
        f"v3.1.1.1.{HANDOFF_ID.hex}.1",
    ],
)
def test_the_route_s_pattern_is_anchored_at_both_ends(value: str) -> None:
    # Mutation probe M10: the route (pydantic) searches, where `re.fullmatch` above would hide a
    # missing anchor, so test the pattern as the route uses it.
    assert re.search(handoffs.QUERY_CURSOR_PATTERN, value) is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1.2",
        "v3.1.2",
        f"0.1.{HANDOFF_ID.hex}",
        f"v2.1.1.{HANDOFF_ID.hex}",  # retired (N5)
        f"v3.4.1.1.{HANDOFF_ID.hex}",
        f"v3.-1.1.1.{HANDOFF_ID.hex}",
        f"v1.1.1.1.{HANDOFF_ID.hex}",
        f"V3.1.1.1.{HANDOFF_ID.hex}",
        f"v3.1.1.x.{HANDOFF_ID.hex}",
        f"v3.1.x.1.{HANDOFF_ID.hex}",
        f"v3.\u0661.1.1.{HANDOFF_ID.hex}",  # an Arabic-Indic one: a digit to `isdigit`, not ASCII
        f"v3.1.\u0661.1.{HANDOFF_ID.hex}",
        f"v3.1.00.1.{HANDOFF_ID.hex}",  # 0 is one digit (an arrival page's)
        f"v3.1.01.1.{HANDOFF_ID.hex}",  # as `encode` writes it: no leading zero
        f"v3.1.-0.1.{HANDOFF_ID.hex}",
        f"v3.1.{'9' * 11}.1.{HANDOFF_ID.hex}",
        "v3.1.1.1.zz",
        f"v3.1.1.{'9' * 18}.{HANDOFF_ID.hex}",
        f"v3.1.1.1.{HANDOFF_ID.hex}.1",
        f"v3.1.1.{HANDOFF_ID.hex}",
    ],
)
def test_anything_else_is_not_a_cursor(value: str) -> None:
    with pytest.raises(ValueError):
        QueueCursor.parse(value)


# ── The statements ───────────────────────────────────────────────────────────────────────────


def mine(statement: TextClause) -> None:
    """Each statement names the business and hides an expired row itself (the owner has no
    policy)."""
    assert "business_id = :business_id" in statement.text
    assert "expires_at > now()" in statement.text


NOT_READS: Final = {
    "NO_JIT": "SELECT set_config('jit', 'off', true)",
    # zara's re-review N2: never looser than the timeout in force (the catalog's one row).
    "BUDGET": (
        "SELECT set_config('statement_timeout', CAST(CASE WHEN CAST(setting AS bigint) = 0"
        " THEN CAST(:budget_ms AS bigint) ELSE least(CAST(setting AS bigint),"
        " CAST(:budget_ms AS bigint)) END AS text), true)"
        " FROM pg_settings WHERE name = 'statement_timeout'"
    ),
}
"""The statements that read no business row: the page's `SET LOCAL jit = off` and the fair
read's `SET LOCAL statement_timeout` (one row of `pg_settings`, the catalog's view)."""
STATEMENTS: dict[str, TextClause] = {
    name: value
    for name, value in vars(handoffs).items()
    if isinstance(value, TextClause) and name not in NOT_READS
}
"""Every statement `staff.handoffs` defines, found by a scan (zara's PR 6b review), so a new read
without its business clause cannot be left out of the list below."""


def test_the_statements_that_read_no_row_set_only_local_settings() -> None:
    # Exempted from the scan below by name: they must stay exactly these (no table, `true`: LOCAL).
    for name, expected in NOT_READS.items():
        assert getattr(handoffs, name).text == expected


def test_the_scan_finds_every_statement() -> None:
    # The positive control: the scan found the module's statements, these among them.
    named = {
        QUEUE,
        URGENT_OPEN,
        UNSCREENED_OPEN,
        ARRIVAL_QUEUE,
        ARRIVAL_MARKS,
        URGENT_BURST,
        GROUP_ANCHOR,
        DETAIL,
        HANDOFF_STATE,
        CLAIM,
        RESOLVE,
    }
    assert len(STATEMENTS) >= len(named)
    assert named <= set(STATEMENTS.values())


@pytest.mark.parametrize("name", sorted(STATEMENTS))
def test_every_statement_names_the_business_and_the_expiry(name: str) -> None:
    mine(STATEMENTS[name])


LOCAL_SETTINGS: Final[dict[str, list[Any]]] = {NO_JIT.text: [], BUDGET.text: []}
"""The statements that read no row, answered by every script here without taking a step."""


def scripted(*items: list[Any] | BaseException) -> ScriptedConnection:
    return ScriptedConnection(list(items), fixed=LOCAL_SETTINGS)


def budgets(executed: Sequence[tuple[str, Mapping[str, Any]]]) -> list[int]:
    """The `statement_timeout` (ms) each `BUDGET` call set, in order."""
    return [int(params["budget_ms"]) for text_, params in executed if text_ == BUDGET.text]


def reads(
    executed: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    """What was read: every statement but the local settings."""
    return [(text_, params) for text_, params in executed if text_ not in LOCAL_SETTINGS]


def cancelled() -> DBAPIError:
    """What SQLAlchemy raises when Postgres cancels a statement at its `statement_timeout`."""
    return cancelled_at_budget()


class OtherError(Exception):
    sqlstate = "42501"


async def test_the_queue_asks_for_one_row_more_and_returns_the_next_cursor() -> None:
    rows = [
        page_item_row(id=UUID(int=n), priority="urgent", group_position=n, group_size=3)
        for n in range(1, 4)
    ]
    marks = [mark_row(id=UUID(int=1)), mark_row(id=UUID(int=9), handoff_count=2)]
    connection = scripted([*rows, *marks], [urgent_row(3)], [unscreened_row(4)], [burst_row(1, 3)])

    page = await queue_page(as_connection(connection), BUSINESS, limit=2)

    [(statement, params), counted, unscreened, burst] = reads(connection.executed)
    assert counted == (URGENT_OPEN.text, {"business_id": BUSINESS})  # same snapshot, after
    assert unscreened == (UNSCREENED_OPEN.text, {"business_id": BUSINESS})  # its own clause
    assert burst == (URGENT_BURST.text, {"business_id": BUSINESS})  # N5: beside them, last
    # N5's cost redesign: JIT off for the transaction, then one fair read (the page and its
    # marks) under the whole budget, in one savepoint rolled back after it.
    assert [text_ for text_, _ in connection.executed[:3]] == [
        NO_JIT.text,
        BUDGET.text,
        QUEUE.text,
    ]
    assert connection.savepoints == ["begin", "rollback"]
    assert budgets(connection.executed) == [1000]  # FAIR_BUDGET_DEFAULT_SECONDS
    assert page.order is QueueOrder.FAIR
    assert (page.urgent_open, page.unscreened_open) == (3, 4)
    assert (page.urgent_groups, page.urgent_recent) == (1, 3)
    assert page.ahead == (AheadMark(UUID(int=1), 1, 0), AheadMark(UUID(int=9), 2, 0))
    assert statement == QUEUE.text
    assert params == {
        "business_id": BUSINESS,
        "statuses": ["open", "claimed"],  # the working queue by default [proposal]
        "system": None,
        "group_of": None,
        "after_rank": None,
        "after_position": None,
        "after_created_at": None,
        "after_id": None,
        "limit": 3,
        "ahead": handoffs.AHEAD_MAX,
    }
    assert [row.item.id for row in page.rows] == [UUID(int=1), UUID(int=2)]
    assert [(row.position, row.group_size) for row in page.rows] == [(1, 3), (2, 3)]
    # urgent: rank 0; the last row's place in its network's group (N5).
    assert page.next_cursor == QueueCursor(0, 2, CREATED, UUID(int=2))


async def test_the_last_page_has_no_cursor_and_filters_pass_through() -> None:
    after = QueueCursor(3, 5, CREATED, HANDOFF_ID)
    connection = scripted(
        [page_item_row(priority="high")], [urgent_row()], [unscreened_row()], [burst_row()]
    )

    page = await queue_page(
        as_connection(connection),
        BUSINESS,
        status=HandoffStatus.RESOLVED,
        system=True,
        after=after,
        limit=5,
    )

    params = reads(connection.executed)[0][1]
    assert (params["statuses"], params["system"]) == (["resolved"], True)
    assert (
        params["after_rank"],
        params["after_position"],
        params["after_created_at"],
        params["after_id"],
    ) == (3, 5, CREATED, HANDOFF_ID)
    assert page.next_cursor is None and page.rows[0].item.rank == 2
    assert page.ahead == ()


@pytest.mark.parametrize(
    "parts",
    [[0, 1, 0], [2], [1, 0]],
    ids=["a page row after a mark", "an unknown part", "a mark before the page"],
)
def test_a_fair_read_s_rows_are_its_page_then_its_marks(parts: list[int]) -> None:
    # A changed statement, never a page: `part` 0 rows, then `part` 1 rows, nothing else.
    assert handoffs.fair_parts([SimpleNamespace(part=0), SimpleNamespace(part=1)]) == (
        [SimpleNamespace(part=0)],
        [SimpleNamespace(part=1)],
    )
    with pytest.raises(ValueError):
        handoffs.fair_parts([SimpleNamespace(part=part) for part in parts])


async def test_a_fair_read_past_its_budget_serves_the_page_in_arrival_order() -> None:
    # N5's cost redesign: Postgres cancels the fair read at its `statement_timeout` (57014); the
    # savepoint is rolled back (the transaction and its snapshot go on) and the page and its marks
    # are read in arrival order, flagged, without positions; the counts are read as always.
    rows = [page_item_row(id=UUID(int=n), priority="urgent") for n in range(1, 4)]
    marks = [mark_row(id=UUID(int=1))]
    connection = scripted(
        cancelled(), rows, marks, [urgent_row(3)], [unscreened_row()], [burst_row(1, 3)]
    )

    page = await queue_page(as_connection(connection), BUSINESS, limit=2)

    assert [text_ for text_, _ in reads(connection.executed)] == [
        QUEUE.text,
        ARRIVAL_QUEUE.text,
        ARRIVAL_MARKS.text,
        URGENT_OPEN.text,
        UNSCREENED_OPEN.text,
        URGENT_BURST.text,
    ]
    assert connection.savepoints == ["begin", "rollback"]
    assert page.order is QueueOrder.ARRIVAL
    assert [(row.item.id, row.position, row.group_size) for row in page.rows] == [
        (UUID(int=1), None, None),
        (UUID(int=2), None, None),
    ]
    assert page.next_cursor == QueueCursor(0, 0, CREATED, UUID(int=2))  # position 0: arrival
    assert page.ahead == (AheadMark(UUID(int=1), 1, 0),)
    assert (page.urgent_open, page.urgent_groups) == (3, 1)
    read = reads(connection.executed)
    # The arrival page reads the fair read's parameters but the marks' bound; its marks, theirs.
    assert read[1][1] == {key: value for key, value in read[0][1].items() if key != "ahead"}
    assert read[2][1] == {"business_id": BUSINESS, "limit": handoffs.AHEAD_MAX}


@pytest.mark.parametrize("budget", [0.0, 0.0009, -1.0])
async def test_a_budget_under_one_millisecond_reads_nothing_fair(budget: float) -> None:
    connection = scripted([], [], [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, budget=budget)

    assert page.order is QueueOrder.ARRIVAL
    assert [text_ for text_, _ in connection.executed][:3] == [
        NO_JIT.text,
        ARRIVAL_QUEUE.text,
        ARRIVAL_MARKS.text,
    ]
    assert connection.savepoints == []  # no savepoint, no timeout


@pytest.mark.parametrize(("budget", "milliseconds"), [(1.0, 1000), (0.4567, 456), (0.001, 1)])
async def test_the_budget_is_the_fair_read_s_timeout_in_whole_milliseconds(
    budget: float, milliseconds: int
) -> None:
    # Rounded down: the fair read never gets more than its share of the route's bound.
    connection = scripted([], [urgent_row()], [unscreened_row()], [burst_row()])

    await queue_page(as_connection(connection), BUSINESS, budget=budget)

    assert budgets(connection.executed) == [milliseconds]


@pytest.mark.parametrize(
    ("budget", "deadline", "expected"),
    [
        (1.0, None, 1.0),  # no deadline (scripts, tests): the budget as given
        (0.2, None, 0.2),
        (1.0, 102.0, 1.0),  # the share is the smaller
        (1.0, 101.25, 0.75),  # the deadline less the reserve is the smaller
        (1.0, 101.0, 0.5),  # exactly the reserve: still read
        (1.0, 100.9, 0.0),  # under the reserve: no fair read
        (0.4, 105.0, 0.0),  # a share under the reserve: no fair read
        (1.0, 99.0, 0.0),  # past the deadline
    ],
)
def test_the_fair_budget_leaves_the_reserve_before_the_deadline(
    budget: float, deadline: float | None, expected: float
) -> None:
    # zara's re-review S2 (shesha 2026-12-20): deadline-aware, never a back-off.
    assert handoffs.FAIR_RESERVE_SECONDS == 0.5  # [proposal] from the measured fallback reads
    assert handoffs.fair_budget(budget, deadline, 100.0) == expected


async def test_a_deadline_that_leaves_less_than_the_reserve_reads_no_fair_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A fake clock: 0.9 s left, under the reserve plus anything: arrival, no savepoint.
    monkeypatch.setattr(handoffs, "loop_time", lambda: 100.0)
    connection = scripted([], [], [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, deadline=100.9)

    assert page.order is QueueOrder.ARRIVAL
    assert budgets(connection.executed) == [] and connection.savepoints == []
    assert QUEUE.text not in [text_ for text_, _ in connection.executed]
    assert [text_ for text_, _ in reads(connection.executed)][:2] == [
        ARRIVAL_QUEUE.text,
        ARRIVAL_MARKS.text,
    ]


async def test_a_deadline_with_time_left_shortens_the_fair_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handoffs, "loop_time", lambda: 100.0)
    connection = scripted([], [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, deadline=101.25)

    assert page.order is QueueOrder.FAIR
    assert budgets(connection.executed) == [750]


async def test_a_group_page_takes_the_deadline_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handoffs, "loop_time", lambda: 100.0)
    anchor = UUID(int=7)
    connection = scripted(
        [SimpleNamespace(id=anchor)], [], [], [urgent_row()], [unscreened_row()], [burst_row()]
    )

    page = await group_page(as_connection(connection), BUSINESS, anchor, deadline=100.9)

    assert isinstance(page, handoffs.QueuePage) and page.order is QueueOrder.ARRIVAL
    assert budgets(connection.executed) == []


@pytest.mark.parametrize("budget", [1.0, 0.0])
async def test_an_arrival_cursor_continues_in_arrival_order_without_a_fair_read(
    budget: float,
) -> None:
    # zara's re-review S1: an arrival walk stays arrival, so a walk changes order at most once.
    after = QueueCursor(handoffs.URGENT_RANK, 0, datetime(2026, 12, 20, tzinfo=UTC), UUID(int=3))
    connection = scripted([], [], [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, after=after, budget=budget)

    assert page.order is QueueOrder.ARRIVAL
    assert budgets(connection.executed) == [] and connection.savepoints == []
    arrival = [
        params for text_, params in reads(connection.executed) if text_ == ARRIVAL_QUEUE.text
    ]
    assert [(p["after_rank"], p["after_position"]) for p in arrival] == [(handoffs.URGENT_RANK, 0)]


async def test_a_fair_cursor_still_tries_the_fair_read() -> None:
    after = QueueCursor(handoffs.URGENT_RANK, 1, datetime(2026, 12, 20, tzinfo=UTC), UUID(int=3))
    connection = scripted([], [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, after=after)

    assert page.order is QueueOrder.FAIR and budgets(connection.executed) == [1000]


async def test_another_database_error_in_a_fair_read_is_the_caller_s() -> None:
    # Only a cancel at the budget falls back: any other error keeps today's typed 503.
    other = DBAPIError("SELECT", {}, OtherError("permission denied"))
    connection = scripted(other)

    with pytest.raises(DBAPIError):
        await queue_page(as_connection(connection), BUSINESS)
    assert [text_ for text_, _ in connection.executed] == [NO_JIT.text, BUDGET.text, QUEUE.text]


async def test_a_group_page_reads_its_anchor_first_and_refuses_an_unknown_one() -> None:
    # N5 (`?group_of=<id>`): the anchor by business and id, then the page with `group_of`; no
    # anchor is `Refusal.NOT_FOUND` before any page, count or mark is read.
    found = scripted(
        [SimpleNamespace(id=HANDOFF_ID)], [], [urgent_row()], [unscreened_row()], [burst_row()]
    )
    missing = ScriptedConnection([[]])

    page = await group_page(as_connection(found), BUSINESS, HANDOFF_ID)
    refused = await group_page(as_connection(missing), BUSINESS, HANDOFF_ID)

    assert isinstance(page, handoffs.QueuePage) and page.rows == ()
    assert found.executed[0] == (
        GROUP_ANCHOR.text,
        {"business_id": BUSINESS, "handoff_id": HANDOFF_ID},
    )
    read = reads(found.executed)
    assert read[1][0] == QUEUE.text and read[1][1]["group_of"] == HANDOFF_ID
    assert refused is Refusal.NOT_FOUND
    assert missing.executed == [
        (GROUP_ANCHOR.text, {"business_id": BUSINESS, "handoff_id": HANDOFF_ID})
    ]


@pytest.mark.parametrize("limit", [0, handoffs.PAGE_MAX + 1])
async def test_a_group_page_size_out_of_bounds_is_a_bug_before_any_read(limit: int) -> None:
    connection = ScriptedConnection()
    with pytest.raises(ValueError):
        await group_page(as_connection(connection), BUSINESS, HANDOFF_ID, limit=limit)
    assert connection.executed == []


@pytest.mark.parametrize(
    ("status", "position", "size"),
    [
        ("open", 0, 1),  # a position starts at 1
        ("open", 3, 2),  # within its group
        ("open", 1, None),  # an unresolved item has a size
        ("resolved", 1, 1),  # a resolved item has none
        ("open", None, 1),  # an arrival row has no group at all
        ("resolved", None, 1),
    ],
)
def test_a_page_row_whose_group_does_not_fit_is_a_bug(
    status: str, position: int | None, size: int | None
) -> None:
    with pytest.raises(ValueError):
        handoffs.page_row(page_item_row(status=status, group_position=position, group_size=size))


@pytest.mark.parametrize("limit", [0, handoffs.PAGE_MAX + 1])
async def test_a_page_size_out_of_bounds_is_a_bug(limit: int) -> None:
    with pytest.raises(ValueError):
        await queue_page(as_connection(ScriptedConnection()), BUSINESS, limit=limit)


async def test_the_detail_reads_one_row_by_business_and_id() -> None:
    connection = ScriptedConnection([[detail_row(staff_label="unsure", guidance_shown=None)]])

    found = await handoff_detail(as_connection(connection), BUSINESS, HANDOFF_ID)

    assert connection.executed == [
        (DETAIL.text, {"business_id": BUSINESS, "handoff_id": HANDOFF_ID})
    ]
    assert found is not None
    assert found.staff_label is StaffLabel.UNSURE and found.guidance_shown == ()


async def test_an_unknown_detail_is_none() -> None:
    connection = ScriptedConnection([[]])
    assert await handoff_detail(as_connection(connection), BUSINESS, HANDOFF_ID) is None


async def test_a_claim_is_one_update_from_open() -> None:
    connection = ScriptedConnection([[item_row(status="claimed", claimed_by=STAFF_ID)]])

    claimed = await claim_handoff(as_connection(connection), BUSINESS, HANDOFF_ID, STAFF_ID)

    assert not isinstance(claimed, Refusal) and claimed.status is HandoffStatus.CLAIMED
    [(statement, params)] = connection.executed
    assert statement == CLAIM.text and "AND status = 'open'" in statement
    assert params == {"business_id": BUSINESS, "handoff_id": HANDOFF_ID, "staff_id": STAFF_ID}


@pytest.mark.parametrize(
    ("found", "refusal"),
    [([state_row()], Refusal.ALREADY_CLAIMED), ([], Refusal.NOT_FOUND)],
    ids=["lost the race", "unknown"],
)
async def test_a_claim_that_updated_nothing_reads_why(
    found: list[object], refusal: Refusal
) -> None:
    connection = ScriptedConnection([[], found])

    outcome = await claim_handoff(as_connection(connection), BUSINESS, HANDOFF_ID, STAFF_ID)

    assert outcome is refusal
    assert [statement for statement, _ in connection.executed] == [CLAIM.text, HANDOFF_STATE.text]


async def test_a_resolve_checks_both_rules_in_its_own_update() -> None:
    connection = ScriptedConnection([[item_row(status="resolved", resolved_at=CREATED)]])

    resolved = await resolve_handoff(
        as_connection(connection),
        BUSINESS,
        HANDOFF_ID,
        STAFF_ID,
        label=StaffLabel.NOT_NEEDED,
        reply="We have booked you in.",
        seen_count=3,
    )

    assert not isinstance(resolved, Refusal) and resolved.status is HandoffStatus.RESOLVED
    [(statement, params)] = connection.executed
    assert statement == RESOLVE.text
    assert "AND claimed_by = :staff_id AND count = :seen_count AND" in statement  # zara
    assert f"AND {handoffs.TAKES_LABEL_SQL} = (CAST(:label AS text) IS NOT NULL)" in statement
    assert f"(CAST(:reply AS text) IS NULL OR {handoffs.TAKES_REPLY_SQL})" in statement
    assert "status = 'claimed' AND claimed_by = :staff_id" in statement
    assert params == {
        "business_id": BUSINESS,
        "handoff_id": HANDOFF_ID,
        "staff_id": STAFF_ID,
        "seen_count": 3,
        "label": "not_needed",
        "reply": "We have booked you in.",
    }


def test_the_reply_time_is_set_exactly_with_a_reply() -> None:
    # Mutation probe H27: migration 0009's CHECK (reply IS NULL) = (replied_at IS NULL).
    assert (
        "replied_at = CASE WHEN CAST(:reply AS text) IS NULL THEN NULL ELSE now() END"
        in RESOLVE.text
    )


async def test_a_resolve_that_updated_nothing_names_the_rule() -> None:
    connection = ScriptedConnection([[], [state_row(reason="safety_floor_off")]])

    outcome = await resolve_handoff(
        as_connection(connection),
        BUSINESS,
        HANDOFF_ID,
        STAFF_ID,
        label=StaffLabel.NEEDED,
        reply=None,
        seen_count=1,
    )

    assert outcome is Refusal.LABEL_REFUSED
    assert "count AS handoff_count" in connection.executed[1][0]  # the state read has the count


def test_no_staff_statement_writes_to_pending_actions() -> None:
    # ADR 0016 W2, ADR 0019: a staff route never creates, confirms or changes an action.
    statements = [
        value
        for module in (handoffs, staff_actions)
        for value in vars(module).values()
        if isinstance(value, TextClause)
    ]
    assert len(statements) >= 9  # the positive control: the scan found the module's statements
    for statement in statements:  # no write, and no row lock (leo's PR 3 review)
        assert not touches_pending_actions(statement.text), statement.text
    assert "confirm_token_sha256" not in staff_actions.ACTIONS.text
    assert set(staff_actions.STATEMENTS) <= set(statements)


def test_a_cursor_is_exact_at_any_microsecond() -> None:
    for micros in (0, 1, 999_999):
        moment = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)
        cursor = QueueCursor(1, 1, moment, HANDOFF_ID)
        assert QueueCursor.parse(cursor.encode()).created_at == moment


@pytest.mark.parametrize(
    ("priority", "reason", "rank"),
    [
        ("urgent", "guard_error", 0),
        ("high", "guard_error", 1),
        ("normal", "not_covered_language", 1),
        ("high", "guards_not_configured", 1),
        ("high", "safety_floor_off", 2),
        ("normal", "customer_asked", 3),
    ],
)
async def test_a_page_s_cursor_carries_its_last_row_s_rank(
    priority: str, reason: str, rank: int
) -> None:
    rows = [page_item_row(id=UUID(int=n), priority=priority, reason=reason) for n in (1, 2)]
    connection = scripted(rows, [urgent_row()], [unscreened_row()], [burst_row()])

    page = await queue_page(as_connection(connection), BUSINESS, limit=1)

    assert page.next_cursor == QueueCursor(rank, 1, CREATED, UUID(int=1))
