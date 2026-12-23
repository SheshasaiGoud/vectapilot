"""The image's migration history and the API's startup schema check (M10 PR 7; ADR 0021 D9 (a),
R4).

**The history** is written out (`SCHEMA_HISTORY`, oldest first), not read from `migrations/` at
run time: the package then needs no folder lookup, and tests/deploy/test_schema.py compares it
with Alembic's own chain, so a new migration fails CI until it is appended here.

**The startup check** (`require_schema_head`, run by `Database.verify_role` for the API only):
the app role reads `alembic_version` (migration 0014's grant) and

- at this image's head: serves;
- at an older revision of this image's history (or none, or before 0014's grant): refuses with
  `SchemaBehind`, an `UnsafeDatabaseRole`, so startup stops, or, when the database was down at
  startup, the first business transaction fails closed instead. The release task migrates before
  traffic moves (D9 (a)), so this is a deploy that skipped it;
- at a revision this image does not know: serves and logs `schema_ahead_of_image` once. That is
  the rollback case (R4): an older image on a database a newer release migrated, which every
  migration's "safe with the previous release" line allows;
- more than one row (a branched history this image does not have): refuses.

Refusals are fixed text naming revisions of this image only, never a value read from the
database (R7).
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.db import UnsafeDatabaseRole

logger = logging.getLogger("vectapilot_api.deploy")

SCHEMA_HISTORY: Final = (
    "0001",
    "0002",
    "0003",
    "0004",
    "0005",
    "0006",
    "0007",
    "0008",
    "0009",
    "0010",
    "0011",
    "0012",
    "0013",
    "0014",
    "0015",
    "0016",
    "0017",
    "0018",
    "0019",
    "0020",
)
"""Every migration of this image, oldest first (a test compares it with Alembic's chain)."""
SCHEMA_HEAD: Final = SCHEMA_HISTORY[-1]

READ_REVISION: Final = "SELECT version_num FROM alembic_version"
"""Unqualified, as Alembic itself names the table (migration 0014's docstring)."""
_READ_REVISION: Final = text(READ_REVISION)

UNREADABLE_SQLSTATES: Final = frozenset({"42501", "42P01"})
"""Insufficient privilege (before 0014's grant) and undefined table (never migrated): both mean
the database is behind this image's head. Any other database error is not a schema state."""

SCHEMA_AHEAD: Final = "schema_ahead_of_image"
"""The startup log line for the rollback case (a fixed name; its extra names this image's head)."""


class SchemaState(StrEnum):
    AT_HEAD = "at_head"
    BEHIND = "behind"
    """An older revision of this image's history, no revision at all, or no readable table."""
    AHEAD = "ahead"
    """One revision this image does not know: a newer release migrated the database."""
    BRANCHED = "branched"
    """More than one row: a history this image does not have."""


@dataclass(frozen=True)
class SchemaReading:
    """What a role read of `alembic_version`: its rows, or None when the table could not be read
    (42501 or 42P01)."""

    revisions: tuple[str, ...] | None


def schema_state(
    revisions: Sequence[str] | None, history: Sequence[str] | None = None
) -> SchemaState:
    """The database's revisions (`alembic_version`'s rows; None when unreadable) against
    `history` (oldest first; this image's `SCHEMA_HISTORY`, read at call time, when None). See the
    module docstring for each outcome."""
    if history is None:
        history = SCHEMA_HISTORY
    if revisions is None or len(revisions) == 0:
        return SchemaState.BEHIND
    if len(revisions) > 1:
        return SchemaState.BRANCHED
    [revision] = revisions
    if revision == history[-1]:
        return SchemaState.AT_HEAD
    if revision in history:
        return SchemaState.BEHIND
    return SchemaState.AHEAD


async def read_schema_revision(connection: AsyncConnection) -> SchemaReading:
    """`alembic_version`'s rows as `connection`'s role sees them. 42501 and 42P01 are a reading
    (None: behind); any other error propagates (a database that is down is not behind)."""
    try:
        rows = (await connection.execute(_READ_REVISION)).scalars().all()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) in UNREADABLE_SQLSTATES:
            await connection.rollback()  # the failed statement aborted the transaction
            return SchemaReading(None)
        raise
    return SchemaReading(tuple(str(row) for row in rows))


SCHEMA_BEHIND: Final = (
    f"the database's schema is behind this image's head ({SCHEMA_HEAD}): run the release task"
    " (alembic upgrade head, then vectapilot-db-provision) before the API starts (ADR 0021 D9)"
)
SCHEMA_BRANCHED: Final = (
    "the database's alembic_version has more than one row: a branched history this image"
    f" (head {SCHEMA_HEAD}) does not have; refused (ADR 0021 D9)"
)


class SchemaBehind(UnsafeDatabaseRole):
    """The database is behind this image's head (or branched): the API must not serve on it. An
    `UnsafeDatabaseRole`, so every caller that stops on an unsafe database stops here too."""


async def require_schema_head(connection: AsyncConnection) -> None:
    """The API's startup schema check (`Database(schema_check=...)`), after the role check, on
    the app role's connection: refuse a database behind this image's head or branched, warn once
    on one ahead."""
    state = schema_state((await read_schema_revision(connection)).revisions)
    if state is SchemaState.BEHIND:
        raise SchemaBehind(SCHEMA_BEHIND)
    if state is SchemaState.BRANCHED:
        raise SchemaBehind(SCHEMA_BRANCHED)
    if state is SchemaState.AHEAD:
        logger.warning(SCHEMA_AHEAD, extra={"image_head": SCHEMA_HISTORY[-1]})
