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
- **Fair order by network** (ledger N5, decided by shesha 2026-12-18, Q-N5-1 (a), Q-N5-2 (a), Q-N5-4
  (a), Q-N5-5 (a)): each hand-off row may carry a network key (`client_group`, migration 0019: an
  HMAC of the customer's IPv4 address or IPv6 /48 under the limiter's hourly key, `guards.clients`;
  NULL for none). Within each rank the queue orders by `group_position`, then the oldest first, then
  the id: an item's position is 1 + the number of its network's unresolved items of the same rank
  that are older than it (`created_at`, then `id`), and 1 for an item without a key (a group of
  one). So every network's oldest item comes before any network's second: on a page served in this
  order (`order: fair`; below, "The cost"), a real urgent item r whose key no older unresolved
  urgent item shares is placed at 1 + the number of distinct keys among the older unresolved
  urgent items (a NULL key counted per item, I2), on page 1 while fewer than
  `PAGE_DEFAULT` keys are ahead however many items each holds; with 50 or more it is not, and only
  the counts, `urgent_recent` and the creation windows help (stated, not hidden). A key is hourly,
  so **a network counts once per hour in which it created rows that are still open** (zara S3: S17's
  raise keeps a row's `created_at` and first key, so rows created over many hours and raised
  together still count once per hour each). **The trade-off, accepted by shesha 2026-12-18 (zara
  S1):** a network's second item sorts behind every newer network's first. Two patients on one
  clinic Wi-Fi hand off at 09:00 and 09:05, then 60 other networks one item each from 09:10: the
  previous order keeps the 09:05 item 2nd; this order places it 62nd (page 2, and past `AHEAD_MAX`
  newer networks out of the marks too). The 09:00 item stays on page 1 with `group_size` 2, so the
  dashboard's "n - 1 more from the same network" and Show all on a group's first item (`?group_of=`)
  are what reach it: a hard requirement of the dashboard, not an option
  (`tests/staff/test_grouping.py` and `tests/canary/test_queue_grouping.py` pin both places).
  **Every row is kept**: grouping reorders, never collapses, hides or merges a row, and no filter
  hides a member (I1). One key for all (an untrusted proxy, PR 9's known limit) or none gives
  exactly the previous order under every filter (I5), resolved rows included (their position counts
  the same older unresolved items, so it never breaks the order's agreement with `created_at`).
  `group_place` is the rule in Python (`GROUP_POSITION_SQL` in SQL, a test evaluates both). Each
  page item carries its `group_position` and `group_size` (its network's unresolved items of its
  rank; None for a resolved item), **never the key**: the key is read inside the statements only and
  never selected out of them. `?group_of=<id>` (`group_page`) narrows a page to that item's group:
  its network's unresolved items of its rank (only itself for an item without a key or a resolved
  one), under the same filters, cursor, counts and marks; another business's id, an unknown one and
  an expired one are the one 404 (`GROUP_ANCHOR`, its own business clause). **A resolve can move a
  group-mate earlier** (its position falls by one), so one walk may miss it as a raise can (below,
  zara N1: a resolve of an older group-mate between two pages, the commonest action in a flood); a
  fresh walk from page 1 shows it, and it stays counted and marked meanwhile. So the dashboard
  restarts "Load more" from page 1 after a resolve or a count drop, and dedupes by id when it
  appends. Claim and resolve stay per item (no group action, Q-N5-4 (a)).
- **The burst numbers** (`URGENT_BURST`, Q-N5-5 (a)): every page also carries `urgent_groups`, how
  many networks the unresolved urgent items come from (distinct keys, a NULL key counted per item),
  and `urgent_recent`, how many of them became urgent (created so, or raised: zara S3) in the last
  `URGENT_RECENT_SECONDS` (10 minutes [proposal]), by their own statement with its own business
  clause, in the same snapshot, beside `urgent_open` and `unscreened_open` (never instead, I3).
  Counts only: never a key. The dashboard shows a fixed burst line from `URGENT_RECENT_LINE` (10
  [proposal, unmeasured]).
- **The marks** (M9 PR 6b, closing M8's known limit Z5): every page also carries `ahead`, the (id,
  `count`, rank) of each of the business's unresolved items of rank 0 or 1 (the same rows
  `urgent_open` and `unscreened_open` count), in the queue's order (N5's fair order: a new network's
  first item is marked while fewer than `AHEAD_MAX` groups are ahead), up to `AHEAD_MAX`, in the
  same snapshot as the page and both counts: in the fair order read by `QUEUE` itself, from the rows
  it groups for the page (N5's cost redesign: one window for both), and in arrival order by
  `ARRIVAL_MARKS`, with its own business clause. The counts alone cannot tell "one resolved while
  another arrived" from "nothing happened" (both stay equal), and the page shows only the items that
  reach it: with page 1 all urgent, an unscreened item beyond it could be resolved while another
  arrived and nobody was told. The dashboard keys the marks as it keys page 1's items, (id,
  `count`), so such an arrival (or a merge or a raise into rank 0 or 1) is a mark it has not seen.
  Ids and numbers only, of items no filter hides; never text. Past `AHEAD_MAX` marks (more than 100
  unresolved urgent and unscreened items) the rest are still counted, as before PR 6b.
- **The cost** (N5's cost redesign, shesha 2026-12-19): the fair order needs every unresolved row of
  the business (a position counts older rows), so its read grows with them; the order before N5 read
  a page by index. So the fair read is bounded and has a fallback, and within the reserve below the
  grouping is never the reason a page fails: `QUEUE` is one statement (the rows grouped once, by a
  window, for the page, its marks and its groups' sizes; narrow rows, item columns read by id for
  the page's and the marks' rows only), run in a savepoint of the page's transaction under a
  `statement_timeout` of `FAIR_BUDGET_SHARE` of the route's bound, but never past the route's
  deadline less `FAIR_RESERVE_SECONDS` (the arrival page and the counts' time) and never looser than
  the timeout already in force (`fair_budget`, `BUDGET`, `queue.py`); a budget under the reserve
  reads nothing fair (zara's re-review S2, N2). If Postgres cancels it there (57014), the savepoint
  is rolled back and the same page and marks are read in **arrival order** (`ARRIVAL_QUEUE`,
  `ARRIVAL_MARKS`: rank, then age, then id, the order before N5, by migration 0019's
  `handoffs_queue_arrival`), in the same transaction and snapshot, with the same filters and group
  filter, and the page says so (`QueuePage.order`, the response's `order`: `arrival`); its items
  carry no position or size (they would not be the page's order). The counts are read after either,
  as always. Any other error is the route's typed 503, as before. JIT is off for the page's
  transaction (`NO_JIT`): a fair read's estimated cost passes Postgres's JIT thresholds, and
  compiling it cost more than running it (measured, runbook §7.5). **So I2 holds on a fair page**
  (`order: fair`); a page past the budget is in arrival order, where a real item sits behind every
  older unresolved urgent item (as before N5), and says so. How many rows the fair read holds within
  its budget is measured, not promised (runbook §7.5, Known limits). A cursor carries its page's
  order: position 0 is an arrival page's. **An arrival walk stays arrival** (zara's re-review S1,
  shesha 2026-12-20): an arrival cursor is read in arrival order without trying the fair read, so a
  walk changes order at most once, from fair to arrival. A fair page's cursor read in arrival order
  starts again at its rank: items may repeat, none is skipped (`tests/canary/test_queue_grouping.py`
  walks both ways and with budgets that alternate). Past the reserve (the arrival page and the
  counts themselves slower than it, at about a million open rows by zara's arithmetic, not measured)
  the route's bound is still a 503.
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

import asyncio
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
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
POSITION_DIGITS: Final = 10
"""A `group_position` in a cursor: 1 to 9,999,999,999, far above any business's unresolved rows;
0 for a page served in arrival order (`QueueOrder.ARRIVAL`, which has no positions)."""
CURSOR_VERSION: Final = "v3"
CURSOR_PATTERN: Final = (
    rf"^{CURSOR_VERSION}\.[0-{RANK_MAX}]\.(?:0|[1-9][0-9]{{0,{POSITION_DIGITS - 1}}})"
    r"\.[0-9]{1,17}\.[0-9a-f]{32}$"
)
"""`v3.<rank>.<group_position>.<microseconds since the epoch>.<id as 32 hex digits>`: opaque to the
client. `v3` (ledger N5): each rank is ordered by `group_position` first (module docstring); an
arrival page's cursor carries position 0 and continues in arrival order; a fair page's cursor
read in arrival order starts its rank again, without skipping an item (module docstring, "The
cost")."""
FIRST_CURSOR_PATTERN: Final = r"^[1-3]\.[0-9]{1,17}\.[0-9a-f]{32}$"
"""PR 3's first cursor (`<priority rank 1-3>.<microseconds>.<id>`), whose rank had no unscreened
band (retired 2026-11-30)."""
V2_CURSOR_PATTERN: Final = r"^v2\.[0-3]\.[0-9]{1,17}\.[0-9a-f]{32}$"
"""The `v2` cursor (`v2.<rank>.<microseconds>.<id>`), whose order had no network position (retired
by ledger N5)."""
RETIRED_CURSOR_PATTERNS: Final = (FIRST_CURSOR_PATTERN, V2_CURSOR_PATTERN)
RETIRED_CURSOR_PATTERN: Final = "|".join(f"(?:{pattern})" for pattern in RETIRED_CURSOR_PATTERNS)
"""Every retired form. Continuing from one under today's order would skip items nobody was shown
(unscreened ones for the first, a network's first items for `v2`), so the route still takes its
form and `QueueCursor.parse` refuses it: the one 422 `invalid_cursor`, on which the dashboard
reloads from the first page."""
QUERY_CURSOR_PATTERN: Final = f"(?:{CURSOR_PATTERN})|{RETIRED_CURSOR_PATTERN}"
"""What the route's `cursor` query parameter takes: today's cursor, or a retired one (refused with
the typed 422 after it)."""
CURSOR_MAX: Final = len(CURSOR_VERSION) + 1 + 1 + 1 + POSITION_DIGITS + 1 + 17 + 1 + 32
URGENT_RECENT_SECONDS: Final = 600
"""`urgent_recent`'s window (Q-N5-5 (a)) [proposal: 10 minutes, not a measurement], over when an
item became urgent (`coalesce(raised_at, created_at)`, zara S3)."""
URGENT_RECENT_LINE: Final = 10
"""From how many `urgent_recent` items the dashboard shows its fixed burst line (Q-N5-5 (a))
[proposal: 10 items, unmeasured]; the dashboard's own constant mirrors it."""
FAIR_BUDGET_SHARE: Final = 0.5
"""The fair-order reads' share of the route's bound (`handoff_store_timeout_seconds`) [proposal,
shesha's N5 cost redesign, 2026-12-19]: past it the page is served in arrival order (module
docstring, "The cost"), so the rest of the bound is left for that page and the counts."""
FAIR_BUDGET_DEFAULT_SECONDS: Final = 1.0
"""`FAIR_BUDGET_SHARE` of the setting's default bound (2 s; a test pins the product), for a caller
without the app's settings (the tests and the measurement scripts)."""
FAIR_RESERVE_SECONDS: Final = 0.5
"""What a page needs after a fair read that does not finish (module docstring, "The cost"): the
arrival page, its marks and the three counts [proposal, from measurements: those reads took at
most 329 ms together at 259,200 open rows, N5's cost redesign, so 0.5 s leaves half again]. A
fair read gets at most the route's remaining time less this, and none at all when that, or its
share of the bound, is under it (zara's re-review S2, shesha 2026-12-20). So the default bound
(2 s) leaves the fair read its 1 s; a bound of 1 s or less never reads the fair order."""
QUERY_CANCELED: Final = "57014"
"""Postgres's `query_canceled`: here, a fair read that ran past its `statement_timeout`."""


class QueueOrder(StrEnum):
    """How a page is ordered (module docstring, "The cost"): `fair` by network within each rank,
    or `arrival`, today's order before N5, when the fair reads ran past their budget."""

    FAIR = "fair"
    ARRIVAL = "arrival"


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
    """Where a queue page ended: the last item's rank, `group_position` (0 on an arrival page),
    creation time and id (module docstring)."""

    rank: int
    position: int
    created_at: datetime
    id: UUID

    def encode(self) -> str:
        micros = (self.created_at - EPOCH) // timedelta(microseconds=1)
        return f"{CURSOR_VERSION}.{self.rank}.{self.position}.{micros}.{self.id.hex}"

    @classmethod
    def parse(cls, value: str) -> "QueueCursor":
        """`value` as `encode` wrote it; `ValueError` for anything else (the route's 422), a
        retired cursor (`RETIRED_CURSOR_PATTERNS`) included."""
        parts = value.split(".")
        if len(parts) != 5 or parts[0] != CURSOR_VERSION:
            raise ValueError("not a queue cursor")
        _, rank, position, micros, hex_id = parts
        if not all(_ascii_digits(part) for part in (rank, position, micros)):
            raise ValueError("not a queue cursor")
        if not URGENT_RANK <= int(rank) <= RANK_MAX:
            raise ValueError("not a queue cursor")
        if (position.startswith("0") and position != "0") or len(position) > POSITION_DIGITS:
            raise ValueError("not a queue cursor")  # as `encode` writes it: no leading zero
        try:
            created_at = EPOCH + timedelta(microseconds=int(micros))
        except OverflowError:
            raise ValueError("not a queue cursor") from None
        return cls(int(rank), int(position), created_at, UUID(hex=hex_id))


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


@dataclass(frozen=True)
class PageRow:
    """One queue page's item with its place in its network's group (module docstring): never the
    key. `position` is the order's `group_position` (for a resolved item, 1 + its group's older
    unresolved items of its rank: the order only); `group_size` the group's unresolved items of
    the item's rank (1 without a key), None for a resolved item. Both None on a page served in
    arrival order (`QueueOrder.ARRIVAL`: no group was read)."""

    item: QueueRow
    position: int | None
    group_size: int | None

    def __post_init__(self) -> None:
        if self.position is None:
            if self.group_size is not None:
                raise ValueError("an arrival page's row has no group")
            return
        resolved = self.item.status is HandoffStatus.RESOLVED
        if self.position < 1 or (self.group_size is None) != resolved:
            raise ValueError("a page row's group does not fit its status")
        if self.group_size is not None and self.position > self.group_size:
            raise ValueError("an unresolved item's position is within its group")

    @property
    def cursor(self) -> QueueCursor:
        position = 0 if self.position is None else self.position
        return QueueCursor(self.item.rank, position, self.item.created_at, self.item.id)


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
    rows: tuple[PageRow, ...]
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
    urgent_groups: int
    """How many networks `urgent_open`'s items come from (a NULL key counted per item, N5)."""
    urgent_recent: int
    """How many of `urgent_open`'s items became urgent (created so, or raised) in the last
    `URGENT_RECENT_SECONDS` (N5; zara S3)."""
    order: QueueOrder
    """How `rows` and `ahead` are ordered (module docstring, "The cost"); no default, so every
    page says which (zara's re-review N1)."""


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


# ── The fair order in Python (ledger N5): the rule `GROUP_POSITION_SQL` must equal ─────────


@dataclass(frozen=True)
class Placed:
    """What the queue's order reads of one of a business's unexpired hand-offs: its rank, age,
    id, whether it is resolved, and its network key (`client_group`, None for none). The key is
    held here for the reference rule and its tests only: no route builds one."""

    id: UUID
    rank: int
    created_at: datetime
    resolved: bool
    client_group: str | None


def group_place(row: Placed, rows: Iterable[Placed]) -> tuple[int, int | None]:
    """`row`'s (`group_position`, `group_size`) among `rows`, one business's unexpired hand-offs
    (module docstring): its position is 1 + its network's unresolved items of its rank older than
    it (by `created_at`, then `id`), 1 without a key; its size those items with itself, 1 without a
    key, None when it is resolved. `GROUP_POSITION_SQL` and `GROUP_SIZE_SQL` are the same rule."""
    size = None if row.resolved else 1
    if row.client_group is None:
        return 1, size
    mates = [
        other
        for other in rows
        if not other.resolved and other.client_group == row.client_group and other.rank == row.rank
    ]
    older = sum(1 for other in mates if (other.created_at, other.id) < (row.created_at, row.id))
    return 1 + older, (None if row.resolved else len(mates))


def queue_order(rows: Sequence[Placed]) -> list[Placed]:
    """`rows` in the queue's order (module docstring): rank, `group_position`, `created_at`, id."""

    def key(row: Placed) -> tuple[int, int, datetime, UUID]:
        return row.rank, group_place(row, rows)[0], row.created_at, row.id

    return sorted(rows, key=key)


def group_count(rows: Iterable[Placed]) -> int:
    """How many groups `rows` come from: distinct keys, an item without one counted on its own
    (`URGENT_BURST`'s `urgent_groups` over the unresolved urgent items)."""
    listed = list(rows)
    return len({row.client_group for row in listed if row.client_group is not None}) + sum(
        1 for row in listed if row.client_group is None
    )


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
ITEM_NAMES: Final = ", ".join(column.rpartition(" AS ")[2] for column in ITEM_COLUMNS.split(", "))
"""`ITEM_COLUMNS`' output names: what a page's outer select reads from its grouped rows."""
_MINE: Final = "business_id = :business_id AND id = :handoff_id AND expires_at > now()"

UNRESOLVED_SQL: Final = f"status <> '{HandoffStatus.RESOLVED.value}'"
_GROUP: Final = "PARTITION BY client_group, queue_rank"
GROUP_POSITION_SQL: Final = (
    f"(CASE WHEN client_group IS NULL THEN 1 ELSE 1 + count(*) FILTER (WHERE {UNRESOLVED_SQL})"
    f" OVER ({_GROUP} ORDER BY created_at, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"
    " END)"
)
"""`group_place`'s position in SQL (module docstring), over rows that carry `queue_rank`: 1 + the
unresolved rows of the same key and rank strictly before this one by (`created_at`, `id`); 1
without a key (NULL keys share a partition, which the CASE ignores). Computed once per
statement, for the page, its marks and its sizes (module docstring, "The cost")."""
GROUP_SIZE_SQL: Final = (
    "SELECT client_group, queue_rank, count(*) AS group_size FROM grouped"  # noqa: S608
    f" WHERE {UNRESOLVED_SQL} AND (client_group, queue_rank) IN (SELECT client_group, queue_rank"
    f" FROM page WHERE client_group IS NOT NULL AND {UNRESOLVED_SQL})"
    " GROUP BY client_group, queue_rank"
)
"""`group_place`'s size in SQL, for the groups a page shows only: the unresolved rows of the same
key and rank among the statement's own grouped rows (all the business's unresolved ones), in one
pass over them: `MATERIALIZED` in `QUEUE`, so Postgres cannot inline it into the page's join and
run that pass once per page row (measured: 51 passes, 3.5 s at 172,800 rows under one key, for
`?group_of=`). A row without a key is 1 and a resolved row NULL (`_PAGE_SELECT`)."""
ORDER_SQL: Final = "queue_rank, group_position, created_at, id"
"""The queue's order over grouped rows (module docstring): one ascending total order."""
_NARROW: Final = "business_id, id, client_group, created_at, status, priority, reason"
"""What the order reads of a row: no text, no item column it does not need (module docstring,
"The cost"); the page's item columns are read by id for its own rows only, and the marks'
columns for the marked rows only."""
MARK_NAMES: Final = frozenset({"id", "priority", "reason", "handoff_count", "created_at"})
"""What a mark reads of its row (`ahead_mark`, and `created_at` for the marks' order); every
other item column of a mark row is NULL (`_PAGE_SELECT`): never text, never more than a mark
shows (M9 PR 6b)."""
_RANKED: Final = (
    f"WITH ranked AS NOT MATERIALIZED (SELECT viewed.*, {RANK_SQL} AS queue_rank"  # noqa: S608
    f" FROM (SELECT {_NARROW}, expires_at FROM handoffs WHERE {UNRESOLVED_SQL}"
    f" UNION ALL SELECT {_NARROW}, expires_at FROM handoffs"
    f" WHERE status = '{HandoffStatus.RESOLVED.value}'"
    f" AND '{HandoffStatus.RESOLVED.value}' = ANY(CAST(:statuses AS text[]))) viewed"
    " WHERE business_id = :business_id AND expires_at > now()),"
)
"""The business's unresolved rows (positions need them all) and, when the status filter asks for
them, its resolved ones, each with its rank: two branches, so a view without resolved items
never reads a resolved row (the second branch's test of the filter is checked once, before any
row); one business clause, which Postgres pushes into both. Not materialized, so
`IN_GROUP_SQL`'s lookup of one id reads its row by key, not every row."""
IN_GROUP_SQL: Final = (
    "(CAST(:group_of AS uuid) IS NULL OR g.id = CAST(:group_of AS uuid)"  # noqa: S608 (constants)
    f" OR (g.{UNRESOLVED_SQL} AND (g.client_group, g.queue_rank) ="
    " (SELECT a.client_group, a.queue_rank FROM ranked a"
    f" WHERE a.id = CAST(:group_of AS uuid) AND a.{UNRESOLVED_SQL})))"
)
"""`?group_of=<id>` (module docstring): the anchor itself, and, when it is unresolved and has a
key, its network's unresolved items of its rank. Read from the statement's own rows (one
business clause, `ranked`'s); an anchor `ranked` does not hold is a resolved one the status filter
would hide anyway, so the page is then empty either way. The anchor's (key, rank) is one
**uncorrelated** scalar subquery, evaluated once per statement (zara S2: a correlated `EXISTS`
under `OR` rescanned the grouped rows for every row, about N x N during a flood, exactly when
§7.5 sends staff to Show all). No anchor row, a resolved one, or a NULL key gives NULL there
(a row comparison with a NULL is never true), so only the anchor itself matches. On a connection
where `ranked` lost its business clause, an id two businesses hold makes the subquery return two
rows and the statement raises (the canary's red proof)."""
_FILTERS: Final = (
    f" (status = ANY(CAST(:statuses AS text[])) OR {URGENT_OPEN_SQL} OR {UNSCREENED_OPEN_SQL})"
    f" AND (CAST(:system AS boolean) IS NULL OR priority = '{Priority.URGENT.value}'"
    f" OR {UNSCREENED_SQL} OR {IS_SYSTEM_SQL} = CAST(:system AS boolean))"
    f" AND {IN_GROUP_SQL}"
)
"""Both filters with their urgent and unscreened bypasses (the status one for items not
resolved), and the group filter: one text for both orders."""
_MARKED: Final = f"({URGENT_OPEN_SQL} OR {UNSCREENED_OPEN_SQL})"
"""The marked rows: exactly the rows `URGENT_OPEN` and `UNSCREENED_OPEN` count (one text for both
orders' marks)."""
_ITEMS: Final = ", ".join(f"h.{column}" for column in ITEM_COLUMNS.split(", "))
_MARK_ITEMS: Final = ", ".join(
    f"h.{column}" if column.rpartition(" AS ")[2] in MARK_NAMES else "NULL"
    for column in ITEM_COLUMNS.split(", ")
)
_PAGE_SELECT: Final = (
    f" grouped AS MATERIALIZED (SELECT ranked.*, {GROUP_POSITION_SQL} AS group_position"  # noqa: S608
    " FROM ranked),"
    " page AS MATERIALIZED (SELECT business_id, id, client_group, queue_rank, created_at,"
    f" status, group_position FROM grouped g WHERE{_FILTERS}"
    " AND (CAST(:after_rank AS integer) IS NULL"
    f" OR ({ORDER_SQL}) > (CAST(:after_rank AS integer), CAST(:after_position AS bigint),"
    " CAST(:after_created_at AS timestamptz), CAST(:after_id AS uuid)))"
    f" ORDER BY {ORDER_SQL} LIMIT :limit),"
    " marked AS MATERIALIZED (SELECT business_id, id, queue_rank, group_position, created_at"
    f" FROM grouped WHERE {_MARKED} ORDER BY {ORDER_SQL} LIMIT :ahead),"
    f" sizes AS MATERIALIZED ({GROUP_SIZE_SQL})"
    f" SELECT 0 AS part, p.queue_rank, {_ITEMS}, p.group_position,"
    f" CASE WHEN p.{UNRESOLVED_SQL} THEN coalesce(s.group_size, 1) END AS group_size"
    " FROM page p JOIN handoffs h ON h.business_id = p.business_id AND h.id = p.id"
    " LEFT JOIN sizes s ON s.client_group = p.client_group AND s.queue_rank = p.queue_rank"
    f" UNION ALL SELECT 1, m.queue_rank, {_MARK_ITEMS}, m.group_position, NULL"
    " FROM marked m JOIN handoffs h ON h.business_id = m.business_id AND h.id = m.id"
    " ORDER BY part, queue_rank, group_position, created_at, id"
)
QUEUE: Final = text(_RANKED + _PAGE_SELECT)
"""One queue page and its marks in the fair order (module docstring, "The cost"): every
unresolved row of the business, and the resolved ones the status filter asks for, grouped once,
before any filter (narrow rows); from those grouped rows the page (the bypasses in both filters,
the group filter, the keyset and the order), the marks (exactly the rows the two counts count, in
the same order; their positions are the page's, since a rank's group holds only that rank's
unresolved rows, all of them here) and the page's groups' sizes; then the page's own rows' item
columns and the marked rows' mark columns by id. `part` 0 is a page row, 1 a mark. An arrival
page's cursor (position 0) is never read here (`_page`); if it were, positions start at 1, so it
would continue from the start of its rank: items may repeat, none is skipped."""
ARRIVAL_QUEUE: Final = text(
    f"WITH ranked AS NOT MATERIALIZED (SELECT {ITEM_COLUMNS}, client_group,"  # noqa: S608
    f" {RANK_SQL} AS queue_rank FROM handoffs"
    " WHERE business_id = :business_id AND expires_at > now())"
    f" SELECT {ITEM_NAMES} FROM ranked g WHERE{_FILTERS}"
    " AND (CAST(:after_rank AS integer) IS NULL OR (queue_rank, created_at, id) >"
    " (CAST(:after_rank AS integer), CASE WHEN CAST(:after_position AS bigint) = 0"
    " THEN CAST(:after_created_at AS timestamptz) ELSE '-infinity' END, CAST(:after_id AS uuid)))"
    " ORDER BY queue_rank, created_at, id LIMIT :limit"
)
"""The same page in arrival order (module docstring, "The cost"): today's order before N5, read
in `handoffs_queue_arrival`'s order, with the same filters and group filter; no position or size.
A fair page's cursor (position 1 or more) continues from the start of its rank (a fair walk has
not yet shown that rank's later positions): items may repeat, none is skipped."""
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
ARRIVAL_MARKS: Final = text(
    "SELECT id, count AS handoff_count, priority, reason FROM handoffs"  # noqa: S608 (constants)
    f" WHERE business_id = :business_id AND expires_at > now() AND {_MARKED}"
    f" ORDER BY {RANK_SQL}, created_at, id LIMIT :limit"
)
"""The marks of an arrival page (module docstring, "The cost"): the same rows, in arrival order."""
URGENT_BURST: Final = text(
    "SELECT count(DISTINCT client_group)"  # noqa: S608 (constants only)
    " + count(*) FILTER (WHERE client_group IS NULL) AS urgent_groups,"
    " count(*) FILTER (WHERE coalesce(raised_at, created_at) > now()"
    f" - make_interval(secs => {URGENT_RECENT_SECONDS})) AS urgent_recent"
    " FROM handoffs"
    f" WHERE business_id = :business_id AND expires_at > now() AND {URGENT_OPEN_SQL}"
)
"""`urgent_groups` and `urgent_recent` beside every page (module docstring): over exactly the rows
`URGENT_OPEN` counts, by its own statement with its own business clause; counts only.
`urgent_recent` counts by when an item became urgent (`raised_at`, which S17 sets on every
raise, else `created_at`; zara S3), so a flood of raises on old rows shows too."""
GROUP_ANCHOR: Final = text(f"SELECT id FROM handoffs WHERE {_MINE}")  # noqa: S608 (constants)
"""`?group_of=<id>`'s item: the business's, not expired, or the one 404 (module docstring)."""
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


def page_row(row: Any) -> PageRow:
    """One `QUEUE` row: the item, and its place in its group (never the key)."""
    return PageRow(queue_row(row), row.group_position, row.group_size)


def arrival_row(row: Any) -> PageRow:
    """One `ARRIVAL_QUEUE` row: the item, without a group (none was read)."""
    return PageRow(queue_row(row), None, None)


async def queue_page(
    connection: AsyncConnection,
    business_id: str,
    *,
    status: HandoffStatus | None = None,
    system: bool | None = None,
    after: QueueCursor | None = None,
    limit: int = PAGE_DEFAULT,
    budget: float = FAIR_BUDGET_DEFAULT_SECONDS,
    deadline: float | None = None,
) -> QueuePage:
    """One page of `business_id`'s queue (module docstring), where the next one starts, both
    counts, the marks and the burst numbers. One snapshot (the caller's
    `business_transaction(..., snapshot=True)`) makes the reads agree: the marks are then exactly
    the rows the counts count (up to `AHEAD_MAX`). `budget`: the fair-order reads' seconds, past
    which the page and its marks are read in arrival order; `deadline`: the caller's, in the
    running loop's time, which the fair read leaves `FAIR_RESERVE_SECONDS` before (module
    docstring, "The cost")."""
    if not 1 <= limit <= PAGE_MAX:
        raise ValueError(f"a queue page holds 1 to {PAGE_MAX} items")
    budget = fair_budget(budget, deadline, loop_time())
    return await _page(connection, business_id, status, system, after, limit, None, budget)


async def group_page(
    connection: AsyncConnection,
    business_id: str,
    group_of: UUID,
    *,
    status: HandoffStatus | None = None,
    system: bool | None = None,
    after: QueueCursor | None = None,
    limit: int = PAGE_DEFAULT,
    budget: float = FAIR_BUDGET_DEFAULT_SECONDS,
    deadline: float | None = None,
) -> QueuePage | Refusal:
    """`queue_page` narrowed to `group_of`'s group (module docstring), or `Refusal.NOT_FOUND` for
    an id that is not one of the business's unexpired hand-offs (read first, in the same
    snapshot, by its own business clause)."""
    if not 1 <= limit <= PAGE_MAX:
        raise ValueError(f"a queue page holds 1 to {PAGE_MAX} items")
    anchor = (
        await connection.execute(GROUP_ANCHOR, {"business_id": business_id, "handoff_id": group_of})
    ).one_or_none()
    if anchor is None:
        return Refusal.NOT_FOUND
    budget = fair_budget(budget, deadline, loop_time())
    return await _page(connection, business_id, status, system, after, limit, group_of, budget)


def loop_time() -> float:
    """The running loop's clock, the one `asyncio.timeout` keeps its deadline in (a test replaces
    it)."""
    return asyncio.get_running_loop().time()


def fair_budget(budget: float, deadline: float | None, now: float) -> float:
    """The fair read's seconds (module docstring, "The cost"; zara's re-review S2): `budget`, but
    never past `deadline` less `FAIR_RESERVE_SECONDS`, and 0 (no fair read) when a deadline
    leaves it under the reserve. Without a deadline (scripts, tests) `budget` as given."""
    if deadline is None:
        return budget
    budget = min(budget, deadline - now - FAIR_RESERVE_SECONDS)
    return budget if budget >= FAIR_RESERVE_SECONDS else 0.0


NO_JIT: Final = text("SELECT set_config('jit', 'off', true)")
"""`SET LOCAL jit = off` for the page's transaction (module docstring, "The cost"): a fair read's
estimated cost grows with the business's rows past Postgres's JIT threshold (`jit_above_cost`),
and compiling it took 0.8 to 1.9 s of a 2 s bound at 259,200 rows (measured, N5's cost
redesign); a queue read never runs long enough to win that back. Reads no row."""
BUDGET: Final = text(
    "SELECT set_config('statement_timeout', CAST(CASE WHEN CAST(setting AS bigint) = 0"
    " THEN CAST(:budget_ms AS bigint) ELSE least(CAST(setting AS bigint),"
    " CAST(:budget_ms AS bigint)) END AS text), true)"
    " FROM pg_settings WHERE name = 'statement_timeout'"
)
"""`SET LOCAL statement_timeout` as a function (`SET` takes no bind parameter), inside the fair
read's savepoint only: rolling the savepoint back ends it (module docstring, "The cost"). Never
looser than the timeout already in force (the role's, the session's or the transaction's, in
milliseconds in `pg_settings`; 0 is none): the smaller of the two (zara's re-review N2)."""


async def _fair_read(
    connection: AsyncConnection, params: Mapping[str, Any], budget: float
) -> Sequence[Any] | None:
    """The page and its marks in the fair order (`QUEUE`, one statement), within `budget`
    seconds, or None past it (module docstring, "The cost"): under a `statement_timeout` of the
    budget, in a savepoint of the caller's transaction, so its snapshot (and the counts after)
    stays the page's. A statement Postgres cancels at its timeout rolls the savepoint back; any
    other error is the caller's (the route's typed 503). A budget under 1 ms reads nothing."""
    milliseconds = math.floor(budget * 1000)
    if milliseconds < 1:
        return None
    savepoint = await connection.begin_nested()
    found: Sequence[Any] | None = None
    try:
        await connection.execute(BUDGET, {"budget_ms": milliseconds})
        found = (await connection.execute(QUEUE, params)).all()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) != QUERY_CANCELED:
            raise
    await savepoint.rollback()  # it held only the budget: the rows are already in `found`
    return found


async def _page(
    connection: AsyncConnection,
    business_id: str,
    status: HandoffStatus | None,
    system: bool | None,
    after: QueueCursor | None,
    limit: int,
    group_of: UUID | None,
    budget: float,
) -> QueuePage:
    statuses = WORKING_STATUSES if status is None else (status,)
    params = {
        "business_id": business_id,
        "statuses": [value.value for value in statuses],
        "system": system,
        "group_of": group_of,
        "after_rank": None if after is None else after.rank,
        "after_position": None if after is None else after.position,
        "after_created_at": None if after is None else after.created_at,
        "after_id": None if after is None else after.id,
        "limit": limit + 1,
    }
    await connection.execute(NO_JIT)
    # An arrival cursor stays arrival (zara's re-review S1): a walk changes order at most once,
    # from fair to arrival, so pages that alternate cannot restart its rank on every page.
    arrival = after is not None and after.position == 0
    fair = None if arrival else await _fair_read(connection, params | {"ahead": AHEAD_MAX}, budget)
    if fair is None:
        order = QueueOrder.ARRIVAL
        rows = (await connection.execute(ARRIVAL_QUEUE, params)).all()
        marks = {"business_id": business_id, "limit": AHEAD_MAX}
        marked = (await connection.execute(ARRIVAL_MARKS, marks)).all()
        found = tuple(arrival_row(row) for row in rows[:limit])
    else:
        order = QueueOrder.FAIR
        rows, marked = fair_parts(fair)
        found = tuple(page_row(row) for row in rows[:limit])
    # In the same snapshot as the page and the marks: the counts count exactly the marked rows.
    urgent = (await connection.execute(URGENT_OPEN, {"business_id": business_id})).one()
    unscreened = (await connection.execute(UNSCREENED_OPEN, {"business_id": business_id})).one()
    burst = (await connection.execute(URGENT_BURST, {"business_id": business_id})).one()
    more = len(rows) > limit
    return QueuePage(
        found,
        found[-1].cursor if more and found else None,
        urgent.urgent_open,
        unscreened.unscreened_open,
        tuple(ahead_mark(row) for row in marked),
        burst.urgent_groups,
        burst.urgent_recent,
        order,
    )


def fair_parts(found: Sequence[Any]) -> tuple[list[Any], list[Any]]:
    """`QUEUE`'s rows split into the page's (`part` 0) and the marks' (`part` 1), each in its
    order; any other part, or a page row after a mark, is no page (a changed statement)."""
    rows = [row for row in found if row.part == 0]
    marked = [row for row in found if row.part == 1]
    if len(rows) + len(marked) != len(found) or [row.part for row in found] != sorted(
        row.part for row in found
    ):
        raise ValueError("a fair read's rows are its page's, then its marks'")
    return rows, marked


def ahead_mark(row: Any) -> AheadMark:
    """One mark row (`QUEUE`'s `part` 1, or `ARRIVAL_MARKS`'); its rank by `queue_rank` (the one
    rule), never 2 or 3 (their WHERE)."""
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
