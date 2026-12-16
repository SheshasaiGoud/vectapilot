"""M10 PR 9: the staff idle timeout (D12 (a)) and the per-client login window (D19 (b)), on the
real app with `ScriptedDatabase` and `FakeLimiter` (`tests.widget.served`). Unit: no database, no
Redis. The Redis side (TTL, renewal that never recreates, the windows' counts) is
`tests/guards/test_limits_redis.py`; the login's rollback against Postgres is
`tests/canary/test_session_routes.py`.

- **Idle**: every staff request a member makes renews its session's activity window; one that has
  expired is the one 401, byte for byte, before the role check; Redis down is S14's typed 503,
  never a pass, and its record names the Redis failure. An unknown session asks Redis nothing.
- **Polls** (shesha 2026-12-16): a request with `X-VP-Poll` only checks the window (never renews
  it), whatever the marker's value; on an expired window it is the same 401.
- **Logout** never asks the window: an idle session can still be ended.
- **Login**: the client's window first (a 429 with `Retry-After`, or a typed 503 when Redis is
  down; neither opens a transaction, so the link stays unused); then, inside the login's one
  transaction, the new session's activity window, whose failure is a typed 503 with no cookie
  (Postgres rolls the session and the link's use back).
- **The 30-minute default is a proposal, not a measurement** (D12 (a)), and it sits beside the 8 h
  absolute lifetime, never above it.
"""

import logging
from pathlib import Path
from typing import Final

import pytest
from pydantic import ValidationError

from tests.auth.fakes import BUSINESS, SESSION_ID, ScriptedDatabase, staff_row
from tests.conftest import make_settings
from tests.staff.test_routes import (
    LINK,
    LOGOUT,
    ME,
    UNAUTHORIZED_BODY,
    login,
    staff_cookie,
    used_link,
)
from tests.widget.served import NEW_SESSION_ID, NO_STORE, SAME_ORIGIN, inserted, same_bytes, serve
from vectapilot_api import config
from vectapilot_api.auth.dependencies import LOOKUP_UNAVAILABLE
from vectapilot_api.auth.store import INSERT_SESSION, REVOKE_SESSION, USE_LOGIN_LINK
from vectapilot_api.config import Settings
from vectapilot_api.guards.fake_limiter import (
    REDIS_DOWN,
    ActivityCall,
    ActivityMode,
    FakeLimiter,
    LimiterCall,
)
from vectapilot_api.guards.types import RouteSlug

QUEUE: Final = "/v1/staff/handoffs"
LIMITS_UNAVAILABLE_BODY: Final = {
    "detail": "logins cannot be checked now; try again later",
    "error": "limits_unavailable",
}
STORE_UNAVAILABLE_BODY: Final = {
    "detail": "sessions cannot be checked now; try again later",
    "error": "session_store_unavailable",
}


# ── Idle ─────────────────────────────────────────────────────────────────────────────────────


def test_every_staff_request_renews_its_sessions_activity_window() -> None:
    with serve() as served:
        served.script([staff_row()])
        response = served.client.get(ME, headers=staff_cookie())

    assert response.status_code == 200
    assert served.limiter.activity_calls == [ActivityCall("renew", BUSINESS, SESSION_ID)]
    assert served.limiter.calls == []  # no rate window on a staff read


def test_an_idle_session_is_the_one_401_before_the_role_check() -> None:
    with serve(limiter=FakeLimiter(activity="idle")) as served:
        served.script([staff_row()], [staff_row()])
        idle = served.client.get(ME, headers=staff_cookie())
        # An admin-only route: still the 401, never the reviewer's 403.
        admin = served.client.get("/v1/staff/metrics", headers=staff_cookie())
        served.use(ScriptedDatabase())
        anonymous = served.client.get(ME)

    assert idle.json() == UNAUTHORIZED_BODY and admin.json() == UNAUTHORIZED_BODY
    assert same_bytes(idle, admin, anonymous)  # one 401, byte for byte (S3)
    assert idle.headers["cache-control"] == NO_STORE


def test_once_idle_a_session_stays_refused() -> None:
    limiter = FakeLimiter(activity=["active", "idle", "active"])  # a fake: Redis never recreates
    with serve(limiter=limiter) as served:
        served.script([staff_row()], [staff_row()])
        first = served.client.get(ME, headers=staff_cookie())
        second = served.client.get(ME, headers=staff_cookie())

    assert (first.status_code, second.status_code) == (200, 401)


def test_redis_down_is_the_typed_503_never_a_pass() -> None:
    with serve(limiter=FakeLimiter(activity="raise")) as served:
        served.script([staff_row()])
        response = served.client.get(QUEUE, headers=staff_cookie())

    assert (response.status_code, response.json()) == (503, STORE_UNAVAILABLE_BODY)
    assert response.headers["cache-control"] == NO_STORE


def test_an_unknown_session_asks_redis_nothing() -> None:
    with serve() as served:
        served.script([])
        response = served.client.get(ME, headers=staff_cookie())

    assert response.json() == UNAUTHORIZED_BODY
    assert served.limiter.activity_calls == []


# ── Polls check, never renew (shesha 2026-12-16) ─────────────────────────────────────────────

POLL: Final = {"x-vp-poll": "1"}
"""What the dashboard's automatic reads send (`auth.dependencies.POLL_HEADER`)."""


def test_a_marked_poll_checks_the_window_and_never_renews_it() -> None:
    with serve() as served:
        served.script([staff_row()], [staff_row()])
        poll = served.client.get(ME, headers={**staff_cookie(), **POLL})
        click = served.client.get(ME, headers=staff_cookie())

    assert (poll.status_code, click.status_code) == (200, 200)
    assert served.limiter.activity_calls == [
        ActivityCall("check", BUSINESS, SESSION_ID),  # the poll: read only
        ActivityCall("renew", BUSINESS, SESSION_ID),  # a member's request: renewed, as before
    ]


@pytest.mark.parametrize("value", ["1", "0", "", "renew"])
def test_any_marker_value_only_takes_renewal_away(value: str) -> None:
    # The marker can only reduce what a request gets: whatever its value, the request is a poll.
    with serve() as served:
        served.script([staff_row()])
        served.client.get(ME, headers={**staff_cookie(), "x-vp-poll": value})

    assert [call.operation for call in served.limiter.activity_calls] == ["check"]


def test_a_marked_poll_on_an_expired_window_is_the_one_401() -> None:
    with serve(limiter=FakeLimiter(activity="idle")) as served:
        served.script([staff_row()])
        poll = served.client.get(QUEUE, headers={**staff_cookie(), **POLL})
        served.use(ScriptedDatabase())
        anonymous = served.client.get(ME)

    assert poll.json() == UNAUTHORIZED_BODY
    assert same_bytes(poll, anonymous)  # fail closed: the same 401 as any idle session
    assert [call.operation for call in served.limiter.activity_calls] == ["check"]


def test_a_marked_poll_with_redis_down_is_the_typed_503() -> None:
    with serve(limiter=FakeLimiter(activity="raise")) as served:
        served.script([staff_row()])
        response = served.client.get(QUEUE, headers={**staff_cookie(), **POLL})

    assert (response.status_code, response.json()) == (503, STORE_UNAVAILABLE_BODY)


class Kept(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_a_redis_failure_logs_its_error_type_never_only_guard_refused() -> None:
    # zara's PR 9 review: the 503's record names which Redis failure (a class name only). A
    # handler on the module's own logger: `create_app`'s `configure_logging` replaces the root's.
    kept = Kept()
    auth_logger = logging.getLogger("vectapilot_api.auth")
    auth_logger.addHandler(kept)
    try:
        with serve(limiter=FakeLimiter(activity="raise")) as served:
            served.script([staff_row()])
            served.client.get(ME, headers=staff_cookie())
    finally:
        auth_logger.removeHandler(kept)

    [record] = [r for r in kept.records if r.getMessage() == LOOKUP_UNAVAILABLE]
    assert record.__dict__["reason"] == REDIS_DOWN  # "ConnectionError", not "GuardRefused"


# ── Logout skips the window (zara's PR 9 review) ─────────────────────────────────────────────


@pytest.mark.parametrize("activity", ["active", "idle", "raise"])
def test_logout_revokes_whatever_the_activity_window_says(activity: ActivityMode) -> None:
    with serve(limiter=FakeLimiter(activity=activity)) as served:
        database = served.script([staff_row()], [object()])
        response = served.client.post(LOGOUT, headers={**SAME_ORIGIN, **staff_cookie()})

    assert response.status_code == 204, response.text
    assert served.limiter.activity_calls == []  # never asked: revoking is always safe
    statement, _ = database.connection.executed[1]
    assert statement == REVOKE_SESSION.text


# ── Login ────────────────────────────────────────────────────────────────────────────────────


def test_login_counts_the_client_then_opens_the_new_sessions_activity_window() -> None:
    with serve() as served:
        database = served.script([used_link()], [inserted(NEW_SESSION_ID)])
        response = login(served)

    assert response.status_code == 204
    assert served.limiter.calls == [
        LimiterCall("admit", BUSINESS, RouteSlug.STAFF_LOGIN, customered=False, clientele=True)
    ]
    assert served.limiter.activity_calls == [ActivityCall("open", BUSINESS, NEW_SESSION_ID)]
    assert [statement for statement, _ in database.connection.executed] == [
        USE_LOGIN_LINK.text,
        INSERT_SESSION.text,
    ]


def test_a_full_login_window_is_a_429_and_the_link_is_not_used() -> None:
    with serve(limiter=FakeLimiter(limit="refuse", retry_after_s=17)) as served:
        response = login(served)
        database: ScriptedDatabase = served.app.state.database

    assert response.status_code == 429
    assert response.json() == {
        "detail": "too many requests: retry after the number of seconds given",
        "error": "rate_limited",
        "retry_after_seconds": 17,
        "guidance": [],  # staff: no customer guidance
    }
    assert response.headers["retry-after"] == "17"
    assert response.headers["cache-control"] == NO_STORE
    assert "set-cookie" not in response.headers
    assert database.opened == []  # no transaction: the link stays unused
    assert served.limiter.activity_calls == []


def test_redis_down_at_the_login_window_is_a_typed_503_and_the_link_is_not_used() -> None:
    with serve(limiter=FakeLimiter(limit="raise")) as served:
        response = login(served)
        database: ScriptedDatabase = served.app.state.database

    assert (response.status_code, response.json()) == (503, LIMITS_UNAVAILABLE_BODY)
    assert response.headers["cache-control"] == NO_STORE
    assert database.opened == []


def test_an_activity_window_that_cannot_be_opened_fails_the_login_with_no_cookie() -> None:
    with serve(limiter=FakeLimiter(activity="raise")) as served:
        database = served.script([used_link()], [inserted(NEW_SESSION_ID)])
        response = login(served)

    assert (response.status_code, response.json()) == (503, LIMITS_UNAVAILABLE_BODY)
    assert "set-cookie" not in response.headers
    # Raised inside the transaction, after the insert: Postgres rolls both back (the canary).
    assert database.opened == [BUSINESS]
    assert served.limiter.activity_calls == [ActivityCall("open", BUSINESS, NEW_SESSION_ID)]


def test_a_malformed_link_is_the_one_401_before_any_window() -> None:
    with serve() as served:
        response = login(served, {"token": LINK + "x"})

    assert response.json() == UNAUTHORIZED_BODY
    assert served.limiter.calls == [] and served.limiter.activity_calls == []


# ── The setting ──────────────────────────────────────────────────────────────────────────────


def test_the_idle_default_is_the_30_minute_proposal_beside_the_8_hour_lifetime() -> None:
    fields = Settings.model_fields
    assert fields["staff_idle_timeout_seconds"].default == 30 * 60
    assert fields["staff_session_lifetime_seconds"].default == 8 * 60 * 60
    # Labelled where it is defined: rule 3, a proposal is never presented as a measurement.
    source = " ".join(Path(config.__file__).read_text("utf-8").split())
    assert "[D12 (a): 30 minutes, a proposal, not a measurement]" in source


def test_an_idle_timeout_above_the_absolute_lifetime_is_refused() -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(staff_session_lifetime_seconds=3_600, staff_idle_timeout_seconds=3_601)

    assert "staff_idle_timeout_seconds must be <= staff_session_lifetime_seconds" in str(
        refused.value
    )
    assert make_settings(staff_session_lifetime_seconds=3_600, staff_idle_timeout_seconds=3_600)
