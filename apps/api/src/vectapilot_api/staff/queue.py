"""The staff hand-off queue (M8 PR 3, part 3a; S1, S5, S9, S11, S14, S17, D7 (a), D11, ADR 0019).

Every route needs a staff session of the `reviewer` role or above (`require_staff`, read on every
request: the business and the member come from the session row only, S1, S5), refuses
`X-Business-Id` first (400), answers every authentication failure with the one 401 and a lookup
that cannot run with S14's typed 503. Every non-GET route also carries S5's CSRF dependency
(`require_same_origin`: `Origin` equal to `public_origin`, absent is refused; `Sec-Fetch-Site:
same-origin` when sent; a body only as `application/json`), checked before the session lookup, as
logout. Every response carries `Cache-Control: no-store` and every 422 echoes nothing
(`auth.http.SessionRoute`); bodies are closed.

- **`GET /v1/staff/handoffs?status=&system=&group_of=&cursor=&limit=`**: one page of the
  business's queue
  (`staff.handoffs`): urgent, then unscreened below urgent, then high, normal, then oldest; an
  urgent item never hidden by a filter, an unscreened one never by the `system` filter, and
  neither shown as plain "system" (`urgent_notice`); keyset paging by an opaque `cursor` (one that
  parses as no cursor this queue gives, a retired one included, is the 422 `invalid_cursor`),
  with `urgent_open` and `unscreened_open` beside every page (paging can miss an item raised or
  created meanwhile), and `ahead_marks`, the (id, count, rank) of every item those count, up to
  100 (M9 PR 6b: one resolved while another arrived leaves both counts equal), all four read in
  one snapshot. Ledger N5: within each rank, each network's oldest item before any network's
  second (`group_position`, never the network key), each item with its `group_position` and
  `group_size`, and `urgent_groups` and `urgent_recent` beside the counts in the same snapshot;
  `group_of=<id>` narrows the page to that item's group (`staff.handoffs.group_page`), and an id
  that is not one of the business's unexpired hand-offs is the one 404 `handoff_not_found`. N5's
  cost redesign: the fair order is read within `FAIR_BUDGET_SHARE` of the route's bound, never
  past the route's deadline less `FAIR_RESERVE_SECONDS`; past it the same page and marks are read
  in arrival order, in the same snapshot, `order` says which (`fair` or `arrival`), and an
  arrival walk stays arrival; the request that fell back logs `staff_queue_fair_fallback` (no
  field). So, within the reserve, the grouping is never the reason for the 503 below.
- **`GET /v1/staff/handoffs/{handoff_id}`**: one hand-off with its masked message, the guidance as
  sent, its label and reply, and its session's pending actions, read-only (`staff.actions`).
- **`POST /v1/staff/handoffs/{handoff_id}/claim`** (no body): one atomic update from `open`; a
  claim that lost a race, or of a resolved row, is 409 `already_claimed`.
- **`POST /v1/staff/handoffs/{handoff_id}/resolve {seen_count, label?, reply?}`**: from `claimed`,
  by the member who claimed it (409 `not_claimed` otherwise) [proposal], of the version they read
  (`seen_count`, the item's `count`: 409 `handoff_changed` when S17 has raised or repeated it
  since); the label rule and the reply rule checked against the row in the same update (422
  `label_required`, `label_refused`, `reply_not_shown`).

An unknown id, another business's (the same id may exist there: the session's business is the
only one read) and an expired hand-off are one 404 `handoff_not_found`. Each store call is
bounded by `handoff_store_timeout_seconds` (S14) [proposal: the widget's own bound, no new
setting]; a call that cannot run is a typed 503 `handoff_store_unavailable`, logged as
`staff_store_failed` with the error's class name only.

**What no staff route does** (ADR 0016 W2, ADR 0019): none depends on the confirm service or its
limits, none serializes a confirm token, and no staff statement writes to `pending_actions` (the
route inventory and `tests/staff/test_queue.py` check all three).

Nothing here logs a message, a reply, a summary or a token.
"""

import asyncio
import logging
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.auth.dependencies import (
    NO_STORE,
    refuse_business_header,
    require_same_origin,
    require_staff,
)
from vectapilot_api.auth.http import SessionRoute
from vectapilot_api.auth.store import StaffRole, StaffSession, customer_ref_for
from vectapilot_api.config import Settings
from vectapilot_api.handoffs.store import HandoffStatus
from vectapilot_api.kb.types import KbError
from vectapilot_api.staff.actions import action_views
from vectapilot_api.staff.handoffs import (
    CURSOR_MAX,
    FAIR_BUDGET_DEFAULT_SECONDS,
    FAIR_BUDGET_SHARE,
    PAGE_DEFAULT,
    PAGE_MAX,
    QUERY_CURSOR_PATTERN,
    QueueCursor,
    QueueOrder,
    QueuePage,
    QueueRow,
    Refusal,
    StaffLabel,
    claim_handoff,
    group_page,
    handoff_detail,
    queue_page,
    resolve_handoff,
)
from vectapilot_api.staff.models import (
    AheadMarkItem,
    HandoffDetailResponse,
    QueueItem,
    QueuePageItem,
    QueuePageResponse,
    ResolveRequest,
)
from vectapilot_api.tools.config import ToolsConfig
from vectapilot_api.tools.files import BusinessTools

logger = logging.getLogger("vectapilot_api.staff")

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=SessionRoute)

STORE_FAILED: Final = "staff_store_failed"
FAIR_FALLBACK: Final = "staff_queue_fair_fallback"
"""Logged once per page request served in arrival order because the fair read did not fit
(Postgres cancelled it at its budget, or the deadline left it no budget), never for the next
pages of an arrival walk; no field (no id, key, count or value: zara's re-review N3). Runbook
§7.5's trigger."""
"""The warning a failed or hung store call logs, with `reason` (the error's class name) only."""
STORE_UNAVAILABLE: Final = "hand-offs cannot be read or changed now; try again later"
INVALID_CURSOR: Final = "the cursor is not one this queue gave"
REFUSALS: Final[Mapping[Refusal, tuple[int, str]]] = {
    Refusal.NOT_FOUND: (status.HTTP_404_NOT_FOUND, "there is no hand-off with this id"),
    Refusal.ALREADY_CLAIMED: (status.HTTP_409_CONFLICT, "this hand-off is no longer open"),
    Refusal.NOT_CLAIMED: (
        status.HTTP_409_CONFLICT,
        "only the staff member who claimed this hand-off can resolve it",
    ),
    Refusal.LABEL_REQUIRED: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "this hand-off was a decision: resolving it needs a label",
    ),
    Refusal.LABEL_REFUSED: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "this hand-off was not a decision a turn made: it takes no label",
    ),
    Refusal.REPLY_NOT_SHOWN: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "the customer's widget does not wait for a reply to this hand-off",
    ),
    Refusal.CHANGED: (
        status.HTTP_409_CONFLICT,
        "this hand-off changed since it was read; reload it and try again",
    ),
}
"""Each refusal's status and fixed message (never a value from the row or the request)."""

_TYPED: Final = "a typed error: `{detail, error}`, `Cache-Control: no-store`"
READ_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    code: {"description": _TYPED} for code in (400, 401, 403, 404, 422, 503)
}
WRITE_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    code: {"description": _TYPED} for code in (400, 401, 403, 404, 409, 415, 422, 503)
}


class StaffQueue(Protocol):
    """What the queue routes call (`PostgresStaffQueue`; a test may pass its own). Each method
    raises on any failure; the routes bound each call and answer a typed 503."""

    async def page(
        self,
        business_id: str,
        *,
        status: HandoffStatus | None,
        system: bool | None,
        after: QueueCursor | None,
        limit: int,
        group_of: UUID | None = None,
        deadline: float | None = None,
    ) -> QueuePage | Refusal: ...

    async def detail(self, business_id: str, handoff_id: UUID) -> HandoffDetailResponse | None: ...

    async def claim(
        self, business_id: str, handoff_id: UUID, staff_id: UUID
    ) -> QueueRow | Refusal: ...

    async def resolve(
        self,
        business_id: str,
        handoff_id: UUID,
        staff_id: UUID,
        *,
        label: StaffLabel | None,
        reply: str | None,
        seen_count: int,
    ) -> QueueRow | Refusal: ...


class SnapshotTransactions(Protocol):
    """What the queue needs from `db.Database`: one business transaction (role check, then RLS),
    as a read-only snapshot for a queue page and its counts (`snapshot=True`, shesha,
    2026-11-30), as `retrieval.search.BusinessTransactions` for a hybrid search."""

    def business_transaction(
        self, business_id: str, *, snapshot: bool = False
    ) -> AbstractAsyncContextManager[AsyncConnection]: ...


class PostgresStaffQueue:
    """The `StaffQueue` over Postgres, one business transaction per call. `tools`: the app's tool
    configuration (`app.state.tools`), for the actions view's summaries."""

    def __init__(
        self,
        database: SnapshotTransactions,
        tools: Mapping[str, BusinessTools] | None,
        *,
        fair_budget: float = FAIR_BUDGET_DEFAULT_SECONDS,
    ) -> None:
        self._database = database
        self._tools = tools or {}
        self._fair_budget = fair_budget

    def _config(self, business_id: str) -> ToolsConfig | None:
        loaded = self._tools.get(business_id)
        return None if loaded is None else loaded.config

    async def page(
        self,
        business_id: str,
        *,
        status: HandoffStatus | None,
        system: bool | None,
        after: QueueCursor | None,
        limit: int,
        group_of: UUID | None = None,
        deadline: float | None = None,
    ) -> QueuePage | Refusal:
        # One snapshot (REPEATABLE READ READ ONLY) for the page, both counts (shesha, 2026-11-30),
        # the marks (M9 PR 6b) and the burst numbers (N5), and a group's anchor: a hand-off stored
        # between them can no longer be announced twice or late, and the marks are exactly the
        # rows the counts count.
        async with self._database.business_transaction(business_id, snapshot=True) as connection:
            if group_of is not None:
                return await group_page(
                    connection,
                    business_id,
                    group_of,
                    status=status,
                    system=system,
                    after=after,
                    limit=limit,
                    budget=self._fair_budget,
                    deadline=deadline,
                )
            return await queue_page(
                connection,
                business_id,
                status=status,
                system=system,
                after=after,
                limit=limit,
                budget=self._fair_budget,
                deadline=deadline,
            )

    async def detail(self, business_id: str, handoff_id: UUID) -> HandoffDetailResponse | None:
        async with self._database.business_transaction(business_id) as connection:
            found = await handoff_detail(connection, business_id, handoff_id)
            if found is None:
                return None
            actions = await action_views(
                connection,
                business_id,
                customer_ref_for(found.session_id),
                config=self._config(business_id),
            )
        return HandoffDetailResponse.build(found, actions)

    async def claim(self, business_id: str, handoff_id: UUID, staff_id: UUID) -> QueueRow | Refusal:
        async with self._database.business_transaction(business_id) as connection:
            return await claim_handoff(connection, business_id, handoff_id, staff_id)

    async def resolve(
        self,
        business_id: str,
        handoff_id: UUID,
        staff_id: UUID,
        *,
        label: StaffLabel | None,
        reply: str | None,
        seen_count: int,
    ) -> QueueRow | Refusal:
        async with self._database.business_transaction(business_id) as connection:
            return await resolve_handoff(
                connection,
                business_id,
                handoff_id,
                staff_id,
                label=label,
                reply=reply,
                seen_count=seen_count,
            )


def get_staff_queue(request: Request) -> StaffQueue:
    """The queue over the app's database (a dependency, so a test can replace it); the fair-order
    reads get `FAIR_BUDGET_SHARE` of the route's bound, so a page served in arrival order after
    them still fits inside it (`staff.handoffs`, "The cost")."""
    return PostgresStaffQueue(
        request.app.state.database,
        request.app.state.tools,
        fair_budget=_bound(request) * FAIR_BUDGET_SHARE,
    )


def _error(status_code: int, code: str, message: str) -> KbError:
    return KbError(status_code, code, message, headers=NO_STORE)


def refused(refusal: Refusal) -> KbError:
    status_code, message = REFUSALS[refusal]
    return _error(status_code, refusal.value, message)


def store_unavailable(error: Exception) -> KbError:
    """The typed 503 (module docstring); the caller raises it outside its `except`."""
    logger.warning(STORE_FAILED, extra={"reason": type(error).__name__})
    return _error(
        status.HTTP_503_SERVICE_UNAVAILABLE, "handoff_store_unavailable", STORE_UNAVAILABLE
    )


def _bound(request: Request) -> float:
    settings: Settings = request.app.state.settings
    return settings.handoff_store_timeout_seconds


Reviewer = Annotated[StaffSession, Depends(require_staff(StaffRole.REVIEWER))]
Queue = Annotated[StaffQueue, Depends(get_staff_queue)]


@router.get("/handoffs", response_model=QueuePageResponse, responses=READ_RESPONSES)
async def list_handoffs(
    session: Reviewer,
    request: Request,
    queue: Queue,
    status_filter: Annotated[HandoffStatus | None, Query(alias="status")] = None,
    system: bool | None = None,
    group_of: UUID | None = None,
    cursor: Annotated[
        str | None, Query(min_length=1, max_length=CURSOR_MAX, pattern=QUERY_CURSOR_PATTERN)
    ] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> QueuePageResponse:
    """One page of the queue (module docstring)."""
    try:
        after = None if cursor is None else QueueCursor.parse(cursor)
    except ValueError:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_cursor", INVALID_CURSOR
        ) from None
    try:
        async with asyncio.timeout(_bound(request)) as scope:
            page = await queue.page(
                session.business_id,
                status=status_filter,
                system=system,
                after=after,
                limit=limit,
                group_of=group_of,
                deadline=scope.when(),
            )
    except (OSError, SQLAlchemyError) as error:  # TimeoutError is an OSError
        failure = store_unavailable(error)
    else:
        if isinstance(page, Refusal):  # `group_of`: unknown, another business's, or expired
            raise refused(page)
        # This request fell back; an arrival walk's next pages never tried, so they log nothing.
        if page.order is QueueOrder.ARRIVAL and (after is None or after.position != 0):
            logger.warning(FAIR_FALLBACK)
        return QueuePageResponse(
            items=[QueuePageItem.placed(row) for row in page.rows],
            next_cursor=None if page.next_cursor is None else page.next_cursor.encode(),
            urgent_open=page.urgent_open,
            unscreened_open=page.unscreened_open,
            ahead_marks=[AheadMarkItem.of(mark) for mark in page.ahead],
            urgent_groups=page.urgent_groups,
            urgent_recent=page.urgent_recent,
            order=page.order,
        )
    raise failure  # outside the `except`: nothing (and no message) is chained to it


@router.get(
    "/handoffs/{handoff_id}", response_model=HandoffDetailResponse, responses=READ_RESPONSES
)
async def get_handoff(
    handoff_id: UUID, session: Reviewer, request: Request, queue: Queue
) -> HandoffDetailResponse:
    """One hand-off and its session's actions (module docstring)."""
    try:
        async with asyncio.timeout(_bound(request)):
            found = await queue.detail(session.business_id, handoff_id)
    except (OSError, SQLAlchemyError) as error:
        failure = store_unavailable(error)
    else:
        if found is None:
            raise refused(Refusal.NOT_FOUND)
        return found
    raise failure


def _item(outcome: QueueRow | Refusal) -> QueueItem:
    if isinstance(outcome, Refusal):
        raise refused(outcome)
    return QueueItem.of(outcome)


@router.post(
    "/handoffs/{handoff_id}/claim",
    response_model=QueueItem,
    # The header first, as on every session route (S1), then S5's Origin check, then the session.
    dependencies=[Depends(refuse_business_header), Depends(require_same_origin)],
    responses=WRITE_RESPONSES,
)
async def claim(handoff_id: UUID, session: Reviewer, request: Request, queue: Queue) -> QueueItem:
    """Claim an open hand-off for this staff member (module docstring)."""
    try:
        async with asyncio.timeout(_bound(request)):
            outcome = await queue.claim(session.business_id, handoff_id, session.staff_id)
    except (OSError, SQLAlchemyError) as error:
        failure = store_unavailable(error)
    else:
        return _item(outcome)
    raise failure


@router.post(
    "/handoffs/{handoff_id}/resolve",
    response_model=QueueItem,
    dependencies=[Depends(refuse_business_header), Depends(require_same_origin)],
    responses=WRITE_RESPONSES,
)
async def resolve(
    handoff_id: UUID,
    body: ResolveRequest,
    session: Reviewer,
    request: Request,
    queue: Queue,
) -> QueueItem:
    """Resolve the hand-off this member claimed, as they read it, with its label and reply
    (module docstring)."""
    try:
        async with asyncio.timeout(_bound(request)):
            outcome = await queue.resolve(
                session.business_id,
                handoff_id,
                session.staff_id,
                label=body.label,
                reply=body.reply,
                seen_count=body.seen_count,
            )
    except (OSError, SQLAlchemyError) as error:
        failure = store_unavailable(error)
    else:
        return _item(outcome)
    raise failure


QUEUE_ROLES: Final[dict[tuple[str, str], StaffRole | None]] = {
    ("GET", "/v1/staff/handoffs"): StaffRole.REVIEWER,
    ("GET", "/v1/staff/handoffs/{handoff_id}"): StaffRole.REVIEWER,
    ("POST", "/v1/staff/handoffs/{handoff_id}/claim"): StaffRole.REVIEWER,
    ("POST", "/v1/staff/handoffs/{handoff_id}/resolve"): StaffRole.REVIEWER,
}
"""This module's part of `staff.router.ROUTE_ROLES` (P2: the queue is a reviewer's work)."""
