"""Extraction review through its real routes (M8 PR 3, part 3b; S1, S5, S9, migration 0011, ADR
0017 E7, E10). Integration only, under tests/canary/ so the canary gate's no-skip rule covers them.
Against Postgres as the app role, on two planted businesses (`test_sessions.plant`) that each also
hold, planted here by the owner, the same extraction id (`read_paths.BAIT_EXTRACTION_ID`, live)
with a field in review (`pet_name`, its value and span the business's canary) and an accepted
field (`pet_species`), and an expired extraction with a field in review; served by
`tests.canary.widget.served_widgets`:

- **Staff A against B:** A's list and detail show A's extraction only (B's has the same id); A's
  cookie with B's prefix is the one 401.
- **Decisions change their own business only:** A's decisions are A's rows, B's rows stay byte for
  byte; the latest decision wins (a correction, then a confirm), append-only; a withdrawal makes
  the field undecided again and the extraction waits again (ananya's PR 3 review); a correction
  of the accepted field (a silent error) is stored.
- **What a field takes:** a confirm of the accepted field is 409, a withdrawal with nothing to
  withdraw 409, an unknown field 404, the expired extraction 404 (and not listed), B's
  extraction id from A's session A's own.
- **CSRF (S5) on a real decision:** from another origin it is a 403 and writes nothing.
- **Values and spans as text:** a hostile value comes back as the same JSON string.

Every planted business is removed afterwards (its extractions, with their fields and decisions,
then `sessions.SESSION_UPROOT`).
"""

import secrets
from collections.abc import AsyncIterator
from typing import Any, Final
from uuid import UUID

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.checks import Planted
from tests.canary.read_paths import BAIT_EXTRACTION_ID
from tests.canary.sessions import BAIT_STAFF_ID, SESSION_UPROOT, Purpose, bait_token
from tests.canary.test_sessions import app_url, owner_url, plant
from tests.canary.widget import SAME_ORIGIN, served_widgets
from tests.conftest import integration
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.dependencies import UNAUTHORIZED
from vectapilot_api.db import business_transaction

pytestmark = [integration, pytest.mark.anyio]

UNAUTHORIZED_BODY: Final = {"detail": UNAUTHORIZED, "error": "unauthorized"}
HOSTILE: Final = "<img src=x onerror=alert(1)>"
EXTRACTION: Final = text(
    "INSERT INTO extractions (business_id, id, kind, template_version, prompt_version,"
    " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days,"
    " created_at)"
    " VALUES (:b, :e, 'vaccination_record', 1, 'extract-fields.1', 'extraction-rules.1',"
    " 'needs_review', repeat('f', 64), 1, '{}', repeat('a', 32), 30,"
    " now() - make_interval(days => :age))"
)
REVIEW_FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page) VALUES (:b, :e, 'pet_name', 'review', 'medium', ARRAY['always_review'],"
    " to_jsonb(CAST(:value AS text)), :span, 1)"
)
ACCEPTED_FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page) VALUES (:b, :e, 'pet_species', 'accepted', 'high', '{}',"
    " to_jsonb(CAST('dog' AS text)), 'Species: dog', 1)"
)
REVIEWS: Final = text(
    "SELECT * FROM extraction_reviews WHERE business_id = :b ORDER BY decided_at, id"
)
EXPIRED_IDS: Final[dict[str, UUID]] = {}
"""Each planted business's expired extraction (random ids, unlike the shared bait)."""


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


async def plant_extractions(owner: AsyncEngine, business: Planted) -> UUID:
    """The bait extraction (live, shared id) and an expired one; the expired one's id."""
    expired = UUID(bytes=secrets.token_bytes(16), version=4)
    base = {"b": business.business_id}
    async with business_transaction(owner, business.business_id) as connection:
        for extraction_id, age in ((BAIT_EXTRACTION_ID, 0), (expired, 40)):
            await connection.execute(EXTRACTION, {**base, "e": extraction_id, "age": age})
            await connection.execute(
                REVIEW_FIELD,
                {**base, "e": extraction_id, "value": business.canary, "span": business.canary},
            )
        await connection.execute(ACCEPTED_FIELD, {**base, "e": BAIT_EXTRACTION_ID})
    return expired


@pytest.fixture
async def planted(
    owner_engine: AsyncEngine, app_engine: AsyncEngine
) -> AsyncIterator[tuple[Planted, Planted]]:
    seeded: list[Planted] = []
    try:
        for letter in "ab":
            business = await plant(owner_engine, app_engine, letter)
            seeded.append(business)
            EXPIRED_IDS[business.business_id] = await plant_extractions(owner_engine, business)
        yield seeded[0], seeded[1]
    finally:
        for business in seeded:
            async with business_transaction(owner_engine, business.business_id) as connection:
                for statement in (
                    text("DELETE FROM extractions WHERE business_id = :b"),  # fields, decisions
                    *SESSION_UPROOT,
                    text("DELETE FROM businesses WHERE business_id = :b"),
                ):
                    await connection.execute(statement, {"b": business.business_id})
            EXPIRED_IDS.pop(business.business_id, None)


def cookie(token: str) -> dict[str, str]:
    return {"cookie": f"{STAFF_COOKIE}={token}"}


def staff(business: Planted) -> dict[str, str]:
    """`business`'s live bait staff session (a reviewer, `BAIT_STAFF_ID`)."""
    return cookie(bait_token(business.business_id, Purpose.STAFF))


def edited(mine: Planted, other: Planted) -> str:
    secret = bait_token(mine.business_id, Purpose.STAFF).rpartition(".")[2]
    return f"{other.business_id}.{secret}"


def listing(client: TestClient, who: dict[str, str], **params: str) -> httpx2.Response:
    client.cookies.clear()
    return client.get("/v1/staff/extractions", params=params, headers=who)


def detail(client: TestClient, who: dict[str, str], extraction_id: Any) -> httpx2.Response:
    client.cookies.clear()
    return client.get(f"/v1/staff/extractions/{extraction_id}", headers=who)


def decide(
    client: TestClient,
    who: dict[str, str],
    extraction_id: Any,
    field: str,
    body: dict[str, Any],
    **headers: str,
) -> httpx2.Response:
    client.cookies.clear()
    return client.post(
        f"/v1/staff/extractions/{extraction_id}/fields/{field}/decisions",
        json=body,
        headers={**SAME_ORIGIN, **who, **headers},
    )


async def reviews(engine: AsyncEngine, business_id: str) -> list[dict[str, Any]]:
    """Every decision of `business_id`, as the owner, oldest first."""
    async with business_transaction(engine, business_id) as connection:
        result = await connection.execute(REVIEWS, {"b": business_id})
        return [dict(row._mapping) for row in result]


# ── Staff A against B ────────────────────────────────────────────────────────────────────────


async def test_each_businesss_staff_sees_only_its_own_extraction(
    planted: tuple[Planted, Planted],
) -> None:
    a, b = planted
    with served_widgets([a.business_id, b.business_id]) as client:
        lists = {p.business_id: listing(client, staff(p)) for p in planted}
        details = {p.business_id: detail(client, staff(p), BAIT_EXTRACTION_ID) for p in planted}
        moved = detail(client, cookie(edited(a, b)), BAIT_EXTRACTION_ID)

    for mine, other in ((a, b), (b, a)):
        page, found = lists[mine.business_id], details[mine.business_id]
        assert page.status_code == 200 and found.status_code == 200, (page.text, found.text)
        assert [item["id"] for item in page.json()["items"]] == [str(BAIT_EXTRACTION_ID)]
        fields = {f["field"]: f for f in found.json()["fields"]}
        assert (fields["pet_name"]["value"], fields["pet_name"]["span"]) == (
            mine.canary,
            mine.canary,
        )
        for marker in (other.canary, other.business_id):
            assert marker not in page.text and marker not in found.text
    assert (moved.status_code, moved.json()) == (401, UNAUTHORIZED_BODY)


async def test_an_expired_extraction_is_neither_listed_nor_shown_nor_decided(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    expired = EXPIRED_IDS[a.business_id]
    with served_widgets([a.business_id]) as client:
        lists = [listing(client, staff(a), status=s) for s in ("needs_review", "reviewed")]
        shown = detail(client, staff(a), expired)
        decided = decide(client, staff(a), expired, "pet_name", {"decision": "confirmed"})

    assert all(str(expired) not in page.text for page in lists)
    assert (shown.status_code, shown.json()["error"]) == (404, "extraction_not_found")
    assert (decided.status_code, decided.json()["error"]) == (404, "extraction_not_found")
    assert await reviews(owner_engine, a.business_id) == []


# ── Decisions ────────────────────────────────────────────────────────────────────────────────


async def test_decisions_are_appended_in_their_own_business_and_the_latest_wins(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, b = planted
    before_b = await reviews(owner_engine, b.business_id)
    with served_widgets([a.business_id, b.business_id]) as client:
        corrected = decide(
            client,
            staff(a),
            BAIT_EXTRACTION_ID,
            "pet_name",
            {"decision": "corrected", "value": "Bela"},
        )
        confirmed = decide(
            client, staff(a), BAIT_EXTRACTION_ID, "pet_name", {"decision": "confirmed"}
        )
        shown = detail(client, staff(a), BAIT_EXTRACTION_ID)
        reviewed = listing(client, staff(a), status="reviewed")
        waiting = listing(client, staff(a))
        b_shown = detail(client, staff(b), BAIT_EXTRACTION_ID)
        silent = decide(
            client,
            staff(a),
            BAIT_EXTRACTION_ID,
            "pet_species",
            {"decision": "corrected", "value": "cat"},
        )
        withdrawn = decide(
            client, staff(a), BAIT_EXTRACTION_ID, "pet_name", {"decision": "withdrawn"}
        )
        undecided = detail(client, staff(a), BAIT_EXTRACTION_ID)
        waiting_again = listing(client, staff(a))

    assert (corrected.status_code, confirmed.status_code) == (201, 201), corrected.text
    assert (silent.status_code, withdrawn.status_code) == (201, 201), silent.text
    assert corrected.json()["decided_by"] == str(BAIT_STAFF_ID)
    stored = await reviews(owner_engine, a.business_id)
    assert [(row["field"], row["decision"], row["value"]) for row in stored] == [
        ("pet_name", "corrected", "Bela"),
        ("pet_name", "confirmed", None),
        ("pet_species", "corrected", "cat"),
        ("pet_name", "withdrawn", None),
    ]
    assert {row["decided_by"] for row in stored} == {BAIT_STAFF_ID}
    fields = {f["field"]: f for f in shown.json()["fields"]}
    current = fields["pet_name"]["decision"]
    assert (current["decision"], current["value"]) == ("confirmed", None)
    assert fields["pet_name"]["decisions"] == 2
    assert fields["pet_species"]["decision"] is None
    assert [item["id"] for item in reviewed.json()["items"]] == [str(BAIT_EXTRACTION_ID)]
    assert waiting.json()["items"] == []  # nothing left to review in A
    assert await reviews(owner_engine, b.business_id) == before_b  # B byte for byte
    b_fields = {f["field"]: f for f in b_shown.json()["fields"]}
    assert b_fields["pet_name"]["decision"] is None  # B's same id was never decided
    after = {f["field"]: f for f in undecided.json()["fields"]}
    assert (after["pet_name"]["decision"], after["pet_name"]["decisions"]) == (None, 3)
    assert after["pet_species"]["decision"]["value"] == "cat"
    assert [item["id"] for item in waiting_again.json()["items"]] == [str(BAIT_EXTRACTION_ID)]


@pytest.mark.parametrize(
    ("field", "body", "status", "error"),
    [
        ("pet_species", {"decision": "confirmed"}, 409, "field_not_in_review"),
        ("pet_species", {"decision": "withdrawn"}, 409, "nothing_to_withdraw"),
        ("microchip_number", {"decision": "confirmed"}, 404, "field_not_found"),
    ],
    ids=["a confirm of an accepted field", "nothing to withdraw", "an unknown field"],
)
async def test_a_decision_its_field_does_not_take_is_refused_and_writes_nothing(
    planted: tuple[Planted, Planted],
    owner_engine: AsyncEngine,
    field: str,
    body: dict[str, str],
    status: int,
    error: str,
) -> None:
    a, _ = planted
    with served_widgets([a.business_id]) as client:
        response = decide(client, staff(a), BAIT_EXTRACTION_ID, field, body)

    assert (response.status_code, response.json()["error"]) == (status, error)
    assert await reviews(owner_engine, a.business_id) == []


async def test_a_decision_from_another_origin_is_a_403_and_writes_nothing(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    with served_widgets([a.business_id]) as client:
        refused = [
            decide(
                client,
                staff(a),
                BAIT_EXTRACTION_ID,
                "pet_name",
                {"decision": "confirmed"},
                origin="https://evil.example",
            ),
            decide(
                client,
                staff(a),
                BAIT_EXTRACTION_ID,
                "pet_name",
                {"decision": "confirmed"},
                **{"sec-fetch-site": "cross-site"},
            ),
        ]

    assert [r.status_code for r in refused] == [403, 403]
    assert await reviews(owner_engine, a.business_id) == []


async def test_a_hostile_value_comes_back_as_the_same_text(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine
) -> None:
    a, _ = planted
    with served_widgets([a.business_id]) as client:
        corrected = decide(
            client,
            staff(a),
            BAIT_EXTRACTION_ID,
            "pet_name",
            {"decision": "corrected", "value": HOSTILE},
        )
        shown = detail(client, staff(a), BAIT_EXTRACTION_ID)

    assert corrected.status_code == 201, corrected.text
    assert shown.headers["content-type"] == "application/json"
    fields = {f["field"]: f for f in shown.json()["fields"]}
    assert fields["pet_name"]["decision"]["value"] == HOSTILE  # data, never markup (S9)
    assert shown.headers["cache-control"] == "no-store"
