"""Extraction review and the staff upload (M8 PR 3, part 3b; S1, S5, S9, S14, P2, ADR 0017 E7,
E10, ADR 0018 G13, ADR 0019).

Every route needs a staff session (`require_staff`, read on every request: the business and the
member come from the session row only, S1, S5), refuses `X-Business-Id` first (400), answers every
authentication failure with the one 401 and a lookup that cannot run with S14's typed 503. Every
non-GET route also carries S5's CSRF dependency, checked before the session lookup. Every response
carries `Cache-Control: no-store` and every 422 echoes nothing (`auth.http.SessionRoute`); bodies
are closed.

- **`GET /v1/staff/extractions?status=&cursor=&limit=`** (reviewer): one page of the business's
  extractions, oldest first, with their field counts and no text (`staff.extractions`). `status`
  is `needs_review` (the default), `reviewed` or `complete` [proposal]; keyset paging by an opaque
  `cursor` (a malformed one is the one 422 `invalid_cursor`).
- **`GET /v1/staff/extractions/{extraction_id}`** (reviewer): the extraction's metadata and every
  field as stored, **its value and span as text**: untrusted document text (E7), sent as JSON
  strings for the dashboard to render as text, never as markup or instructions (S9), with each
  field's current decision.
- **`POST /v1/staff/extractions/{extraction_id}/fields/{field}/decisions {decision, value?}`**
  (reviewer): append one decision on a field (201) [proposal, ananya's PR 3 review]: `confirmed`
  on a field in review only (409 `field_not_in_review` otherwise), `corrected` and `rejected` on
  any field (a silent error found in review is recorded), `withdrawn` to take back the field's
  current decision (409 `nothing_to_withdraw` without one). `value` exactly with `corrected`, one
  line of plain text that differs from the stored value (422 `correction_unchanged`). An unknown
  field is 404 `field_not_found`.
- **`POST /v1/staff/extractions?kind=<kind>`** (admin, P2; cut 3): the raw PDF body, as
  `POST /v1/extractions`, for the session's business: a thin wrapper over the same steps
  (`extraction.router.find_kind`, `extract_and_store`) and M7's `ExtractionGuard` (its limits
  before the body is read, its document screen after the extraction and before the store). S5's
  check here is `require_same_origin_pdf` (the body is a PDF, not JSON). **No unguarded branch**
  (S6's rule, carried): with `guard_routes = off` there is no guard, and the upload is a typed 503
  `document_scan_unavailable` before the body is read, never M6's unguarded path.

An unknown extraction, another business's (the same id may exist there: the session's business
is the only one read) and an expired one are one 404 `extraction_not_found`. Each review store
call is bounded by `handoff_store_timeout_seconds` [proposal: one bound for the staff stores, no
new setting]; a call that cannot run is a typed 503 `extraction_store_unavailable`, logged as
`staff_store_failed` with the error's class name only. The upload keeps M6's own bounds and
errors (`extraction.router`).

Nothing here logs a value, a span, a document or a token.
"""

import asyncio
import logging
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Final, Protocol, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.auth.dependencies import (
    NO_STORE,
    refuse_business_header,
    require_same_origin,
    require_same_origin_pdf,
    require_staff,
)
from vectapilot_api.auth.http import SessionRoute
from vectapilot_api.auth.store import StaffRole, StaffSession
from vectapilot_api.config import Settings
from vectapilot_api.extraction.config import SNAKE_MAX, SNAKE_PATTERN
from vectapilot_api.extraction.router import (
    EXTRACTION_RESPONSES,
    ExtractionParams,
    ExtractionResponse,
    extract_and_store,
    find_kind,
    get_extraction_guard,
    get_extraction_service,
    get_extraction_store,
)
from vectapilot_api.extraction.routing import DocumentStatus, FieldStatus, Level, Reason
from vectapilot_api.extraction.service import ExtractionService
from vectapilot_api.extraction.store import ExtractionStore
from vectapilot_api.guards.document import (
    SCAN_UNAVAILABLE,
    SCAN_UNAVAILABLE_DETAIL,
    ExtractionGuard,
)
from vectapilot_api.handoffs.store import BusinessTransactions
from vectapilot_api.kb.types import KbError
from vectapilot_api.retrieval.router import TRACE_HEADER
from vectapilot_api.retrieval.search import new_trace_id
from vectapilot_api.staff.extractions import (
    CURSOR_MAX,
    CURSOR_PATTERN,
    PAGE_DEFAULT,
    PAGE_MAX,
    VALUE_MAX,
    CurrentDecision,
    Decision,
    DecisionRefusal,
    ExtractionDetail,
    FieldRow,
    ReviewCursor,
    ReviewPage,
    ReviewRow,
    ReviewStatus,
    StoredDecision,
    decide_field,
    extraction_detail,
    review_page,
)
from vectapilot_api.staff.queue import STORE_FAILED

logger = logging.getLogger("vectapilot_api.staff")

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=SessionRoute)

STORE_UNAVAILABLE: Final = "extractions cannot be read or reviewed now; try again later"
INVALID_CURSOR: Final = "the cursor is not one this list gave"
VALUE_REFUSED: Final = "a corrected value is one line of text, without control characters"
VALUE_WITH_DECISION: Final = "a value comes exactly with the decision `corrected`"
REFUSALS: Final[Mapping[DecisionRefusal, tuple[int, str]]] = {
    DecisionRefusal.EXTRACTION_NOT_FOUND: (
        status.HTTP_404_NOT_FOUND,
        "there is no extraction with this id",
    ),
    DecisionRefusal.FIELD_NOT_FOUND: (
        status.HTTP_404_NOT_FOUND,
        "this extraction has no field of this name",
    ),
    DecisionRefusal.NOT_IN_REVIEW: (
        status.HTTP_409_CONFLICT,
        "this field is not in review: nobody needs to confirm it (correct or reject it instead)",
    ),
    DecisionRefusal.CORRECTION_UNCHANGED: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "the corrected value is the stored value: confirm the field instead",
    ),
    DecisionRefusal.NOTHING_TO_WITHDRAW: (
        status.HTTP_409_CONFLICT,
        "this field has no current decision to withdraw",
    ),
    DecisionRefusal.CHANGED: (
        status.HTTP_409_CONFLICT,
        "this extraction changed while the decision was being stored; reload it",
    ),
}
"""Each refusal's status and fixed message (never a value from the row or the request)."""
ALLOWED_FORMAT: Final = frozenset({"‌", "‍"})
"""ZWNJ and ZWJ: Hindi and Telugu need them (as `staff.models.ALLOWED_CONTROLS`, without the line
break and tab: a field's value is one line)."""

_TYPED: Final = "a typed error: `{detail, error}`, `Cache-Control: no-store`"
READ_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    code: {"description": _TYPED} for code in (400, 401, 403, 404, 422, 503)
}
WRITE_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    code: {"description": _TYPED} for code in (400, 401, 403, 404, 409, 415, 422, 503)
}
UPLOAD_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    **EXTRACTION_RESPONSES,
    **{code: {"description": _TYPED} for code in (401, 403)},
}

FieldName = Annotated[str, Path(min_length=2, max_length=SNAKE_MAX, pattern=SNAKE_PATTERN)]


# ── Bodies ───────────────────────────────────────────────────────────────────────────────────


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewItem(_Closed):
    """One extraction in the review list: metadata and counts, no text."""

    id: UUID
    kind: str
    template_version: int
    status: DocumentStatus
    failure: Reason | None
    pages: int
    created_at: datetime
    expires_at: datetime
    fields: int = Field(ge=0, description="the template's fields")
    in_review: int = Field(ge=0, description="fields a person must look at")
    decided: int = Field(ge=0, description="fields in review that carry a decision")

    @classmethod
    def of(cls, row: ReviewRow) -> Self:
        return cls(
            id=row.id,
            kind=row.kind,
            template_version=row.template_version,
            status=row.status,
            failure=row.failure,
            pages=row.pages,
            created_at=row.created_at,
            expires_at=row.expires_at,
            fields=row.fields,
            in_review=row.in_review,
            decided=row.decided,
        )


class ReviewPageResponse(_Closed):
    """200 of `GET /v1/staff/extractions`: one page, and the cursor of the next (None: last)."""

    items: list[ReviewItem]
    next_cursor: str | None


class DecisionView(_Closed):
    """A field's current decision (the latest of its decisions, append-only; never `withdrawn`:
    a withdrawn field shows none)."""

    decision: Decision
    value: str | None = Field(description="the corrected value; untrusted text")
    decided_by: UUID
    decided_at: datetime

    @classmethod
    def of(cls, current: CurrentDecision) -> Self:
        return cls(
            decision=current.decision,
            value=current.value,
            decided_by=current.decided_by,
            decided_at=current.decided_at,
        )


class ReviewField(_Closed):
    """One field as stored, with its current decision. `value` and `span` are untrusted document
    text (E7): render them as text."""

    field: str
    status: FieldStatus
    level: Level | None
    reasons: list[Reason]
    value: str | None
    span: str | None
    page: int | None
    decisions: int = Field(ge=0, description="how many decisions the field has had")
    decision: DecisionView | None

    @classmethod
    def of(cls, row: FieldRow) -> Self:
        return cls(
            field=row.field,
            status=row.status,
            level=row.level,
            reasons=list(row.reasons),
            value=row.value,
            span=row.span,
            page=row.page,
            decisions=row.decisions,
            decision=None if row.current is None else DecisionView.of(row.current),
        )


class ExtractionDetailResponse(_Closed):
    """200 of `GET /v1/staff/extractions/{id}`."""

    id: UUID
    kind: str
    template_version: int
    prompt_version: str
    rules_version: str
    status: DocumentStatus
    failure: Reason | None
    pages: int
    image_pages: list[int]
    created_at: datetime
    expires_at: datetime
    fields: list[ReviewField]

    @classmethod
    def of(cls, detail: ExtractionDetail) -> Self:
        extraction = detail.extraction
        return cls(
            id=extraction.id,
            kind=extraction.kind,
            template_version=extraction.template_version,
            prompt_version=extraction.prompt_version,
            rules_version=extraction.rules_version,
            status=extraction.status,
            failure=extraction.failure,
            pages=extraction.pages,
            image_pages=list(extraction.image_pages),
            created_at=extraction.created_at,
            expires_at=extraction.expires_at,
            fields=[ReviewField.of(row) for row in detail.fields],
        )


class DecisionRequest(BaseModel):
    """`POST .../fields/{field}/decisions`'s body: the decision, and the value only with
    `corrected` [proposal]. Closed."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    decision: Decision
    value: str | None = Field(default=None, min_length=1, max_length=VALUE_MAX)

    @field_validator("value")
    @classmethod
    def _one_line(cls, value: str | None) -> str | None:
        """Not blank, no space around it, and no control, format or unassigned character but ZWNJ
        and ZWJ (a value is one line; the others could reorder or hide what a reader sees)."""
        if value is None:
            return None
        if not value.strip() or value != value.strip():
            raise ValueError(VALUE_REFUSED)
        for character in value:
            if character in ALLOWED_FORMAT:
                continue
            if unicodedata.category(character) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
                raise ValueError(VALUE_REFUSED)
        return value

    @model_validator(mode="after")
    def _value_with_correction(self) -> Self:
        if (self.decision is Decision.CORRECTED) != (self.value is not None):
            raise ValueError(VALUE_WITH_DECISION)
        return self


class DecisionResponse(_Closed):
    """201 of a decision: the row as the database stored it."""

    id: UUID
    extraction_id: UUID
    field: str
    decision: Decision
    value: str | None
    decided_by: UUID
    decided_at: datetime

    @classmethod
    def of(cls, stored: StoredDecision) -> Self:
        return cls(
            id=stored.id,
            extraction_id=stored.extraction_id,
            field=stored.field,
            decision=stored.decision,
            value=stored.value,
            decided_by=stored.decided_by,
            decided_at=stored.decided_at,
        )


# ── The store ────────────────────────────────────────────────────────────────────────────────


class StaffReview(Protocol):
    """What the review routes call (`PostgresStaffReview`; a test may pass its own). Each method
    raises on any failure; the routes bound each call and answer a typed 503."""

    async def page(
        self, business_id: str, *, status: ReviewStatus, after: ReviewCursor | None, limit: int
    ) -> ReviewPage: ...

    async def detail(self, business_id: str, extraction_id: UUID) -> ExtractionDetail | None: ...

    async def decide(
        self,
        business_id: str,
        extraction_id: UUID,
        field: str,
        staff_id: UUID,
        *,
        decision: Decision,
        value: str | None,
    ) -> StoredDecision | DecisionRefusal: ...


class PostgresStaffReview:
    """The `StaffReview` over Postgres, one business transaction per call."""

    def __init__(self, database: BusinessTransactions) -> None:
        self._database = database

    async def page(
        self, business_id: str, *, status: ReviewStatus, after: ReviewCursor | None, limit: int
    ) -> ReviewPage:
        async with self._database.business_transaction(business_id) as connection:
            return await review_page(
                connection, business_id, status=status, after=after, limit=limit
            )

    async def detail(self, business_id: str, extraction_id: UUID) -> ExtractionDetail | None:
        async with self._database.business_transaction(business_id) as connection:
            return await extraction_detail(connection, business_id, extraction_id)

    async def decide(
        self,
        business_id: str,
        extraction_id: UUID,
        field: str,
        staff_id: UUID,
        *,
        decision: Decision,
        value: str | None,
    ) -> StoredDecision | DecisionRefusal:
        async with self._database.business_transaction(business_id) as connection:
            return await decide_field(
                connection,
                business_id,
                extraction_id,
                field,
                staff_id,
                decision=decision,
                value=value,
            )


def get_staff_review(request: Request) -> StaffReview:
    """The review store over the app's database (a dependency, so a test can replace it)."""
    return PostgresStaffReview(request.app.state.database)


def _error(status_code: int, code: str, message: str) -> KbError:
    return KbError(status_code, code, message, headers=NO_STORE)


def refused(refusal: DecisionRefusal) -> KbError:
    status_code, message = REFUSALS[refusal]
    return _error(status_code, refusal.value, message)


def store_unavailable(error: Exception) -> KbError:
    """The typed 503 (module docstring); the caller raises it outside its `except`."""
    logger.warning(STORE_FAILED, extra={"reason": type(error).__name__})
    return _error(
        status.HTTP_503_SERVICE_UNAVAILABLE, "extraction_store_unavailable", STORE_UNAVAILABLE
    )


def _bound(request: Request) -> float:
    settings: Settings = request.app.state.settings
    return settings.handoff_store_timeout_seconds


Reviewer = Annotated[StaffSession, Depends(require_staff(StaffRole.REVIEWER))]
Admin = Annotated[StaffSession, Depends(require_staff(StaffRole.ADMIN))]
Review = Annotated[StaffReview, Depends(get_staff_review)]


# ── Routes ───────────────────────────────────────────────────────────────────────────────────


@router.get("/extractions", response_model=ReviewPageResponse, responses=READ_RESPONSES)
async def list_extractions(
    session: Reviewer,
    request: Request,
    review: Review,
    status_filter: Annotated[ReviewStatus, Query(alias="status")] = ReviewStatus.NEEDS_REVIEW,
    cursor: Annotated[
        str | None, Query(min_length=1, max_length=CURSOR_MAX, pattern=CURSOR_PATTERN)
    ] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> ReviewPageResponse:
    """One page of the review list (module docstring)."""
    try:
        after = None if cursor is None else ReviewCursor.parse(cursor)
    except ValueError:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_cursor", INVALID_CURSOR
        ) from None
    try:
        async with asyncio.timeout(_bound(request)):
            page = await review.page(
                session.business_id, status=status_filter, after=after, limit=limit
            )
    except (OSError, SQLAlchemyError) as error:  # TimeoutError is an OSError
        failure = store_unavailable(error)
    else:
        return ReviewPageResponse(
            items=[ReviewItem.of(row) for row in page.rows],
            next_cursor=None if page.next_cursor is None else page.next_cursor.encode(),
        )
    raise failure  # outside the `except`: nothing (and no message) is chained to it


@router.get(
    "/extractions/{extraction_id}",
    response_model=ExtractionDetailResponse,
    responses=READ_RESPONSES,
)
async def get_extraction(
    extraction_id: UUID, session: Reviewer, request: Request, review: Review
) -> ExtractionDetailResponse:
    """One extraction, its values and spans as text (module docstring)."""
    try:
        async with asyncio.timeout(_bound(request)):
            found = await review.detail(session.business_id, extraction_id)
    except (OSError, SQLAlchemyError) as error:
        failure = store_unavailable(error)
    else:
        if found is None:
            raise refused(DecisionRefusal.EXTRACTION_NOT_FOUND)
        return ExtractionDetailResponse.of(found)
    raise failure


@router.post(
    "/extractions/{extraction_id}/fields/{field}/decisions",
    status_code=status.HTTP_201_CREATED,
    response_model=DecisionResponse,
    # The header first, as on every session route (S1), then S5's Origin check, then the session.
    dependencies=[Depends(refuse_business_header), Depends(require_same_origin)],
    responses=WRITE_RESPONSES,
)
async def decide(
    extraction_id: UUID,
    field: FieldName,
    body: DecisionRequest,
    session: Reviewer,
    request: Request,
    review: Review,
) -> DecisionResponse:
    """Append this member's decision on one field (module docstring)."""
    try:
        async with asyncio.timeout(_bound(request)):
            outcome = await review.decide(
                session.business_id,
                extraction_id,
                field,
                session.staff_id,
                decision=body.decision,
                value=body.value,
            )
    except (OSError, SQLAlchemyError) as error:
        failure = store_unavailable(error)
    else:
        if isinstance(outcome, DecisionRefusal):
            raise refused(outcome)
        return DecisionResponse.of(outcome)
    raise failure


SCAN_REQUIRED: Final = (
    status.HTTP_503_SERVICE_UNAVAILABLE,
    SCAN_UNAVAILABLE,
    SCAN_UNAVAILABLE_DETAIL,
)
"""The upload without a guard (`guard_routes = off`): fail closed, nothing read or stored."""


@router.post(
    "/extractions",
    status_code=status.HTTP_201_CREATED,
    response_model=ExtractionResponse,
    response_model_exclude_unset=True,  # `document_flags` only when set (as M6's route)
    dependencies=[Depends(refuse_business_header), Depends(require_same_origin_pdf)],
    responses=UPLOAD_RESPONSES,
)
async def upload(
    session: Admin,
    request: Request,
    response: Response,
    params: Annotated[ExtractionParams, Query()],
    service: Annotated[ExtractionService, Depends(get_extraction_service)],
    store: Annotated[ExtractionStore, Depends(get_extraction_store)],
    guard: Annotated[ExtractionGuard | None, Depends(get_extraction_guard)],
) -> ExtractionResponse | JSONResponse:
    """An admin's upload for the session's business (module docstring): the kind (404), the
    guard (503 without one), its limits before the body is read, then M6's extraction, M7's
    document screen and the store."""
    business_id = session.business_id
    kind = find_kind(request, business_id, params.kind)
    if guard is None:
        raise _error(*SCAN_REQUIRED)
    trace_id = new_trace_id()  # the guard record's, then the extraction's
    admitted = await guard.admit(business_id, trace_id=trace_id)
    if isinstance(admitted, JSONResponse):
        admitted.headers[TRACE_HEADER] = trace_id
        return admitted
    try:
        return await extract_and_store(
            request, response, business_id, kind, service, store, trace_id, admitted
        )
    finally:
        admitted.finish()  # the request's one `guard` record, whatever happened


REVIEW_ROLES: Final[dict[tuple[str, str], StaffRole | None]] = {
    ("GET", "/v1/staff/extractions"): StaffRole.REVIEWER,
    ("GET", "/v1/staff/extractions/{extraction_id}"): StaffRole.REVIEWER,
    ("POST", "/v1/staff/extractions/{extraction_id}/fields/{field}/decisions"): StaffRole.REVIEWER,
    ("POST", "/v1/staff/extractions"): StaffRole.ADMIN,
}
"""This module's part of `staff.router.ROUTE_ROLES` (P2: review is a reviewer's work, the upload
an admin's)."""
