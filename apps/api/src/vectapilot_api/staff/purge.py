"""The purge of expired hand-offs' text, one business at a time, as the owner (M8 PR 3, part 3b;
S11, D6 (a), P5).

Hand-offs are hidden from the app role when they expire (migration 0009's restrictive
`hidden_at_expiry` policy), but they stay in the table. This purge, run by hand through
`python -m vectapilot_api.staff purge-handoffs --business <id>` (`cli.py`, local, test and ci
only, as M6's extraction purge), **NULLs the text columns** of the business's expired rows, the
masked message (`message_masked`), the guidance shown (`guidance_shown`) and the staff reply
(`reply`), and **keeps every other column**: reason, priority, origin, intent, count, status, the
escalation label, who claimed and resolved it and when, channel and UI language. So labels outlive
retention for M11 (S11), and customer text does not.

**The reply's time goes with the reply** [proposal]: migration 0009's CHECK `(reply IS NULL) =
(replied_at IS NULL)` allows no reply time without its text, so `replied_at` is NULLed with
`reply`. Keeping it would need a new migration that changes that CHECK; nothing in §6 or M11's
plan reads it.

**One statement, scoped by its own clause** (as `extraction.purge`): `UPDATE handoffs ... WHERE
business_id = :business_id AND expires_at < now()`. It runs as the owner, which skips row-level
security (a superuser locally and in CI, ADR 0009 "Limit"), so the statement's own business clause
keeps every other business out; the tests prove it on the owner's connection, and that the same
check turns red without the clause. It also runs inside `business_transaction` for that business,
and `purge_expired_handoffs` refuses a connection set to any other business, or none. Only rows
that still hold text are touched, so a second purge changes nothing. `now()` is the transaction's
start: a row that expires during the purge waits for the next one. An unexpired hand-off is never
touched, whatever its status.

**The network key goes with the text** (ledger N5, Q-N5-3 (a), migration 0019): a hand-off's
`client_group` (the queue's flood grouping, `guards.clients`) is NULLed by the same statement, and
a row "still holds" something to purge while it holds text **or** a key (`HOLDS`), so a row whose
text an earlier purge blanked but whose key it left (the previous release's purge during a
rollback, 0019's R4 note) is reached once more and then never again.

**On a deployed environment** (M10 release blocker E3b) this owner command stays refused (local,
test and ci only, `cli.STAFF_DATA_ENVIRONMENTS`); the scheduled purge (`retention.purge`) sends
`PURGE_ROLE_HANDOFFS` as `vectapilot_purge` instead. That role may UPDATE only `BLANKED_COLUMNS`
and read only the keys and `expires_at` (migrations 0018 and 0019), so its statement cannot carry
the "still holds" filter above: the role's restrictive policy carries it (`USING` expired and
holding text or a key, `WITH CHECK` every blanked text column NULL; the key is left free there
for the previous release's purge, 0019's R4 note), so both statements change the same rows and
report the same count.
"""

from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

PURGE_REFUSED: Final = "the purge runs inside business_transaction for the named business"
_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
TEXT_COLUMNS: Final = ("message_masked", "guidance_shown", "reply")
"""S11's text columns (migration 0009)."""
KEY_COLUMN: Final = "client_group"
"""The queue's network key (migration 0019): blanked with the text (module docstring)."""
HELD_COLUMNS: Final = (*TEXT_COLUMNS, KEY_COLUMN)
"""A row still holds something to purge while one of these is not NULL."""
HOLDS: Final = "(" + " OR ".join(f"{column} IS NOT NULL" for column in HELD_COLUMNS) + ")"
"""The owner's filter (migration 0019's `HOLDS`, which the purge role's policy carries)."""
BLANKED_COLUMNS: Final = (*TEXT_COLUMNS, "replied_at", KEY_COLUMN)
"""What a purge NULLs: the text, the reply's time and the key (module docstring); migrations 0018
and 0019 grant the purge role UPDATE on exactly these."""
_BLANK: Final = "UPDATE handoffs SET " + ", ".join(  # noqa: S608 (constants only)
    f"{column} = NULL" for column in BLANKED_COLUMNS
)
_EXPIRED: Final = " WHERE business_id = :business_id AND expires_at < now()"
PURGE_HANDOFFS: Final = text(f"{_BLANK}{_EXPIRED} AND {HOLDS}")
"""The one statement a purge sends (module docstring)."""
PURGE_ROLE_HANDOFFS: Final = text(f"{_BLANK}{_EXPIRED}")
"""The scheduled purge's statement, as `vectapilot_purge` (module docstring): `PURGE_HANDOFFS`
without the "still holds" filter, which the role's policy applies instead."""


class PurgeRefused(RuntimeError):
    """The purge would run where it must not. Fixed text (`PURGE_REFUSED`), never a value."""


async def purge_expired_handoffs(connection: AsyncConnection, business_id: str) -> int:
    """NULL the text of `business_id`'s expired hand-offs on `connection`, an owner connection
    inside `business_transaction(engine, business_id)` (the caller commits). The number of
    hand-offs changed. Refuses a connection set to another business, or to none, before it sends
    anything else."""
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise PurgeRefused(PURGE_REFUSED)
    result = await connection.execute(PURGE_HANDOFFS, {"business_id": business_id})
    return int(result.rowcount)
