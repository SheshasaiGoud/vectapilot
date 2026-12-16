"""M10 PR 9 (D19 (b)): urgent-queue flood control never drops or delays a red-flag hand-off. Unit:
the real app with the guards on, `FakeLimiter`, `ScriptedDatabase` (`tests.widget.guarded`).

The control is on the way in, never on the emergency path:
- **New sessions are bounded per client** (the client's window beside the business's, in one
  script): one client can open only so many sessions a minute, and a session holds at most one
  open hand-off (S17), so one client can put only so many new urgent items in a business's queue
  a minute (the arithmetic, not a measurement: at most `session_limit_client_per_minute` per
  client per minute, and `session_limit_business_per_minute` for the business).
- **A message on an open session is never limited before the red-flag screen** (M7 G1): with
  every window full, or Redis down, a red-flag message still hands off urgent, with the guidance,
  and is queued. Nothing groups, holds back or reorders it: urgent items stay oldest first.
- A full creation window is a 429 that carries the guidance for a health business (G3), so a
  customer refused a session still sees what to do in an emergency.
"""

from typing import Final

from tests.auth.fakes import BUSINESS
from tests.widget.guarded import BENIGN, RAT_POISON, serve_guarded, stored_row
from tests.widget.helpers import guidance_of
from tests.widget.served import SAME_ORIGIN
from vectapilot_api.guards.fake_limiter import FakeLimiter, LimiterCall
from vectapilot_api.guards.limits import RATE_LIMITED
from vectapilot_api.guards.types import RouteSlug

GUIDANCE: Final = guidance_of(BUSINESS)


def test_a_red_flag_message_over_the_limit_still_hands_off_urgent_and_is_queued() -> None:
    with serve_guarded(limiter=FakeLimiter(limit="refuse")) as served:
        served.script()
        limited = served.send(BENIGN)
        served.script([stored_row()], [])
        emergency = served.send(RAT_POISON)

    assert limited.status_code == 429 and limited.json()["error"] == RATE_LIMITED
    assert emergency.status_code == 200
    body = emergency.json()
    assert (body["turn"]["kind"], body["turn"]["reason"], body["turn"]["priority"]) == (
        "handoff",
        "safety",
        "urgent",
    )
    assert body["turn"]["guidance"] == GUIDANCE
    assert body["handoff"]["queued"] is True
    # The emergency asked the limiter nothing: only the benign message met the full window.
    assert served.limiter.calls == [LimiterCall("admit", BUSINESS, RouteSlug.AGENT, True)]


def test_a_client_over_its_session_window_gets_the_guidance_and_open_sessions_still_hand_off() -> (
    None
):
    with serve_guarded(limiter=FakeLimiter(limit="refuse")) as served:
        refused = served.client.post(
            "/v1/widget/sessions",
            json={"business_id": BUSINESS, "ui_language": "en"},
            headers=SAME_ORIGIN,
        )
        served.script([stored_row()], [])
        emergency = served.send(RAT_POISON)

    assert refused.status_code == 429
    assert refused.json()["guidance"] == GUIDANCE  # a health business: what to do now (G3)
    assert served.limiter.calls[0] == LimiterCall(
        "admit", BUSINESS, RouteSlug.SESSION, customered=False, clientele=True
    )
    assert emergency.json()["turn"]["priority"] == "urgent"
    assert emergency.json()["handoff"]["queued"] is True
