"""`m11-hold open|close|status`: one business's database M11 hold (ledger N10, decided by shesha
2026-12-22, Q-N10-4 (a); migration 0020, `retention.hold`).

The hold lives on the business's `business_switches` row, the owner's alone to write (0016). As
`owner.switches`: one statement, inside `db.business_transaction` for that business (so under a
non-superuser owner FORCE RLS admits the one row), naming the business itself too, after the
connection's business (`SwitchRefused`) and the registry (`SwitchSet.UNREGISTERED`) are checked.

- **open** (`OPEN_HOLD`): an upsert that changes the row only when the hold is not open already,
  and stamps `m11_hold_since` then; a second `open` changes nothing (the age keeps counting from
  the first) and says `unchanged`.
- **close** (`CLOSE_HOLD`): an UPDATE of an open hold only (no row, or a closed one: `unchanged`).
  The CLI refuses it first while HEAD's retention file still says `m11_window_open: true`
  (`close_refusal`): the two close in order, file first (a merged PR), database second. A fence
  against a mistyped business, not against the owner, who can always change the row by SQL.
- **status** (`read_status`): read-only, no `owner_audit` row (as `deploy preflight` and
  `rowcount`); the CLI adds what HEAD's retention file says.

`open` and `close` write one `owner_audit` row each (`m11-hold-open`, `m11-hold-close`, `{}`).
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.owner.audit import AuditCommand
from vectapilot_api.owner.switches import REGISTERED, SwitchRefused, SwitchSet
from vectapilot_api.retention.config import (
    BUSINESSES,
    JSON_SUFFIX,
    MAX_FILE_BYTES,
    RetentionConfigError,
    parse_retention_file,
)
from vectapilot_api.retention.hold import DatabaseHold, read_database_hold

HoldAction = Literal["open", "close"]
_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
OPEN_HOLD: Final = text(
    "INSERT INTO business_switches (business_id, m11_hold, m11_hold_since)"
    " VALUES (:business_id, 'open', now())"
    " ON CONFLICT (business_id) DO UPDATE SET m11_hold = 'open', m11_hold_since = now(),"
    " updated_at = now() WHERE business_switches.m11_hold <> 'open'"
    " RETURNING business_id"
)
"""Insert an open row, or open a closed one (a row returned), or nothing (already open)."""
CLOSE_HOLD: Final = text(
    "UPDATE business_switches SET m11_hold = 'closed', m11_hold_since = NULL, updated_at = now()"
    " WHERE business_id = :business_id AND m11_hold = 'open' RETURNING business_id"
)
"""Close an open hold (a row returned), or nothing (no row, or closed already)."""
STATEMENTS: Final = {"open": OPEN_HOLD, "close": CLOSE_HOLD}
COMMANDS: Final[dict[HoldAction, AuditCommand]] = {
    "open": "m11-hold-open",
    "close": "m11-hold-close",
}
"""The audit command of each action (migration 0020's `HOLD_COMMANDS`)."""
WRONG_TRANSACTION: Final = "the hold is set inside its own business's transaction"


async def _checked(connection: AsyncConnection, business_id: BusinessId) -> bool:
    """`SwitchRefused` for another business's transaction; whether the business is registered."""
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise SwitchRefused(WRONG_TRANSACTION)
    registered = await connection.scalar(REGISTERED, {"business_id": business_id})
    return bool(registered == business_id)


async def set_hold(
    connection: AsyncConnection, business_id: BusinessId, action: HoldAction
) -> SwitchSet:
    """Open or close `business_id`'s hold on `connection`, an owner connection inside
    `business_transaction(engine, business_id)` (the caller commits)."""
    if action not in STATEMENTS:
        raise ValueError("an unknown hold action")
    if not await _checked(connection, business_id):
        return SwitchSet.UNREGISTERED
    row = (await connection.execute(STATEMENTS[action], {"business_id": business_id})).one_or_none()
    return SwitchSet.CHANGED if row is not None else SwitchSet.UNCHANGED


async def read_status(connection: AsyncConnection, business_id: BusinessId) -> DatabaseHold | None:
    """`business_id`'s hold, or None when the business is not registered. Writes nothing."""
    if not await _checked(connection, business_id):
        return None
    return await read_database_hold(connection, business_id)


RETENTION_AT_HEAD: Final = PurePosixPath("data", "retention", BUSINESSES)
"""Where HEAD's retention files are, from the repository root (the image copies this folder)."""


def head_file_path(business_id: str) -> PurePosixPath:
    return RETENTION_AT_HEAD / f"{business_id}{JSON_SUFFIX}"


@dataclass(frozen=True, slots=True)
class FileAtHead:
    """What HEAD's retention file says of the window, or why it cannot say."""

    window_open: bool | None
    problem: str | None = None


def file_at_head(business_id: str, data: bytes | None) -> FileAtHead:
    """HEAD's file for `business_id` (its bytes, or None when HEAD has none or git cannot read
    it), parsed as the purge parses it. Fixed text, never a value."""
    where = str(head_file_path(business_id))
    if data is None:
        return FileAtHead(None, f"no committed {where} at HEAD (run inside the repository)")
    if len(data) > MAX_FILE_BYTES:
        return FileAtHead(None, f"{where} at HEAD is larger than {MAX_FILE_BYTES} bytes")
    try:
        parsed = parse_retention_file(data.decode("utf-8"), where)
    except UnicodeDecodeError:
        return FileAtHead(None, f"{where} at HEAD is not UTF-8")
    except RetentionConfigError as error:
        return FileAtHead(None, str(error))
    if parsed.business_id != business_id:
        return FileAtHead(None, f"{where} at HEAD names a different business_id")
    return FileAtHead(parsed.m11_window_open)


def close_refusal(business_id: str, data: bytes | None) -> str | None:
    """Why `close` is refused, or None: HEAD's retention file must exist, be valid and say
    `m11_window_open: false` (module docstring; fails closed when it cannot be read)."""
    found = file_at_head(business_id, data)
    if found.problem is not None:
        return f"{found.problem}: close checks that HEAD's retention file says the window is shut"
    if found.window_open:
        return (
            f"{head_file_path(business_id)} at HEAD still says m11_window_open: true; close the"
            " file first (a merged PR), then the database hold"
        )
    return None
