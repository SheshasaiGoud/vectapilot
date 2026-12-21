"""The staff hand-off queue's routes without a database or Redis (M8 PR 3, part 3a; S1, S5, S9,
S14, D7 (a), D11): `GET /v1/staff/handoffs`, `GET .../{id}`, `POST .../{id}/claim` and `POST
.../{id}/resolve` on the real app with `ScriptedDatabase` (the staff lookup is the first
statement, then the route's). Against Postgres (isolation, the claim race, every filter
combination, the label rule both ways): `tests/canary/test_staff_routes.py`."""

import asyncio
import json
import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import httpx2
import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from tests.auth.fakes import BUSINESS, STAFF_ID, TOKEN, staff_row
from tests.staff.rows import (
    CREATED,
    CUSTOMER_SESSION_ID,
    HANDOFF_ID,
    action_row,
    burst_row,
    cancelled_at_budget,
    detail_row,
    item_row,
    mark_row,
    page_item_row,
    slot_row,
    state_row,
    unscreened_row,
    urgent_row,
)
from tests.tools.helpers import SANDBOX_DIR
from tests.widget.helpers import widget_settings
from tests.widget.served import LOCAL_SETTINGS, NO_STORE, SAME_ORIGIN, Served, serve
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.dependencies import CROSS_SITE_REFUSED, JSON_ONLY, UNAUTHORIZED
from vectapilot_api.auth.http import UNKNOWN_KEY
from vectapilot_api.auth.store import StaffRole, customer_ref_for
from vectapilot_api.staff import handoffs
from vectapilot_api.staff.actions import ACTIONS, SLOT
from vectapilot_api.staff.handoffs import (
    ARRIVAL_MARKS,
    ARRIVAL_QUEUE,
    BUDGET,
    CLAIM,
    DETAIL,
    FAIR_BUDGET_SHARE,
    GROUP_ANCHOR,
    GUARD_ERROR_NOTICE,
    HANDOFF_STATE,
    LANGUAGE_NOTICE,
    QUEUE,
    RESOLVE,
    UNSCREENED_OPEN,
    URGENT_BURST,
    URGENT_OPEN,
    URGENT_SYSTEM_NOTICE,
    QueueCursor,
)
from vectapilot_api.staff.models import QueuePageResponse, ResolveRequest
from vectapilot_api.staff.queue import (
    FAIR_FALLBACK,
    INVALID_CURSOR,
    STORE_FAILED,
    get_staff_queue,
)
from vectapilot_api.staff.router import ROUTE_ROLES

QUEUE_PATH: Final = "/v1/staff/handoffs"
DETAIL_PATH: Final = f"/v1/staff/handoffs/{HANDOFF_ID}"
CLAIM_PATH: Final = f"{DETAIL_PATH}/claim"
RESOLVE_PATH: Final = f"{DETAIL_PATH}/resolve"
COOKIE: Final = {"cookie": f"{STAFF_COOKIE}={TOKEN}"}
WRITE: Final = {**SAME_ORIGIN, **COOKIE}
UNAUTHORIZED_BODY: Final = {"detail": UNAUTHORIZED, "error": "unauthorized"}
RESOLVE_BODY: Final = {"seen_count": 1, "label": "needed"}
"""A valid resolve body (a GET ignores it)."""
MARKER: Final = "zqxmarker"
ITEM_KEYS: Final = {
    "id",
    "status",
    "priority",
    "reason",
    "origin",
    "system",
    "urgent_notice",
    "takes_label",
    "takes_reply",
    "intent",
    "count",
    "channel",
    "ui_language",
    "created_at",
    "raised_at",
    "pressed_at",
    "claimed_by",
    "claimed_at",
    "resolved_at",
    "expires_at",
}
PAGE_ITEM_KEYS: Final = ITEM_KEYS | {"group_position", "group_size"}
"""A queue page's item (ledger N5): its place in its network's group, never the key."""
DETAIL_KEYS: Final = ITEM_KEYS | {
    "trace_id",
    "message_masked",
    "guidance_shown",
    "resolved_by",
    "staff_label",
    "reply",
    "replied_at",
    "actions",
}
ACTION_KEYS: Final = {
    "tool",
    "state",
    "created_at",
    "expires_at",
    "confirmed_at",
    "finished_at",
    "failure_reason",
    "result",
    "summary",
}
"""The plan's list for the actions view (leo), and nothing else."""


@pytest.fixture
def served() -> Iterator[Served]:
    with serve() as served:
        yield served


def statements(served: Served) -> list[str]:
    """What the app read, without the queue's local settings (`NO_JIT`, `BUDGET`: no row; the
    budget test below reads those)."""
    executed = served.app.state.database.connection.executed
    return [statement for statement, _ in executed if statement not in LOCAL_SETTINGS]


# ── GET /v1/staff/handoffs ───────────────────────────────────────────────────────────────────


def test_the_queue_is_one_page_of_items_without_text(served: Served) -> None:
    urgent = page_item_row(priority="urgent", reason="guard_error", id=UUID(int=1))
    floor = page_item_row(
        priority="urgent", reason="safety_floor_off", id=UUID(int=2), group_size=2
    )
    normal = page_item_row(id=UUID(int=3))
    language = page_item_row(priority="high", reason="not_covered_language", id=UUID(int=4))
    database = served.script(
        [staff_row()],
        [
            urgent,
            floor,
            normal,
            language,
            mark_row(id=UUID(int=1), reason="guard_error"),
            mark_row(id=UUID(int=2), reason="safety_floor_off"),
            mark_row(id=UUID(int=4), priority="high", reason="not_covered_language"),
        ],
        [urgent_row(2)],
        [unscreened_row(1)],
        [burst_row(urgent_groups=2, urgent_recent=1)],
    )

    response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert (body["next_cursor"], body["urgent_open"], body["unscreened_open"]) == (None, 2, 1)
    assert set(body) == {
        "items",
        "next_cursor",
        "urgent_open",
        "unscreened_open",
        "ahead_marks",
        "urgent_groups",
        "urgent_recent",
        "order",
    }
    # N5: the burst numbers beside the counts, in the same snapshot; never a key.
    assert (body["urgent_groups"], body["urgent_recent"]) == (2, 1)
    # M9 PR 6b: ids and numbers of the counted items, in the queue's order; never text.
    assert body["ahead_marks"] == [
        {"id": str(UUID(int=1)), "count": 1, "rank": 0},
        {"id": str(UUID(int=2)), "count": 1, "rank": 0},
        {"id": str(UUID(int=4)), "count": 1, "rank": 1},
    ]
    assert [set(item) for item in body["items"]] == [PAGE_ITEM_KEYS] * 4
    # N5: each item's place in its network's group, as the statement gave it.
    places = [(item["group_position"], item["group_size"]) for item in body["items"]]
    assert places == [(1, 1), (1, 2), (1, 1), (1, 1)]
    first, second, third, fourth = body["items"]
    # Unscreened at any priority (zara): a possible emergency, never plain "system".
    assert (fourth["system"], fourth["urgent_notice"]) == (True, LANGUAGE_NOTICE)
    # Never plain "system": an urgent system item carries its fixed reading; `system` stays true
    # (it is still left out of M11's precision).
    assert (first["system"], first["urgent_notice"]) == (True, GUARD_ERROR_NOTICE)
    assert (second["system"], second["urgent_notice"]) == (True, URGENT_SYSTEM_NOTICE)
    assert (third["system"], third["urgent_notice"]) == (False, None)
    assert (third["takes_label"], third["takes_reply"]) == (True, True)
    assert (first["takes_label"], first["takes_reply"]) == (False, False)
    assert database.opened == [BUSINESS, BUSINESS]  # the lookup, then the queue: the token's
    # One snapshot for the page, both counts, the marks (M9 PR 6b) and the burst numbers (N5);
    # the lookup is not one.
    assert database.snapshots == [False, True]
    # One transaction: the page and the marks (M9 PR 6b) in one statement under the fair order's
    # budget, then both counts (shesha, 2026-11-30) and the burst numbers (N5).
    assert statements(served)[1:] == [
        QUEUE.text,
        URGENT_OPEN.text,
        UNSCREENED_OPEN.text,
        URGENT_BURST.text,
    ]
    assert body["order"] == "fair"


@pytest.mark.parametrize(("bound", "budget_ms"), [(2.0, 1000), (1.5, 750), (3.0, 1500)])
def test_the_fair_reads_get_their_share_of_the_route_s_bound(bound: float, budget_ms: int) -> None:
    # N5's cost redesign: the budget comes from the route's own bound (the setting), so a page
    # served in arrival order after it still fits inside the bound; a bound other than the
    # default proves it is read, not assumed (the mutation pass's F14).
    with serve(widget_settings(handoff_store_timeout_seconds=bound)) as served:
        database = served.script(
            [staff_row()], [], [urgent_row()], [unscreened_row()], [burst_row()]
        )

        response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    budgets = [
        int(params["budget_ms"])
        for statement, params in database.connection.executed
        if statement == BUDGET.text
    ]
    assert budgets == [budget_ms] == [int(bound * FAIR_BUDGET_SHARE * 1000)]  # one statement


def test_a_page_past_the_fair_budget_is_served_in_arrival_order(served: Served) -> None:
    # Postgres cancels the fair read at its budget (57014): the same page in arrival order, its
    # marks too, flagged, with no group fields; the counts as always.
    cancelled = cancelled_at_budget()
    rows = [page_item_row(id=UUID(int=n), priority="urgent") for n in (1, 2)]
    database = served.script(
        [staff_row()],
        cancelled,
        rows,
        [mark_row(id=UUID(int=1))],
        [urgent_row(2)],
        [unscreened_row()],
        [burst_row(1, 2)],
    )

    response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["order"] == "arrival"
    assert [(item["group_position"], item["group_size"]) for item in body["items"]] == [
        (None, None),
        (None, None),
    ]
    assert statements(served)[1:] == [
        QUEUE.text,
        ARRIVAL_QUEUE.text,
        ARRIVAL_MARKS.text,
        URGENT_OPEN.text,
        UNSCREENED_OPEN.text,
        URGENT_BURST.text,
    ]
    assert database.connection.savepoints == ["begin", "rollback"]
    assert (body["urgent_open"], body["urgent_groups"]) == (2, 1)


def test_the_route_s_deadline_shortens_the_fair_read(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    # zara's re-review S2: the route passes its own deadline; with 0.8 s of the 2 s bound gone
    # (a clock 0.8 s ahead) the fair read gets the rest less the reserve, about 0.7 s, not 1 s.
    real = handoffs.loop_time
    monkeypatch.setattr(handoffs, "loop_time", lambda: real() + 0.8)
    database = served.script([staff_row()], [], [urgent_row()], [unscreened_row()], [burst_row()])

    response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    [budget] = [
        int(params["budget_ms"])
        for statement, params in database.connection.executed
        if statement == BUDGET.text
    ]
    assert 600 < budget <= 700


def test_a_fallback_logs_one_event_without_a_field(
    served: Served, caplog: pytest.LogCaptureFixture
) -> None:
    # zara's re-review N3: the runbook's trigger, once per request that fell back; no id, key,
    # count or value; an arrival walk's next page (it never tried) logs nothing.
    rows = [page_item_row(id=UUID(int=1), priority="urgent")]
    standard = vars(logging.makeLogRecord({})).keys() | {"message", "asctime", "taskName"}
    with caplog.at_level(logging.INFO, logger="vectapilot_api.staff"):
        served.script(
            [staff_row()],
            cancelled_at_budget(),
            rows,
            [],
            [urgent_row()],
            [unscreened_row()],
            [burst_row()],
        )
        first = served.client.get(QUEUE_PATH, headers=COOKIE)
        served.script([staff_row()], rows, [], [urgent_row()], [unscreened_row()], [burst_row()])
        cursor = f"v3.0.0.{10**15}.{UUID(int=1).hex}"
        nxt = served.client.get(QUEUE_PATH, params={"cursor": cursor}, headers=COOKIE)

    assert (first.status_code, nxt.status_code) == (200, 200), (first.text, nxt.text)
    assert (first.json()["order"], nxt.json()["order"]) == ("arrival", "arrival")
    [record] = [r for r in caplog.records if r.name == "vectapilot_api.staff"]
    assert record.getMessage() == FAIR_FALLBACK == "staff_queue_fair_fallback"
    assert record.levelno == logging.WARNING
    assert set(vars(record)) <= standard  # no field of its own


def test_a_fair_page_logs_nothing(served: Served, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="vectapilot_api.staff"):
        served.script([staff_row()], [], [urgent_row()], [unscreened_row()], [burst_row()])
        response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200 and response.json()["order"] == "fair"
    assert [r for r in caplog.records if r.name == "vectapilot_api.staff"] == []


def test_a_full_page_gives_the_next_cursor_and_the_filters_reach_the_query(
    served: Served,
) -> None:
    rows = [
        page_item_row(id=UUID(int=n), priority="high", group_position=n, group_size=3)
        for n in range(1, 4)
    ]
    database = served.script([staff_row()], rows, [urgent_row()], [unscreened_row()], [burst_row()])
    after = QueueCursor(1, 4, CREATED, UUID(int=9)).encode()

    response = served.client.get(
        QUEUE_PATH,
        params={"status": "claimed", "system": "false", "limit": 2, "cursor": after},
        headers=COOKIE,
    )

    assert response.status_code == 200, response.text
    # N5: the cursor carries the last row's `group_position` (2 of its network's 3).
    assert response.json()["next_cursor"] == QueueCursor(2, 2, CREATED, UUID(int=2)).encode()
    params = [item for item in database.connection.executed if item[0] not in LOCAL_SETTINGS][1][1]
    assert (params["statuses"], params["system"], params["limit"]) == (["claimed"], False, 3)
    assert (params["after_rank"], params["after_position"], params["after_id"]) == (
        1,
        4,
        UUID(int=9),
    )
    assert params["group_of"] is None


@pytest.mark.parametrize(
    "params",
    [
        {"status": MARKER},
        {"system": MARKER},
        {"limit": 0},
        {"limit": 101},
        {"cursor": MARKER},
        {"cursor": f"1.{'9' * 18}.{HANDOFF_ID.hex}"},
    ],
    ids=["status", "system", "limit 0", "limit 101", "cursor", "cursor too long"],
)
def test_a_bad_filter_is_a_422_that_echoes_nothing_and_reads_nothing(
    served: Served, params: dict[str, Any]
) -> None:
    database = served.script([staff_row()])

    response = served.client.get(QUEUE_PATH, params=params, headers=COOKIE)

    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text and "9" * 18 not in response.text
    assert statements(served) == [statements(served)[0]] and len(database.opened) == 1


@pytest.mark.parametrize(
    "retired",
    [
        *(f"{rank}.{'9' * 17}.{HANDOFF_ID.hex}" for rank in (1, 2, 3)),
        *(f"v2.{rank}.{'9' * 17}.{HANDOFF_ID.hex}" for rank in (0, 1, 2, 3)),
    ],
)
def test_a_retired_cursor_is_the_typed_invalid_cursor_and_reads_nothing(
    served: Served, retired: str
) -> None:
    # shesha, 2026-11-30: PR 3's first cursor ranked by priority alone. Continuing from one under
    # today's order would skip unscreened items nobody was shown, so it is refused with the one
    # typed 422 (the dashboard then reloads from page 1), never read as today's rank. Ledger N5:
    # so is `v2`, whose order had no network position (it would skip a network's first items).
    database = served.script([staff_row()])

    response = served.client.get(QUEUE_PATH, params={"cursor": retired}, headers=COOKIE)

    assert response.status_code == 422
    assert response.json() == {"detail": INVALID_CURSOR, "error": "invalid_cursor"}
    assert response.headers["cache-control"] == NO_STORE
    assert HANDOFF_ID.hex not in response.text
    assert len(statements(served)) == 1 and len(database.opened) == 1  # the lookup only


@pytest.mark.parametrize(
    "cursor",
    [
        f"v2.4.1.{HANDOFF_ID.hex}",
        f"v1.0.1.{HANDOFF_ID.hex}",
        f"0.1.{HANDOFF_ID.hex}",
        # Mutation probes M10 and M09 (the route's pattern searches, so its anchors matter here
        # and nowhere else): a cursor with a tail, and a retired one with 18 digits, are no form
        # this queue gave, so the closed `invalid_request`, never the typed `invalid_cursor`.
        f"v2.1.1.{HANDOFF_ID.hex}x",
        f"v2.1.1.{HANDOFF_ID.hex}.1",
        f"1.1.{HANDOFF_ID.hex}x",
        f"1.{'9' * 18}.{HANDOFF_ID.hex}",
        # N5's v3: a position of 00, with a leading zero or of 11 digits (0 alone is an arrival
        # page's, N5's cost redesign), and a v2 with 18 digits.
        f"v3.1.00.1.{HANDOFF_ID.hex}",
        f"v3.1.01.1.{HANDOFF_ID.hex}",
        f"v3.1.{'9' * 11}.1.{HANDOFF_ID.hex}",
        f"v2.1.{'9' * 18}.{HANDOFF_ID.hex}",
    ],
    ids=[
        "rank 4",
        "another version",
        "today's rank without the version",
        "a tail",
        "a fifth part",
        "a retired one with a tail",
        "a retired one with 18 digits",
        "position 00",
        "a position with a leading zero",
        "a position of 11 digits",
        "a v2 one with 18 digits",
    ],
)
def test_a_cursor_of_no_form_this_queue_gave_is_a_closed_422(served: Served, cursor: str) -> None:
    database = served.script([staff_row()])
    response = served.client.get(QUEUE_PATH, params={"cursor": cursor}, headers=COOKIE)
    assert response.status_code == 422
    assert response.json()["error"] == "invalid_request"
    assert HANDOFF_ID.hex not in response.text
    assert len(database.opened) == 1


EMPTY_PAGE: Final[dict[str, object]] = {
    "items": [],
    "next_cursor": None,
    "urgent_open": 0,
    "unscreened_open": 0,
    "ahead_marks": [],
    "urgent_groups": 0,
    "urgent_recent": 0,
    "order": "fair",
}


@pytest.mark.parametrize(
    "count", ["urgent_open", "unscreened_open", "urgent_groups", "urgent_recent"]
)
def test_a_negative_count_is_no_queue_page(count: str) -> None:
    # Mutation probe M07: `count(*)` is never negative, so only the model (and the OpenAPI schema
    # PR 5 reads) shows the bound.
    page = dict(EMPTY_PAGE)
    assert QueuePageResponse.model_validate(page).model_dump() == page
    with pytest.raises(ValidationError):
        QueuePageResponse.model_validate({**page, count: -1})


@pytest.mark.parametrize(
    "marks",
    [
        [{"id": str(UUID(int=n)), "count": 1, "rank": 0} for n in range(101)],
        [{"id": str(HANDOFF_ID), "count": 1, "rank": 2}],
        [{"id": str(HANDOFF_ID), "count": 0, "rank": 1}],
        [{"id": str(HANDOFF_ID), "count": 1, "rank": 1, "reason": "guard_error"}],
    ],
    ids=["more than AHEAD_MAX", "rank 2", "count 0", "text in a mark"],
)
def test_marks_out_of_bounds_are_no_queue_page(marks: list[dict[str, object]]) -> None:
    # M9 PR 6b: the bounds the dashboard's parser and the fixture guard rely on.
    page = EMPTY_PAGE | {"ahead_marks": marks[:100] if len(marks) > 100 else []}
    QueuePageResponse.model_validate(page)
    with pytest.raises(ValidationError):
        QueuePageResponse.model_validate({**page, "ahead_marks": marks})


PAGE_ITEM: Final[dict[str, object]] = {
    "id": str(HANDOFF_ID),
    "status": "open",
    "priority": "urgent",
    "reason": "safety",
    "origin": "turn",
    "system": False,
    "urgent_notice": None,
    "takes_label": True,
    "takes_reply": False,
    "intent": None,
    "count": 1,
    "channel": "web",
    "ui_language": "en",
    "created_at": CREATED.isoformat(),
    "raised_at": None,
    "pressed_at": None,
    "claimed_by": None,
    "claimed_at": None,
    "resolved_at": None,
    "expires_at": CREATED.isoformat(),
    "group_position": 1,
    "group_size": 1,
}


@pytest.mark.parametrize(
    "change",
    [
        {"group_position": 0},
        {"group_size": 0},
        {"client_group": "0123456789abcdef"},
    ],
    ids=["position 0", "size 0", "a network key"],
)
def test_a_page_item_has_a_place_from_1_and_never_a_key(change: dict[str, object]) -> None:
    # N5: the model is closed: a key in an item is no queue page, whatever its value.
    QueuePageResponse.model_validate(EMPTY_PAGE | {"items": [PAGE_ITEM]})
    with pytest.raises(ValidationError):
        QueuePageResponse.model_validate(EMPTY_PAGE | {"items": [PAGE_ITEM | change]})


def test_a_group_page_reads_its_anchor_first_and_passes_it_to_the_queue(served: Served) -> None:
    # N5 (`?group_of=<id>`): the anchor by business and id, in the same snapshot, then the page
    # with `group_of`, the counts, the marks and the burst numbers.
    rows = [page_item_row(id=UUID(int=n), priority="urgent", group_size=2) for n in (1, 2)]
    database = served.script(
        [staff_row()],
        [SimpleNamespace(id=HANDOFF_ID)],
        rows,
        [urgent_row(2)],
        [unscreened_row()],
        [burst_row(1, 2)],
    )

    response = served.client.get(QUEUE_PATH, params={"group_of": str(HANDOFF_ID)}, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert statements(served)[1:] == [
        GROUP_ANCHOR.text,
        QUEUE.text,
        URGENT_OPEN.text,
        UNSCREENED_OPEN.text,
        URGENT_BURST.text,
    ]
    executed = [item for item in database.connection.executed if item[0] not in LOCAL_SETTINGS]
    assert executed[1][1] == {"business_id": BUSINESS, "handoff_id": HANDOFF_ID}
    assert executed[2][1]["group_of"] == HANDOFF_ID
    assert database.snapshots == [False, True]  # the anchor inside the page's snapshot
    assert [item["group_size"] for item in response.json()["items"]] == [2, 2]


def test_a_group_of_no_hand_off_of_this_business_is_the_one_404_and_reads_no_page(
    served: Served,
) -> None:
    # N5: unknown, another business's (the session's business is the only one read) or expired:
    # one answer, before any page, count or mark is read.
    served.script([staff_row()], [])

    response = served.client.get(QUEUE_PATH, params={"group_of": str(HANDOFF_ID)}, headers=COOKIE)

    assert response.status_code == 404
    assert response.json() == {
        "detail": "there is no hand-off with this id",
        "error": "handoff_not_found",
    }
    assert response.headers["cache-control"] == NO_STORE
    assert statements(served)[1:] == [GROUP_ANCHOR.text]


def test_a_group_of_that_is_no_uuid_is_a_closed_422_that_reads_nothing(served: Served) -> None:
    database = served.script([staff_row()])
    response = served.client.get(QUEUE_PATH, params={"group_of": MARKER}, headers=COOKIE)
    assert response.status_code == 422
    assert response.json()["error"] == "invalid_request"
    assert MARKER not in response.text
    assert len(database.opened) == 1


# ── GET /v1/staff/handoffs/{id} ──────────────────────────────────────────────────────────────


def test_the_detail_carries_the_texts_and_the_sessions_actions_read_only(served: Served) -> None:
    database = served.script(
        [staff_row()],
        [detail_row(priority="urgent", reason="guard_error")],
        [action_row(), action_row(state="executed", result={"ticket_id": str(UUID(int=7))})],
    )

    response = served.client.get(DETAIL_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert set(body) == DETAIL_KEYS
    assert body["message_masked"] == "My dog ate chocolate, call [PHONE]"
    assert body["guidance_shown"][-1] == "Do not wait for a reply in the chat."
    assert body["urgent_notice"] == GUARD_ERROR_NOTICE
    assert [set(action) for action in body["actions"]] == [ACTION_KEYS, ACTION_KEYS]
    assert [action["state"] for action in body["actions"]] == ["pending", "executed"]
    assert body["actions"][1]["result"] == {"ticket_id": str(UUID(int=7))}
    # No tool configuration in these settings: no summary (never a raw argument instead).
    assert [action["summary"] for action in body["actions"]] == [None, None]
    for forbidden in ("confirm_token", "arguments", "customer_ref", "Bella"):
        assert forbidden not in response.text, forbidden
    (detail, detail_params), (actions, action_params) = database.connection.executed[1:]
    assert (detail, detail_params) == (
        DETAIL.text,
        {"business_id": BUSINESS, "handoff_id": HANDOFF_ID},
    )
    assert actions == ACTIONS.text
    assert action_params["customer_ref"] == customer_ref_for(CUSTOMER_SESSION_ID)  # S4


def test_with_tools_the_detail_renders_each_summary_by_its_template() -> None:
    with serve(widget_settings(tools_config_dir=SANDBOX_DIR)) as served:
        served.script(
            [staff_row()],
            [detail_row()],
            [action_row(), action_row(tool="book", arguments={"slot_id": "S-17"})],
            [slot_row()],
        )
        response = served.client.get(DETAIL_PATH, headers=COOKIE)
        executed = statements(served)

    assert response.status_code == 200, response.text
    ticket, booking = (action["summary"] for action in response.json()["actions"])
    assert ticket.startswith("Send a message to staff (Something else).")
    assert booking.startswith("Book Vaccinations on Tuesday 1 December 2026 at 09:30")
    assert executed[-1] == SLOT.text


def test_an_unknown_or_other_business_or_expired_hand_off_is_the_one_404(served: Served) -> None:
    served.script([staff_row()], [])
    response = served.client.get(DETAIL_PATH, headers=COOKIE)

    assert response.status_code == 404
    assert response.json()["error"] == "handoff_not_found"
    assert response.headers["cache-control"] == NO_STORE
    assert len(statements(served)) == 2  # no actions read for a hand-off that is not there


def test_a_handoff_id_that_is_not_a_uuid_is_a_422_that_echoes_nothing(served: Served) -> None:
    served.script([staff_row()])
    response = served.client.get(f"{QUEUE_PATH}/{MARKER}", headers=COOKIE)
    assert response.status_code == 422 and MARKER not in response.text


# ── POST .../claim ───────────────────────────────────────────────────────────────────────────


def test_a_claim_is_one_update_and_answers_the_item(served: Served) -> None:
    claimed = item_row(status="claimed", claimed_by=STAFF_ID, claimed_at=CREATED)
    database = served.script([staff_row()], [claimed])

    response = served.client.post(CLAIM_PATH, headers=WRITE)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    assert set(response.json()) == ITEM_KEYS
    assert (response.json()["status"], response.json()["claimed_by"]) == ("claimed", str(STAFF_ID))
    (statement, params) = database.connection.executed[1]
    assert statement == CLAIM.text
    assert database.snapshots == [False, False]  # a write is never in a read-only snapshot
    assert params == {"business_id": BUSINESS, "handoff_id": HANDOFF_ID, "staff_id": STAFF_ID}


@pytest.mark.parametrize(
    ("found", "status", "error"),
    [([state_row()], 409, "already_claimed"), ([], 404, "handoff_not_found")],
    ids=["lost the race", "unknown"],
)
def test_a_claim_that_updated_nothing_is_a_typed_refusal(
    served: Served, found: list[object], status: int, error: str
) -> None:
    served.script([staff_row()], [], found)

    response = served.client.post(CLAIM_PATH, headers=WRITE)

    assert (response.status_code, response.json()["error"]) == (status, error)
    assert response.headers["cache-control"] == NO_STORE
    assert statements(served)[1:] == [CLAIM.text, HANDOFF_STATE.text]


# ── POST .../resolve ─────────────────────────────────────────────────────────────────────────


def resolve(served: Served, body: object, **headers: str) -> httpx2.Response:
    """`body` with `seen_count` 1 unless it names its own (or is not an object)."""
    sent = {"seen_count": 1, **body} if isinstance(body, dict) else body
    return served.client.post(RESOLVE_PATH, json=sent, headers={**WRITE, **headers})


def test_a_resolve_with_a_label_and_a_reply_is_one_update(served: Served) -> None:
    resolved = item_row(status="resolved", resolved_at=CREATED, claimed_by=STAFF_ID)
    database = served.script([staff_row()], [resolved])

    response = resolve(
        served, {"label": "needed", "reply": "We have called you back.", "seen_count": 4}
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "resolved"
    statement, params = database.connection.executed[1]
    assert statement == RESOLVE.text
    assert params == {
        "business_id": BUSINESS,
        "handoff_id": HANDOFF_ID,
        "staff_id": STAFF_ID,
        "seen_count": 4,
        "label": "needed",
        "reply": "We have called you back.",
    }


@pytest.mark.parametrize(
    ("body", "state", "status", "error"),
    [
        ({}, state_row(), 422, "label_required"),
        ({"label": "needed"}, state_row(reason="guard_error"), 422, "label_refused"),
        ({"label": "unsure"}, state_row(origin="button"), 422, "label_refused"),
        (
            {"label": "needed", "reply": "Hello"},
            state_row(priority="urgent", reason="safety"),
            422,
            "reply_not_shown",
        ),
        ({"label": "needed"}, state_row(status="open", claimed_by=None), 409, "not_claimed"),
        ({"label": "needed"}, state_row(claimed_by=UUID(int=5)), 409, "not_claimed"),
        (
            {"label": "not_needed"},
            state_row(handoff_count=2, reason="safety"),
            409,
            "handoff_changed",
        ),
        ({"label": "needed"}, state_row(), 409, "handoff_changed"),
    ],
    ids=[
        "a decision without a label",
        "a label on a system row",
        "a label on a button row",
        "a reply nobody will read",
        "not claimed",
        "claimed by another member",
        "raised since it was read",
        "changed in between",
    ],
)
def test_a_resolve_that_updated_nothing_names_the_rule_it_broke(
    served: Served, body: dict[str, str], state: object, status: int, error: str
) -> None:
    served.script([staff_row()], [], [state])

    response = resolve(served, body)

    assert (response.status_code, response.json()["error"]) == (status, error)
    assert response.headers["cache-control"] == NO_STORE
    assert "Hello" not in response.text
    assert statements(served)[1:] == [RESOLVE.text, HANDOFF_STATE.text]


@pytest.mark.parametrize(
    "body",
    [
        {"label": "needed", "seen_count": 0},
        {"label": "needed", "seen_count": 2**31},
        {"label": "needed", "seen_count": "1"},
        {"label": "needed", "seen_count": None},
    ],
    ids=["zero", "over int4", "a string", "null"],
)
def test_a_seen_count_that_is_not_a_count_is_a_422_that_reads_nothing(
    served: Served, body: dict[str, object]
) -> None:
    database = served.script([staff_row()])
    response = resolve(served, body)
    assert response.status_code == 422, response.text
    assert len(database.connection.executed) == 1  # the lookup only


def test_a_resolve_without_its_seen_count_is_a_422(served: Served) -> None:
    served.script([staff_row()])
    response = served.client.post(RESOLVE_PATH, json={"label": "needed"}, headers=WRITE)
    assert response.status_code == 422
    assert response.json()["problems"] == [{"loc": ["body", "seen_count"], "type": "missing"}]


@pytest.mark.parametrize(
    "body",
    [
        {"label": "needed", "business_id": "sunrise-clinic"},
        {"label": "needed", "staff_id": str(STAFF_ID)},
        {"label": "needed", MARKER: MARKER},
    ],
    ids=["business_id", "staff_id", "anything else"],
)
def test_a_resolve_body_with_any_other_field_is_a_422_that_echoes_nothing(
    served: Served, body: dict[str, str]
) -> None:
    served.script([staff_row()])
    response = resolve(served, body)

    assert response.status_code == 422
    assert response.json()["problems"] == [
        {"loc": ["body", UNKNOWN_KEY], "type": "extra_forbidden"}
    ]
    for value in (*body, *body.values()):
        if value not in ("label", "needed", "seen_count", 1):
            assert value not in response.text


@pytest.mark.parametrize(
    "reply",
    ["", "   ", f"{MARKER}\x00", f"{MARKER}‮", "x" * 2_001, {"text": MARKER}],
    ids=["empty", "blank", "NUL", "a bidi override", "over the bound", "not text"],
)
def test_a_reply_that_is_not_plain_text_is_a_422_that_echoes_nothing(
    served: Served, reply: object
) -> None:
    served.script([staff_row()])
    response = resolve(served, {"label": "needed", "reply": reply})

    assert response.status_code == 422
    assert MARKER not in response.text and "xxxx" not in response.text


@pytest.mark.parametrize("character", ["\r", "\x0b", "\x0c", "\x85"])
def test_a_reply_has_no_control_character_but_a_line_break_and_a_tab(character: str) -> None:
    # Mutation probe M04: among the controls only "\n" and "\t" pass (and ZWNJ, ZWJ).
    with pytest.raises(ValidationError):
        ResolveRequest(seen_count=1, reply=f"We called you.{character}Bye")


def test_a_reply_may_hold_lines_tabs_and_the_joiners_hindi_and_telugu_need(
    served: Served,
) -> None:
    reply = "नमस्ते\nక్ష‌మ\tధన్యవాదాలు‍"
    served.script([staff_row()], [item_row(status="resolved", resolved_at=CREATED)])
    response = resolve(served, {"label": "needed", "reply": reply})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("label", [MARKER, "NEEDED", ""])
def test_a_label_outside_the_three_is_a_422(served: Served, label: str) -> None:
    served.script([staff_row()])
    response = resolve(served, {"label": label})
    assert response.status_code == 422 and (not label or label not in response.text)


# ── S5 on every non-GET route; the one 401; the header; S14 ──────────────────────────────────

NON_GET: Final = [CLAIM_PATH, RESOLVE_PATH]


@pytest.mark.parametrize("path", NON_GET)
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no Origin"),
        pytest.param({"origin": "https://evil.example"}, id="another site"),
        pytest.param({"origin": "null"}, id="an opaque origin"),
        pytest.param({**SAME_ORIGIN, "sec-fetch-site": "cross-site"}, id="a cross-site fetch"),
        pytest.param({**SAME_ORIGIN, "sec-fetch-site": "same-site"}, id="a same-site fetch"),
    ],
)
def test_csrf_another_origin_is_a_403_before_the_lookup(
    served: Served, path: str, headers: dict[str, str]
) -> None:
    response = served.client.post(path, json={"label": "needed"}, headers={**headers, **COOKIE})

    assert response.status_code == 403
    assert response.json() == {"detail": CROSS_SITE_REFUSED, "error": "cross_site_refused"}
    assert response.headers["cache-control"] == NO_STORE
    assert served.app.state.database.opened == []


@pytest.mark.parametrize("path", NON_GET)
@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b'{"label": "needed"}', "text/plain"),
        (b"label=needed", "application/x-www-form-urlencoded"),
        (b"--b\r\n\r\n--b--\r\n", "multipart/form-data; boundary=b"),
    ],
    ids=["text/plain", "a form", "multipart"],
)
def test_csrf_a_simple_request_body_is_a_415_before_the_lookup(
    served: Served, path: str, content: bytes, content_type: str
) -> None:
    response = served.client.post(
        path, content=content, headers={**WRITE, "content-type": content_type}
    )

    assert response.status_code == 415
    assert response.json() == {"detail": JSON_ONLY, "error": "json_only"}
    assert served.app.state.database.opened == []


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", QUEUE_PATH), ("GET", DETAIL_PATH), ("POST", CLAIM_PATH), ("POST", RESOLVE_PATH)],
)
def test_without_a_cookie_every_route_is_the_one_401(
    served: Served, method: str, path: str
) -> None:
    kwargs: dict[str, Any] = {"json": {"label": "needed"}} if path == RESOLVE_PATH else {}
    response = served.client.request(method, path, headers=SAME_ORIGIN, **kwargs)

    assert response.json() == UNAUTHORIZED_BODY
    assert response.headers["cache-control"] == NO_STORE
    assert "www-authenticate" not in response.headers
    assert served.app.state.database.opened == []


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", QUEUE_PATH), ("GET", DETAIL_PATH), ("POST", CLAIM_PATH), ("POST", RESOLVE_PATH)],
)
def test_the_business_header_is_a_400_first(served: Served, method: str, path: str) -> None:
    response = served.client.request(
        method, path, headers={**WRITE, "X-Business-Id": BUSINESS}, json={"label": "needed"}
    )

    assert response.status_code == 400
    assert response.json()["error"] == "business_header_refused"
    assert served.app.state.database.opened == []


ADMIN_ROUTES: Final[frozenset[tuple[str, str]]] = frozenset(
    {("POST", "/v1/staff/extractions"), ("GET", "/v1/staff/metrics")}
)
"""The staff routes only an admin may use (P2): part 3b's upload (`POST /v1/staff/extractions`,
cut 3) and M9 PR 6's metrics (`GET /v1/staff/metrics`, D9 (a)). The dependency's own 403 is also
pinned on a probe route (`tests/auth/test_dependencies.py`, `ADMIN_PROBE`)."""
PDF_BODY: Final = {"content-type": "application/pdf"}
"""What the upload's CSRF check (`require_same_origin_pdf`) wants before the session is read."""


def test_a_reviewer_on_every_admin_route_is_a_403_role_refused(served: Served) -> None:
    admin = {key for key, role in ROUTE_ROLES.items() if role is StaffRole.ADMIN}
    assert admin == ADMIN_ROUTES  # a new admin route must be listed, and so is checked below
    for method, path in sorted(admin):
        database = served.script([staff_row(role="reviewer")])
        response = served.client.request(
            method, path, params={"kind": "referral_letter"}, headers={**WRITE, **PDF_BODY}
        )
        assert (response.status_code, response.json()["error"]) == (403, "role_refused"), path
        assert len(database.connection.executed) == 1  # the lookup only: nothing read or stored
    queue = {key for key, role in ROUTE_ROLES.items() if key[1].startswith(QUEUE_PATH)}
    assert queue and all(ROUTE_ROLES[key] is StaffRole.REVIEWER for key in queue)


@pytest.mark.parametrize("role", ["reviewer", "admin"])
def test_a_reviewer_and_an_admin_may_work_the_queue(served: Served, role: str) -> None:
    served.script([staff_row(role=role)], [], [urgent_row()], [unscreened_row()], [burst_row()])
    response = served.client.get(QUEUE_PATH, headers=COOKIE)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("method", "path", "script"),
    [
        ("GET", QUEUE_PATH, OperationalError("SELECT", {}, OSError("zqxmarker"))),
        ("GET", DETAIL_PATH, OperationalError("SELECT", {}, OSError("zqxmarker"))),
        ("POST", CLAIM_PATH, OperationalError("UPDATE", {}, OSError("zqxmarker"))),
        ("POST", RESOLVE_PATH, OperationalError("UPDATE", {}, OSError("zqxmarker"))),
    ],
)
def test_a_store_call_that_cannot_run_is_the_typed_503_and_logs_the_class_only(
    served: Served,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
    script: BaseException,
) -> None:
    served.script([staff_row()], script)
    with caplog.at_level(logging.WARNING, logger="vectapilot_api.staff"):
        response = served.client.request(method, path, headers=WRITE, json=RESOLVE_BODY)

    assert response.status_code == 503
    assert response.json()["error"] == "handoff_store_unavailable"
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text
    [record] = [r for r in caplog.records if r.name == "vectapilot_api.staff"]
    assert (record.getMessage(), record.__dict__["reason"]) == (STORE_FAILED, "OperationalError")
    assert MARKER not in json.dumps(record.__dict__, default=str)


class HangingQueue:
    """A `StaffQueue` whose every call waits forever (a database that never answers)."""

    async def _hang(self, *args: object, **kwargs: object) -> Any:
        await asyncio.Event().wait()

    page = detail = claim = resolve = _hang


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", QUEUE_PATH), ("GET", DETAIL_PATH), ("POST", CLAIM_PATH), ("POST", RESOLVE_PATH)],
)
def test_a_hung_store_call_ends_at_the_store_bound(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve(widget_settings(handoff_store_timeout_seconds=0.05)) as served:
        served.app.dependency_overrides[get_staff_queue] = HangingQueue
        served.script([staff_row()])
        response = served.client.request(method, path, headers=WRITE, json=RESOLVE_BODY)

    assert response.status_code == 503
    assert response.json()["error"] == "handoff_store_unavailable"


def test_each_store_call_is_bounded_by_handoff_store_timeout_seconds() -> None:
    # Mutation probe Q06: read the bound itself, so a bound that ignores the setting fails at
    # once, not after the hung-store test's hour.
    from types import SimpleNamespace
    from typing import cast

    from fastapi import Request

    from vectapilot_api.staff import queue, review

    settings = SimpleNamespace(handoff_store_timeout_seconds=0.123)
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    request = cast(Request, SimpleNamespace(app=app))
    assert queue._bound(request) == 0.123
    assert review._bound(request) == 0.123


def test_detail_claim_and_resolve_read_pending_actions_only_through_the_actions_view(
    served: Served,
) -> None:
    # leo's PR 3 review: whatever module a staff route reaches, the only statement it sends that
    # names `pending_actions` is the actions view's read (the inventory's scan is text only).
    served.script(
        [staff_row()],
        [detail_row()],
        [action_row()],
        [staff_row()],
        [item_row(status="claimed", claimed_by=STAFF_ID)],
        [staff_row()],
        [item_row(status="resolved", resolved_at=CREATED)],
    )

    shown = served.client.get(DETAIL_PATH, headers=COOKIE)
    claimed = served.client.post(CLAIM_PATH, headers=WRITE)
    resolved = resolve(served, {"label": "needed"})

    assert [r.status_code for r in (shown, claimed, resolved)] == [200, 200, 200]
    sent = statements(served)
    naming = [statement for statement in sent if "pending_actions" in statement]
    assert naming == [ACTIONS.text]  # exactly one read, and the positive control
    assert {CLAIM.text, RESOLVE.text} <= set(sent)
