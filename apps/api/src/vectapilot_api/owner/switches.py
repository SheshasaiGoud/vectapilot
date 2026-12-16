"""`paid-calls|tool-writes enable|disable`: set one business's switch (M10 PR 10; ADR 0021 D17
(a); migration 0016, `vectapilot_api.guards.switches`).

The switches are the owner's to write: the app role may only read its own business's row. One
statement, an upsert that changes the row only when the value differs (`SET_SWITCH`), so a second
run changes nothing and says so, and two owners at once cannot collide on the primary key. It runs
inside `db.business_transaction` for that business, so under a non-superuser owner FORCE RLS admits
the one row (WITH CHECK), and the statement names the business itself too (the owner is the
bootstrap superuser locally and in CI, where RLS never applies).

**Refused** (a refused row in `owner_audit`, nothing written): a business that is not registered
(the registry is read in the same transaction; the foreign key would refuse it too), and, as
`owner.business`, a connection set to another business or to none (`SwitchRefused`, before
anything else is sent).

**How fast it acts:** `tool_writes` on the next confirm (read inside its transaction, never
cached); `paid_calls` within the API's `paid_calls_cache_seconds` (each process caches a read for
that long, `guards.paid_calls`).
"""

from enum import StrEnum
from typing import Final

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.switches import SwitchName, SwitchValue
from vectapilot_api.owner.audit import AuditCommand

_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
REGISTERED: Final = text("SELECT business_id FROM businesses WHERE business_id = :business_id")


def _set_switch(name: SwitchName) -> TextClause:
    # `name` is one of `SwitchName`'s two literals (checked by the caller), never input.
    return text(
        f"INSERT INTO business_switches (business_id, {name}) VALUES (:business_id, :value)"  # noqa: S608
        f" ON CONFLICT (business_id) DO UPDATE SET {name} = EXCLUDED.{name}, updated_at = now()"
        f" WHERE business_switches.{name} IS DISTINCT FROM EXCLUDED.{name}"
        " RETURNING business_id"
    )


SET_SWITCH: Final[dict[SwitchName, TextClause]] = {
    "paid_calls": _set_switch("paid_calls"),
    "tool_writes": _set_switch("tool_writes"),
}
"""Insert the row, or change the one switch when it differs (a row returned), or nothing (no row:
it already had that value)."""

COMMANDS: Final[dict[tuple[SwitchName, SwitchValue], AuditCommand]] = {
    ("paid_calls", "enabled"): "paid-calls-enable",
    ("paid_calls", "disabled"): "paid-calls-disable",
    ("tool_writes", "enabled"): "tool-writes-enable",
    ("tool_writes", "disabled"): "tool-writes-disable",
}
"""The audit command of each switch and value (migration 0016's `SWITCH_COMMANDS`)."""


class SwitchSet(StrEnum):
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    """It already had that value: nothing was written."""
    UNREGISTERED = "unregistered"
    """The business is not in the registry: refused, nothing written."""


class SwitchRefused(RuntimeError):
    """The switch would be set outside its business's transaction. Fixed text."""


async def set_switch(
    connection: AsyncConnection, business_id: BusinessId, name: SwitchName, value: SwitchValue
) -> SwitchSet:
    """Set `business_id`'s switch `name` to `value` on `connection`, an owner connection inside
    `business_transaction(engine, business_id)` (the caller commits)."""
    if name not in SET_SWITCH:
        raise ValueError("an unknown switch")
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise SwitchRefused("the switch is set inside its own business's transaction")
    registered = await connection.scalar(REGISTERED, {"business_id": business_id})
    if registered != business_id:
        return SwitchSet.UNREGISTERED
    row = (
        await connection.execute(SET_SWITCH[name], {"business_id": business_id, "value": value})
    ).one_or_none()
    return SwitchSet.CHANGED if row is not None else SwitchSet.UNCHANGED
