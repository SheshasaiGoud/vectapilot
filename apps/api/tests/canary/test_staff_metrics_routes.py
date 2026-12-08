"""The admin metrics route against Postgres (M9 PR 6; D9 (a), D20 (a), O15, ADR 0009). Integration
only, under tests/canary/ so the canary gate's no-skip rule covers it. Two planted businesses
(`test_sessions.plant`, each with its live admin and reviewer bait sessions), served by
`tests.canary.widget.served_widgets` as the app role, through PR 4's real reader under RLS:

- **Each admin sees only its own business's turns.** A gets 2 answer turns and 1 hand-off in the
  last day plus 1 answer turn 3 days ago; B gets 4 hand-offs in the last day. The trace ids are
  shared on purpose (A's traces 1-4 are B's traces 1-4, the bait pattern): a read that crossed
  businesses would merge them. A's admin gets 3 turns in 24 h and 4 in 7 d and in its retention;
  B's admin gets 4 hand-offs in every window, never one of A's answers.
- **Roles and the session:** A's reviewer is a 403 that reads nothing; A's admin cookie with B's
  prefix is the one 401.
- **Red proof:** the same route with a reader that ignores the session's business (B's rows for
  A's admin) is refused with a 503, never B's numbers: PR 4's own business check is live on this
  path, so the isolation assertions above can fail.

Every number here is synthetic, planted to exercise a rule. Every planted business is removed
afterwards (its spans first, then `sessions.SESSION_UPROOT`).
"""

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any, Final

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.checks import Planted
from tests.canary.sessions import BAIT_WIDGET_SESSION_ID, SESSION_UPROOT, Purpose, bait_token
from tests.canary.test_sessions import app_url, owner_url, plant
from tests.canary.widget import served_widgets
from tests.conftest import integration
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.db import Database, business_transaction
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow
from vectapilot_api.staff.metrics import PostgresMetricsReader, get_metrics_reader

pytestmark = [integration, pytest.mark.anyio]

METRICS: Final = "/v1/staff/metrics"
PLANT_ROOT: Final = text(
    "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
    " session_id, started_at, start_offset_ms, duration_ms, approximate, status, attrs,"
    " retention_days)"
    " VALUES (:b, :trace_id, :span_id, NULL, 'http.request', 0, :session_id,"
    " now() - CAST(:ago AS interval), 0, :span_ms, false, 'ok',"
    ' CAST(\'{"route": "/v1/widget/messages", "http_status": 200}\' AS jsonb), 14)'
)
"""A widget turn's root span, started `ago` before now (at least a minute: the app's clock ends the
window, and a database clock a little ahead must not push a turn past it)."""
PLANT_TURN: Final = text(
    "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, reason, priority,"
    " answer_outcome, channel, ui_language, server_latency_ms)"
    " VALUES (:b, :session_id, :trace_id, :kind, :reason, :priority, :outcome, 'web', 'en', :ms)"
)
"""Its M8 row (migration 0009's checks: a reason and a priority exactly on a hand-off, an outcome
exactly on an answer)."""

ANSWER: Final = {"kind": "answer", "reason": None, "priority": None, "outcome": "answered"}
HANDOFF: Final = {"kind": "handoff", "reason": "safety", "priority": "urgent", "outcome": None}
PLANTS: Final[dict[str, list[tuple[int, timedelta, dict[str, Any]]]]] = {
    "a": [
        (1, timedelta(minutes=1), ANSWER),
        (2, timedelta(minutes=2), ANSWER),
        (3, timedelta(minutes=3), HANDOFF),
        (4, timedelta(days=3), ANSWER),
    ],
    "b": [(n, timedelta(minutes=n), HANDOFF) for n in (1, 2, 3, 4)],
}
"""Per business: (trace number, how long ago, the turn). Synthetic; the trace ids are shared."""


def trace(n: int) -> str:
    return f"{0xC0FFEE:08x}{n:024x}"


def span(n: int) -> str:
    return f"{0xC0FFEE:08x}{n:08x}"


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
                for n, ago, turn in PLANTS[letter]:
                    params = {
                        "b": business.business_id,
                        "trace_id": trace(n),
                        "span_id": span(n),
                        "session_id": BAIT_WIDGET_SESSION_ID,
                        "ago": ago,
                        "span_ms": 100.0 * n,
                        "ms": 100 * n,
                        **turn,
                    }
                    await connection.execute(PLANT_ROOT, params)
                    await connection.execute(PLANT_TURN, params)
        yield seeded[0], seeded[1]
    finally:
        for business in seeded:
            async with business_transaction(owner_engine, business.business_id) as connection:
                for statement in (
                    text("DELETE FROM trace_spans WHERE business_id = :b"),
                    *SESSION_UPROOT,
                    text("DELETE FROM businesses WHERE business_id = :b"),
                ):
                    await connection.execute(statement, {"b": business.business_id})


def cookie(business_id: str, purpose: Purpose) -> dict[str, str]:
    return {"cookie": f"{STAFF_COOKIE}={bait_token(business_id, purpose)}"}


def kinds(body: dict[str, Any]) -> dict[str, int]:
    return {count["code"]: count["k"] for count in body["turns_by_kind"]}


async def test_each_admin_sees_only_its_own_businesss_turns(
    planted: tuple[Planted, Planted],
) -> None:
    a, b = planted
    with served_widgets([a.business_id, b.business_id]) as client:
        answers = {
            (who.business_id, window): client.get(
                METRICS, params={"window": window}, headers=cookie(who.business_id, Purpose.ADMIN)
            )
            for who in (a, b)
            for window in ("24h", "7d", "retention")
        }

    for (business_id, window), response in answers.items():
        assert response.status_code == 200, (business_id, window, response.text)
        body = response.json()
        assert body["business_id"] == business_id and body["window"] == window
        other = b if business_id == a.business_id else a
        assert other.business_id not in response.text and other.canary not in response.text
        assert body["synthetic"] is True and "cost" not in body
    a_day = answers[a.business_id, "24h"].json()
    assert (a_day["turns"], kinds(a_day)) == (3, {"answer": 2, "handoff": 1})
    for window in ("7d", "retention"):
        assert kinds(answers[a.business_id, window].json()) == {"answer": 3, "handoff": 1}
    for window in ("24h", "7d", "retention"):
        body = answers[b.business_id, window].json()
        assert (body["turns"], kinds(body)) == (4, {"handoff": 4})
        assert body["answer_turns"] == 0  # none of A's answers
        assert body["sessions"] == 1


async def test_a_reviewer_is_a_403_and_a_cookie_with_the_other_prefix_is_the_one_401(
    planted: tuple[Planted, Planted],
) -> None:
    a, b = planted
    admin = bait_token(a.business_id, Purpose.ADMIN)
    edited = f"{b.business_id}.{admin.rpartition('.')[2]}"
    with served_widgets([a.business_id, b.business_id]) as client:
        reviewer = client.get(METRICS, headers=cookie(a.business_id, Purpose.STAFF))
        client.cookies.clear()
        crossed = client.get(METRICS, headers={"cookie": f"{STAFF_COOKIE}={edited}"})

    assert (reviewer.status_code, reviewer.json()["error"]) == (403, "role_refused")
    assert (crossed.status_code, crossed.json()["error"]) == (401, "unauthorized")


class OtherBusinessReader:
    """A reader that ignores the session's business and reads `other`'s rows (a route bug)."""

    def __init__(self, database: Database, other: str) -> None:
        self._reader = PostgresMetricsReader(database)
        self._other = other

    async def __call__(self, business_id: str, window: ReportWindow) -> ReportRows:
        return await self._reader(self._other, window)


async def test_red_proof_a_reader_of_the_other_business_is_refused_not_shown(
    planted: tuple[Planted, Planted],
) -> None:
    a, b = planted
    with served_widgets([a.business_id, b.business_id]) as client:
        app = client.app
        assert isinstance(app, FastAPI)
        database: Database = app.state.database
        honest = client.get(METRICS, headers=cookie(a.business_id, Purpose.ADMIN))
        reader = OtherBusinessReader(database, b.business_id)
        app.dependency_overrides[get_metrics_reader] = lambda: reader
        client.cookies.clear()
        crossed = client.get(METRICS, headers=cookie(a.business_id, Purpose.ADMIN))

    assert honest.status_code == 200 and kinds(honest.json()) == {"answer": 2, "handoff": 1}
    assert (crossed.status_code, crossed.json()["error"]) == (503, "metrics_unavailable")
    assert b.business_id not in crossed.text
    assert json.loads(crossed.text).keys() == {"detail", "error"}
