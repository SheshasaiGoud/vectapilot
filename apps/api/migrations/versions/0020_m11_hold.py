"""The M11 hold in the database, binding every image's scheduled purge (ledger N10, decided by
shesha 2026-12-22, Q-N10-1 to Q-N10-6 as recommended, and B1's after-checks 2026-12-23; zara B3 on
the runbook draft; ADR 0021 D13 (a) and D11 (a) as amended 2026-12-22).

**The gap.** The scheduled purge decided "held" from `data/retention/businesses/<id>.json`, baked
into the image it runs from, so a rollback to an older image could close an open M11 window and the
next run would delete the rows M11 needs. Code cannot bind an older image; the database, which every
image's purge passes through as `vectapilot_purge` (0017, 0018), can.

- **State** (`ADD_COLUMNS`, Q-N10-1 (a)): `business_switches` (0016: one row per business, the
  owner's alone to write, FORCE RLS with `business_isolation`) gains `m11_hold` (`open` or `closed`,
  default `closed`) and `m11_hold_since` (set when opened, NULL when closed; the named CHECK
  `SINCE_CHECK` ties the two). No row, or `closed`, means not held. A constant default is a
  catalog-only change (no rewrite); the CHECKs scan the table (one row per business) under its
  ACCESS EXCLUSIVE lock. **Every lock this migration takes waits at most 2 s** (`LOCK_TIMEOUT`,
  0019's [proposal], kept for the whole upgrade: zara S1 on N10), and `business_switches` is altered
  last, so the confirm's and the budget's reads of it are blocked only from then to the commit.
- **Enforcement, before** (`CREATE_FUNCTION`, `TRIGGERS`, Q-N10-2 (a)): one function, `SECURITY
  INVOKER`, its `search_path` pinned, attached `BEFORE DELETE OR UPDATE ... FOR EACH STATEMENT` to
  every table the purge role may change (`GUARDED_TABLES`: 0017's seven and 0018's `handoffs`), each
  `ENABLE ALWAYS` (as 0015's audit trigger: `session_replication_role` does not skip it). For any
  role but `vectapilot_purge` it returns at once (a nested `IF`: no other role runs the read, so the
  app role's claims and resolves and the owner are untouched). For the purge role, when the current
  business's row says `open`, it raises a fixed text with SQLSTATE `VP011` (class `VP`, which no
  PostgreSQL class uses). A BEFORE STATEMENT trigger fires once per statement, even one that would
  touch no row, before any row or cascade: an extraction's fields and decisions are never reached
  either. **No SECURITY DEFINER**: the purge role reads the hold by a column grant.
- **Enforcement, after** (`CREATE_ROW_CHECK`, `ROW_TRIGGERS`; zara B1 on N10, decided by shesha
  2026-12-23 (a)). A BEFORE STATEMENT trigger reads `app.business_id` once, but row-level security
  re-reads it for every row, so a statement that calls `set_config` mid-way (in a `USING` or `FROM`
  subquery, or in `RETURNING`) could pass the check as an unheld business and then reach a held
  business's rows. So each table also gets `AFTER DELETE` and `AFTER UPDATE` triggers `REFERENCING
  OLD TABLE AS gone FOR EACH STATEMENT` (one event each: Postgres allows a transition table only on
  a single-event trigger), `ENABLE ALWAYS`: for the purge role alone, `VP011` if any row the
  statement deleted or updated has a `business_id` other than the business set when the statement
  ends, or if that business is held. Either way the whole statement, and the business's transaction,
  rolls back. Our own purges, old and new, never switch the business inside a statement; the check
  is for someone holding the purge role's password. Its cost: every DELETE and UPDATE on the eight
  tables, by any role, keeps its old rows in a transition table until the statement ends (other
  roles' triggers then return at once); a large purge may spill that store to a temporary file.
- **Grants** (`PURGE_GRANTS`): the purge role gets `SELECT (business_id, m11_hold, m11_hold_since)`
  on `business_switches` and nothing else there (the trigger reads as the invoker, and the new purge
  reports the hold's age); FORCE RLS shows it its current business's row only. The app role gets
  nothing new: its table-wide SELECT already covers the columns (the canary reads every business
  table in full) and no API path reads the hold. The owner owns everything.
- **`owner_audit`'s command CHECK** (0016's list) dropped and re-added with `m11-hold-open` and
  `m11-hold-close` appended, in `owner.audit.AuditCommand`'s order. `status` writes no row.

**Safe with the previous release: yes, with one intended difference** (R4). The previous release
names neither column (its two reads of `business_switches`, `guards/switches.py` and
`actions/confirm.py`, select named columns), writes neither new command, and its purge runs exactly
as at 0019 for every business without an open hold. **While a business's database hold is open, the
previous release's purge fails for that business** (`VP011`: its transaction rolls back, nothing
deleted or blanked, the other businesses purged, exit 1): that is the point of N10, and the only
difference.

**Expand-only:** columns, functions, triggers, a column grant, a widened CHECK; nothing dropped or
narrowed. PR 17's rollback drill can roll back across it. PR 14's rollback check must accept exactly
this migration's qualified "yes" above (ledger N10, zara N7).

**Known limits.** The purge role can read the hold's state of any business it sets `app.business_id`
to (it may set any; FORCE RLS shows it that business's row only): whether a business is held and
since when, nothing else (zara N3 on N10, accepted). The owner is not bound: it owns the tables and
can disable a trigger (a fence against mistakes, as `owner_audit`'s). TRUNCATE fires none of these
triggers, so the purge role must never be granted it (a test checks).

**Checks mirror the code** (written out: migrations are frozen in time; tests compare them with
`retention.hold`, `retention.purge` and `owner.audit`). Frozen once merged.

**The downgrade** drops the triggers, the functions and the purge role's column grant, deletes the
`owner_audit` rows of the two commands (the append-only trigger disabled for that one statement and
re-enabled `ALWAYS`, as 0016), restores 0016's CHECK and drops the two columns. Local, test and ci
only (R4: a marked database is never downgraded, `db_provision.migration_guard`).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PURGE_ROLE: Final = "vectapilot_purge"
"""Written out here (migrations are frozen in time); a test checks it equals `db.PURGE_ROLE`."""
TABLE: Final = "business_switches"
CURRENT_BUSINESS: Final = "nullif(current_setting('app.business_id', true), '')"

# ── Frozen at 0020: a change to a value below is a NEW migration. ────────────────────────────

STATES: Final = ("open", "closed")
"""`retention.hold.HoldState`, in its order."""
DEFAULT: Final = "closed"
GUARDED_TABLES: Final = (
    "trace_spans",
    "llm_calls",
    "embedding_calls",
    "trace_drops",
    "turn_feedback",
    "widget_turns",
    "extractions",
    "handoffs",
)
"""Every table the purge role may DELETE from or UPDATE (`retention.purge.COUNTED_TABLES`)."""
SQLSTATE: Final = "VP011"
"""`retention.hold.HOLD_SQLSTATE`."""
REFUSAL: Final = (
    "an M11 hold is open for this business (migration 0020): the purge role may not change its rows"
)
"""The BEFORE trigger's message: fixed, no value."""
ROW_REFUSAL: Final = (
    "a purge statement reached the rows of another business or of an M11-held business"
    " (migration 0020): refused"
)
"""The AFTER triggers' message: fixed, no value (which of the two, never which business)."""
COMMANDS_0016: Final = (
    "business-register",
    "staff-add",
    "staff-issue-link",
    "staff-disable",
    "staff-export-candidates",
    "staff-purge-handoffs",
    "sandbox-reset",
    "paid-calls-enable",
    "paid-calls-disable",
    "tool-writes-enable",
    "tool-writes-disable",
)
"""0016's `COMMANDS`, written out again (a test compares)."""
HOLD_COMMANDS: Final = ("m11-hold-open", "m11-hold-close")
"""The owner's hold commands, appended (`owner.audit.AuditCommand`)."""
COMMANDS: Final = (*COMMANDS_0016, *HOLD_COMMANDS)

# ── End of the frozen values. ────────────────────────────────────────────────────────────────

FUNCTION: Final = "m11_hold_refuses_purge"
TRIGGER: Final = "m11_hold_refuses_purge"
ROW_FUNCTION: Final = "m11_hold_checks_rows"
DELETED_TRIGGER: Final = "m11_hold_checks_deleted"
UPDATED_TRIGGER: Final = "m11_hold_checks_updated"
TRANSITION: Final = "gone"
STATE_CHECK: Final = "business_switches_m11_hold"
SINCE_CHECK: Final = "business_switches_m11_hold_since"
AUDIT: Final = "owner_audit"
COMMAND_CHECK: Final = "owner_audit_command_check"
AUDIT_TRIGGER: Final = "owner_audit_append_only"
PURGE_COLUMNS: Final = ("business_id", "m11_hold", "m11_hold_since")


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


LOCK_TIMEOUT: Final = "SET LOCAL lock_timeout = '2s'"
"""How long the upgrade waits for any lock [proposal: 0019's 2 s], for the whole upgrade (zara S1
on N10): each CREATE TRIGGER locks its table, and the reads of `business_switches` and every
writer of the eight tables queue behind a waiting ALTER TABLE. A timeout rolls the whole run back;
run it again when the tables are quiet."""
ADD_COLUMNS: Final = (
    f"ALTER TABLE {TABLE}"
    f" ADD COLUMN m11_hold text NOT NULL DEFAULT '{DEFAULT}'"
    f" CONSTRAINT {STATE_CHECK} CHECK (m11_hold IN ({_one_of(STATES)})),"
    " ADD COLUMN m11_hold_since timestamptz,"
    f" ADD CONSTRAINT {SINCE_CHECK} CHECK ((m11_hold = 'open') = (m11_hold_since IS NOT NULL))"
)

# plpgsql. No `%` and no `::` (SQLAlchemy's text() reads `:name`), as 0015's function.
CREATE_FUNCTION: Final = f"""
    CREATE FUNCTION {FUNCTION}() RETURNS trigger
    LANGUAGE plpgsql
    SECURITY INVOKER
    SET search_path = pg_catalog, public
    AS $$
    BEGIN
        IF current_user = '{PURGE_ROLE}' THEN
            IF EXISTS (SELECT 1 FROM public.{TABLE} s
                       WHERE s.business_id = {CURRENT_BUSINESS} AND s.m11_hold = 'open') THEN
                RAISE EXCEPTION USING ERRCODE = '{SQLSTATE}', MESSAGE = '{REFUSAL}';
            END IF;
        END IF;
        RETURN NULL;
    END
    $$
    """  # noqa: S608 (constants only)
# The check after the statement (zara B1): the rows it touched all belong to the business set at its
# end, and that business is not held.
CREATE_ROW_CHECK: Final = f"""
    CREATE FUNCTION {ROW_FUNCTION}() RETURNS trigger
    LANGUAGE plpgsql
    SECURITY INVOKER
    SET search_path = pg_catalog, public
    AS $$
    BEGIN
        IF current_user = '{PURGE_ROLE}' THEN
            IF EXISTS (SELECT 1 FROM {TRANSITION} g
                       WHERE g.business_id IS DISTINCT FROM {CURRENT_BUSINESS})
               OR EXISTS (SELECT 1 FROM public.{TABLE} s
                          WHERE s.business_id = {CURRENT_BUSINESS} AND s.m11_hold = 'open') THEN
                RAISE EXCEPTION USING ERRCODE = '{SQLSTATE}', MESSAGE = '{ROW_REFUSAL}';
            END IF;
        END IF;
        RETURN NULL;
    END
    $$
    """  # noqa: S608 (constants only)
TRIGGERS: Final = tuple(
    statement
    for table in GUARDED_TABLES
    for statement in (
        f"CREATE TRIGGER {TRIGGER} BEFORE DELETE OR UPDATE ON {table}"
        f" FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER {TRIGGER}",
    )
)
ROW_TRIGGERS: Final = tuple(
    statement
    for table in GUARDED_TABLES
    for trigger, event in ((DELETED_TRIGGER, "DELETE"), (UPDATED_TRIGGER, "UPDATE"))
    for statement in (
        f"CREATE TRIGGER {trigger} AFTER {event} ON {table}"
        f" REFERENCING OLD TABLE AS {TRANSITION}"
        f" FOR EACH STATEMENT EXECUTE FUNCTION {ROW_FUNCTION}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER {trigger}",
    )
)
PURGE_GRANTS: Final = (f"GRANT SELECT ({', '.join(PURGE_COLUMNS)}) ON {TABLE} TO {PURGE_ROLE}",)


def _command_check(commands: Sequence[str]) -> str:
    return (
        f"ALTER TABLE {AUDIT} ADD CONSTRAINT {COMMAND_CHECK}"
        f" CHECK (command IN ({_one_of(commands)}))"
    )


UPGRADE: Final = (
    LOCK_TIMEOUT,
    CREATE_FUNCTION,
    f"REVOKE ALL ON FUNCTION {FUNCTION}() FROM PUBLIC",
    CREATE_ROW_CHECK,
    f"REVOKE ALL ON FUNCTION {ROW_FUNCTION}() FROM PUBLIC",
    *TRIGGERS,
    *ROW_TRIGGERS,
    f"ALTER TABLE {AUDIT} DROP CONSTRAINT {COMMAND_CHECK}",
    _command_check(COMMANDS),
    ADD_COLUMNS,
    *PURGE_GRANTS,
)
"""plpgsql resolves the functions' column names when they first run, not when created, so the
columns can come last (zara S1): `business_switches`' ACCESS EXCLUSIVE lock is the last one taken.
No other session sees a trigger before the commit, the columns included."""
DOWNGRADE: Final = (
    *(
        f"DROP TRIGGER {trigger} ON {table}"
        for table in reversed(GUARDED_TABLES)
        for trigger in (UPDATED_TRIGGER, DELETED_TRIGGER, TRIGGER)
    ),
    f"DROP FUNCTION {ROW_FUNCTION}()",
    f"DROP FUNCTION {FUNCTION}()",
    f"REVOKE SELECT ({', '.join(PURGE_COLUMNS)}) ON {TABLE} FROM {PURGE_ROLE}",  # noqa: S608
    f"ALTER TABLE {AUDIT} DISABLE TRIGGER {AUDIT_TRIGGER}",
    f"DELETE FROM {AUDIT} WHERE command IN ({_one_of(HOLD_COMMANDS)})",  # noqa: S608 (constants)
    f"ALTER TABLE {AUDIT} ENABLE ALWAYS TRIGGER {AUDIT_TRIGGER}",
    f"ALTER TABLE {AUDIT} DROP CONSTRAINT {COMMAND_CHECK}",
    _command_check(COMMANDS_0016),
    f"ALTER TABLE {TABLE} DROP COLUMN m11_hold_since, DROP COLUMN m11_hold",
)
"""The upgrade undone (module docstring): triggers, function and grant first (they name the table
and the role), then the audit rows and 0016's CHECK, then the columns with their CHECKs."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
