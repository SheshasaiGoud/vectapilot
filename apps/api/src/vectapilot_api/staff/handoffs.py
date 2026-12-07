"""The staff side of migration 0009's hand-offs (M8 PR 3, part 3a; S5, S11, S17, D7 (a), D11).

Every statement runs inside the staff session's business transaction
(`Database.business_transaction(business_id)`) and also names the business itself
(`business_id = :business_id`), so on a connection where RLS cannot help (the owner's) the
statement alone keeps another business out: the canary suite runs each of them on the owner's
connection too (`tests/canary/read_paths.py`, `OWNER_CONNECTION_PATHS`), with the same hand-off id
planted in two businesses. Every statement also writes `expires_at > now()`: the app role's
restrictive policy hides an expired row as well, but the owner's connection has no policy.

**The queue** (`QUEUE`): by rank (`queue_rank`, `RANK_SQL`): urgent (0), then every other
unscreened item (1, below: they read "treat as a possible emergency", so they sort right after
every urgent item and before any other high or normal item; shesha, 2026-11-30), then high (2),
then normal (3); then the oldest first, then the id (a total order, so keyset paging never repeats
a row: `QueueCursor`). An unscreened item reaches page 1 only while the urgent and unscreened
items ahead of it fit there; past that it is still counted (below). The default status is the
working queue (`open` and `claimed`) [proposal]. **Paging can still miss an urgent or an
unscreened item** (zara's PR 3 review): S17 raises a row's rank but keeps its `created_at` (a
raise to urgent, or to an unscreened reason), and a new urgent or unscreened row sorts ahead of
the rows after it, so either can land before a cursor that has already left its section. So every
page also carries `urgent_open` (`URGENT_OPEN`), the business's unresolved urgent items, and
`unscreened_open` (`UNSCREENED_OPEN`), its unresolved unscreened items below urgent (an urgent one
is counted in `urgent_open` only), each counted in the same transaction after the page, ignoring
the cursor and both filters, by its own statement with its own business clause: the dashboard
announces them and reloads from the first page when either rises (PR 5). Since S17 ranks an
unscreened reason above a decision (2026-11-30), a row leaves the unscreened rank at the same
priority only for `safety` (rank 2 or 3: it moves later, so one walk may show it twice, never miss
it), and a screened message never overwrites an unscreened one at the same priority. A higher
priority still raises an unscreened row whatever its class (a normal `not_covered_language`, then
a high decision): its unread message is then replaced (open for shesha: a sticky marker needs a
migration).
- **The marks** (`AHEAD_MARKS`, M9 PR 6b, closing M8's known limit Z5): every page also carries
  `ahead`, the (id, `count`, rank) of each of the business's unresolved items of rank 0 or 1 (the
  same rows `urgent_open` and `unscreened_open` count), in the queue's order, up to `AHEAD_MAX`,
  by its own statement with its own business clause, in the same snapshot as the page and both
  counts. The counts alone cannot tell "one resolved while another arrived" from "nothing
  happened" (both stay equal), and the page shows only the items that reach it: with page 1 all
  urgent, an unscreened item beyond it could be resolved while another arrived and nobody was
  told. The dashboard keys the marks as it keys page 1's items, (id, `count`), so such an arrival
  (or a merge or a raise into rank 0 or 1) is a mark it has not seen. Ids and numbers only, of
  items no filter hides; never text. Past `AHEAD_MAX` marks (more than 100 unresolved urgent and
  unscreened items) the rest are still counted, as before PR 6b.
- **System hand-offs** (`SYSTEM_REASONS`): S17's two system classes (`ReasonClass.SYSTEM` and
  `UNSCREENED`), the system fell back and nobody decided. One classification: it is derived from
  `handoffs.store.reason_class`, and a test pins it equal to
  `tooleval.metrics.INFRASTRUCTURE_HANDOFF_REASONS` (and to migration 0009's copy). Each item
  carries `system`, which still excludes it from M11's precision.
- **An urgent item is never hidden** (zara, noah): the `system` filter never hides an urgent item,
  and the `status` filter never hides an urgent item that is not resolved (an emergency that
  nobody has closed shows under every filter combination).
- **Nor an unscreened one** (zara's PR 3 review, a tightening of the plan's "non-urgent items
  only"; the status bypass added 2026-11-30 by zara's and noah's reviews, applied as recommended,
  open for shesha): `UNSCREENED_REASONS` (`handoffs.store`) are system reasons whose message the
  red-flag screen may never have read: `guard_error` (the screen raised or timed out; a
  non-health business's is high, and today every non-health `/v1/agent` message takes it while H1
  is a stub), `guards_not_configured` (no screen at all, local, test and ci only) and
  `not_covered_language` (a script nobody reviewed terms for, e.g. a Telugu "chest pain"). The
  `system` filter never hides these at any priority, and the `status` filter never hides one that
  is not resolved (so the list agrees with `unscreened_open` under every filter); they stay
  `system: true` for M11's precision.
- **Never plain "system"**: such items carry a fixed reading (`urgent_notice`, at any priority for
  an unscreened reason): `guard_error` and `guards_not_configured` read `GUARD_ERROR_NOTICE`,
  `not_covered_language` reads `LANGUAGE_NOTICE`, and any other urgent system item (today
  `safety_floor_off` or a health business's `turn_timeout`) `URGENT_SYSTEM_NOTICE`.

**Claim** (`CLAIM`): one atomic `UPDATE ... WHERE status = 'open' ... RETURNING`. Two staff
members claiming at once: the second waits for the first's row lock, then re-checks its WHERE
against the updated row (READ COMMITTED) and updates nothing, so exactly one wins; the other is
told apart from an unknown id by a read in the same transaction (`HANDOFF_STATE`).

**Resolve** (`RESOLVE`): one `UPDATE` from `claimed`, by the member who claimed it [proposal], **of
the version the member read** (zara's PR 3 review): the request carries `seen_count`, the item's
`count` as shown, and the update needs `count = :seen_count`. S17 bumps `count` on every new
hand-off of the session (a raise or a repeat; a press does not), so a resolve sent from a tab
opened before a red flag raised the claimed row is 409 `handoff_changed`, never a `not_needed`
label on an emergency nobody read. It checks the label rule against the row **in the same
statement** (noah's PR 2 review): a claimed row can still be raised by S17 (a raise can turn a
system row into a decision row, or a button row into a turn row), so a rule checked on an
earlier read could be stale. A label is required on
a decision row a turn made (`origin = turn`, a reason outside `SYSTEM_REASONS`) and refused on a
system row and a button row (`takes_label`; migration 0009's CHECK refuses the second, migration
0010's the first). The one reply (D7 (a)) is refused on a row the widget never polls (urgent or
`safety`, `handoffs.store.invites_follow_up`: nobody would read it, D11) [proposal], also in the
statement. When nothing was updated, a read in the same transaction names why
(`resolve_refusal`), the same rules in Python.

Nothing here logs; no statement's text or parameters ever reach a log line.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.auth.store import Channel
from vectapilot_api.handoffs.store import (
    UNSCREENED_REASONS as UNSCREENED_REASONS,  # re-exported: the queue's own name for S17's set
)
from vectapilot_api.handoffs.store import (
    HandoffStatus,
    Origin,
    ReasonClass,
    invites_follow_up,
    reason_class,
)
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent


class StaffLabel(StrEnum):
    """Migration 0009's `handoffs.staff_label`: "staff agree it was needed" (§6, for M11)."""

    NEEDED = "needed"
    NOT_NEEDED = "not_needed"
    UNSURE = "unsure"


SYSTEM_REASONS: Final[frozenset[HandoffReason]] = frozenset(
    reason
    for reason in HandoffReason
    if reason_class(reason) in (ReasonClass.SYSTEM, ReasonClass.UNSCREENED)
)
"""The one system classification (module docstring): S17's two system classes, pinned equal to
`tooleval.metrics.INFRASTRUCTURE_HANDOFF_REASONS` by a test. `UNSCREENED_REASONS` (imported from
`handoffs.store`, S17's own set) is a subset (a test checks): no filter hides those (module
docstring)."""

GUARD_ERROR_NOTICE: Final = "Safety check could not run: treat as a possible emergency"
LANGUAGE_NOTICE: Final = (
    "The safety check could not read this language: treat as a possible emergency"
)
URGENT_SYSTEM_NOTICE: Final = "Urgent: the automatic safety step did not clear this message"
"""The fixed readings of an item that must never read as plain "system" (module docstring)."""

QUEUE_ORDER: Final = tuple(Priority)
"""Most urgent first (`intents.policy.Priority`'s order, migration 0009's `PRIORITIES`)."""
URGENT_RANK: Final = 0
UNSCREENED_RANK: Final = 1
"""An unscreened item below urgent (module docstring): after every urgent item, before every
other item."""
RANK_MAX: Final = UNSCREENED_RANK + len(QUEUE_ORDER) - 1
"""Normal's rank (3): high is 2."""
WORKING_STATUSES: Final = (HandoffStatus.OPEN, HandoffStatus.CLAIMED)
"""The queue's default status filter [proposal]."""
PAGE_MAX: Final = 100
PAGE_DEFAULT: Final = 50
"""Items per page [proposal]: a bound on one read, not a limit on the queue."""
AHEAD_MAX: Final = PAGE_MAX
"""The most marks a page carries (module docstring) [proposal, M9 PR 6b]: one page's bound, about
6 KB of ids and numbers on a 10 s poll; the counts still count the rest."""
REPLY_MAX: Final = 2_000
"""Migration 0009's `REPLY_MAX`."""
EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
CURSOR_VERSION: Final = "v2"
CURSOR_PATTERN: Final = rf"^{CURSOR_VERSION}\.[0-{RANK_MAX}]\.[0-9]{{1,17}}\.[0-9a-f]{{32}}$"
"""`v2.<rank>.<microseconds since the epoch>.<id as 32 hex digits>`: opaque to the client. `v2`:
the rank is `queue_rank`'s (unscreened items below urgent have their own)."""
RETIRED_CURSOR_PATTERN: Final = r"^[1-3]\.[0-9]{1,17}\.[0-9a-f]{32}$"
"""PR 3's first cursor (`<priority rank 1-3>.<microseconds>.<id>`), whose rank had no unscreened
band. Continuing from one under today's order would skip unscreened items nobody was shown, so
the route still takes its form and `QueueCursor.parse` refuses it: the one 422 `invalid_cursor`,
on which the dashboard reloads from the first page."""
QUERY_CURSOR_PATTERN: Final = f"(?:{CURSOR_PATTERN})|(?:{RETIRED_CURSOR_PATTERN})"
"""What the route's `cursor` query parameter takes: today's cursor, or a retired one (refused with
the typed 422 after it)."""
CURSOR_MAX: Final = len(CURSOR_VERSION) + 1 + 1 + 1 + 17 + 1 + 32


def is_system(reason: HandoffReason) -> bool:
    return reason in SYSTEM_REASONS


def queue_rank(priority: Priority, reason: HandoffReason) -> int:
    """The queue's rank of a row (module docstring): 0 urgent, 1 an unscreened reason below
    urgent, 2 high, 3 normal. `RANK_SQL` is the same rule in SQL (a test evaluates both)."""
    if priority is Priority.URGENT:
        return URGENT_RANK
    if reason in UNSCREENED_REASONS:
        return UNSCREENED_RANK
    return UNSCREENED_RANK + QUEUE_ORDER.index(priority)


def urgent_notice(priority: Priority, reason: HandoffReason) -> str | None:
    """The fixed reading an item carries instead of "system": an unscreened reason at any
    priority, any other system reason when urgent (module docstring)."""
    if reason in (HandoffReason.GUARD_ERROR, HandoffReason.GUARDS_NOT_CONFIGURED):
        return GUARD_ERROR_NOTICE
    if reason is HandoffReason.NOT_COVERED_LANGUAGE:
        return LANGUAGE_NOTICE
    if priority is Priority.URGENT and is_system(reason):
        return URGENT_SYSTEM_NOTICE
    return None


def takes_label(origin: Origin, reason: HandoffReason) -> bool:
    """Whether a resolve must carry a label (and may): a decision a turn made (module docstring)."""
    return origin is Origin.TURN and not is_system(reason)


def takes_reply(priority: Priority, reason: HandoffReason) -> bool:
    """Whether a resolve may carry the one reply: only where the widget polls (D11)."""
    return invites_follow_up(priority, reason)


def _ascii_digits(value: str) -> bool:
    """Only 0-9 (`isdecimal` alone takes other scripts' digits, which `int` reads too)."""
    return value.isascii() and value.isdecimal()


@dataclass(frozen=True)
class QueueCursor:
    """Where a queue page ended: the last item's rank, creation time and id (module docstring)."""

    rank: int
    created_at: datetime
    id: UUID

    def encode(self) -> str:
        micros = (self.created_at - EPOCH) // timedelta(microseconds=1)
        return f"{CURSOR_VERSION}.{self.rank}.{micros}.{self.id.hex}"

    @classmethod
    def parse(cls, value: str) -> "QueueCursor":
        """`value` as `encode` wrote it; `ValueError` for anything else (the route's 422), a
        retired cursor (`RETIRED_CURSOR_PATTERN`) included."""
        parts = value.split(".")
        if len(parts) != 4 or parts[0] != CURSOR_VERSION:
            raise ValueError("not a queue cursor")
        _, rank, micros, hex_id = parts
        if not _ascii_digits(rank) or not _ascii_digits(micros):
            raise ValueError("not a queue cursor")
        if not URGENT_RANK <= int(rank) <= RANK_MAX:
            raise ValueError("not a queue cursor")
        try:
            created_at = EPOCH + timedelta(microseconds=int(micros))
        except OverflowError:
            raise ValueError("not a queue cursor") from None
        return cls(int(rank), created_at, UUID(hex=hex_id))


@dataclass(frozen=True)
class QueueRow:
    """One hand-off as the queue shows it: no text. `business_id` is the row's own (the canary
    shows it); the routes never send it."""

    business_id: str
    id: UUID
    status: HandoffStatus
    priority: Priority
    reason: HandoffReason
    origin: Origin
    intent: Intent | None
    count: int
    channel: Channel
    ui_language: str
    created_at: datetime
    raised_at: datetime | None
    pressed_at: datetime | None
    claimed_by: UUID | None
    claimed_at: datetime | None
    resolved_at: datetime | None
    expires_at: datetime

    @property
    def rank(self) -> int:
        return queue_rank(self.priority, self.reason)

    @property
    def cursor(self) -> QueueCursor:
        return QueueCursor(self.rank, self.created_at, self.id)


@dataclass(frozen=True)
class DetailRow:
    """One hand-off with what a person needs to act on it (S11: the masked message and the
    guidance as sent, both untrusted data, never instructions), and its session's id (for the
    actions view's `customer_ref`, S4)."""

    item: QueueRow
    session_id: UUID
    trace_id: str
    message_masked: str | None
    guidance_shown: tuple[str, ...]
    resolved_by: UUID | None
    staff_label: StaffLabel | None
    reply: str | None
    replied_at: datetime | None


@dataclass(frozen=True)
class AheadMark:
    """One unresolved item of rank 0 or 1 as the dashboard keys it (module docstring): its id, its
    `count` (a merge or a raise changes it) and its rank (which announcement it belongs to)."""

    id: UUID
    count: int
    rank: int


@dataclass(frozen=True)
class QueuePage:
    rows: tuple[QueueRow, ...]
    next_cursor: QueueCursor | None
    urgent_open: int
    """The business's unresolved urgent items, whatever the cursor and filters (module
    docstring)."""
    unscreened_open: int
    """The business's unresolved unscreened items below urgent, whatever the cursor and filters
    (module docstring): never one counted in `urgent_open`."""
    ahead: tuple[AheadMark, ...]
    """The marks of the items those two count, in the queue's order, up to `AHEAD_MAX`, whatever
    the cursor and filters (module docstring)."""


class Refusal(StrEnum):
    """Why a claim or a resolve updated nothing (each the route's typed 404, 409 or 422)."""

    NOT_FOUND = "handoff_not_found"
    """Unknown, another business's (the same answer) or expired."""
    ALREADY_CLAIMED = "already_claimed"
    """A claim of a row that is no longer open: another member won, or it is resolved."""
    NOT_CLAIMED = "not_claimed"
    """A resolve of a row this member has not claimed (open, another's, or resolved)."""
    LABEL_REQUIRED = "label_required"
    LABEL_REFUSED = "label_refused"
    REPLY_NOT_SHOWN = "reply_not_shown"
    CHANGED = "handoff_changed"
    """The row is not the version the member read (`seen_count`), or it changed between the
    update and the read that explains it: reload it."""


@dataclass(frozen=True)
class RowState:
    """What `resolve_refusal` reads of a row that a resolve did not update."""

    status: HandoffStatus
    claimed_by: UUID | None
    origin: Origin
    reason: HandoffReason
    priority: Priority
    count: int


def resolve_refusal(
    state: RowState | None,
    staff_id: UUID,
    label: StaffLabel | None,
    reply: str | None,
    *,
    seen_count: int,
) -> Refusal:
    """Why `RESOLVE` updated nothing: `RESOLVE`'s own WHERE, in Python (module docstring). A row
    that is not the version the member read is `CHANGED` before any label or reply rule: those
    rules would be judged on a row nobody has seen."""
    if state is None:
        return Refusal.NOT_FOUND
    if state.status is not HandoffStatus.CLAIMED or state.claimed_by != staff_id:
        return Refusal.NOT_CLAIMED
    if state.count != seen_count:
        return Refusal.CHANGED
    needed = takes_label(state.origin, state.reason)
    if needed and label is None:
        return Refusal.LABEL_REQUIRED
    if not needed and label is not None:
        return Refusal.LABEL_REFUSED
    if reply is not None and not takes_reply(state.priority, state.reason):
        return Refusal.REPLY_NOT_SHOWN
    return Refusal.CHANGED


# ── SQL ───────────────────────────────────────────────────────────────────────────────────────


def _quoted(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


_SYSTEM: Final = _quoted(tuple(sorted(reason.value for reason in SYSTEM_REASONS)))
IS_SYSTEM_SQL: Final = f"(reason IN ({_SYSTEM}))"
UNSCREENED_SQL: Final = (
    f"(reason IN ({_quoted(tuple(sorted(reason.value for reason in UNSCREENED_REASONS)))}))"
)
RANK_SQL: Final = (
    f"(CASE WHEN priority = '{Priority.URGENT.value}' THEN {URGENT_RANK}"
    f" WHEN {UNSCREENED_SQL} THEN {UNSCREENED_RANK}"
    + "".join(
        f" WHEN priority = '{priority.value}' THEN {UNSCREENED_RANK + index}"
        for index, priority in enumerate(QUEUE_ORDER)
        if priority is not Priority.URGENT
    )
    + " END)"
)
"""`queue_rank` in SQL, the same expression in `QUEUE`'s ORDER BY and its keyset: 0 urgent, 1
unscreened below urgent, 2 high, 3 normal."""
TAKES_LABEL_SQL: Final = f"(origin = '{Origin.TURN.value}' AND reason NOT IN ({_SYSTEM}))"
TAKES_REPLY_SQL: Final = (
    f"(priority <> '{Priority.URGENT.value}' AND reason <> '{HandoffReason.SAFETY.value}')"
)
URGENT_OPEN_SQL: Final = (
    f"(priority = '{Priority.URGENT.value}' AND status <> '{HandoffStatus.RESOLVED.value}')"
)
"""An urgent item nobody has closed: no status filter hides it (module docstring)."""
UNSCREENED_OPEN_SQL: Final = (
    f"(priority <> '{Priority.URGENT.value}' AND status <> '{HandoffStatus.RESOLVED.value}'"
    f" AND {UNSCREENED_SQL})"
)
"""An unscreened item below urgent nobody has closed, "unresolved" as in `URGENT_OPEN_SQL`; an
urgent one is `URGENT_OPEN_SQL`'s alone (never counted twice). No status filter hides it either
(module docstring)."""

ITEM_COLUMNS: Final = (
    "business_id, id, status, priority, reason, origin, intent, count AS handoff_count, channel,"
    " ui_language, created_at, raised_at, pressed_at, claimed_by, claimed_at, resolved_at,"
    " expires_at"
)
"""`count AS handoff_count`: a row is a tuple, whose own `count` method would shadow it."""
_MINE: Final = "business_id = :business_id AND id = :handoff_id AND expires_at > now()"

QUEUE: Final = text(
    f"SELECT {ITEM_COLUMNS} FROM handoffs"  # noqa: S608 (constants only)
    " WHERE business_id = :business_id AND expires_at > now()"
    f" AND (status = ANY(CAST(:statuses AS text[])) OR {URGENT_OPEN_SQL}"
    f" OR {UNSCREENED_OPEN_SQL})"
    f" AND (CAST(:system AS boolean) IS NULL OR priority = '{Priority.URGENT.value}'"
    f" OR {UNSCREENED_SQL} OR {IS_SYSTEM_SQL} = CAST(:system AS boolean))"
    " AND (CAST(:after_rank AS integer) IS NULL"
    f" OR ({RANK_SQL}, created_at, id) > (CAST(:after_rank AS integer),"
    " CAST(:after_created_at AS timestamptz), CAST(:after_id AS uuid)))"
    f" ORDER BY {RANK_SQL}, created_at, id LIMIT :limit"
)
"""One queue page (module docstring): the urgent and the unscreened bypasses are in both filters
(the status one for items not resolved)."""
URGENT_OPEN: Final = text(
    "SELECT count(*) AS urgent_open FROM handoffs"  # noqa: S608 (constants only)
    f" WHERE business_id = :business_id AND expires_at > now() AND {URGENT_OPEN_SQL}"
)
"""The business's unresolved urgent items, beside every page (module docstring)."""
UNSCREENED_OPEN: Final = text(
    "SELECT count(*) AS unscreened_open FROM handoffs"  # noqa: S608 (constants only)
    f" WHERE business_id = :business_id AND expires_at > now() AND {UNSCREENED_OPEN_SQL}"
)
"""The business's unresolved unscreened items below urgent, beside every page (module
docstring), by its own statement with its own business clause."""
AHEAD_MARKS: Final = text(
    "SELECT id, count AS handoff_count, priority, reason FROM handoffs"  # noqa: S608 (constants only)
    " WHERE business_id = :business_id AND expires_at > now()"
    f" AND ({URGENT_OPEN_SQL} OR {UNSCREENED_OPEN_SQL})"
    f" ORDER BY {RANK_SQL}, created_at, id LIMIT :limit"
)
"""The marks beside every page (module docstring): exactly the rows the two counts count, in the
queue's order, by its own statement with its own business clause."""
DETAIL: Final = text(
    f"SELECT {ITEM_COLUMNS}, session_id, trace_id, message_masked, guidance_shown,"  # noqa: S608
    f" resolved_by, staff_label, reply, replied_at FROM handoffs WHERE {_MINE}"
)
HANDOFF_STATE: Final = text(
    "SELECT status, claimed_by, origin, reason, priority, count AS handoff_count"  # noqa: S608
    f" FROM handoffs WHERE {_MINE}"
)
"""Why a claim or a resolve updated nothing (module docstring)."""
CLAIM: Final = text(
    "UPDATE handoffs SET status = 'claimed', claimed_by = :staff_id, claimed_at = now()"  # noqa: S608
    f" WHERE {_MINE} AND status = 'open' RETURNING {ITEM_COLUMNS}"
)
RESOLVE: Final = text(
    "UPDATE handoffs SET status = 'resolved', resolved_by = :staff_id, resolved_at = now(),"  # noqa: S608
    " staff_label = CAST(:label AS text), reply = CAST(:reply AS text),"
    " replied_at = CASE WHEN CAST(:reply AS text) IS NULL THEN NULL ELSE now() END"
    f" WHERE {_MINE} AND status = 'claimed' AND claimed_by = :staff_id AND count = :seen_count"
    f" AND {TAKES_LABEL_SQL} = (CAST(:label AS text) IS NOT NULL)"
    f" AND (CAST(:reply AS text) IS NULL OR {TAKES_REPLY_SQL})"
    f" RETURNING {ITEM_COLUMNS}"
)
"""The resolve of the version the member read, with the label and reply rules checked against
the row it updates."""


def _optional[E: StrEnum](kind: type[E], value: str | None) -> E | None:
    return None if value is None else kind(value)


def queue_row(row: Any) -> QueueRow:
    return QueueRow(
        business_id=row.business_id,
        id=row.id,
        status=HandoffStatus(row.status),
        priority=Priority(row.priority),
        reason=HandoffReason(row.reason),
        origin=Origin(row.origin),
        intent=_optional(Intent, row.intent),
        count=row.handoff_count,
        channel=Channel(row.channel),
        ui_language=row.ui_language,
        created_at=row.created_at,
        raised_at=row.raised_at,
        pressed_at=row.pressed_at,
        claimed_by=row.claimed_by,
        claimed_at=row.claimed_at,
        resolved_at=row.resolved_at,
        expires_at=row.expires_at,
    )


async def queue_page(
    connection: AsyncConnection,
    business_id: str,
    *,
    status: HandoffStatus | None = None,
    system: bool | None = None,
    after: QueueCursor | None = None,
    limit: int = PAGE_DEFAULT,
) -> QueuePage:
    """One page of `business_id`'s queue (module docstring), where the next one starts, both
    counts and the marks. One snapshot (the caller's `business_transaction(..., snapshot=True)`)
    makes the four reads agree: the marks are then exactly the rows the counts count (up to
    `AHEAD_MAX`)."""
    if not 1 <= limit <= PAGE_MAX:
        raise ValueError(f"a queue page holds 1 to {PAGE_MAX} items")
    statuses = WORKING_STATUSES if status is None else (status,)
    rows = (
        await connection.execute(
            QUEUE,
            {
                "business_id": business_id,
                "statuses": [value.value for value in statuses],
                "system": system,
                "after_rank": None if after is None else after.rank,
                "after_created_at": None if after is None else after.created_at,
                "after_id": None if after is None else after.id,
                "limit": limit + 1,
            },
        )
    ).all()
    # After the page, in the same transaction: never older than the page they are shown beside.
    urgent = (await connection.execute(URGENT_OPEN, {"business_id": business_id})).one()
    unscreened = (await connection.execute(UNSCREENED_OPEN, {"business_id": business_id})).one()
    marks = (
        await connection.execute(AHEAD_MARKS, {"business_id": business_id, "limit": AHEAD_MAX})
    ).all()
    found = tuple(queue_row(row) for row in rows[:limit])
    more = len(rows) > limit
    return QueuePage(
        found,
        found[-1].cursor if more and found else None,
        urgent.urgent_open,
        unscreened.unscreened_open,
        tuple(ahead_mark(row) for row in marks),
    )


def ahead_mark(row: Any) -> AheadMark:
    """One `AHEAD_MARKS` row; its rank by `queue_rank` (the one rule), never 2 or 3 (its WHERE)."""
    rank = queue_rank(Priority(row.priority), HandoffReason(row.reason))
    if rank > UNSCREENED_RANK:
        raise ValueError("a mark is an item of rank 0 or 1")
    return AheadMark(id=row.id, count=row.handoff_count, rank=rank)


async def handoff_detail(
    connection: AsyncConnection, business_id: str, handoff_id: UUID
) -> DetailRow | None:
    """`business_id`'s hand-off `handoff_id`, or None. More than one row raises."""
    row = (
        await connection.execute(DETAIL, {"business_id": business_id, "handoff_id": handoff_id})
    ).one_or_none()
    if row is None:
        return None
    return DetailRow(
        item=queue_row(row),
        session_id=row.session_id,
        trace_id=row.trace_id,
        message_masked=row.message_masked,
        guidance_shown=tuple(row.guidance_shown or ()),
        resolved_by=row.resolved_by,
        staff_label=_optional(StaffLabel, row.staff_label),
        reply=row.reply,
        replied_at=row.replied_at,
    )


async def _state(
    connection: AsyncConnection, business_id: str, handoff_id: UUID
) -> RowState | None:
    row = (
        await connection.execute(
            HANDOFF_STATE, {"business_id": business_id, "handoff_id": handoff_id}
        )
    ).one_or_none()
    if row is None:
        return None
    return RowState(
        status=HandoffStatus(row.status),
        claimed_by=row.claimed_by,
        origin=Origin(row.origin),
        reason=HandoffReason(row.reason),
        priority=Priority(row.priority),
        count=row.handoff_count,
    )


async def claim_handoff(
    connection: AsyncConnection, business_id: str, handoff_id: UUID, staff_id: UUID
) -> QueueRow | Refusal:
    """Claim an open hand-off for `staff_id`, once (module docstring)."""
    params = {"business_id": business_id, "handoff_id": handoff_id, "staff_id": staff_id}
    row = (await connection.execute(CLAIM, params)).one_or_none()
    if row is not None:
        return queue_row(row)
    state = await _state(connection, business_id, handoff_id)
    return Refusal.NOT_FOUND if state is None else Refusal.ALREADY_CLAIMED


async def resolve_handoff(
    connection: AsyncConnection,
    business_id: str,
    handoff_id: UUID,
    staff_id: UUID,
    *,
    label: StaffLabel | None,
    reply: str | None,
    seen_count: int,
) -> QueueRow | Refusal:
    """Resolve the hand-off `staff_id` claimed, as they read it (`seen_count`, its `count`), with
    its label and reply (module docstring)."""
    params = {
        "business_id": business_id,
        "handoff_id": handoff_id,
        "staff_id": staff_id,
        "seen_count": seen_count,
        "label": None if label is None else label.value,
        "reply": reply,
    }
    row = (await connection.execute(RESOLVE, params)).one_or_none()
    if row is not None:
        return queue_row(row)
    state = await _state(connection, business_id, handoff_id)
    return resolve_refusal(state, staff_id, label, reply, seen_count=seen_count)
