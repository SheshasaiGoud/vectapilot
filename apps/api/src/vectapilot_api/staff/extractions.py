"""The staff side of extraction review (M8 PR 3, part 3b; migration 0011, ADR 0017 E7, E10).

Every statement runs inside the staff session's business transaction
(`Database.business_transaction(business_id)`) and also names the business itself
(`business_id = :business_id`), so on a connection where RLS cannot help (the owner's) the
statement alone keeps another business out: the canary suite runs each of them on the owner's
connection too (`tests/canary/read_paths.py`, `OWNER_CONNECTION_PATHS`), with the same extraction
id planted in two businesses. Every statement also writes `expires_at > now()` on the extraction:
the app role's restrictive policies hide an expired extraction, its fields and its decisions as
well, but the owner's connection has no policy.

**The review list** (`REVIEW_LIST`): the business's extractions, oldest first, then by id (a
total order, so keyset paging never skips or repeats one: `ReviewCursor`), each with how many
fields it has, how many are in review and how many of those carry a decision (a field whose
latest decision is `withdrawn` carries none). The `status` filter [proposal]: `needs_review` (the
default: stored `needs_review` with at least one field in review still undecided), `reviewed`
(stored `needs_review`, every field in review decided) and `complete` (nothing to review, D5
(a)). Each field's latest decision is read per field through the `extraction_reviews_latest`
index (ananya's PR 3 review: never a scan of the business's whole decision history per page).
No text: the detail has the values and spans.

**The detail** (`EXTRACTION`, `FIELDS`): the extraction's metadata (never the file's hash, which
only the owner's export reads) and every field as stored, its value and span as text (untrusted
document text, E7: the dashboard renders them as text, never as markup or instructions), and the
field's number of decisions and its current decision: the latest row (`decided_at`, then
`id`), or none when there is none or the latest is `withdrawn`.

**A decision** (`DECIDE`): one `INSERT ... SELECT` from the field of a live extraction [proposal,
ananya's PR 3 review]:
- `confirmed` only on a field in `review` (an accepted or absent field needs nobody's
  confirmation: 409 `field_not_in_review`);
- `corrected` and `rejected` on any field, so a reviewer who sees a wrong accepted value or a
  wrongly absent field records ADR 0017's silent error (the export names the field's stored
  status). A correction must differ from the stored value (422 `correction_unchanged`: a
  "correction" to the same value would be a false eval candidate);
- `withdrawn` takes back the field's current decision (the field is undecided again), only when
  it has one (409 `nothing_to_withdraw`).
An unknown field, or an expired, unknown or other business's extraction, inserts nothing too; a
read in the same transaction then names why (`DECISION_STATE`, `decision_refusal`). Append-only
(migration 0011): the latest decision per field wins; a change of mind is a new decision, an undo
a `withdrawn` one. A corrected value is plain text on one line (`staff.review.DecisionRequest`),
at most `VALUE_MAX` characters.

Nothing here logs; no statement's text or parameters ever reach a log line (values are document
text).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.extraction.routing import DocumentStatus, FieldStatus, Level, Reason
from vectapilot_api.extraction.service import STORED_VALUE_MAX


class Decision(StrEnum):
    """Migration 0011's `extraction_reviews.decision`."""

    CONFIRMED = "confirmed"
    """The stored value, or its absence, is right."""
    CORRECTED = "corrected"
    """The right value is the decision's `value`."""
    REJECTED = "rejected"
    """The stored value is wrong, and the reviewer gives none."""
    WITHDRAWN = "withdrawn"
    """The field's current decision is taken back: the field is undecided again."""


SETTLED: Final = frozenset({Decision.CONFIRMED, Decision.CORRECTED, Decision.REJECTED})
"""The decisions that decide a field (`withdrawn` undoes one)."""


class ReviewStatus(StrEnum):
    """The review list's filter [proposal] (module docstring)."""

    NEEDS_REVIEW = "needs_review"
    REVIEWED = "reviewed"
    COMPLETE = "complete"


class DecisionRefusal(StrEnum):
    """Why a decision inserted nothing (each the route's typed 404 or 409)."""

    EXTRACTION_NOT_FOUND = "extraction_not_found"
    """Unknown, another business's (the same answer) or expired."""
    FIELD_NOT_FOUND = "field_not_found"
    """The extraction has no field of that name."""
    NOT_IN_REVIEW = "field_not_in_review"
    """A `confirmed` on an accepted or absent field: nobody needs to confirm it."""
    CORRECTION_UNCHANGED = "correction_unchanged"
    """A `corrected` whose value is the stored value: not a correction."""
    NOTHING_TO_WITHDRAW = "nothing_to_withdraw"
    """A `withdrawn` on a field with no current decision."""
    CHANGED = "extraction_changed"
    """The extraction expired between the insert and the read that explains it."""


VALUE_MAX: Final = STORED_VALUE_MAX
"""Migration 0011's (and 0007's) `VALUE_MAX`: the longest value the extraction could store."""
PAGE_MAX: Final = 100
PAGE_DEFAULT: Final = 50
"""Extractions per page [proposal]: a bound on one read, not a limit on the list."""
EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
CURSOR_PATTERN: Final = r"^[0-9]{1,17}\.[0-9a-f]{32}$"
"""`<microseconds since the epoch>.<id as 32 hex digits>`: opaque to the client."""
CURSOR_MAX: Final = 17 + 1 + 32


@dataclass(frozen=True)
class ReviewCursor:
    """Where a review page ended: the last extraction's creation time and id."""

    created_at: datetime
    id: UUID

    def encode(self) -> str:
        micros = (self.created_at - EPOCH) // timedelta(microseconds=1)
        return f"{micros}.{self.id.hex}"

    @classmethod
    def parse(cls, value: str) -> "ReviewCursor":
        """`value` as `encode` wrote it; `ValueError` for anything else (the route's 422)."""
        micros, hex_id = value.split(".")
        if not micros.isdigit():
            raise ValueError("not a review cursor")
        try:
            created_at = EPOCH + timedelta(microseconds=int(micros))
        except OverflowError:
            raise ValueError("not a review cursor") from None
        return cls(created_at, UUID(hex=hex_id))


@dataclass(frozen=True)
class ReviewRow:
    """One extraction as the review list shows it: metadata and counts, no text. `business_id`
    is the row's own (the canary shows it); the routes never send it."""

    business_id: str
    id: UUID
    kind: str
    template_version: int
    status: DocumentStatus
    failure: Reason | None
    pages: int
    created_at: datetime
    expires_at: datetime
    fields: int
    in_review: int
    decided: int

    @property
    def cursor(self) -> ReviewCursor:
        return ReviewCursor(self.created_at, self.id)


@dataclass(frozen=True)
class ReviewPage:
    rows: tuple[ReviewRow, ...]
    next_cursor: ReviewCursor | None


@dataclass(frozen=True)
class CurrentDecision:
    """A field's latest decision when it decides the field (never `withdrawn`)."""

    decision: Decision
    value: str | None
    decided_by: UUID
    decided_at: datetime


@dataclass(frozen=True)
class FieldRow:
    """One field as stored, with its current decision. `value` and `span` are untrusted
    document text (E7)."""

    business_id: str
    field: str
    status: FieldStatus
    level: Level | None
    reasons: tuple[Reason, ...]
    value: str | None
    span: str | None
    page: int | None
    decisions: int
    """How many decisions the field has had, a withdrawn one included."""
    current: CurrentDecision | None


@dataclass(frozen=True)
class ExtractionRow:
    """One extraction's metadata as the detail shows it (never its file's hash)."""

    business_id: str
    id: UUID
    kind: str
    template_version: int
    prompt_version: str
    rules_version: str
    status: DocumentStatus
    failure: Reason | None
    pages: int
    image_pages: tuple[int, ...]
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class ExtractionDetail:
    extraction: ExtractionRow
    fields: tuple[FieldRow, ...]


@dataclass(frozen=True)
class StoredDecision:
    """A decision as the database stored it."""

    business_id: str
    id: UUID
    extraction_id: UUID
    field: str
    decision: Decision
    value: str | None
    decided_by: UUID
    decided_at: datetime


# ── SQL ───────────────────────────────────────────────────────────────────────────────────────

_LIVE: Final = "e.expires_at > now()"
_REVIEW: Final = f"'{FieldStatus.REVIEW.value}'"
_WITHDRAWN: Final = f"'{Decision.WITHDRAWN.value}'"
_LATEST: Final = (
    "SELECT r.decision FROM extraction_reviews r"
    " WHERE r.business_id = f.business_id AND r.extraction_id = f.extraction_id"
    " AND r.field = f.field ORDER BY r.decided_at DESC, r.id DESC LIMIT 1"
)
"""The field `f`'s latest decision (the `extraction_reviews_latest` index's order)."""
_IN_REVIEW_COUNT: Final = f"count(f.field) FILTER (WHERE f.status = {_REVIEW})"
_DECIDED_COUNT: Final = (
    f"count(f.field) FILTER (WHERE f.status = {_REVIEW} AND d.decision <> {_WITHDRAWN})"
)
"""`d` is the field's latest decision (a LEFT JOIN LATERAL: NULL when it has none, so the
comparison is not true and the field is not counted)."""
_NEEDS: Final = f"'{DocumentStatus.NEEDS_REVIEW.value}'"

REVIEW_LIST: Final = text(
    "SELECT e.business_id, e.id, e.kind, e.template_version, e.status, e.failure_reason,"  # noqa: S608 (constants only)
    " e.pages, e.created_at, e.expires_at, count(f.field) AS field_count,"
    f" {_IN_REVIEW_COUNT} AS in_review, {_DECIDED_COUNT} AS decided"
    " FROM extractions e LEFT JOIN extraction_fields f"
    " ON f.business_id = e.business_id AND f.extraction_id = e.id"
    f" LEFT JOIN LATERAL ({_LATEST}) d ON true"
    f" WHERE e.business_id = :business_id AND {_LIVE}"
    " AND (CAST(:after_id AS uuid) IS NULL OR (e.created_at, e.id)"
    " > (CAST(:after_created_at AS timestamptz), CAST(:after_id AS uuid)))"
    " GROUP BY e.business_id, e.id"
    " HAVING CASE CAST(:status AS text)"
    f" WHEN '{ReviewStatus.NEEDS_REVIEW.value}' THEN e.status = {_NEEDS}"
    f" AND {_DECIDED_COUNT} < {_IN_REVIEW_COUNT}"
    f" WHEN '{ReviewStatus.REVIEWED.value}' THEN e.status = {_NEEDS}"
    f" AND {_DECIDED_COUNT} = {_IN_REVIEW_COUNT}"
    f" ELSE e.status = '{DocumentStatus.COMPLETE.value}' END"
    " ORDER BY e.created_at, e.id LIMIT :limit"
)
"""One page of the review list (module docstring)."""
EXTRACTION: Final = text(
    "SELECT e.business_id, e.id, e.kind, e.template_version, e.prompt_version, e.rules_version,"  # noqa: S608 (constants only)
    " e.status, e.failure_reason, e.pages, e.image_pages, e.created_at, e.expires_at"
    f" FROM extractions e WHERE e.business_id = :business_id AND e.id = :extraction_id AND {_LIVE}"
)
FIELDS: Final = text(
    "SELECT f.business_id, f.field, f.status, f.level, f.reasons, f.value #>> '{}' AS value,"  # noqa: S608 (constants only)
    " f.span, f.page, d.decision, d.value AS decided_value, d.decided_by, d.decided_at,"
    " d.decisions"
    " FROM extraction_fields f JOIN extractions e"
    " ON e.business_id = f.business_id AND e.id = f.extraction_id"
    " LEFT JOIN LATERAL (SELECT r.decision, r.value, r.decided_by, r.decided_at,"
    " count(*) OVER () AS decisions FROM extraction_reviews r"
    " WHERE r.business_id = f.business_id AND r.extraction_id = f.extraction_id"
    " AND r.field = f.field ORDER BY r.decided_at DESC, r.id DESC LIMIT 1) d ON true"
    f" WHERE f.business_id = :business_id AND f.extraction_id = :extraction_id AND {_LIVE}"
    " ORDER BY f.field"
)
"""Every field of a live extraction, with its latest decision (`count(*) OVER ()` is computed
before the `LIMIT`: the field's number of decisions)."""
_SETTLED: Final = ", ".join(f"'{decision.value}'" for decision in Decision if decision in SETTLED)
_STORED_VALUE: Final = "(f.value #>> '{}')"
"""The stored value as text (0007 stores a JSON string, or NULL when absent)."""
DECIDE: Final = text(
    "INSERT INTO extraction_reviews (business_id, extraction_id, field, decision, value,"  # noqa: S608 (constants only)
    " decided_by)"
    " SELECT f.business_id, f.extraction_id, f.field, CAST(:decision AS text),"
    " CAST(:value AS text), CAST(:staff_id AS uuid)"
    " FROM extraction_fields f JOIN extractions e"
    " ON e.business_id = f.business_id AND e.id = f.extraction_id"
    f" LEFT JOIN LATERAL ({_LATEST}) d ON true"
    f" WHERE f.business_id = :business_id AND f.extraction_id = :extraction_id"
    f" AND f.field = :field AND {_LIVE}"
    f" AND (CAST(:decision AS text) <> '{Decision.CONFIRMED.value}' OR f.status = {_REVIEW})"
    f" AND (CAST(:decision AS text) <> '{Decision.CORRECTED.value}'"
    f" OR {_STORED_VALUE} IS DISTINCT FROM CAST(:value AS text))"
    f" AND (CAST(:decision AS text) <> {_WITHDRAWN} OR d.decision IN ({_SETTLED}))"
    " RETURNING business_id, id, extraction_id, field, decision, value, decided_by, decided_at"
)
"""A decision its field takes, on a live extraction, or nothing (module docstring)."""
DECISION_STATE: Final = text(
    f"SELECT e.id, f.status, {_STORED_VALUE} AS stored_value, d.decision AS latest"  # noqa: S608 (constants only)
    " FROM extractions e LEFT JOIN extraction_fields f"
    " ON f.business_id = e.business_id AND f.extraction_id = e.id AND f.field = :field"
    f" LEFT JOIN LATERAL ({_LATEST}) d ON true"
    f" WHERE e.business_id = :business_id AND e.id = :extraction_id AND {_LIVE}"
)
"""Why `DECIDE` inserted nothing: no row (no such live extraction), no field, its status, its
stored value or its latest decision."""

STATEMENTS: Final = (REVIEW_LIST, EXTRACTION, FIELDS, DECIDE, DECISION_STATE)
"""Every statement of the review routes; each names `:business_id` once (a test checks)."""


def _optional[E: StrEnum](kind: type[E], value: str | None) -> E | None:
    return None if value is None else kind(value)


def review_row(row: Any) -> ReviewRow:
    return ReviewRow(
        business_id=row.business_id,
        id=row.id,
        kind=row.kind,
        template_version=row.template_version,
        status=DocumentStatus(row.status),
        failure=_optional(Reason, row.failure_reason),
        pages=row.pages,
        created_at=row.created_at,
        expires_at=row.expires_at,
        fields=row.field_count,
        in_review=row.in_review,
        decided=row.decided,
    )


async def review_page(
    connection: AsyncConnection,
    business_id: str,
    *,
    status: ReviewStatus = ReviewStatus.NEEDS_REVIEW,
    after: ReviewCursor | None = None,
    limit: int = PAGE_DEFAULT,
) -> ReviewPage:
    """One page of `business_id`'s review list (module docstring), and where the next starts."""
    if not 1 <= limit <= PAGE_MAX:
        raise ValueError(f"a review page holds 1 to {PAGE_MAX} extractions")
    rows = (
        await connection.execute(
            REVIEW_LIST,
            {
                "business_id": business_id,
                "status": status.value,
                "after_created_at": None if after is None else after.created_at,
                "after_id": None if after is None else after.id,
                "limit": limit + 1,
            },
        )
    ).all()
    found = tuple(review_row(row) for row in rows[:limit])
    more = len(rows) > limit
    return ReviewPage(found, found[-1].cursor if more and found else None)


def _current(row: Any) -> CurrentDecision | None:
    """The latest decision when it decides the field: None without one, or when withdrawn."""
    if row.decision is None or Decision(row.decision) not in SETTLED:
        return None
    return CurrentDecision(
        decision=Decision(row.decision),
        value=row.decided_value,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
    )


def field_row(row: Any) -> FieldRow:
    return FieldRow(
        business_id=row.business_id,
        field=row.field,
        status=FieldStatus(row.status),
        level=_optional(Level, row.level),
        reasons=tuple(Reason(reason) for reason in row.reasons or ()),
        value=row.value,
        span=row.span,
        page=row.page,
        decisions=row.decisions or 0,
        current=_current(row),
    )


async def extraction_detail(
    connection: AsyncConnection, business_id: str, extraction_id: UUID
) -> ExtractionDetail | None:
    """`business_id`'s live extraction `extraction_id` with its fields, or None. More than one
    extraction row raises."""
    params = {"business_id": business_id, "extraction_id": extraction_id}
    row = (await connection.execute(EXTRACTION, params)).one_or_none()
    if row is None:
        return None
    extraction = ExtractionRow(
        business_id=row.business_id,
        id=row.id,
        kind=row.kind,
        template_version=row.template_version,
        prompt_version=row.prompt_version,
        rules_version=row.rules_version,
        status=DocumentStatus(row.status),
        failure=_optional(Reason, row.failure_reason),
        pages=row.pages,
        image_pages=tuple(row.image_pages or ()),
        created_at=row.created_at,
        expires_at=row.expires_at,
    )
    fields = (await connection.execute(FIELDS, params)).all()
    return ExtractionDetail(extraction, tuple(field_row(field) for field in fields))


def decision_refusal(state: Any, decision: Decision, value: str | None) -> DecisionRefusal:
    """Why `DECIDE` inserted nothing, from `DECISION_STATE`'s row (or None): `DECIDE`'s own
    WHERE, in Python, in its order."""
    if state is None:
        return DecisionRefusal.EXTRACTION_NOT_FOUND
    if state.status is None:
        return DecisionRefusal.FIELD_NOT_FOUND
    if decision is Decision.CONFIRMED and state.status != FieldStatus.REVIEW.value:
        return DecisionRefusal.NOT_IN_REVIEW
    if decision is Decision.CORRECTED and state.stored_value == value:
        return DecisionRefusal.CORRECTION_UNCHANGED
    if decision is Decision.WITHDRAWN and (
        state.latest is None or Decision(state.latest) not in SETTLED
    ):
        return DecisionRefusal.NOTHING_TO_WITHDRAW
    return DecisionRefusal.CHANGED


async def decide_field(
    connection: AsyncConnection,
    business_id: str,
    extraction_id: UUID,
    field: str,
    staff_id: UUID,
    *,
    decision: Decision,
    value: str | None,
) -> StoredDecision | DecisionRefusal:
    """Append `staff_id`'s decision on `field` (module docstring). `ValueError` before any SQL
    when the value does not fit the decision (migration 0011's CHECK)."""
    if (decision is Decision.CORRECTED) != (value is not None):
        raise ValueError("a value comes exactly with a correction")
    if value is not None and not 1 <= len(value) <= VALUE_MAX:
        raise ValueError(f"a corrected value is 1 to {VALUE_MAX} characters")
    params = {
        "business_id": business_id,
        "extraction_id": extraction_id,
        "field": field,
        "staff_id": staff_id,
        "decision": decision.value,
        "value": value,
    }
    row = (await connection.execute(DECIDE, params)).one_or_none()
    if row is not None:
        return StoredDecision(
            business_id=row.business_id,
            id=row.id,
            extraction_id=row.extraction_id,
            field=row.field,
            decision=Decision(row.decision),
            value=row.value,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
        )
    state = (
        await connection.execute(
            DECISION_STATE,
            {"business_id": business_id, "extraction_id": extraction_id, "field": field},
        )
    ).one_or_none()
    return decision_refusal(state, decision, value)
