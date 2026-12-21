"""M8 PR 1's session bait for the canary suite (migration 0008; S3, S5, ADR 0019 decision 8).

Every planted business gets rows in the three new tables, so the catalog-wide checks (every
business table shows rows, and only its own) cover them from the day they exist, and the auth
read paths (`read_paths.py`) and the session attack tests (`test_sessions.py`) have something to
leak.

**Shared on purpose, as the sandbox bait** (`read_paths.BAIT_SLOT_IDS`): both businesses hold
the same session id, staff member id and staff session id, and the same *hashes* under them (a
customer session's, a staff session's and a login link's). A hash can never be shared by real
tokens (the hash covers the business prefix), so this is a planted collision: with it, a lookup
or the link use that lost its own `business_id` clause reads two rows on the owner's connection
(no RLS) and raises instead of choosing. The staff member's display name is the business's
canary, so a staff lookup that read across would show the other canary.

**Real tokens per business** (`bait_token`): derived from the business id like
`read_paths.bait_action_id` (a planted business id is random per run, so these are too), each in
the exact token form (`auth.tokens`), for the tests that go through the dependencies: a live
customer session, a live staff session, an expired one, a revoked one, a disabled member's
session and a fresh login link. All of them synthetic.

**Lifetimes are long on purpose**: a live row stays live for the whole test (an hour or more), so
a "nothing changed" comparison never flips because a row expired in between. The expired session
is expired from the start (created 13 hours ago with a 12-hour lifetime).

The owner plants what only the owner may write (staff members, links, rows with a chosen id or a
past `created_at`); the app role plants the rest through `auth.store`, which also proves its
column grants under RLS (`insert_session`, `revoke_session`).

**Migration 0009's bait (M8 PR 2)**, shared the same way: both businesses hold the same widget
session id (`BAIT_WIDGET_SESSION_ID`, each under its own real token, `Purpose.WIDGET`), the same
hand-off id on it (`BAIT_HANDOFF_ID`, its masked message, guidance line and reply the business's
canary, and since M10 N5 the same network key, `BAIT_NETWORK_KEY`), and the same turn trace id
(`BAIT_TRACE_ID`) with a rating. A hand-off read that lost its business clause reads both
businesses' rows on the owner's connection (and raises), and a route that read across would show
the other canary.

**M8 PR 3a** reads the widget bait session's actions through its S4 `customer_ref`
(`owner_session_params`' `widget_customer_ref`, the same in both businesses): the leakage suite
plants one pending action under it per business (`test_leakage.OWNER_PLANT`, where its uproot
order already removes `pending_actions` after the write rows).

**M9 PR 6** adds a live admin (`BAIT_ADMIN_STAFF_ID`, its display name the canary, its session
under `Purpose.ADMIN`'s token): the metrics route is an admin's (P2), and the canary read path
`GET /v1/staff/metrics` goes through it with that business's own admin session.
"""

import base64
import hashlib
from enum import StrEnum
from typing import Any, Final
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.auth.store import (
    SessionKind,
    customer_ref_for,
    insert_session,
    revoke_session,
)
from vectapilot_api.auth.tokens import parse_token, token_sha256

BAIT_SESSION_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-session")
BAIT_STAFF_SESSION_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-staff-session")
BAIT_STAFF_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-staff")
BAIT_DISABLED_STAFF_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-disabled-staff")
BAIT_ADMIN_STAFF_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-admin-staff")
"""M9 PR 6: an enabled admin, so the admin-only metrics route has a live session to read with."""
SHARED_CUSTOMER_SHA256: Final = token_sha256("vectapilot-canary-shared-customer-session")
SHARED_STAFF_SHA256: Final = token_sha256("vectapilot-canary-shared-staff-session")
SHARED_LINK_SHA256: Final = token_sha256("vectapilot-canary-shared-login-link")
BAIT_WIDGET_SESSION_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-widget-session")
BAIT_HANDOFF_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-handoff")
BAIT_TRACE_ID: Final = "ca7a0000ca7a0000ca7a0000ca7a0000"
"""Migration 0009's shared bait (module docstring): a W3C trace id's form (32 lowercase hex)."""
BAIT_NETWORK_KEY: Final = "ca7a0000ca7a0000"
"""M10 N5 (zara N7): the bait hand-off's network key (migration 0019's form, 16 lowercase hex),
the same in both businesses, so a group read that lost its business clause joins on the key and
not only on the shared id."""
LIVE_HOURS: Final = 2
"""The app-planted sessions' lifetime: far beyond any test, inside the 24-hour CHECK."""


class Purpose(StrEnum):
    """What a per-business bait token opens (`bait_token`)."""

    CUSTOMER = "customer"
    STAFF = "staff"
    EXPIRED = "expired"
    REVOKED = "revoked"
    DISABLED_STAFF = "disabled-staff"
    LINK = "link"
    WIDGET = "widget"
    """M8 PR 2: the live customer session that holds the shared hand-off bait."""
    ADMIN = "admin"
    """M9 PR 6: a live staff session of the enabled admin (`BAIT_ADMIN_STAFF_ID`)."""


def bait_token(business_id: str, purpose: Purpose) -> str:
    """`business_id`'s bait token for `purpose`: the exact token form, `<business_id>.<43
    base64url characters>`, derived (not random) so a test can name it without the database."""
    digest = hashlib.sha256(f"vectapilot-canary-token:{purpose}:{business_id}".encode()).digest()
    secret = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"{business_id}.{secret}"


def bait_sha256(business_id: str, purpose: Purpose) -> str:
    return token_sha256(bait_token(business_id, purpose))


OWNER_SESSION_PLANT: Final = (
    text(
        "INSERT INTO staff_users (business_id, id, display_name, role)"
        " VALUES (:b, :staff_id, :canary, 'reviewer')"
    ),
    text(
        "INSERT INTO staff_users (business_id, id, display_name, role, disabled_at)"
        " VALUES (:b, :disabled_staff_id, :canary, 'admin', now())"
    ),
    # M9 PR 6: an enabled admin (the metrics route is an admin's).
    text(
        "INSERT INTO staff_users (business_id, id, display_name, role)"
        " VALUES (:b, :admin_staff_id, :canary, 'admin')"
    ),
    text(
        "INSERT INTO staff_login_links (business_id, staff_id, token_sha256, expires_at)"
        " VALUES (:b, :staff_id, :shared_link_sha256, now() + interval '1 hour')"
    ),
    text(
        "INSERT INTO staff_login_links (business_id, staff_id, token_sha256, expires_at)"
        " VALUES (:b, :staff_id, :link_sha256, now() + interval '1 hour')"
    ),
    text(
        "INSERT INTO sessions (business_id, id, kind, token_sha256, channel, ui_language,"
        " expires_at) VALUES (:b, :session_id, 'customer', :shared_customer_sha256, 'web', 'en',"
        " now() + interval '12 hours')"
    ),
    text(
        "INSERT INTO sessions (business_id, id, kind, staff_id, token_sha256, channel,"
        " expires_at) VALUES (:b, :staff_session_id, 'staff', :staff_id, :shared_staff_sha256,"
        " 'web', now() + interval '8 hours')"
    ),
    text(
        "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, created_at,"
        " expires_at) VALUES (:b, 'customer', :expired_sha256, 'web', 'en',"
        " now() - interval '13 hours', now() - interval '1 hour')"
    ),
    # M8 PR 2 (migration 0009): the widget session, its hand-off, its turn and the turn's rating,
    # each with an id shared by both businesses; the texts are the business's canary.
    text(
        "INSERT INTO sessions (business_id, id, kind, token_sha256, channel, ui_language,"
        " expires_at) VALUES (:b, :widget_session_id, 'customer', :widget_sha256, 'web', 'en',"
        " now() + interval '12 hours')"
    ),
    text(
        "INSERT INTO handoffs (business_id, id, session_id, trace_id, origin, reason, priority,"
        " channel, ui_language, guidance_shown, message_masked, reply, replied_at,"
        " retention_days, client_group) VALUES (:b, :handoff_id, :widget_session_id, :trace_id,"
        " 'turn', 'safety', 'urgent', 'web', 'en', ARRAY[CAST(:canary AS text)], :canary, :canary,"
        " now(), 30, :network_key)"
    ),
    text(
        "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, reason, priority,"
        " channel, ui_language, server_latency_ms) VALUES (:b, :widget_session_id, :trace_id,"
        " 'handoff', 'safety', 'urgent', 'web', 'en', 1)"
    ),
    text(
        "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating)"
        " VALUES (:b, :widget_session_id, :trace_id, 'down')"
    ),
)
"""What only the owner may plant (staff members, links, chosen ids, a past `created_at`)."""

SESSION_UPROOT: Final = (
    # M8 PR 3b (migration 0011): review decisions before the staff members they name (the
    # extractions themselves go later, with their fields).
    text("DELETE FROM extraction_reviews WHERE business_id = :b"),
    # M8 PR 2 (migration 0009): ratings, turns and hand-offs before the sessions they name.
    text("DELETE FROM turn_feedback WHERE business_id = :b"),
    text("DELETE FROM widget_turns WHERE business_id = :b"),
    text("DELETE FROM handoffs WHERE business_id = :b"),
    text("DELETE FROM sessions WHERE business_id = :b"),
    text("DELETE FROM staff_login_links WHERE business_id = :b"),
    text("DELETE FROM staff_users WHERE business_id = :b"),
)
"""Children first (0011's decisions and 0009's tables reference `staff_users`, 0009's `sessions`;
both of 0008's children reference `staff_users`), before the business itself."""


def owner_session_params(business_id: str) -> dict[str, Any]:
    """`OWNER_SESSION_PLANT`'s parameters for `business_id`, but `b` and `canary`."""
    return {
        "staff_id": BAIT_STAFF_ID,
        "disabled_staff_id": BAIT_DISABLED_STAFF_ID,
        "admin_staff_id": BAIT_ADMIN_STAFF_ID,
        "session_id": BAIT_SESSION_ID,
        "staff_session_id": BAIT_STAFF_SESSION_ID,
        "shared_customer_sha256": SHARED_CUSTOMER_SHA256,
        "shared_staff_sha256": SHARED_STAFF_SHA256,
        "shared_link_sha256": SHARED_LINK_SHA256,
        "link_sha256": bait_sha256(business_id, Purpose.LINK),
        "expired_sha256": bait_sha256(business_id, Purpose.EXPIRED),
        "widget_session_id": BAIT_WIDGET_SESSION_ID,
        "widget_sha256": bait_sha256(business_id, Purpose.WIDGET),
        "handoff_id": BAIT_HANDOFF_ID,
        "trace_id": BAIT_TRACE_ID,
        "network_key": BAIT_NETWORK_KEY,
        "widget_customer_ref": customer_ref_for(BAIT_WIDGET_SESSION_ID),
    }


async def plant_app_sessions(connection: AsyncConnection, business_id: str) -> None:
    """What the app role plants itself, through `auth.store` (inside `business_id`'s
    transaction): a live customer session, a live staff session, a revoked customer session, a
    disabled member's staff session and (M9 PR 6) a live admin session, each under its bait
    token."""
    hours = LIVE_HOURS * 60 * 60
    for purpose, language in ((Purpose.CUSTOMER, "en"), (Purpose.REVOKED, "hi")):
        await insert_session(
            connection,
            parse_token(bait_token(business_id, purpose)),
            kind=SessionKind.CUSTOMER,
            lifetime_s=hours,
            ui_language=language,
        )
    for purpose, staff_id in (
        (Purpose.STAFF, BAIT_STAFF_ID),
        (Purpose.DISABLED_STAFF, BAIT_DISABLED_STAFF_ID),
        (Purpose.ADMIN, BAIT_ADMIN_STAFF_ID),  # M9 PR 6
    ):
        await insert_session(
            connection,
            parse_token(bait_token(business_id, purpose)),
            kind=SessionKind.STAFF,
            lifetime_s=hours,
            staff_id=staff_id,
        )
    revoked = await connection.scalar(
        text("SELECT id FROM sessions WHERE business_id = :b AND token_sha256 = :sha256"),
        {"b": business_id, "sha256": bait_sha256(business_id, Purpose.REVOKED)},
    )
    assert await revoke_session(connection, business_id, revoked), "the bait was not revoked"
