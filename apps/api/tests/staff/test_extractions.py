"""Extraction review's statements without a database (M8 PR 3, part 3b; migration 0011, ADR 0017
E7, E10): `staff.extractions` on `ScriptedConnection`. Against Postgres (RLS, the policies, the
latest decision winning, the cascade): `tests/test_migrations.py` and
`tests/canary/test_staff_review_routes.py`."""

import re
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.exc import MultipleResultsFound

from tests.auth.fakes import BUSINESS, STAFF_ID, ScriptedConnection, as_connection
from tests.staff.rows import (
    CREATED,
    DECISION_ID,
    EXTRACTION_ID,
    decision_row,
    extraction_row,
    field_row,
    review_row,
)
from vectapilot_api.extraction.routing import DocumentStatus, FieldStatus, Level, Reason
from vectapilot_api.staff import extractions
from vectapilot_api.staff.extractions import (
    DECIDE,
    DECISION_STATE,
    EXTRACTION,
    FIELDS,
    PAGE_MAX,
    REVIEW_LIST,
    STATEMENTS,
    VALUE_MAX,
    Decision,
    DecisionRefusal,
    ReviewCursor,
    ReviewStatus,
    StoredDecision,
    decide_field,
    decision_refusal,
    extraction_detail,
    review_page,
)

pytestmark = pytest.mark.anyio

WRITES: re.Pattern[str] = re.compile(r"\b(UPDATE|DELETE|TRUNCATE|MERGE)\b", re.IGNORECASE)


# ── The statements themselves ────────────────────────────────────────────────────────────────


def test_every_statement_names_the_business_once_and_reads_live_extractions_only() -> None:
    assert set(STATEMENTS) == {REVIEW_LIST, EXTRACTION, FIELDS, DECIDE, DECISION_STATE}
    for statement in STATEMENTS:
        sql = statement.text
        # Exactly one clause on the business: the canary's red proof removes it.
        assert sql.count("business_id = :business_id AND ") == 1, sql
        assert "e.expires_at > now()" in sql, sql  # the owner's connection has no policy
        assert not WRITES.search(sql), sql  # append-only: never an UPDATE or DELETE
    # Only the decision writes, and only into `extraction_reviews`.
    writers = [s for s in STATEMENTS if "INSERT" in s.text.upper()]
    assert writers == [DECIDE]
    assert DECIDE.text.startswith("INSERT INTO extraction_reviews ")
    # The detail never reads the file's hash (only the owner's export does).
    assert all("file_sha256" not in s.text for s in STATEMENTS)


def test_each_decision_is_inserted_only_where_its_field_takes_it() -> None:
    # ananya's PR 3 review: `confirmed` on a field in review only; `corrected` and `rejected` on
    # any field of a live extraction; a correction differs from the stored value; `withdrawn`
    # only over a decision that decides the field.
    sql = DECIDE.text
    assert " AND (CAST(:decision AS text) <> 'confirmed' OR f.status = 'review')" in sql
    assert (
        " AND (CAST(:decision AS text) <> 'corrected'"
        " OR (f.value #>> '{}') IS DISTINCT FROM CAST(:value AS text))"
    ) in sql
    assert (
        " AND (CAST(:decision AS text) <> 'withdrawn'"
        " OR d.decision IN ('confirmed', 'corrected', 'rejected'))"
    ) in sql
    assert f"LEFT JOIN LATERAL ({extractions._LATEST}) d ON true" in sql
    assert " AND f.status = 'review' AND " not in sql  # no longer a rule for every decision


def test_the_latest_decision_is_by_time_then_id() -> None:
    assert "ORDER BY r.decided_at DESC, r.id DESC LIMIT 1" in FIELDS.text
    assert "ORDER BY r.decided_at DESC, r.id DESC LIMIT 1" in extractions._LATEST
    assert "ORDER BY e.created_at, e.id LIMIT :limit" in REVIEW_LIST.text


def test_the_list_reads_each_fields_latest_decision_never_the_whole_history() -> None:
    # ananya's PR 3 review: one indexed read per field (`extraction_reviews_latest`), never a
    # DISTINCT over every decision of the business for each page.
    sql = REVIEW_LIST.text
    assert f"LEFT JOIN LATERAL ({extractions._LATEST}) d ON true" in sql
    assert "DISTINCT" not in sql
    assert extractions._LATEST.startswith(
        "SELECT r.decision FROM extraction_reviews r WHERE r.business_id = f.business_id"
        " AND r.extraction_id = f.extraction_id AND r.field = f.field"
    )


def test_needs_review_means_a_field_in_review_is_still_undecided() -> None:
    # Mutation probe X07 (adapted to the per-field read): `needs_review` while decided <
    # in_review, `reviewed` once they are equal; a withdrawn field is undecided.
    sql = REVIEW_LIST.text
    decided = "count(f.field) FILTER (WHERE f.status = 'review' AND d.decision <> 'withdrawn')"
    in_review = "count(f.field) FILTER (WHERE f.status = 'review')"
    assert f"WHEN 'needs_review' THEN e.status = 'needs_review' AND {decided} < {in_review}" in sql
    assert f"WHEN 'reviewed' THEN e.status = 'needs_review' AND {decided} = {in_review}" in sql
    assert "ELSE e.status = 'complete' END" in sql


def test_the_review_list_pages_strictly_after_the_cursor_in_its_own_order() -> None:
    # Mutation probe X09: the keyset is the ORDER BY's tuple, strictly after (`>=` repeats the
    # cursor's row).
    sql = REVIEW_LIST.text
    assert sql.endswith(" ORDER BY e.created_at, e.id LIMIT :limit")
    assert (
        " OR (e.created_at, e.id) > (CAST(:after_created_at AS timestamptz),"
        " CAST(:after_id AS uuid)))"
    ) in sql


def test_the_enums_mirror_the_migration() -> None:
    assert tuple(d.value for d in Decision) == ("confirmed", "corrected", "rejected", "withdrawn")
    assert {Decision.CONFIRMED, Decision.CORRECTED, Decision.REJECTED} == extractions.SETTLED
    assert VALUE_MAX == 200
    assert {s.value for s in ReviewStatus} == {"needs_review", "reviewed", "complete"}


# ── The cursor ───────────────────────────────────────────────────────────────────────────────


def test_a_cursor_round_trips_and_matches_its_pattern() -> None:
    cursor = ReviewCursor(CREATED, EXTRACTION_ID)
    encoded = cursor.encode()

    assert re.fullmatch(extractions.CURSOR_PATTERN, encoded)
    assert len(encoded) <= extractions.CURSOR_MAX
    assert ReviewCursor.parse(encoded) == cursor


@pytest.mark.parametrize(
    "value",
    ["", "1", "x.y", f"-1.{EXTRACTION_ID.hex}", f"{'9' * 30}.{EXTRACTION_ID.hex}", "1.nothex"],
)
def test_anything_else_is_not_a_cursor(value: str) -> None:
    with pytest.raises(ValueError):
        ReviewCursor.parse(value)


# ── The review list ──────────────────────────────────────────────────────────────────────────


async def test_a_page_is_one_read_with_its_filter_and_the_next_cursor() -> None:
    rows = [
        review_row(id=UUID(int=n), created_at=CREATED + timedelta(seconds=n)) for n in (1, 2, 3)
    ]
    connection = ScriptedConnection([rows])
    after = ReviewCursor(CREATED, UUID(int=9))

    page = await review_page(
        as_connection(connection), BUSINESS, status=ReviewStatus.REVIEWED, after=after, limit=2
    )

    [(statement, params)] = connection.executed
    assert statement == REVIEW_LIST.text
    assert params == {
        "business_id": BUSINESS,
        "status": "reviewed",
        "after_created_at": CREATED,
        "after_id": UUID(int=9),
        "limit": 3,
    }
    assert [row.id for row in page.rows] == [UUID(int=1), UUID(int=2)]
    assert page.next_cursor == ReviewCursor(CREATED + timedelta(seconds=2), UUID(int=2))
    first = page.rows[0]
    assert (first.status, first.failure, first.fields, first.in_review, first.decided) == (
        DocumentStatus.NEEDS_REVIEW,
        None,
        2,
        1,
        0,
    )


async def test_the_last_page_has_no_cursor_and_the_defaults_are_the_working_list() -> None:
    connection = ScriptedConnection([[review_row(failure_reason="timeout")]])

    page = await review_page(as_connection(connection), BUSINESS)

    params = connection.executed[0][1]
    assert (params["status"], params["after_id"], params["limit"]) == ("needs_review", None, 51)
    assert page.next_cursor is None and page.rows[0].failure is Reason.TIMEOUT


@pytest.mark.parametrize("limit", [0, PAGE_MAX + 1])
async def test_a_page_outside_its_bounds_raises_before_any_sql(limit: int) -> None:
    connection = ScriptedConnection()
    with pytest.raises(ValueError):
        await review_page(as_connection(connection), BUSINESS, limit=limit)
    assert connection.executed == []


# ── The detail ───────────────────────────────────────────────────────────────────────────────


async def test_the_detail_reads_the_extraction_then_its_fields_with_their_decisions() -> None:
    decided = field_row(
        field="vaccine",
        decision="corrected",
        decided_value="Rabies",
        decided_by=STAFF_ID,
        decided_at=CREATED,
        decisions=2,
    )
    absent = field_row(
        field="microchip", status="absent", level=None, reasons=[], value=None, span=None, page=None
    )
    withdrawn = field_row(
        field="pet_name", decision="withdrawn", decided_by=STAFF_ID, decided_at=CREATED, decisions=3
    )
    connection = ScriptedConnection(
        [[extraction_row(image_pages=[1])], [decided, absent, withdrawn]]
    )

    found = await extraction_detail(as_connection(connection), BUSINESS, EXTRACTION_ID)

    assert found is not None
    params = {"business_id": BUSINESS, "extraction_id": EXTRACTION_ID}
    assert connection.executed == [(EXTRACTION.text, params), (FIELDS.text, params)]
    assert found.extraction.image_pages == (1,)
    first, second, third = found.fields
    assert (first.status, first.level, first.reasons) == (
        FieldStatus.REVIEW,
        Level.MEDIUM,
        (Reason.ALWAYS_REVIEW,),
    )
    assert first.current is not None
    assert (first.current.decision, first.current.value, first.decisions) == (
        Decision.CORRECTED,
        "Rabies",
        2,
    )
    assert (second.status, second.level, second.reasons, second.current, second.decisions) == (
        FieldStatus.ABSENT,
        None,
        (),
        None,
        0,
    )
    # A withdrawn latest decision: undecided again, its history still counted (ananya).
    assert (third.current, third.decisions) == (None, 3)


async def test_an_unknown_extraction_reads_no_fields() -> None:
    connection = ScriptedConnection([[]])
    assert await extraction_detail(as_connection(connection), BUSINESS, EXTRACTION_ID) is None
    assert len(connection.executed) == 1


async def test_two_extraction_rows_raise_instead_of_choosing() -> None:
    # The canary's red proof: a detail that lost its business clause reads the shared id twice.
    connection = ScriptedConnection([[extraction_row(), extraction_row(business_id="other")]])
    with pytest.raises(MultipleResultsFound):
        await extraction_detail(as_connection(connection), BUSINESS, EXTRACTION_ID)


# ── A decision ───────────────────────────────────────────────────────────────────────────────


async def test_a_decision_is_one_insert_and_returns_the_stored_row() -> None:
    connection = ScriptedConnection([[decision_row()]])

    stored = await decide_field(
        as_connection(connection),
        BUSINESS,
        EXTRACTION_ID,
        "pet_name",
        STAFF_ID,
        decision=Decision.CORRECTED,
        value="Bela",
    )

    assert stored == StoredDecision(
        business_id=BUSINESS,
        id=DECISION_ID,
        extraction_id=EXTRACTION_ID,
        field="pet_name",
        decision=Decision.CORRECTED,
        value="Bela",
        decided_by=STAFF_ID,
        decided_at=CREATED + timedelta(hours=1),
    )
    assert connection.executed == [
        (
            DECIDE.text,
            {
                "business_id": BUSINESS,
                "extraction_id": EXTRACTION_ID,
                "field": "pet_name",
                "staff_id": STAFF_ID,
                "decision": "corrected",
                "value": "Bela",
            },
        )
    ]


def state(
    status: str | None = "review", stored: str | None = "Bella", latest: str | None = None
) -> SimpleNamespace:
    """`DECISION_STATE`'s row."""
    return SimpleNamespace(id=EXTRACTION_ID, status=status, stored_value=stored, latest=latest)


CONFIRM = (Decision.CONFIRMED, None)
CORRECT = (Decision.CORRECTED, "Bela")
REJECT = (Decision.REJECTED, None)
WITHDRAW = (Decision.WITHDRAWN, None)


@pytest.mark.parametrize(
    ("row", "decision", "refusal"),
    [
        (None, CONFIRM, DecisionRefusal.EXTRACTION_NOT_FOUND),
        (state(status=None), CORRECT, DecisionRefusal.FIELD_NOT_FOUND),
        (state(status="accepted"), CONFIRM, DecisionRefusal.NOT_IN_REVIEW),
        (state(status="absent", stored=None), CONFIRM, DecisionRefusal.NOT_IN_REVIEW),
        (state(status="accepted"), CORRECT, DecisionRefusal.CHANGED),
        (state(status="absent", stored=None), REJECT, DecisionRefusal.CHANGED),
        (state(stored="Bela"), CORRECT, DecisionRefusal.CORRECTION_UNCHANGED),
        (state(status="accepted", stored="Bela"), CORRECT, DecisionRefusal.CORRECTION_UNCHANGED),
        (state(), WITHDRAW, DecisionRefusal.NOTHING_TO_WITHDRAW),
        (state(latest="withdrawn"), WITHDRAW, DecisionRefusal.NOTHING_TO_WITHDRAW),
        (state(latest="rejected"), WITHDRAW, DecisionRefusal.CHANGED),
        (state(), CONFIRM, DecisionRefusal.CHANGED),
    ],
    ids=[
        "no extraction",
        "no field",
        "confirm an accepted field",
        "confirm an absent field",
        "correct an accepted field: allowed",
        "reject an absent field: allowed",
        "a correction to the stored value",
        "a correction to an accepted field's stored value",
        "withdraw nothing",
        "withdraw twice",
        "withdraw a decision: allowed",
        "changed",
    ],
)
async def test_a_decision_that_inserted_nothing_names_why(
    row: SimpleNamespace | None, decision: tuple[Decision, str | None], refusal: DecisionRefusal
) -> None:
    connection = ScriptedConnection([[], [] if row is None else [row]])

    outcome = await decide_field(
        as_connection(connection),
        BUSINESS,
        EXTRACTION_ID,
        "pet_name",
        STAFF_ID,
        decision=decision[0],
        value=decision[1],
    )

    assert outcome is refusal
    assert decision_refusal(row, *decision) is refusal
    assert [statement for statement, _ in connection.executed] == [DECIDE.text, DECISION_STATE.text]
    assert connection.executed[1][1] == {
        "business_id": BUSINESS,
        "extraction_id": EXTRACTION_ID,
        "field": "pet_name",
    }


@pytest.mark.parametrize(
    ("decision", "value"),
    [
        (Decision.CORRECTED, None),
        (Decision.CONFIRMED, "Bela"),
        (Decision.REJECTED, "Bela"),
        (Decision.WITHDRAWN, "Bela"),
        (Decision.CORRECTED, ""),
        (Decision.CORRECTED, "x" * (VALUE_MAX + 1)),
    ],
    ids=[
        "correction without a value",
        "confirm with one",
        "reject with one",
        "withdraw with one",
        "empty",
        "too long",
    ],
)
async def test_a_value_that_does_not_fit_its_decision_raises_before_any_sql(
    decision: Decision, value: str | None
) -> None:
    connection = ScriptedConnection()
    with pytest.raises(ValueError):
        await decide_field(
            as_connection(connection),
            BUSINESS,
            EXTRACTION_ID,
            "pet_name",
            STAFF_ID,
            decision=decision,
            value=value,
        )
    assert connection.executed == []
