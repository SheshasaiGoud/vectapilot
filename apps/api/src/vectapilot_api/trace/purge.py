"""The owner's purge of expired rows, one business at a time (M9 PR 2; D4 (a), D22 (a), O12,
zara Z6, Z16, leo 9).

Every table M9 and M8 store without text has a retention and is hidden from the app role at expiry
(migration 0012's restrictive `hidden_at_expiry` policies), but its rows stay until this purge.
Nothing schedules it (D4 (a): M10 does, with hosting): it runs by hand, `python -m
vectapilot_api.trace purge --business <id> [--dry-run]` (`cli.py`), as the owner, only in
`PURGE_ENVIRONMENTS`. **Cadence [P4]: weekly, by hand, while the stack is local.**

**A closed list.** `PURGE_STATEMENTS` is the whole of it, in order: expired spans, LLM calls,
embedding calls and stored drops (`trace_drops`, noah F2); the ratings of expired turns (and expired
ratings), then the expired turns, since a rating references its turn; then M6's extraction purge
(`extraction.purge.purge_expired`, which deletes expired extractions with their fields and review
decisions) and M8's hand-off purge (`staff.purge.purge_expired_handoffs`, which NULLs an expired
hand-off's text and keeps its metadata and labels for M11, zara Z16). Never `tool_audit`
(append-only, the record of every write, and it outlives span retention: leo 9), and never
`pending_actions` or the sandbox (D22 (a): not in M9). tests/trace/test_purge.py checks the targets
equal this list.

**One transaction, scoped by its own clauses.** Every statement names `business_id =
:business_id` (and the rating's turn pairs its business). It runs as the owner, which skips
row-level security (a superuser locally and in CI, ADR 0009 "Limit"), so RLS cannot keep another
business out: each statement's clause does, and the canary suite proves on the owner's connection
that purging one business leaves every other business's rows the same, and that the same check
turns red without the clause. It also runs inside `business_transaction` for that business, and
`purge_expired_rows` refuses a connection set to any other business, or none, before it sends
anything else. A dry run sends the very same statements and rolls the transaction back.

`now()` is the transaction's start: a row that expires during the purge waits for the next one.
An unexpired row is never touched, whatever its age.
"""

from collections.abc import Mapping
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.extraction.purge import purge_expired
from vectapilot_api.staff.purge import purge_expired_handoffs

PURGE_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""Where the purge may run (`extraction.purge.PURGE_ENVIRONMENTS`, a test keeps them equal): never
`production`, nor any environment added later, until M10 decides how the purge is scheduled."""

PURGE_REFUSED: Final = "the purge runs inside business_transaction for the named business"
_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")

PURGE_STATEMENTS: Final = (
    (
        "trace_spans",
        text("DELETE FROM trace_spans WHERE business_id = :business_id AND expires_at < now()"),
    ),
    (
        "llm_calls",
        text("DELETE FROM llm_calls WHERE business_id = :business_id AND expires_at < now()"),
    ),
    (
        "embedding_calls",
        text("DELETE FROM embedding_calls WHERE business_id = :business_id AND expires_at < now()"),
    ),
    (
        "trace_drops",
        text("DELETE FROM trace_drops WHERE business_id = :business_id AND expires_at < now()"),
    ),
    (
        "turn_feedback",
        text(
            "DELETE FROM turn_feedback f WHERE f.business_id = :business_id"
            " AND (f.expires_at < now() OR EXISTS (SELECT 1 FROM widget_turns t"
            " WHERE t.business_id = f.business_id AND t.session_id = f.session_id"
            " AND t.trace_id = f.trace_id AND t.expires_at < now()))"
        ),
    ),
    (
        "widget_turns",
        text("DELETE FROM widget_turns WHERE business_id = :business_id AND expires_at < now()"),
    ),
)
"""The purge's own statements, in order (module docstring)."""
EXTRACTIONS: Final = "extractions"
HANDOFFS: Final = "handoffs"
PURGED: Final = (*(table for table, _ in PURGE_STATEMENTS), EXTRACTIONS, HANDOFFS)
"""What `purge_expired_rows` reports, in order: rows deleted per table, extractions deleted (with
their fields and decisions), hand-offs whose text was NULLed."""


class PurgeRefused(RuntimeError):
    """The purge would run where it must not. Fixed text (`PURGE_REFUSED`), never a value."""


async def purge_expired_rows(connection: AsyncConnection, business_id: str) -> Mapping[str, int]:
    """Purge `business_id`'s expired rows on `connection`, an owner connection inside
    `business_transaction(engine, business_id)` (the caller commits or rolls back): how many per
    `PURGED` name. Refuses a connection set to another business, or to none, before it sends
    anything else."""
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise PurgeRefused(PURGE_REFUSED)
    purged: dict[str, int] = {}
    for table, statement in PURGE_STATEMENTS:
        result = await connection.execute(statement, {"business_id": business_id})
        purged[table] = int(result.rowcount)
    purged[EXTRACTIONS] = await purge_expired(connection, business_id)
    purged[HANDOFFS] = await purge_expired_handoffs(connection, business_id)
    return purged
