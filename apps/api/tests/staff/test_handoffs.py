"""The staff side of the hand-off store without a database (M8 PR 3, part 3a): the one system
classification, the unscreened set and the fixed readings, the label and reply rules (both
ways), the resolve's version check, the urgent count, the keyset cursor, and each statement's
parameters and business clause, over `ScriptedConnection`. Against Postgres:
`tests/canary/test_staff_routes.py` and `tests/test_migrations.py`."""

import itertools
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import TextClause

from tests.auth.fakes import BUSINESS, STAFF_ID, ScriptedConnection, as_connection
from tests.auth.test_route_inventory import touches_pending_actions
from tests.staff.rows import (
    CREATED,
    HANDOFF_ID,
    OTHER_STAFF_ID,
    detail_row,
    item_row,
    state_row,
    urgent_row,
)
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.handoffs.store import HandoffStatus, Origin, invites_follow_up
from vectapilot_api.intents.policy import Priority
from vectapilot_api.staff import actions as staff_actions
from vectapilot_api.staff import handoffs
from vectapilot_api.staff.handoffs import (
    CLAIM,
    DETAIL,
    GUARD_ERROR_NOTICE,
    HANDOFF_STATE,
    LANGUAGE_NOTICE,
    QUEUE,
    RESOLVE,
    SYSTEM_REASONS,
    UNSCREENED_REASONS,
    URGENT_OPEN,
    URGENT_SYSTEM_NOTICE,
    QueueCursor,
    Refusal,
    RowState,
    StaffLabel,
    claim_handoff,
    handoff_detail,
    queue_page,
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
    # Both filters carry the bypass: the status filter for an urgent item nobody closed, the
    # system filter for every urgent item. The SQL's semantics are checked against Postgres
    # (`test_staff_routes.py`, every filter combination).
    sql = QUEUE.text
    assert f"OR {handoffs.URGENT_OPEN_SQL})" in sql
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


def test_the_queue_pages_in_one_ascending_total_order() -> None:
    # Mutation probe H05/H06: ORDER BY and the keyset are the same tuple, ascending, and the
    # next page starts strictly after the cursor (`>=` would repeat the cursor's row).
    order = f"{handoffs.RANK_SQL}, created_at, id"
    assert QUEUE.text.endswith(f" ORDER BY {order} LIMIT :limit")
    assert f" OR ({order}) > (CAST(:after_rank AS integer)," in QUEUE.text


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


def test_a_cursor_round_trips_to_the_microsecond() -> None:
    cursor = QueueCursor(2, CREATED, HANDOFF_ID)

    encoded = cursor.encode()

    assert re.fullmatch(handoffs.CURSOR_PATTERN, encoded)
    assert len(encoded) <= handoffs.CURSOR_MAX
    assert QueueCursor.parse(encoded) == cursor


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1.2",
        f"0.1.{HANDOFF_ID.hex}",
        f"4.1.{HANDOFF_ID.hex}",
        f"1.x.{HANDOFF_ID.hex}",
        "1.1.zz",
        f"1.{'9' * 18}.{HANDOFF_ID.hex}",
        f"1.1.{HANDOFF_ID.hex}.1",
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


@pytest.mark.parametrize("statement", [QUEUE, URGENT_OPEN, DETAIL, HANDOFF_STATE, CLAIM, RESOLVE])
def test_every_statement_names_the_business_and_the_expiry(statement: TextClause) -> None:
    mine(statement)


async def test_the_queue_asks_for_one_row_more_and_returns_the_next_cursor() -> None:
    rows = [item_row(id=UUID(int=n), priority="urgent") for n in range(1, 4)]
    connection = ScriptedConnection([rows, [urgent_row(3)]])

    page = await queue_page(as_connection(connection), BUSINESS, limit=2)

    [(statement, params), counted] = connection.executed
    assert counted == (URGENT_OPEN.text, {"business_id": BUSINESS})  # after the page
    assert page.urgent_open == 3
    assert statement == QUEUE.text
    assert params == {
        "business_id": BUSINESS,
        "statuses": ["open", "claimed"],  # the working queue by default [proposal]
        "system": None,
        "after_rank": None,
        "after_created_at": None,
        "after_id": None,
        "limit": 3,
    }
    assert [row.id for row in page.rows] == [UUID(int=1), UUID(int=2)]
    assert page.next_cursor == QueueCursor(1, CREATED, UUID(int=2))


async def test_the_last_page_has_no_cursor_and_filters_pass_through() -> None:
    after = QueueCursor(3, CREATED, HANDOFF_ID)
    connection = ScriptedConnection([[item_row(priority="high")], [urgent_row()]])

    page = await queue_page(
        as_connection(connection),
        BUSINESS,
        status=HandoffStatus.RESOLVED,
        system=True,
        after=after,
        limit=5,
    )

    params = connection.executed[0][1]
    assert (params["statuses"], params["system"]) == (["resolved"], True)
    assert (params["after_rank"], params["after_created_at"], params["after_id"]) == (
        3,
        CREATED,
        HANDOFF_ID,
    )
    assert page.next_cursor is None and page.rows[0].rank == 2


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
        assert QueueCursor.parse(QueueCursor(1, moment, HANDOFF_ID).encode()).created_at == moment
