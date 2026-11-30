"""The actions view: a hand-off's session's pending actions, read-only (M8 PR 3, part 3a; leo's
target; ADR 0016 W2, W3, W6; S4, S11).

A staff member sees what the customer was asked to confirm, never what would let anyone confirm
it. Per action, only (the plan's list, `ActionView`):
- the `tool`;
- a derived `state`: `executed` or `failed` as stored (the stored outcome wins over the clock:
  every action is past its `expires_at` soon after it is confirmed), else `expired` when
  `expires_at <= clock_timestamp()` **by the database's clock, in the query** (W6), read when the
  row is, as confirm's `LOCK_ACTION` (leo's PR 3 review: `now()` is the detail transaction's
  start, so the view and confirm could draw the line at different instants), else `pending`;
- `created_at`, `expires_at`, `confirmed_at`, `finished_at`;
- the typed `failure_reason` and the typed `result` (an executed action's tool output, as confirm
  stored it);
- the `summary`, **re-rendered** by the tool's own fixed template (W3) from the stored, validated
  arguments and typed columns only (a slot's `label` is never read), with `create_ticket`'s text
  through S11's helper (`handoffs.at_rest.mask_at_rest`): the ticket text is model-written and
  customer-derived, so it is masked like any customer text at rest. None whenever it cannot be
  rendered exactly so (no tool configuration, an argument that no longer validates, a slot or
  booking gone, a service or category the business no longer has, masking that failed, a masked
  text over the template's bound): never a raw argument, never a partial summary.

**Never** the action's id, `confirm_token_sha256`, `customer_ref`, `trace_id` or raw `arguments`
(model-written, untrusted, unmasked, W3): `ACTIONS` selects no token hash, and the arguments it
reads stay in this module (`ActionRow.arguments` is never serialized; `ActionView` has no field
for it and is closed). Only actions of the hand-off's own session: `customer_ref` is S4's
`s-<session uuid>`, never a client's.

**Read-only.** No statement here writes (a test scans every staff statement for a write to
`pending_actions`), and nothing here imports the confirm service or the pending-action store: a
staff route can never confirm or create an action (ADR 0016 W2, ADR 0019).
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, cast

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.actions.types import ActionStatus, WriteResult
from vectapilot_api.handoffs.at_rest import mask_at_rest
from vectapilot_api.tools import book, create_ticket, reschedule
from vectapilot_api.tools.config import ToolName, ToolsConfig
from vectapilot_api.tools.spec import ToolScope
from vectapilot_api.tools.types import WriteFailure

ACTIONS_MAX: Final = 50
"""The newest actions shown per hand-off [proposal]: a bound on one read."""


class ActionState(StrEnum):
    """An action's state as staff see it (module docstring)."""

    PENDING = "pending"
    EXPIRED = "expired"
    EXECUTED = "executed"
    FAILED = "failed"


ACTIONS: Final = text(
    "SELECT business_id, tool, arguments, created_at, expires_at, confirmed_at, finished_at,"  # noqa: S608 (constants only)
    " failure_reason, result,"
    f" CASE WHEN status = '{ActionStatus.EXECUTED.value}' THEN '{ActionState.EXECUTED.value}'"
    f" WHEN status = '{ActionStatus.FAILED.value}' THEN '{ActionState.FAILED.value}'"
    f" WHEN expires_at <= clock_timestamp() THEN '{ActionState.EXPIRED.value}'"
    f" ELSE '{ActionState.PENDING.value}' END AS state"
    " FROM pending_actions"
    " WHERE business_id = :business_id AND customer_ref = :customer_ref"
    " ORDER BY created_at DESC, id DESC LIMIT :limit"
)
"""The session's actions, newest first: no id, token hash, customer or trace id."""
SLOT: Final = text(
    "SELECT business_id, id, service, starts_at, duration_minutes FROM sandbox_slots"
    " WHERE business_id = :business_id AND id = :slot_id"
)
"""A slot's typed columns, as `book.SLOT_FOR_BOOKING` (never its `label`): `book.slot_fields`."""
BOOKING_SLOT: Final = text(
    "SELECT s.business_id, s.id, s.service, s.starts_at, s.duration_minutes"
    " FROM sandbox_bookings b"
    " JOIN sandbox_slots s ON s.business_id = b.business_id AND s.id = b.slot_id"
    " WHERE b.business_id = :business_id AND b.customer_ref = :customer_ref"
    " AND b.id = :booking_id"
)
"""The slot of one of the session's bookings, whatever its status now (a confirmed `reschedule`
retired it): typed columns only, as `reschedule.OWN_ACTIVE_BOOKING`."""
STATEMENTS: Final = (ACTIONS, SLOT, BOOKING_SLOT)


@dataclass(frozen=True)
class ActionRow:
    """One pending action as `ACTIONS` reads it. `arguments` stays here: it renders the summary
    and is never sent (module docstring)."""

    business_id: str
    tool: ToolName
    arguments: Mapping[str, Any]
    state: ActionState
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None
    finished_at: datetime | None
    failure_reason: str | None
    result: Mapping[str, Any] | None


@dataclass(frozen=True)
class ActionView:
    """What a staff member sees of one action (the plan's list, module docstring)."""

    tool: ToolName
    state: ActionState
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None
    finished_at: datetime | None
    failure_reason: WriteFailure | None
    result: WriteResult | None
    summary: str | None


OUTPUT_MODELS: Final[Mapping[ToolName, type[BaseModel]]] = {
    ToolName.BOOK: book.BookOutput,
    ToolName.RESCHEDULE: reschedule.RescheduleOutput,
    ToolName.CREATE_TICKET: create_ticket.CreateTicketOutput,
}
"""Each write tool's stored output (`actions.types.WriteResult`)."""


def typed_result(row: ActionRow) -> WriteResult | None:
    """An executed action's output as its tool's model, or None (any other state, or a stored
    result that no longer validates: never shown raw)."""
    if row.state is not ActionState.EXECUTED or row.result is None:
        return None
    try:
        return cast(WriteResult, OUTPUT_MODELS[row.tool].model_validate(dict(row.result)))
    except ValidationError:
        return None


def typed_failure(row: ActionRow) -> WriteFailure | None:
    if row.state is not ActionState.FAILED or row.failure_reason is None:
        return None
    try:
        return WriteFailure(row.failure_reason)
    except ValueError:
        return None


async def _slot(
    connection: AsyncConnection, statement: Any, params: Mapping[str, object], scope: ToolScope
) -> book.SlotFields | None:
    rows = (await connection.execute(statement, dict(params))).all()
    if len(rows) != 1 or rows[0].business_id != scope.business_id:
        return None
    return book.slot_fields(rows[0], scope)


async def render_summary(
    connection: AsyncConnection, row: ActionRow, *, customer_ref: str, config: ToolsConfig | None
) -> str | None:
    """`row`'s summary by its tool's fixed template, or None (module docstring)."""
    if config is None:
        return None
    scope = ToolScope(business_id=row.business_id, customer_ref=customer_ref, config=config)
    business = {"business_id": row.business_id}
    try:
        if row.tool is ToolName.CREATE_TICKET:
            ticket = create_ticket.CreateTicketInput.model_validate(dict(row.arguments))
            category = config.category_name(ticket.category)
            masked = mask_at_rest(ticket.summary)
            if category is None or masked is None:
                return None
            fields = create_ticket.TicketFields(
                category=category, quoted=json.dumps(masked, ensure_ascii=False)
            )
            return create_ticket.TOOL.summary(fields)
        if row.tool is ToolName.BOOK:
            booking = book.BookInput.model_validate(dict(row.arguments))
            slot = await _slot(connection, SLOT, {**business, "slot_id": booking.slot_id}, scope)
            return None if slot is None else book.TOOL.summary(slot)
        if row.tool is ToolName.RESCHEDULE:
            move = reschedule.RescheduleInput.model_validate(dict(row.arguments))
            old = await _slot(
                connection,
                BOOKING_SLOT,
                {**business, "customer_ref": customer_ref, "booking_id": move.booking_id},
                scope,
            )
            new = await _slot(connection, SLOT, {**business, "slot_id": move.new_slot_id}, scope)
            if old is None or new is None:
                return None
            summary = reschedule.RescheduleSummary.of(move.booking_id, old, new)
            return reschedule.TOOL.summary(summary)
    except ValidationError:
        return None
    return None  # a read tool is never a pending action (migration 0006's CHECK)


def action_row(row: Any) -> ActionRow:
    return ActionRow(
        business_id=row.business_id,
        tool=ToolName(row.tool),
        arguments=row.arguments,
        state=ActionState(row.state),
        created_at=row.created_at,
        expires_at=row.expires_at,
        confirmed_at=row.confirmed_at,
        finished_at=row.finished_at,
        failure_reason=row.failure_reason,
        result=row.result,
    )


async def session_actions(
    connection: AsyncConnection, business_id: str, customer_ref: str
) -> tuple[ActionRow, ...]:
    """The newest `ACTIONS_MAX` actions of one session (its S4 `customer_ref`) in `business_id`."""
    rows = (
        await connection.execute(
            ACTIONS,
            {"business_id": business_id, "customer_ref": customer_ref, "limit": ACTIONS_MAX},
        )
    ).all()
    return tuple(action_row(row) for row in rows)


async def action_views(
    connection: AsyncConnection,
    business_id: str,
    customer_ref: str,
    *,
    config: ToolsConfig | None,
) -> tuple[ActionView, ...]:
    """The actions view of one session (module docstring)."""
    views: list[ActionView] = []
    for row in await session_actions(connection, business_id, customer_ref):
        views.append(
            ActionView(
                tool=row.tool,
                state=row.state,
                created_at=row.created_at,
                expires_at=row.expires_at,
                confirmed_at=row.confirmed_at,
                finished_at=row.finished_at,
                failure_reason=typed_failure(row),
                result=typed_result(row),
                summary=await render_summary(
                    connection, row, customer_ref=customer_ref, config=config
                ),
            )
        )
    return tuple(views)
