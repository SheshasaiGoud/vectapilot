"""The database's M11 hold, one business's row in `business_switches` (ledger N10, decided by shesha
2026-12-22, Q-N10-1 to Q-N10-6 as recommended; migration 0020; ADR 0021 D13 (a) as amended).

**Why it lives in the database.** The retention file's `m11_window_open` is baked into the image
the scheduled purge runs from, so a rollback to an older image can close an open window by
accident (zara B3). The database hold binds every image's purge: migration 0020's BEFORE
statement trigger (`TRIGGER`, function `FUNCTION`) raises `HOLD_SQLSTATE` for `vectapilot_purge`
on any DELETE or UPDATE of a table the role may change while the current business's hold is
open, so an older purge fails loudly for that business and purges nothing there; its two AFTER
statement triggers (zara B1) raise it too when the statement's rows belong to another business
than the one set at its end, or that business is held (a business switched mid-statement).

**State** (Q-N10-1 (a)): two columns on the business's switch row, `m11_hold` (`open` or `closed`,
default `closed`) and `m11_hold_since` (set when opened, NULL when closed; a CHECK ties them). No
row means not held, as the kill switches' "no row means as before". The owner opens and closes it
(`python -m vectapilot_api.owner m11-hold open|close|status`, `owner.m11hold`), never the app role
or the purge role, which may only read it.

**How the new code reads it** (Q-N10-3 (a)): `read_database_hold`, inside the business's own
transaction, before any purge statement. A business is held if its retention file or the database
says so. The read names its columns; on a database before 0020 they do not exist, the read fails,
and the purge fails closed for that business (never purges it).

**Age, never a cap** (Q-N10-5 (a)): a hold stays open until the owner closes it. Its age in whole
days is reported; past `REVIEW_AFTER_DAYS` the report says to review it (runbook §8.3).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

HoldState = Literal["open", "closed"]
"""Migration 0020's `m11_hold` CHECK, in its order."""
OPEN: Final = "open"
CLOSED: Final = "closed"
HOLD_COLUMNS: Final = ("m11_hold", "m11_hold_since")
"""The two columns migration 0020 adds to `business_switches`."""
HOLD_SQLSTATE: Final = "VP011"
"""The triggers' own SQLSTATE (migration 0020): class `VP`, which no PostgreSQL class uses."""
FUNCTION: Final = "m11_hold_refuses_purge"
TRIGGER: Final = "m11_hold_refuses_purge"
"""Migration 0020's BEFORE trigger function and the trigger's name on every table it guards (the
two AFTER triggers and their function are the migration's alone: no code names them)."""
REVIEW_AFTER_DAYS: Final = 30
"""A hold open longer than this is reviewed by hand (Q-N10-5 (a); runbook §8.3) [proposal: 30]."""

READ_HOLD: Final = text(
    "SELECT m11_hold, m11_hold_since, now() AS checked_at FROM business_switches"
    " WHERE business_id = :business_id"
)
"""The business's own row (it names the business itself; RLS shows only that row anyway). The
purge role may read exactly these columns of it and `business_id` (migration 0020's grant)."""

HELD_IN_DATABASE: Final = (
    "an M11 measurement window is open for this business (its database hold, migration 0020; run"
    " `owner m11-hold status`): nothing purged"
)
"""The owner's purges' refusal (fixed text, R7)."""


@dataclass(frozen=True, slots=True)
class DatabaseHold:
    """One business's database hold as read in its transaction."""

    state: HoldState
    since: datetime | None = None
    checked_at: datetime | None = None
    """The transaction's `now()`, so the age comes from one clock, the database's."""

    @property
    def open(self) -> bool:
        return self.state == OPEN

    def days(self) -> int:
        """Whole days the hold has been open (0 when it is closed)."""
        if not self.open or self.since is None or self.checked_at is None:
            return 0
        return max((self.checked_at - self.since).days, 0)


NOT_HELD: Final = DatabaseHold(CLOSED)
"""No row, or a closed one."""


async def read_database_hold(connection: AsyncConnection, business_id: str) -> DatabaseHold:
    """`business_id`'s hold on `connection`, inside that business's transaction (the caller's
    check). No row reads as closed."""
    row = (await connection.execute(READ_HOLD, {"business_id": business_id})).one_or_none()
    if row is None:
        return NOT_HELD
    state: HoldState = OPEN if row.m11_hold == OPEN else CLOSED
    return DatabaseHold(state, since=row.m11_hold_since, checked_at=row.checked_at)


class HeldInDatabase(RuntimeError):
    """The owner's purge refused: the business's database hold is open. Fixed text."""


async def refuse_open_hold(connection: AsyncConnection, business_id: str) -> None:
    """For the owner's purges (`trace purge`, `staff purge-handoffs`; local, test and ci): raise
    `HeldInDatabase` before any statement when `business_id`'s database hold is open. The owner is
    not bound by the triggers (it owns the tables), so its purges ask first."""
    if (await read_database_hold(connection, business_id)).open:
        raise HeldInDatabase(HELD_IN_DATABASE)


def day_count(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"
