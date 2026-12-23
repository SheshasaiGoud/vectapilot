"""The scheduled purge: each configured business's expired rows deleted, and its expired hand-offs'
text blanked, under the narrow `vectapilot_purge` role, one business per transaction (M10 PR 11
and release blocker E3b; ADR 0021 D13 (a), ADR 0020's retention, ADR 0017 decision 6).

**The closed list** (`PURGE_ROLE_STATEMENTS`, in order): the owner's trace purge statements
(`trace.purge.PURGE_STATEMENTS`, reused, never copied: expired spans, LLM and embedding calls,
stored drops, the ratings of expired turns and expired ratings, then expired turns), then the
expired extractions (`extraction.purge.PURGE`), whose fields and review decisions go with them by
`ON DELETE CASCADE` (`CASCADED`). Migration 0017 grants DELETE on exactly `PURGE_ROLE_TABLES` (a
test compares). Never `tool_audit`, `owner_audit` or `business_switches` (`NEVER_PURGED`).

**Hand-offs are blanked, never deleted** (`BLANK_STATEMENTS`, E3b): last in the same transaction,
`staff.purge.PURGE_ROLE_HANDOFFS` NULLs the text, the reply's time and (ledger N5, migration 0019)
the queue's network key of the business's expired hand-offs and keeps every other column, the
semantics of the owner's `staff purge-handoffs` (which stays local, test and ci). Migrations 0018
and 0019 grant UPDATE on exactly those columns, SELECT on the key and the expiry, and a restrictive
policy under which the role reaches only expired rows that still hold text or a network key and
may leave the text only blank (`WITH CHECK`; the key is left free there so the previous release's
purge still runs, 0019's R4 note), so a second run changes nothing. Its count is reported beside
the deletes (`COUNTED_TABLES`).

**Three fences, each enough on its own for one thing:**
1. the role (migrations 0017 and 0018): DELETE on the listed tables only, UPDATE on the hand-offs'
   blanked columns only, SELECT on keys and expiry only, and restrictive policies under which only
   the current business's expired rows exist (and a hand-off's text can only become NULL);
2. each statement's own clauses (`business_id = :business_id AND expires_at < now()`), the same
   statements the owner's purges send (the hand-off one without the text filter it cannot read);
3. the checks here before anything is sent: the transaction is set to this business
   (`PurgeRefused`), and the connection's role is `vectapilot_purge` and cannot skip row-level
   security (`require_purge_role`: no superuser, no BYPASSRLS, a member of no role at all (zara
   S3: a predefined role such as `pg_read_all_data` would add reads the role must not have),
   owns nothing), and, outside `UNLIMITED_ROLE_ENVIRONMENTS`, has provisioning's
   `statement_timeout` and `idle_in_transaction_session_timeout` (`PurgeRoleRefused`). A wrong
   role stops the whole run before any business is purged.

**Businesses from configuration** (`purge_targets`): the corpus manifests name them
(`deploy.preflight.manifest_businesses`), since `businesses` is FORCE RLS and the role may read no
registry; each business's retention file (`retention.config`) says whether an M11 window is open.
**Never across an open M11 window** (carried from M9, open question 10; ledger N10, Q-N10-3 (a)):
inside each business's transaction, after the checks and before any statement, `purge_business`
reads the business's database hold (`retention.hold`, migration 0020). The business is **held if
its file or the database says so** (only tightens): nothing is sent, it is reported `held` with
the source (`Hold`), and its expired rows and hand-offs' text are kept (all still hidden from the
app role) until the window closes. The database hold binds even an older image's purge (0020's
triggers, `VP011`); a hold in the file alone does not, so on a deployed environment the command
exits 1 for it (`retention.cli`) until the owner opens the database hold. A database before 0020
has no hold columns: the read fails and the business fails closed (`failed`, never purged). A
business removed from configuration is no longer purged here: its rows wait for the owner's purge
by hand.

**One transaction per business.** A failed business rolls back alone and the run goes on (its
failure is reported, the exit code says so); a dry run sends the same statements and rolls each
transaction back. `now()` is the transaction's start: a row that expires during the purge waits
for the next run. Nothing here reads or prints a row's value: counts per table only.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.db import PURGE_ROLE, role_problems
from vectapilot_api.extraction import purge as extraction_purge
from vectapilot_api.retention.config import purge_files
from vectapilot_api.retention.hold import read_database_hold
from vectapilot_api.staff import purge as staff_purge
from vectapilot_api.trace import purge as trace_purge

EXTRACTIONS: Final = "extractions"
PURGE_ROLE_STATEMENTS: Final = (
    *trace_purge.PURGE_STATEMENTS,
    (EXTRACTIONS, extraction_purge.PURGE),
)
"""The closed list's statements, in order (module docstring)."""
PURGE_ROLE_TABLES: Final = tuple(table for table, _ in PURGE_ROLE_STATEMENTS)
"""The tables the purge role may DELETE from: migration 0017's `PURGED_TABLES`."""
CASCADED: Final = ("extraction_fields", "extraction_reviews")
"""Deleted with their extraction by `ON DELETE CASCADE` (0007, 0011), as the table owner: the role
holds nothing on them."""
HANDOFFS: Final = "handoffs"
BLANK_STATEMENTS: Final = ((HANDOFFS, staff_purge.PURGE_ROLE_HANDOFFS),)
"""The UPDATEs after the deletes: expired hand-offs' text and key blanked, never the row (module
docstring; migrations 0018 and 0019)."""
BLANKED_TABLES: Final = tuple(table for table, _ in BLANK_STATEMENTS)
"""Never deleted from: migration 0018 grants no DELETE there."""
ROLE_STATEMENTS: Final = (*PURGE_ROLE_STATEMENTS, *BLANK_STATEMENTS)
"""Everything `purge_business` sends after its checks, in order."""
COUNTED_TABLES: Final = tuple(table for table, _ in ROLE_STATEMENTS)
"""A business's counts, one per statement: rows deleted, then hand-offs blanked."""
NEVER_PURGED: Final = frozenset({"tool_audit", "owner_audit", "business_switches"})
"""Never on either list (D13 (a), ADR 0020, M10 PR 8 and PR 10)."""

PURGE_REFUSED: Final = "the purge runs inside business_transaction for the named business"
ROLE_REFUSED: Final = (
    "the scheduled purge must connect as vectapilot_purge, a role that cannot skip row-level"
    " security (VECTAPILOT_PURGE_DATABASE_URL; migration 0017): nothing was purged"
)
TIMEOUTS_REFUSED: Final = (
    "the purge role has no statement_timeout or no idle_in_transaction_session_timeout on this"
    " database: run vectapilot-db-provision with VECTAPILOT_PURGE_DATABASE_URL first; nothing was"
    " purged"
)
"""Fixed texts (R7): settings and rules, never a value."""

_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
# As `db._ROLE_ATTRIBUTES`, for `current_user` (a role entered with SET ROLE counts as itself),
# plus its name and the session's two server-side bounds.
ROLE_FACTS: Final = text(
    """
    SELECT r.rolname::text AS name, r.rolsuper, r.rolbypassrls,
           EXISTS (SELECT 1 FROM pg_catalog.pg_roles p
                   WHERE (p.rolsuper OR p.rolbypassrls) AND p.oid <> r.oid
                     AND pg_has_role(r.oid, p.oid, 'MEMBER')) AS member_of_privileged,
           EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m
                   WHERE m.member = r.oid) AS member_of_any,
           EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                   WHERE NOT starts_with(n.nspname, 'pg_')
                     AND n.nspname <> 'information_schema'
                     AND pg_has_role(r.oid, c.relowner, 'MEMBER')) AS owns_relations,
           current_setting('statement_timeout') AS statement_timeout,
           current_setting('idle_in_transaction_session_timeout') AS idle_timeout
    FROM pg_catalog.pg_roles r
    WHERE r.rolname = current_user
    """
)


class PurgeRefused(RuntimeError):
    """The transaction is not set to the business being purged. Fixed text."""


class PurgeRoleRefused(RuntimeError):
    """The connection's role is not the narrow purge role, or lacks its bounds. Fixed text."""


async def require_purge_role(connection: AsyncConnection, *, timeouts: bool) -> None:
    """Refuse (`PurgeRoleRefused`) a connection whose role is not `PURGE_ROLE`, or could skip
    row-level security, or (with `timeouts`) lacks provisioning's two bounds."""
    row = (await connection.execute(ROLE_FACTS)).one_or_none()
    if row is None or row.name != PURGE_ROLE:
        raise PurgeRoleRefused(ROLE_REFUSED)
    if role_problems(
        superuser=bool(row.rolsuper),
        bypassrls=bool(row.rolbypassrls),
        member_of_privileged=bool(row.member_of_privileged),
        owns_relations=bool(row.owns_relations),
    ) or bool(row.member_of_any):
        raise PurgeRoleRefused(ROLE_REFUSED)
    if timeouts and "0" in (row.statement_timeout, row.idle_timeout):
        raise PurgeRoleRefused(TIMEOUTS_REFUSED)


ROLE_UNREACHABLE: Final = (
    "could not connect as vectapilot_purge to check its role ({detail}): run"
    " vectapilot-db-provision with VECTAPILOT_PURGE_DATABASE_URL first; nothing was purged"
)


async def check_role_once(
    connect: Callable[[], AbstractAsyncContextManager[AsyncConnection]], *, timeouts: bool
) -> None:
    """One connection and one `require_purge_role` before any business (zara N4): a role that
    cannot log in (NOLOGIN, a wrong password) or is refused gives one refusal line, never one
    failure per business. `purge_business` still checks each transaction's role."""
    try:
        async with connect() as connection:
            await require_purge_role(connection, timeouts=timeouts)
            return
    except (SQLAlchemyError, OSError) as failure:
        detail = failure_detail(failure)
    raise PurgeRoleRefused(ROLE_UNREACHABLE.format(detail=detail))  # outside `except`: unchained


@dataclass(frozen=True, slots=True)
class Hold:
    """Why a business was held (ledger N10): its database hold, open `database_days` whole days
    (None: the database holds nothing), its retention file, or both."""

    database_days: int | None
    file: bool

    @property
    def file_only(self) -> bool:
        """Held by the retention file alone: not rollback-safe (an older image's file may say
        otherwise, and nothing in the database would stop its purge)."""
        return self.file and self.database_days is None


async def purge_business(
    connection: AsyncConnection, business_id: str, *, timeouts: bool, file_held: bool = False
) -> Mapping[str, int] | Hold:
    """Delete `business_id`'s expired rows and blank its expired hand-offs' text on `connection`, a
    purge-role connection inside `business_transaction(engine, business_id)` (the caller commits or
    rolls back): how many per `COUNTED_TABLES` name (extractions counted alone, their fields and
    decisions going with them; hand-offs counted as blanked). Refuses another business's
    transaction and any other role before it sends a DELETE or an UPDATE. A business its
    retention file holds (`file_held`) or its database hold holds sends nothing and is the `Hold`
    (module docstring)."""
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise PurgeRefused(PURGE_REFUSED)
    await require_purge_role(connection, timeouts=timeouts)
    database = await read_database_hold(connection, business_id)
    if database.open or file_held:
        return Hold(database.days() if database.open else None, file_held)
    purged: dict[str, int] = {}
    for table, statement in ROLE_STATEMENTS:
        result = await connection.execute(statement, {"business_id": business_id})
        purged[table] = int(result.rowcount)
    return purged


@dataclass(frozen=True, slots=True)
class PurgeTarget:
    """One configured business, and whether an M11 window holds its purge."""

    business_id: str
    held: bool = False
    """The retention file says `m11_window_open: true` (the database hold is read in the
    business's own transaction, `purge_business`)."""


class Outcome(StrEnum):
    PURGED = "purged"
    DRY_RUN = "dry_run"
    HELD = "held"
    """An M11 window is open (the file, the database, or both: `BusinessResult.hold`): no DELETE
    or UPDATE was sent for the business."""
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BusinessResult:
    business_id: str
    outcome: Outcome
    counts: Mapping[str, int] | None = None
    failure: str | None = None
    """The error's class name and SQLSTATE only, never its text (a row's values could be in it)."""
    hold: Hold | None = None
    """Set when `HELD`: which source held it, and the database hold's age."""


Transactions = Callable[[str], AbstractAsyncContextManager[AsyncConnection]]
"""A business's transaction, set to it (`db.business_transaction` over the purge role's engine;
tests pass savepoints of one rolled-back connection)."""


class _DryRun(Exception):
    """A dry run's counts, raised to roll its transaction back."""

    def __init__(self, counts: Mapping[str, int]) -> None:
        super().__init__()
        self.counts = counts


def failure_detail(failure: BaseException) -> str:
    state = getattr(getattr(failure, "orig", None), "sqlstate", None)
    return type(failure).__name__ + (f" (SQLSTATE {state})" if state else "")


async def purge_businesses(
    transactions: Transactions,
    targets: Sequence[PurgeTarget],
    *,
    dry_run: bool,
    timeouts: bool,
) -> tuple[BusinessResult, ...]:
    """Each target in its own transaction (module docstring): a held one sends nothing after its
    checks and its hold's read, a failed one is reported and the run continued.
    `PurgeRoleRefused` and `PurgeRefused` stop the run."""
    results: list[BusinessResult] = []
    for target in targets:
        try:
            async with transactions(target.business_id) as connection:
                counts = await purge_business(
                    connection, target.business_id, timeouts=timeouts, file_held=target.held
                )
                if isinstance(counts, Hold):
                    results.append(BusinessResult(target.business_id, Outcome.HELD, hold=counts))
                    continue
                if dry_run:
                    raise _DryRun(counts)
        except _DryRun as rolled_back:
            results.append(BusinessResult(target.business_id, Outcome.DRY_RUN, rolled_back.counts))
            continue
        except (SQLAlchemyError, OSError) as failure:
            detail = failure_detail(failure)
            results.append(BusinessResult(target.business_id, Outcome.FAILED, failure=detail))
            continue
        results.append(BusinessResult(target.business_id, Outcome.PURGED, counts))
    return tuple(results)


def targets_from(businesses: Collection[str], held: Collection[str]) -> tuple[PurgeTarget, ...]:
    return tuple(
        PurgeTarget(business_id, held=business_id in held) for business_id in sorted(businesses)
    )


def purge_targets(corpus_dir: Path | None, retention_dir: Path | None) -> tuple[PurgeTarget, ...]:
    """Every business of the corpus manifests, sorted, each held while its retention file says
    an M11 window is open (module docstring). The hold fails closed (zara S1): in every
    environment the folder is required with a file for every configured business
    (`retention.config.purge_files`), or `RetentionConfigError`."""
    files, businesses = purge_files(retention_dir, corpus_dir)
    held = {business_id for business_id, file in files.items() if file.m11_window_open}
    return targets_from(businesses, held)
