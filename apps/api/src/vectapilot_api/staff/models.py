"""The hand-off queue's request and response bodies (M8 PR 3, part 3a; S1, S9, S11, D7 (a)).

Every model is closed (`extra="forbid"`) and frozen. The texts a person reads here (the masked
message, the guidance lines as sent, the reply, an action's summary) are untrusted data, sent as
JSON strings for the dashboard to render as text (S9), never as instructions. No model names a
business (the session does, S1), a token, a token hash or an action's raw arguments.
"""

import unicodedata
from datetime import datetime
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from vectapilot_api.actions.types import WriteResult
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.auth.store import Channel
from vectapilot_api.handoffs.store import HandoffStatus, Origin
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.staff.actions import ActionState, ActionView
from vectapilot_api.staff.handoffs import (
    AHEAD_MAX,
    REPLY_MAX,
    UNSCREENED_RANK,
    URGENT_RANK,
    URGENT_RECENT_SECONDS,
    AheadMark,
    DetailRow,
    PageRow,
    QueueOrder,
    QueueRow,
    StaffLabel,
    is_system,
    takes_label,
    takes_reply,
    urgent_notice,
)
from vectapilot_api.tools.config import ToolName
from vectapilot_api.tools.types import WriteFailure

REPLY_REFUSED: Final = "a reply is text on lines, without other control characters"
ALLOWED_CONTROLS: Final = frozenset({"\n", "\t", "\u200c", "\u200d"})
"""A line break, a tab, and ZWNJ and ZWJ (Hindi and Telugu need them, as `tools.config`'s
single line keeps them)."""


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QueueItem(_Closed):
    """One hand-off in the queue: no customer text (the detail has it; S18's announcements carry
    priority and count only)."""

    id: UUID
    status: HandoffStatus
    priority: Priority
    reason: HandoffReason
    origin: Origin
    system: bool = Field(
        description="the system fell back and nobody decided (excluded from M11's precision)"
    )
    urgent_notice: str | None = Field(
        description=(
            "the fixed text to show instead of 'system': on an item the safety screen may not"
            " have read (any priority) and on any other urgent system item"
        )
    )
    takes_label: bool = Field(description="whether resolving needs a label (and allows one)")
    takes_reply: bool = Field(description="whether the customer's widget will show a reply")
    intent: Intent | None
    count: int = Field(ge=1)
    channel: Channel
    ui_language: str
    created_at: datetime
    raised_at: datetime | None
    pressed_at: datetime | None
    claimed_by: UUID | None
    claimed_at: datetime | None
    resolved_at: datetime | None
    expires_at: datetime

    @classmethod
    def of(cls, row: QueueRow) -> "QueueItem":
        return cls(
            id=row.id,
            status=row.status,
            priority=row.priority,
            reason=row.reason,
            origin=row.origin,
            system=is_system(row.reason),
            urgent_notice=urgent_notice(row.priority, row.reason),
            takes_label=takes_label(row.origin, row.reason),
            takes_reply=takes_reply(row.priority, row.reason),
            intent=row.intent,
            count=row.count,
            channel=row.channel,
            ui_language=row.ui_language,
            created_at=row.created_at,
            raised_at=row.raised_at,
            pressed_at=row.pressed_at,
            claimed_by=row.claimed_by,
            claimed_at=row.claimed_at,
            resolved_at=row.resolved_at,
            expires_at=row.expires_at,
        )


class QueuePageItem(QueueItem):
    """One hand-off on a queue page: the item, and its place in its network's group (ledger N5,
    `staff.handoffs`). Never the network key, the address or anything derived from either but
    these two numbers."""

    group_position: int | None = Field(
        ge=1,
        description=(
            "the item's place in the queue's order within its rank: 1 + the unresolved items of"
            " its rank from the same network that are older than it (1: its network's first, or"
            " an item without a network key); on a resolved item it orders only; null on a page"
            " in arrival order"
        ),
    )
    group_size: int | None = Field(
        ge=1,
        description=(
            "the unresolved items of its rank from the same network, itself included (1 without"
            " a network key); null on a resolved item and on a page in arrival order."
            " ?group_of=<id> lists them"
        ),
    )

    @classmethod
    def placed(cls, row: PageRow) -> "QueuePageItem":
        return cls(
            **QueueItem.of(row.item).model_dump(),
            group_position=row.position,
            group_size=row.group_size,
        )


class AheadMarkItem(_Closed):
    """One unresolved urgent or unscreened hand-off as the dashboard keys it (M9 PR 6b): ids and
    numbers only, never text."""

    id: UUID
    count: int = Field(ge=1)
    rank: int = Field(
        ge=URGENT_RANK,
        le=UNSCREENED_RANK,
        description="0 urgent, 1 unscreened below urgent (the queue's rank)",
    )

    @classmethod
    def of(cls, mark: AheadMark) -> "AheadMarkItem":
        return cls(id=mark.id, count=mark.count, rank=mark.rank)


class QueuePageResponse(_Closed):
    """200 of `GET /v1/staff/handoffs`: one page, the cursor of the next (None: the last), the
    business's unresolved urgent items and unscreened items below urgent (paging can miss one
    raised or created meanwhile), and the marks of those items (M9 PR 6b: a resolve and an
    arrival leave both counts equal)."""

    items: list[QueuePageItem]
    next_cursor: str | None
    urgent_open: int = Field(
        ge=0,
        description=(
            "unresolved urgent hand-offs (open or claimed, not resolved, not expired), whatever"
            " the cursor and filters: reload from the first page when it rises"
        ),
    )
    unscreened_open: int = Field(
        ge=0,
        description=(
            "unresolved hand-offs below urgent (open or claimed, not resolved, not expired) that"
            " the safety screen may not have read (each reads 'treat as a possible emergency'),"
            " whatever the cursor and filters; an urgent one is counted in urgent_open only:"
            " reload from the first page when it rises"
        ),
    )
    ahead_marks: list[AheadMarkItem] = Field(
        max_length=AHEAD_MAX,
        description=(
            "the (id, count, rank) of every item urgent_open and unscreened_open count, in the"
            f" queue's order, up to {AHEAD_MAX}, whatever the cursor and filters, read in the same"
            " snapshot: a mark whose (id, count) was not seen is a new or updated urgent or"
            " unscreened hand-off, wherever it is in the queue"
        ),
    )
    urgent_groups: int = Field(
        ge=0,
        description=(
            "how many networks urgent_open's hand-offs come from (an item without a network key"
            " counted on its own), whatever the cursor and filters, read in the same snapshot"
        ),
    )
    urgent_recent: int = Field(
        ge=0,
        description=(
            f"how many of urgent_open's hand-offs became urgent (created so, or raised) in the last"
            f" {URGENT_RECENT_SECONDS // 60} minutes, whatever the cursor and filters, read in the"
            " same snapshot: a burst is on while it is high"
        ),
    )
    order: QueueOrder = Field(
        description=(
            "fair: within each rank, each network's oldest item before any network's second;"
            " arrival: oldest first within each rank (the fair order could not be read in time),"
            " without group_position and group_size, and the ahead_marks in the same order"
        ),
    )


class ActionItem(_Closed):
    """One pending action of the hand-off's session (`staff.actions`, the plan's list only)."""

    tool: ToolName
    state: ActionState
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None
    finished_at: datetime | None
    failure_reason: WriteFailure | None
    result: WriteResult | None
    summary: str | None = Field(
        description="the tool's fixed English template, ticket text masked; untrusted text"
    )

    @classmethod
    def of(cls, view: ActionView) -> "ActionItem":
        return cls(
            tool=view.tool,
            state=view.state,
            created_at=view.created_at,
            expires_at=view.expires_at,
            confirmed_at=view.confirmed_at,
            finished_at=view.finished_at,
            failure_reason=view.failure_reason,
            result=view.result,
            summary=view.summary,
        )


class HandoffDetailResponse(QueueItem):
    """200 of `GET /v1/staff/handoffs/{id}`: the item, its texts and its session's actions."""

    trace_id: str
    message_masked: str | None = Field(description="S11's masked message; untrusted text")
    guidance_shown: list[str] = Field(description="the guidance lines the customer was sent")
    resolved_by: UUID | None
    staff_label: StaffLabel | None
    reply: str | None
    replied_at: datetime | None
    actions: list[ActionItem]

    @classmethod
    def build(cls, detail: DetailRow, actions: tuple[ActionView, ...]) -> "HandoffDetailResponse":
        return cls(
            **QueueItem.of(detail.item).model_dump(),
            trace_id=detail.trace_id,
            message_masked=detail.message_masked,
            guidance_shown=list(detail.guidance_shown),
            resolved_by=detail.resolved_by,
            staff_label=detail.staff_label,
            reply=detail.reply,
            replied_at=detail.replied_at,
            actions=[ActionItem.of(view) for view in actions],
        )


class ResolveRequest(BaseModel):
    """`POST /v1/staff/handoffs/{id}/resolve`'s body: the item's `count` as the member read it
    (`seen_count`: a row raised or repeated since is 409 `handoff_changed`), the label (on a
    decision row a turn made only) and the one reply (D7 (a), only where the widget polls).
    Closed."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    seen_count: int = Field(ge=1, le=2**31 - 1, strict=True)
    label: StaffLabel | None = None
    reply: str | None = Field(default=None, min_length=1, max_length=REPLY_MAX)

    @field_validator("reply")
    @classmethod
    def _plain_text(cls, value: str | None) -> str | None:
        """Not blank, and no control, format or unassigned character but `ALLOWED_CONTROLS`
        (Postgres refuses NUL; the others could reorder or hide what the customer reads)."""
        if value is None:
            return None
        if not value.strip():
            raise ValueError(REPLY_REFUSED)
        for character in value:
            if character in ALLOWED_CONTROLS:
                continue
            if unicodedata.category(character) in ("Cc", "Cf", "Cs", "Co", "Cn"):
                raise ValueError(REPLY_REFUSED)
        return value
