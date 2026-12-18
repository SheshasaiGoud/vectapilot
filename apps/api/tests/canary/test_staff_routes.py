"""The staff hand-off queue through its real routes (M8 PR 3, part 3a; S1, S5, S17, D7 (a), D11,
ADR 0016 W2). Integration only, under tests/canary/ so the canary gate's no-skip rule covers
them. Against Postgres as the app role, on two planted businesses (`test_sessions.plant`, with
migration 0009's bait: both hold the same hand-off id on the same widget session, so the same
S4 `customer_ref`) plus one pending action per business for that session (planted here), served
by `tests.canary.widget.served_widgets`:

- **Staff A against B:** A's queue, detail and actions view show A's rows only (B's bait has the
  same id); A's claim and resolve change A's row only, B's stays byte for byte; A's cookie with
  B's prefix is the one 401.
- **The claim race:** two claims of one row, both seen waiting on its row lock
  (`until_waiting`, never a sleep): exactly one 200 and one 409, one `claimed_by`.
- **Never hidden:** an urgent `guard_error` item is in the queue under every `status` and
  `system` filter combination, read as "Safety check could not run" and never as plain
  "system"; a high `guard_error` and a high `not_covered_language` (unscreened, zara's PR 3
  review) under every `system` filter, each with its reading; a normal system item next to them
  is filtered (the positive control).
- **Paging (zara's PR 3 review):** a row raised to urgent behind the cursor is missing from the
  next page and counted in its `urgent_open`; a walk one item at a time gives every row once, in
  the single read's order (`queue_rank`'s, unscreened rows of every priority among them), under
  all 12 filter combinations.
- **Unscreened below urgent (shesha, 2026-11-30):** a high and a normal unscreened item created
  after a page's worth of high and normal items reach page 1, right after the urgent items, and
  are counted in `unscreened_open`; the count takes claimed items, never resolved or urgent ones
  (an urgent unscreened item is in `urgent_open` only) nor another business's, and ignores the
  cursor and both filters; no filter hides an unresolved one (the list agrees with the count).
  One created, or raised by S17, behind the cursor is missing from the next page and counted
  beside it, and a raise out of rank 1 (to `safety`) lowers the count; S17 never overwrites an
  unscreened row with a screened one at equal priority (zara's and noah's reviews of
  `m8/staff-unscreened`); neither count takes an expired row, on either role's connection.
- **The marks (M9 PR 6b, Z5):** with page 1 all urgent, an unscreened item beyond it resolved
  while another arrives leaves both counts and page 1 as they were; `ahead_marks` shows the
  arrival, holds exactly the counted rows in the queue's order under any filter, and only the
  business's own.
- **A stale resolve (zara's PR 3 review):** a resolve sent with the `count` read before S17
  raised the claimed row to an urgent `safety` row is 409 `handoff_changed` and changes nothing.
- **The label rule both ways:** a decision row a turn made needs a label (422 without, 200 with),
  a system row and a button row refuse one (422 with, 200 without), and the stored rows agree.
- **The actions view:** no `confirm_token_sha256`, `arguments`, id or customer key anywhere,
  and none of the action's text or hash in the body; with tool configuration (leo's PR 3
  review), a ticket's summary masked and each slot read from its own business, with a red proof
  for `SLOT`'s and `BOOKING_SLOT`'s business clauses on the owner's connection; the detail,
  claim and resolve leave both businesses' pending actions as they were.
- **CSRF (S5) on a real write:** a claim from another origin is a 403 and claims nothing.

Every planted business is removed afterwards (the actions and sandbox rows planted here, then
`sessions.SESSION_UPROOT`).
"""

import asyncio
import secrets
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final
from uuid import UUID

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.actions.db import RACE_BUDGET_S, until_waiting
from tests.canary.checks import Planted
from tests.canary.sessions import (
    BAIT_HANDOFF_ID,
    BAIT_STAFF_ID,
    BAIT_WIDGET_SESSION_ID,
    SESSION_UPROOT,
    Purpose,
    bait_token,
)
from tests.canary.test_sessions import app_url, owner_url, plant
from tests.canary.widget import ORIGIN, SAME_ORIGIN, served_tool_widgets, served_widgets
from tests.conftest import integration
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.dependencies import UNAUTHORIZED
from vectapilot_api.auth.store import SessionKind, customer_ref_for, insert_session
from vectapilot_api.auth.tokens import make_token, parse_token
from vectapilot_api.db import business_transaction
from vectapilot_api.handoffs import store as handoff_store
from vectapilot_api.handoffs.store import NewHandoff, Origin
from vectapilot_api.intents.policy import Priority
from vectapilot_api.staff import actions as staff_actions
from vectapilot_api.staff.handoffs import (
    GUARD_ERROR_NOTICE,
    LANGUAGE_NOTICE,
    queue_page,
    queue_rank,
)

pytestmark = [integration, pytest.mark.anyio]

UNAUTHORIZED_BODY: Final = {"detail": UNAUTHORIZED, "error": "unauthorized"}
TICKET_HASH: Final = "d" * 64
PLANT_ACTION: Final = text(
    "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
    " confirm_token_sha256, status, expires_at)"
    " VALUES (:b, 'create_ticket', jsonb_build_object('category', 'canary', 'summary',"
    " CAST(:canary AS text)), :customer_ref, :token_sha256, 'pending',"
    " now() + interval '15 minutes')"
)
"""One pending ticket for the widget bait session, its text the business's canary (as
`test_leakage.OWNER_PLANT`), so the actions view has a row to show or leak."""
FORBIDDEN_KEYS: Final = frozenset(
    {"confirm_token_sha256", "confirm_token", "arguments", "customer_ref", "id", "trace_id"}
)
"""No key of the actions view (the plan's list only; leo)."""
STATUSES: Final = (None, "open", "claimed", "resolved")
SYSTEMS: Final = (None, "true", "false")


@pytest.fixture
async def owner_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def app_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(app_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def planted(
    owner_engine: AsyncEngine, app_engine: AsyncEngine
) -> AsyncIterator[tuple[Planted, Planted]]:
    seeded: list[Planted] = []
    try:
        for letter in "ab":
            business = await plant(owner_engine, app_engine, letter)
            seeded.append(business)
            async with business_transaction(owner_engine, business.business_id) as connection:
                await connection.execute(
                    PLANT_ACTION,
                    {
                        "b": business.business_id,
                        "canary": business.canary,
                        "customer_ref": customer_ref_for(BAIT_WIDGET_SESSION_ID),
                        "token_sha256": TICKET_HASH,
                    },
                )
        yield seeded[0], seeded[1]
    finally:
        for business in seeded:
            async with business_transaction(owner_engine, business.business_id) as connection:
                for statement in (
                    text("DELETE FROM pending_actions WHERE business_id = :b"),
                    text("DELETE FROM sandbox_bookings WHERE business_id = :b"),
                    text("DELETE FROM sandbox_slots WHERE business_id = :b"),
                    *SESSION_UPROOT,
                    text("DELETE FROM businesses WHERE business_id = :b"),
                ):
                    await connection.execute(statement, {"b": business.business_id})


def cookie(token: str) -> dict[str, str]:
    return {"cookie": f"{STAFF_COOKIE}={token}"}


def staff(business: Planted) -> dict[str, str]:
    """`business`'s live bait staff session (a reviewer, `BAIT_STAFF_ID`)."""
    return cookie(bait_token(business.business_id, Purpose.STAFF))


def edited(mine: Planted, other: Planted) -> str:
    """`mine`'s staff token with `other`'s business prefix (S3: not found there)."""
    secret = bait_token(mine.business_id, Purpose.STAFF).rpartition(".")[2]
    return f"{other.business_id}.{secret}"


def queue(client: TestClient, who: dict[str, str], **params: str) -> httpx2.Response:
    client.cookies.clear()
    return client.get("/v1/staff/handoffs", params=params, headers=who)


def detail(client: TestClient, who: dict[str, str], handoff_id: Any) -> httpx2.Response:
    client.cookies.clear()
    return client.get(f"/v1/staff/handoffs/{handoff_id}", headers=who)


def claim(
    client: TestClient, who: dict[str, str], handoff_id: Any, **headers: str
) -> httpx2.Response:
    client.cookies.clear()
    return client.post(
        f"/v1/staff/handoffs/{handoff_id}/claim", headers={**SAME_ORIGIN, **who, **headers}
    )


def resolve(
    client: TestClient, who: dict[str, str], handoff_id: Any, body: dict[str, object]
) -> httpx2.Response:
    """A resolve of the version read with `count` 1 (every row here before any raise), unless
    `body` names its own `seen_count`."""
    client.cookies.clear()
    return client.post(
        f"/v1/staff/handoffs/{handoff_id}/resolve",
        json={"seen_count": 1, **body},
        headers={**SAME_ORIGIN, **who},
    )


async def handoff_rows(engine: AsyncEngine, business_id: str) -> list[dict[str, Any]]:
    """Every hand-off of `business_id`, as the owner, by id."""
    async with business_transaction(engine, business_id) as connection:
        result = await connection.execute(
            text("SELECT * FROM handoffs WHERE business_id = :b ORDER BY id"), {"b": business_id}
        )
        return [dict(row._mapping) for row in result]


async def action_rows(engine: AsyncEngine, business_id: str) -> list[dict[str, Any]]:
    """Every pending action of `business_id`, every column, as the owner, by id."""
    async with business_transaction(engine, business_id) as connection:
        result = await connection.execute(
            text("SELECT * FROM pending_actions WHERE business_id = :b ORDER BY id"),
            {"b": business_id},
        )
        return [dict(row._mapping) for row in result]


def keys_of(node: object) -> Iterator[str]:
    """Every key anywhere in a JSON value."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from keys_of(value)
    elif isinstance(node, list):
        for item in node:
            yield from keys_of(item)


async def new_handoff(
    engine: AsyncEngine,
    business_id: str,
    *,
    priority: str,
    reason: str,
    origin: Origin = Origin.TURN,
) -> UUID:
    """A new customer session of `business_id` and one hand-off on it, through the app role's own
    statements (`auth.store.insert_session`, `handoffs.store`); the hand-off's id."""
    async with business_transaction(engine, business_id) as connection:
        session = await insert_session(
            connection,
            parse_token(make_token(business_id)),
            kind=SessionKind.CUSTOMER,
            lifetime_s=3600,
            ui_language="en",
        )
        handoff = NewHandoff(
            business_id=business_id,
            session_id=session.session_id,
            trace_id=secrets.token_hex(16),
            origin=origin,
            reason=HandoffReason(reason),
            priority=Priority(priority),
            intent=None,
            ui_language="en",
            guidance_shown=(),
            message_masked=None,
            retention_days=30,
        )
        store = (
            handoff_store.press_button if origin is Origin.BUTTON else handoff_store.store_handoff
        )
        stored = await store(connection, handoff)
    return stored.id


async def raise_handoff(
    engine: AsyncEngine, business_id: str, handoff_id: UUID, *, priority: str, reason: str
) -> None:
    """S17 on `handoff_id`'s session, through the app role's own store: a new hand-off of
    `priority` and `reason` (a raise when it ranks higher; `count` plus one either way)."""
    async with business_transaction(engine, business_id) as connection:
        session_id = await connection.scalar(
            text("SELECT session_id FROM handoffs WHERE business_id = :b AND id = :id"),
            {"b": business_id, "id": handoff_id},
        )
        assert isinstance(session_id, UUID), "no such hand-off"
        stored = await handoff_store.store_handoff(
            connection,
            NewHandoff(
                business_id=business_id,
                session_id=session_id,
                trace_id=secrets.token_hex(16),
                origin=Origin.TURN,
                reason=HandoffReason(reason),
                priority=Priority(priority),
                intent=None,
                ui_language="en",
                guidance_shown=(),
                message_masked=None,
                retention_days=30,
            ),
        )
    assert stored.id == handoff_id  # the session's open row, not a new one


# ── Staff A against B ────────────────────────────────────────────────────────────────────────


async def test_each_businesss_staff_sees_only_its_own_queue_detail_and_actions(
    planted: tuple[Planted, Planted],
) -> None:
    a, b = planted
    with served_widgets([a.business_id, b.business_id]) as client:
        pages = {p.business_id: queue(client, staff(p)) for p in planted}
        details = {p.business_id: detail(client, staff(p), BAIT_HANDOFF_ID) for p in planted}
        moved = detail(client, cookie(edited(a, b)), BAIT_HANDOFF_ID)

    for mine, other in ((a, b), (b, a)):
        page, found = pages[mine.business_id], details[mine.business_id]
        assert page.status_code == 200 and found.status_code == 200, (page.text, found.text)
        assert [item["id"] for item in page.json()["items"]] == [str(BAIT_HANDOFF_ID)]
        body = found.json()
        assert (body["message_masked"], body["guidance_shown"]) == (mine.canary, [mine.canary])
        for marker in (other.canary, other.business_id):
            assert marker not in page.text and marker not in found.text
        [action] = body["actions"]  # the session's own action, in this business only
        assert (action["tool"], action["state"]) == ("create_ticket", "pending")
    assert (moved.status_code, moved.json()) == (401, UNAUTHORIZED_BODY)


async def test_a_claim_and_a_resolve_change_their_own_business_only(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, b = planted
    before_b = await handoff_rows(owner_engine, b.business_id)
    actions_before = [await action_rows(owner_engine, p.business_id) for p in planted]
    with served_widgets([a.business_id, b.business_id]) as client:
        shown = detail(client, staff(a), BAIT_HANDOFF_ID)
        claimed = claim(client, staff(a), BAIT_HANDOFF_ID)
        after_claim_b = await handoff_rows(owner_engine, b.business_id)
        resolved = resolve(client, staff(a), BAIT_HANDOFF_ID, {"label": "needed"})
        b_claims_its_own = claim(client, staff(b), BAIT_HANDOFF_ID)

    assert claimed.status_code == 200, claimed.text
    assert (claimed.json()["status"], claimed.json()["claimed_by"]) == (
        "claimed",
        str(BAIT_STAFF_ID),
    )
    assert resolved.status_code == 200, resolved.text
    assert after_claim_b == before_b  # B byte for byte while A worked on the same id
    [mine] = [
        row
        for row in await handoff_rows(owner_engine, a.business_id)
        if row["id"] == BAIT_HANDOFF_ID
    ]
    assert (mine["status"], mine["staff_label"], mine["resolved_by"]) == (
        "resolved",
        "needed",
        BAIT_STAFF_ID,
    )
    assert b_claims_its_own.status_code == 200  # B's row was still open: the positive control
    # ADR 0016 W2 (leo): the detail, the claims and the resolve left every pending action of
    # both businesses as it was, whatever path a staff statement takes.
    assert shown.status_code == 200 and shown.json()["actions"], shown.text
    assert actions_before[0] and actions_before[1]  # the positive control: rows to compare
    assert [await action_rows(owner_engine, p.business_id) for p in planted] == actions_before


async def test_a_claim_from_another_origin_is_a_403_and_claims_nothing(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    before = await handoff_rows(owner_engine, a.business_id)
    with served_widgets([a.business_id]) as client:
        refused = [
            claim(client, staff(a), BAIT_HANDOFF_ID, origin="https://evil.example"),
            claim(client, staff(a), BAIT_HANDOFF_ID, **{"sec-fetch-site": "cross-site"}),
        ]
        client.cookies.clear()
        bodiless = client.post(f"/v1/staff/handoffs/{BAIT_HANDOFF_ID}/claim", headers=staff(a))

    assert [r.status_code for r in (*refused, bodiless)] == [403, 403, 403]
    assert await handoff_rows(owner_engine, a.business_id) == before


# ── The claim race ───────────────────────────────────────────────────────────────────────────


async def test_two_claims_of_one_row_at_its_lock_give_one_200_and_one_409(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, _ = planted
    with served_widgets([a.business_id]) as client:
        # Test-only (tests/actions/db.py's RACE_BUDGET_S): both claims stay at the lock until the
        # poll sees them; Settings' own bound stays as configured everywhere else.
        app = client.app
        assert isinstance(app, FastAPI)
        monkeypatch.setattr(app.state.settings, "handoff_store_timeout_seconds", RACE_BUDGET_S)

        def attempt() -> httpx2.Response:
            # No cookie jar: each attempt names its own credential.
            return client.post(
                f"/v1/staff/handoffs/{BAIT_HANDOFF_ID}/claim", headers={**SAME_ORIGIN, **staff(a)}
            )

        async with business_transaction(owner_engine, a.business_id) as holder:
            await holder.execute(
                text("SELECT 1 FROM handoffs WHERE business_id = :b AND id = :id FOR UPDATE"),
                {"b": a.business_id, "id": BAIT_HANDOFF_ID},
            )
            racing = asyncio.gather(asyncio.to_thread(attempt), asyncio.to_thread(attempt))
            await until_waiting(owner_engine, 2)  # both at the lock, never a sleep
        responses = await racing

    assert sorted(r.status_code for r in responses) == [200, 409]
    [loser] = [r for r in responses if r.status_code == 409]
    assert loser.json()["error"] == "already_claimed"
    [row] = [
        r for r in await handoff_rows(owner_engine, a.business_id) if r["id"] == BAIT_HANDOFF_ID
    ]
    assert (row["status"], row["claimed_by"]) == ("claimed", BAIT_STAFF_ID)


# ── An urgent item is never hidden ───────────────────────────────────────────────────────────


async def test_an_urgent_guard_error_is_visible_under_every_filter_combination(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    a, _ = planted
    urgent = await new_handoff(app_engine, a.business_id, priority="urgent", reason="guard_error")
    system = await new_handoff(app_engine, a.business_id, priority="normal", reason="budget")
    unscreened = {
        await new_handoff(
            app_engine, a.business_id, priority="high", reason="not_covered_language"
        ): LANGUAGE_NOTICE,
        await new_handoff(
            app_engine, a.business_id, priority="high", reason="guard_error"
        ): GUARD_ERROR_NOTICE,
    }
    seen: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    with served_widgets([a.business_id]) as client:
        for status in STATUSES:
            for system_filter in SYSTEMS:
                params = {
                    name: value
                    for name, value in (("status", status), ("system", system_filter))
                    if value is not None
                }
                page = queue(client, staff(a), **params)
                assert page.status_code == 200, page.text
                seen[(status, system_filter)] = {item["id"]: item for item in page.json()["items"]}

    assert len(seen) == len(STATUSES) * len(SYSTEMS)
    for combination, items in seen.items():
        item = items.get(str(urgent))
        assert item is not None, combination  # never hidden
        assert (item["system"], item["urgent_notice"]) == (True, GUARD_ERROR_NOTICE), combination
        assert item["priority"] == "urgent", combination
        # Urgent first: the two urgent items (the bait's `safety` and this one) lead every page.
        assert set(list(items)[:2]) == {str(urgent), str(BAIT_HANDOFF_ID)}, combination
    # Unscreened (zara): no filter hides a high item the red-flag screen may not have read (the
    # `status` one since zara's and noah's reviews of `m8/staff-unscreened`: it is open, and shows
    # under `claimed` and `resolved` too), and each reads as a possible emergency, never as plain
    # "system".
    for handoff_id, notice in unscreened.items():
        for status in STATUSES:
            for system_filter in SYSTEMS:
                item = seen[(status, system_filter)].get(str(handoff_id))
                assert item is not None, (handoff_id, status, system_filter)
                assert (item["system"], item["urgent_notice"]) == (True, notice)
    # The positive control: the filters do filter a normal system item.
    assert str(system) in seen[(None, "true")] and str(system) not in seen[(None, "false")]
    assert str(system) not in seen[("resolved", None)] and str(system) in seen[("open", None)]


# ── The label rule, both ways ────────────────────────────────────────────────────────────────


async def test_a_label_is_required_on_a_decision_turn_and_refused_on_system_and_button_rows(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    decision = await new_handoff(app_engine, a.business_id, priority="normal", reason="other")
    system = await new_handoff(
        app_engine, a.business_id, priority="high", reason="safety_floor_off"
    )
    button = await new_handoff(
        app_engine, a.business_id, priority="normal", reason="customer_asked", origin=Origin.BUTTON
    )
    with served_widgets([a.business_id]) as client:
        for handoff_id in (decision, system, button):
            assert claim(client, staff(a), handoff_id).status_code == 200
        refusals = {
            "decision without": resolve(client, staff(a), decision, {}),
            "system with": resolve(client, staff(a), system, {"label": "needed"}),
            "button with": resolve(client, staff(a), button, {"label": "unsure"}),
        }
        accepted = {
            "decision with": resolve(
                client, staff(a), decision, {"label": "not_needed", "reply": "We called you."}
            ),
            "system without": resolve(client, staff(a), system, {}),
            "button without": resolve(client, staff(a), button, {}),
        }

    assert {case: (r.status_code, r.json()["error"]) for case, r in refusals.items()} == {
        "decision without": (422, "label_required"),
        "system with": (422, "label_refused"),
        "button with": (422, "label_refused"),
    }
    assert {case: r.status_code for case, r in accepted.items()} == dict.fromkeys(accepted, 200)
    stored = {row["id"]: row for row in await handoff_rows(owner_engine, a.business_id)}
    assert (stored[decision]["staff_label"], stored[decision]["reply"]) == (
        "not_needed",
        "We called you.",
    )
    assert stored[decision]["replied_at"] is not None
    assert stored[system]["staff_label"] is None and stored[button]["staff_label"] is None
    assert {stored[h]["status"] for h in (decision, system, button)} == {"resolved"}


# ── The actions view ─────────────────────────────────────────────────────────────────────────


async def test_the_actions_view_has_no_forbidden_key_and_none_of_the_actions_text(
    planted: tuple[Planted, Planted],
) -> None:
    a, _ = planted
    with served_widgets([a.business_id]) as client:
        response = detail(client, staff(a), BAIT_HANDOFF_ID)

    assert response.status_code == 200, response.text
    actions = response.json()["actions"]
    assert actions, "no action to check: the plant is missing"
    assert not FORBIDDEN_KEYS & set(keys_of(actions))
    # This app has no tool configuration (`served_widgets`), so no summary is rendered: the
    # canary below proves the raw arguments are never sent, not that a summary masks anything
    # (that is `test_with_tools_a_summary_is_masked_and_reads_its_own_businesss_slot`).
    assert [action["summary"] for action in actions] == [None] * len(actions)
    shown = str(actions)
    for value in (a.canary, TICKET_HASH, customer_ref_for(BAIT_WIDGET_SESSION_ID)):
        assert value not in shown
    assert "confirm_token" not in response.text and "arguments" not in response.text
    assert ORIGIN not in response.text


# ── A resolve from a stale tab (zara's PR 3 review) ──────────────────────────────────────────


async def test_a_resolve_read_before_a_raise_to_urgent_safety_is_a_409_and_changes_nothing(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    asked = await new_handoff(app_engine, a.business_id, priority="high", reason="customer_asked")
    with served_widgets([a.business_id]) as client:
        claimed = claim(client, staff(a), asked)
        seen = claimed.json()["count"]
        # Later, the same session's red flag: S17 raises the claimed row (count 2).
        await raise_handoff(app_engine, a.business_id, asked, priority="urgent", reason="safety")
        stale = resolve(client, staff(a), asked, {"seen_count": seen, "label": "not_needed"})
        [after_stale] = [
            row for row in await handoff_rows(owner_engine, a.business_id) if row["id"] == asked
        ]
        reread = detail(client, staff(a), asked)
        current = resolve(
            client, staff(a), asked, {"seen_count": reread.json()["count"], "label": "needed"}
        )

    assert claimed.status_code == 200 and seen == 1, claimed.text
    assert (stale.status_code, stale.json()["error"]) == (409, "handoff_changed")
    assert (after_stale["status"], after_stale["priority"], after_stale["reason"]) == (
        "claimed",
        "urgent",
        "safety",
    )
    assert (after_stale["staff_label"], after_stale["count"]) == (None, 2)
    assert current.status_code == 200, current.text  # the version read now: the positive control


# ── Paging (zara's PR 3 review) ──────────────────────────────────────────────────────────────


async def test_a_row_raised_to_urgent_behind_the_cursor_is_counted_beside_the_next_page(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    a, _ = planted
    high = [
        await new_handoff(app_engine, a.business_id, priority="high", reason="customer_asked")
        for _ in range(3)
    ]
    with served_widgets([a.business_id]) as client:
        first = queue(client, staff(a), limit="2")
        await raise_handoff(app_engine, a.business_id, high[2], priority="urgent", reason="safety")
        second = queue(client, staff(a), limit="2", cursor=first.json()["next_cursor"])
        reloaded = queue(client, staff(a), limit="2")

    assert [item["id"] for item in first.json()["items"]] == [str(BAIT_HANDOFF_ID), str(high[0])]
    assert first.json()["urgent_open"] == 1  # the bait's urgent `safety`
    assert first.json()["unscreened_open"] == 0  # nothing here is unscreened
    # The raised row now sorts before the cursor: the walk misses it, the count does not.
    assert [item["id"] for item in second.json()["items"]] == [str(high[1])]
    assert second.json()["urgent_open"] == 2
    assert [item["id"] for item in reloaded.json()["items"]] == [
        str(BAIT_HANDOFF_ID),
        str(high[2]),
    ]


TOGETHER: Final = (
    ("urgent", "safety"),
    ("urgent", "guard_error"),
    ("high", "not_covered_language"),
    ("high", "routed"),
    ("normal", "budget"),
    ("normal", "customer_asked"),
    ("high", "guards_not_configured"),
    ("normal", "guard_error"),
)
"""Two rows per priority, a system and a decision reason each, and two more unscreened ones below
urgent (shesha, 2026-11-30: with the high `not_covered_language`, three rows of rank 1 across two
priorities), planted in one transaction (equal `created_at`: only the id breaks their ties)."""


async def plant_together(engine: AsyncEngine, business_id: str) -> list[UUID]:
    """`TOGETHER`, each on its own new session, in one transaction of the app role."""
    planted: list[UUID] = []
    async with business_transaction(engine, business_id) as connection:
        for priority, reason in TOGETHER:
            session = await insert_session(
                connection,
                parse_token(make_token(business_id)),
                kind=SessionKind.CUSTOMER,
                lifetime_s=3600,
                ui_language="en",
            )
            stored = await handoff_store.store_handoff(
                connection,
                NewHandoff(
                    business_id=business_id,
                    session_id=session.session_id,
                    trace_id=secrets.token_hex(16),
                    origin=Origin.TURN,
                    reason=HandoffReason(reason),
                    priority=Priority(priority),
                    intent=None,
                    ui_language="en",
                    guidance_shown=(),
                    message_masked=None,
                    retention_days=30,
                ),
            )
            planted.append(stored.id)
    return planted


async def test_a_walk_one_item_at_a_time_gives_every_row_once_in_the_single_reads_order(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    a, _ = planted
    together = await plant_together(app_engine, a.business_id)
    with served_widgets([a.business_id]) as client:
        for status in STATUSES:
            for system_filter in SYSTEMS:
                filters = {
                    name: value
                    for name, value in (("status", status), ("system", system_filter))
                    if value is not None
                }
                whole = queue(client, staff(a), limit="100", **filters).json()
                walked: list[dict[str, Any]] = []
                cursor: str | None = None
                for _ in range(len(TOGETHER) + 2):  # a bound: a cursor that never ends fails here
                    page = queue(
                        client,
                        staff(a),
                        limit="1",
                        **filters,
                        **({} if cursor is None else {"cursor": cursor}),
                    ).json()
                    walked.extend(page["items"])
                    cursor = page["next_cursor"]
                    if cursor is None:
                        break
                combination = (status, system_filter)
                assert cursor is None, combination
                ids = [item["id"] for item in walked]
                assert ids == [item["id"] for item in whole["items"]], combination
                assert len(set(ids)) == len(ids), combination
                ranks = [
                    queue_rank(Priority(item["priority"]), HandoffReason(item["reason"]))
                    for item in walked
                ]
                # Urgent rows first, then unscreened ones (a normal one before every high row
                # that is not), then high, then normal.
                assert ranks == sorted(ranks), combination
                # No filter hides an unresolved row of rank 0 or 1 (all of them are open here).
                ahead = {
                    str(row)
                    for row, (priority, reason) in zip(together, TOGETHER, strict=True)
                    if queue_rank(Priority(priority), HandoffReason(reason)) <= 1
                }
                assert len(ahead) == 5 and ahead <= set(ids), combination
                if status in (None, "open") and system_filter is None:
                    assert {str(row) for row in together} <= set(ids)  # the positive control
                    assert ranks == [0, 0, 0, 1, 1, 1, 2, 3, 3], combination  # every rank met


# ── Unscreened below urgent (shesha, 2026-11-30) ─────────────────────────────────────────────


async def test_an_unscreened_item_behind_a_page_of_other_items_reaches_page_1_and_is_counted(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    a, _ = planted
    older = [
        await new_handoff(app_engine, a.business_id, priority=priority, reason="customer_asked")
        for priority in ("high", "high", "normal", "normal")
    ]
    high = await new_handoff(app_engine, a.business_id, priority="high", reason="guard_error")
    normal = await new_handoff(
        app_engine, a.business_id, priority="normal", reason="not_covered_language"
    )
    with served_widgets([a.business_id]) as client:
        first = queue(client, staff(a), limit="3")
        rest: list[dict[str, Any]] = []
        cursor = first.json()["next_cursor"]
        for _ in range(len(older) + 1):  # a bound
            page = queue(client, staff(a), limit="3", cursor=cursor).json()
            rest.extend(page["items"])
            assert (page["urgent_open"], page["unscreened_open"]) == (1, 2)  # beside every page
            cursor = page["next_cursor"]
            if cursor is None:
                break
        filtered = queue(client, staff(a), limit="3", status="open", system="false")

    assert first.status_code == 200, first.text
    # Created after a page's worth of high and normal items, and still on page 1: right after
    # the urgent bait, the high one first (it is older), each read as a possible emergency.
    body = first.json()
    assert [item["id"] for item in body["items"]] == [str(BAIT_HANDOFF_ID), str(high), str(normal)]
    assert [item["urgent_notice"] for item in body["items"][1:]] == [
        GUARD_ERROR_NOTICE,
        LANGUAGE_NOTICE,
    ]
    assert (body["urgent_open"], body["unscreened_open"]) == (1, 2)
    # The rest follow in the old order, each once: high, then normal, oldest first.
    assert cursor is None
    assert [item["id"] for item in rest] == [str(row) for row in older]
    # No filter moves them off page 1 (the system filter never hides an unscreened item).
    assert [item["id"] for item in filtered.json()["items"]] == [
        str(BAIT_HANDOFF_ID),
        str(high),
        str(normal),
    ]


async def test_the_unscreened_count_takes_unresolved_items_below_urgent_of_its_business_only(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    a, b = planted
    claimed = await new_handoff(app_engine, a.business_id, priority="high", reason="guard_error")
    resolved = await new_handoff(
        app_engine, a.business_id, priority="high", reason="guards_not_configured"
    )
    open_normal = await new_handoff(
        app_engine, a.business_id, priority="normal", reason="not_covered_language"
    )
    await new_handoff(app_engine, a.business_id, priority="urgent", reason="guard_error")
    await new_handoff(app_engine, a.business_id, priority="normal", reason="budget")
    await new_handoff(app_engine, a.business_id, priority="high", reason="customer_asked")
    await new_handoff(app_engine, b.business_id, priority="high", reason="guard_error")
    with served_widgets([a.business_id, b.business_id]) as client:
        before = queue(client, staff(a)).json()
        assert claim(client, staff(a), claimed).status_code == 200
        assert claim(client, staff(a), resolved).status_code == 200
        done = resolve(client, staff(a), resolved, {})  # a system row: no label
        pages = [
            queue(client, staff(a), **params)
            for params in (
                {},
                {"status": "resolved"},
                {"status": "claimed", "system": "false"},
                {"system": "true", "limit": "1"},
            )
        ]
        cursor = pages[-1].json()["next_cursor"]
        after_cursor = queue(client, staff(a), limit="1", cursor=cursor)
        theirs = queue(client, staff(b)).json()

    assert done.status_code == 200, done.text
    # Before: the three unscreened rows below urgent; the urgent `guard_error` and the bait are
    # `urgent_open`'s alone; the normal `budget` and the high decision are neither.
    assert (before["urgent_open"], before["unscreened_open"]) == (2, 3)
    for page in (*pages, after_cursor):
        assert page.status_code == 200, page.text
        # The claimed one still counts, the resolved one no longer, whatever the cursor and the
        # filters: `{claimed, open_normal}`.
        assert (page.json()["urgent_open"], page.json()["unscreened_open"]) == (2, 2)
    shown = {item["id"] for page in pages[:1] for item in page.json()["items"]}
    assert {str(claimed), str(open_normal)} <= shown and str(resolved) not in shown
    # The list agrees with the count under every filter (zara's and noah's reviews of
    # `m8/staff-unscreened`): `status=claimed` shows the open unscreened item too, and
    # `status=resolved` shows both unresolved ones beside the resolved one.
    under_claimed = {item["id"] for item in pages[2].json()["items"]}
    assert {str(claimed), str(open_normal)} <= under_claimed and str(resolved) not in under_claimed
    under_resolved = {item["id"] for item in pages[1].json()["items"]}
    assert {str(claimed), str(open_normal), str(resolved)} <= under_resolved
    assert (theirs["urgent_open"], theirs["unscreened_open"]) == (1, 1)  # b's own only


async def test_an_unscreened_item_created_or_raised_behind_the_cursor_is_counted_beside_it(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    # zara's and noah's reviews of `m8/staff-unscreened`: the reason the count exists. Page 1
    # ends in rank 3; then a new high `guard_error` arrives and a normal decision row already
    # behind the cursor is raised to one (rank 1, its `created_at` kept): the walk misses both,
    # `unscreened_open` does not, and a fresh page 1 shows both right after the urgent bait.
    a, _ = planted
    high = await new_handoff(app_engine, a.business_id, priority="high", reason="customer_asked")
    normal = [
        await new_handoff(app_engine, a.business_id, priority="normal", reason="customer_asked")
        for _ in range(3)
    ]
    with served_widgets([a.business_id]) as client:
        first = queue(client, staff(a), limit="3")
        arrived = await new_handoff(
            app_engine, a.business_id, priority="high", reason="guard_error"
        )
        await raise_handoff(
            app_engine, a.business_id, normal[1], priority="high", reason="guard_error"
        )
        second = queue(client, staff(a), limit="3", cursor=first.json()["next_cursor"])
        reloaded = queue(client, staff(a), limit="3")
        # The raise out of rank 1 (2026-11-30: only a red flag at the same priority): the row
        # moves later, so a walk may show it twice, never miss it; the count falls by one.
        await raise_handoff(app_engine, a.business_id, normal[1], priority="high", reason="safety")
        after_safety = queue(client, staff(a), limit="100")

    assert [item["id"] for item in first.json()["items"]] == [
        str(BAIT_HANDOFF_ID),
        str(high),
        str(normal[0]),
    ]
    assert (first.json()["urgent_open"], first.json()["unscreened_open"]) == (1, 0)
    assert [item["id"] for item in second.json()["items"]] == [str(normal[2])]
    assert (second.json()["urgent_open"], second.json()["unscreened_open"]) == (1, 2)
    body = reloaded.json()
    assert [item["id"] for item in body["items"]] == [
        str(BAIT_HANDOFF_ID),
        str(normal[1]),  # older than the new one: its `created_at` is kept
        str(arrived),
    ]
    assert [item["urgent_notice"] for item in body["items"][1:]] == [GUARD_ERROR_NOTICE] * 2
    assert [item["count"] for item in body["items"][1:]] == [2, 1]
    whole = after_safety.json()
    assert [item["id"] for item in whole["items"]] == [
        str(BAIT_HANDOFF_ID),
        str(arrived),
        str(high),
        str(normal[1]),  # high `safety` now, rank 2, after the older high row
        str(normal[0]),
        str(normal[2]),
    ]
    assert (whole["urgent_open"], whole["unscreened_open"]) == (1, 1)


async def test_z5_a_resolve_and_an_arrival_beyond_page_1_change_the_marks_not_the_counts(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine
) -> None:
    # M9 PR 6b (M8's known limit Z5): page 1 is all urgent (the bait and one more, `limit=2`);
    # an unscreened item beyond it is resolved while another arrives. Both counts and page 1 read
    # the same before and after: only the marks show the new (id, count). They are exactly the
    # rows the counts count, in the queue's order, whatever the filters, and b's never.
    a, b = planted
    urgent = await new_handoff(app_engine, a.business_id, priority="urgent", reason="safety")
    gone = await new_handoff(app_engine, a.business_id, priority="high", reason="guard_error")
    await new_handoff(app_engine, a.business_id, priority="normal", reason="customer_asked")
    await new_handoff(app_engine, b.business_id, priority="high", reason="guard_error")
    with served_widgets([a.business_id, b.business_id]) as client:
        before = queue(client, staff(a), limit="2").json()
        assert claim(client, staff(a), gone).status_code == 200
        assert resolve(client, staff(a), gone, {}).status_code == 200  # a system row: no label
        arrived = await new_handoff(
            app_engine, a.business_id, priority="high", reason="guard_error"
        )
        after = queue(client, staff(a), limit="2").json()
        filtered = queue(client, staff(a), limit="1", status="resolved", system="false").json()
        theirs = queue(client, staff(b)).json()

    page_one = [str(BAIT_HANDOFF_ID), str(urgent)]
    assert [item["id"] for item in before["items"]] == page_one
    assert [item["id"] for item in after["items"]] == page_one  # page 1 as it was
    assert (before["urgent_open"], before["unscreened_open"]) == (2, 1)
    assert (after["urgent_open"], after["unscreened_open"]) == (2, 1)  # the counts as they were
    urgent_marks = [
        {"id": str(BAIT_HANDOFF_ID), "count": 1, "rank": 0},
        {"id": str(urgent), "count": 1, "rank": 0},
    ]
    assert before["ahead_marks"] == [*urgent_marks, {"id": str(gone), "count": 1, "rank": 1}]
    assert after["ahead_marks"] == [*urgent_marks, {"id": str(arrived), "count": 1, "rank": 1}]
    assert filtered["ahead_marks"] == after["ahead_marks"]  # whatever the cursor and filters
    assert [mark["id"] for mark in theirs["ahead_marks"]] == [str(BAIT_HANDOFF_ID)] + [
        item["id"] for item in theirs["items"] if item["reason"] == "guard_error"
    ]  # b's own: the same bait id, and its own unscreened item


async def test_s17_never_overwrites_an_unscreened_row_with_a_screened_one_at_equal_priority(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    # zara's and noah's reviews of `m8/staff-unscreened` (needs shesha, applied as recommended):
    # S17 ranks an unscreened reason above a decision. Scenario A: an open high decision, then
    # the same session's Telugu "chest pain" (`not_covered_language`, high): the row becomes the
    # unread message, rank 1 and counted. Scenario B: an open high `guard_error`, then a screened
    # "I want a person" (`customer_asked`, high): the row keeps the unread message and its notice.
    a, _ = planted
    decided = await new_handoff(app_engine, a.business_id, priority="high", reason="routed")
    unread = await new_handoff(app_engine, a.business_id, priority="high", reason="guard_error")
    with served_widgets([a.business_id]) as client:
        before = queue(client, staff(a)).json()
        await raise_handoff(
            app_engine, a.business_id, decided, priority="high", reason="not_covered_language"
        )
        await raise_handoff(
            app_engine, a.business_id, unread, priority="high", reason="customer_asked"
        )
        after = queue(client, staff(a)).json()
    stored = {row["id"]: row for row in await handoff_rows(owner_engine, a.business_id)}

    assert (before["urgent_open"], before["unscreened_open"]) == (1, 1)
    assert (after["urgent_open"], after["unscreened_open"]) == (1, 2)
    items = {item["id"]: item for item in after["items"]}
    assert [item["id"] for item in after["items"]][:3] == [
        str(BAIT_HANDOFF_ID),
        str(decided),
        str(unread),
    ]
    assert (items[str(decided)]["reason"], items[str(decided)]["urgent_notice"]) == (
        "not_covered_language",
        LANGUAGE_NOTICE,
    )
    assert (items[str(unread)]["reason"], items[str(unread)]["urgent_notice"]) == (
        "guard_error",
        GUARD_ERROR_NOTICE,
    )
    assert [items[str(row)]["count"] for row in (decided, unread)] == [2, 2]
    assert stored[decided]["raised_at"] is not None  # A: raised
    assert stored[unread]["raised_at"] is None  # B: only counted


EXPIRED_HANDOFF: Final = text(
    "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, guidance_shown, retention_days, created_at) VALUES (:b, :session_id,"
    " :trace_id, 'turn', :reason, :priority, 'web', 'en', CAST(ARRAY[] AS text[]), 1,"
    " now() - interval '3 days') RETURNING id, expires_at < now() AS expired"
)
"""An unresolved hand-off past its one day of retention (only the owner chooses `created_at`)."""


async def test_neither_count_takes_an_expired_row_even_on_the_owners_connection(
    planted: tuple[Planted, Planted], app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    # noah's review of `m8/staff-unscreened`: the counts' "not expired" half was pinned by text
    # only. One expired urgent and one expired high `guard_error`, both unresolved: neither is
    # counted, as the app role (RLS hides them too) nor as the owner (no policy: the statement's
    # own `expires_at > now()` does it).
    a, _ = planted
    expired: list[UUID] = []
    for priority, reason in (("urgent", "safety"), ("high", "guard_error")):
        async with business_transaction(app_engine, a.business_id) as connection:
            session = await insert_session(
                connection,
                parse_token(make_token(a.business_id)),
                kind=SessionKind.CUSTOMER,
                lifetime_s=3600,
                ui_language="en",
            )
        async with business_transaction(owner_engine, a.business_id) as connection:
            row = (
                await connection.execute(
                    EXPIRED_HANDOFF,
                    {
                        "b": a.business_id,
                        "session_id": session.session_id,
                        "trace_id": secrets.token_hex(16),
                        "reason": reason,
                        "priority": priority,
                    },
                )
            ).one()
        assert row.expired  # the positive control: planted past its expiry
        expired.append(row.id)

    counts = []
    for engine in (app_engine, owner_engine):
        async with business_transaction(engine, a.business_id) as connection:
            page = await queue_page(connection, a.business_id, limit=100)
        counts.append((page.urgent_open, page.unscreened_open))
        assert not {placed.item.id for placed in page.rows} & set(expired)
    assert counts == [(1, 0), (1, 0)]  # the bait's urgent `safety` only
    assert {row["id"] for row in await handoff_rows(owner_engine, a.business_id)} >= set(expired)


# ── The actions view with tool configuration (leo's PR 3 review) ────────────────────────────

SHARED_SLOT: Final = "S-CANARY"
SHARED_BOOKING: Final = "B-CANARY"
PHONE: Final = "9876543210"
SANDBOX_PLANT: Final = (
    text(
        "INSERT INTO sandbox_slots (business_id, id, service, starts_at, duration_minutes, label)"
        " VALUES (:b, :slot, :service, now() + interval '2 days', 15, :canary)"
    ),
    text(
        "INSERT INTO sandbox_bookings (business_id, id, slot_id, customer_ref, status, origin)"
        " VALUES (:b, :booking, :slot, :customer_ref, 'active', 'seed')"
    ),
)
"""The same slot id and booking id in both businesses, each slot of another service (A's
`vaccination`, B's `grooming`), its label the business's canary (a summary never reads it)."""
TOOL_ACTIONS: Final = text(
    "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
    " confirm_token_sha256, status, expires_at) VALUES"
    " (:b, 'create_ticket', jsonb_build_object('category', 'other', 'summary',"
    " CAST(:ticket AS text)), :customer_ref, :token_sha256, 'pending', now() + interval '1 hour'),"
    " (:b, 'book', jsonb_build_object('slot_id', CAST(:slot AS text)), :customer_ref,"
    " :token_sha256, 'pending', now() + interval '1 hour'),"
    " (:b, 'reschedule', jsonb_build_object('booking_id', CAST(:booking AS text),"
    " 'new_slot_id', CAST(:slot AS text)), :customer_ref, :token_sha256, 'pending',"
    " now() + interval '1 hour')"
)
"""A's ticket (its text the canary and a phone number), booking of the shared slot, and move of
the shared booking to it, for the bait session."""
SERVICES: Final = ("Vaccinations", "Grooming")
"""A's and B's slot services as Paws & Co's `tools.json` names them."""


async def plant_sandbox(engine: AsyncEngine, a: Planted, b: Planted) -> None:
    for business, service in ((a, "vaccination"), (b, "grooming")):
        async with business_transaction(engine, business.business_id) as connection:
            for statement in SANDBOX_PLANT:
                await connection.execute(
                    statement,
                    {
                        "b": business.business_id,
                        "slot": SHARED_SLOT,
                        "booking": SHARED_BOOKING,
                        "service": service,
                        "canary": business.canary,
                        "customer_ref": customer_ref_for(BAIT_WIDGET_SESSION_ID),
                    },
                )
    async with business_transaction(engine, a.business_id) as connection:
        await connection.execute(
            TOOL_ACTIONS,
            {
                "b": a.business_id,
                "ticket": f"{a.canary} call {PHONE}",
                "slot": SHARED_SLOT,
                "booking": SHARED_BOOKING,
                "customer_ref": customer_ref_for(BAIT_WIDGET_SESSION_ID),
                "token_sha256": TICKET_HASH,
            },
        )


async def owner_summaries(engine: AsyncEngine, a: Planted, client: TestClient) -> dict[str, Any]:
    """A's bait session's summaries by tool, rendered on the owner's connection (no RLS)."""
    app = client.app
    assert isinstance(app, FastAPI)
    config = app.state.tools[a.business_id].config
    async with business_transaction(engine, a.business_id) as connection:
        views = await staff_actions.action_views(
            connection,
            a.business_id,
            customer_ref_for(BAIT_WIDGET_SESSION_ID),
            config=config,
        )
    return {view.tool.value: view.summary for view in views if view.tool.value != "create_ticket"}


async def test_with_tools_a_summary_is_masked_and_reads_its_own_businesss_slot(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = planted
    await plant_sandbox(owner_engine, a, b)
    with served_tool_widgets([a.business_id, b.business_id]) as client:
        client.cookies.clear()
        response = detail(client, staff(a), BAIT_HANDOFF_ID)
        as_owner = await owner_summaries(owner_engine, a, client)
        # Each statement's own business clause, alias included (BOOKING_SLOT's is on `b`).
        for name, clause in (
            ("SLOT", "business_id = :business_id AND "),
            ("BOOKING_SLOT", "b.business_id = :business_id AND "),
        ):
            statement = str(getattr(staff_actions, name).text)
            assert statement.count(clause) == 1, f"{name}'s clause changed: update this proof"
            monkeypatch.setattr(staff_actions, name, text(statement.replace(clause, "")))
        unscoped = await owner_summaries(owner_engine, a, client)

    assert response.status_code == 200, response.text
    summaries = {
        action["tool"]: action["summary"]
        for action in response.json()["actions"]
        if action["summary"] is not None
    }
    assert set(summaries) == {"create_ticket", "book", "reschedule"}, response.text
    ticket = summaries["create_ticket"]
    assert a.canary in ticket and "[PHONE]" in ticket and PHONE not in ticket  # S11's masking
    for tool in ("book", "reschedule"):
        assert SERVICES[0] in summaries[tool] and SERVICES[1] not in summaries[tool], tool
        assert b.canary not in summaries[tool] and b.business_id not in summaries[tool]
    # The positive control on the owner's connection: with their clauses, A's slot.
    assert all(SERVICES[0] in str(summary) for summary in as_owner.values()), as_owner
    # The red proof: without them, the owner reads both businesses' slots, and the summary is
    # None (`_slot` wants exactly one row of the session's business), never B's slot.
    assert unscoped == {"book": None, "reschedule": None}
