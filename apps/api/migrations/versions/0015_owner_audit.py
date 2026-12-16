"""The owner's audit log, `owner_audit`: one metadata-only row per owner command (M10 PR 8; ADR 0021
D11 (a), leo M4; mirrors `tool_audit`'s W12, migration 0006).

Owner commands (`python -m vectapilot_api.owner business register`, `python -m
vectapilot_api.staff ...`, `python -m vectapilot_api.tools sandbox reset`) run from shesha's
machine against a deployed database under D11 (a). Each writes one row here
(`vectapilot_api.owner.audit`):

- **a success row in the command's own transaction**, so the command and its row commit or roll
  back together;
- **a refusal or failure row in a short transaction of its own after the rollback**, and the
  command fails closed (exit 1, saying so) if that insert fails.

**Columns: metadata only.** `actor` (a label the person running the command asserts about
themselves through `VECTAPILOT_OWNER_ACTOR`; nothing checks it, and the documentation says so),
`command`, `business_id`, `counts` (how many rows the command wrote or read, by a closed list of
keys), `outcome` and `created_at`. Never an e-mail address, a link token or a hash of one
(`issue-link` records `{"links": 1}` only), a display name, a staff id or any row's content. The
CHECKs make that structural: the actor is a lowercase slug (no `@`, so never an e-mail), the
commands, outcomes and count keys are closed lists, and every count is a non-negative integer.

**Append-only, as a fence against mistakes only.** A statement-level trigger refuses UPDATE,
DELETE and TRUNCATE, `ENABLE ALWAYS` so `session_replication_role = replica` does not skip it.
The owner owns the table and can still disable the trigger or drop the table: this stops a
mistyped statement, not the owner. Like `tool_audit`, it is never on D13's purge list (PR 11), and
no purge role may be granted anything on it.

**Isolation, as every business table (R12; ADR 0004, 0009).** RLS ENABLED and FORCED with the one
`business_isolation` policy, so a non-superuser owner (D10 (a): the deployed owner is NOSUPERUSER
NOBYPASSRLS) writes a row only inside that business's transaction (`db.business_transaction`).
The primary key is `(business_id, id)`, `business_id` first, and so is the one index. The canary
suite finds the table by its `business_id` column; `tests/canary/test_owner_audit.py` is its entry.

**No grant at all to the app role** (or PUBLIC): the API never reads or writes the owner's audit,
and the canary pins that the app role holds no privilege on it. Only the owner writes and reads
it (in M10 by hand, as the owner, from shesha's machine).

**No foreign key to `businesses`** [proposal]: an audit row may precede the business it names (a
`business register` that failed, a `staff add` refused for an unregistered business) and outlive
it, as `tool_audit.action_id` has no key on purpose. The CHECK mirrors `BusinessId` instead.

**Safe with the previous release: yes** (R4). The previous release never names `owner_audit`; the
owner commands of this release need 0015 before they run (the release task migrates first).

**Checks mirror the code** (written out here: migrations are frozen in time; tests compare them
with `vectapilot_api.owner.audit`). A further command, outcome or count key is a NEW migration
that drops and re-adds the named CHECK, never an edit of this one once merged.

**The downgrade** drops the table (its trigger, policy and index go with it) and the trigger
function: every audit row is deleted. Local, test and ci only (R4: a marked database is never
downgraded, `db_provision.migration_guard`).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-16
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
TABLE: Final = "owner_audit"
CURRENT_BUSINESS: Final = "nullif(current_setting('app.business_id', true), '')"

# ── Frozen at 0015: a change to a list below is a NEW migration. ─────────────────────────────

COMMANDS: Final = (
    "business-register",
    "staff-add",
    "staff-issue-link",
    "staff-disable",
    "staff-export-candidates",
    "staff-purge-handoffs",
    "sandbox-reset",
)
"""`owner.audit.AuditCommand`, in its order."""
OUTCOMES: Final = ("ok", "refused", "failed")
"""`owner.audit.AuditOutcome`, in its order."""
COUNT_KEYS: Final = (
    "registered",
    "members",
    "links",
    "handoffs",
    "decisions",
    "slots",
    "bookings",
    "orders",
)
"""`owner.audit.CountKey`, in its order."""
BUSINESS_ID: Final = "^[a-z0-9]+(-[a-z0-9]+)*$"
"""`BusinessId`'s pattern (0002's CHECK), with its length 3-40."""
ACTOR: Final = "^[a-z0-9]+(-[a-z0-9]+)*$"
"""`owner.audit.ActorLabel`'s pattern, with its length 2-40: no `@`, no space, never an e-mail."""
COUNT_MAX: Final = 1_000_000_000
"""A sanity cap on one count (no command writes that many rows)."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────

COUNTS_CHECK: Final = "owner_audit_counts"
TRIGGER: Final = "owner_audit_append_only"
FUNCTION: Final = "owner_audit_append_only"
REFUSAL: Final = "owner_audit is append-only (migration 0015): "
"""The trigger's message, followed by the refused operation (`TG_OP`) and " refused". SQLSTATE
P0001 (`raise_exception`, plpgsql's default)."""


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _count_rule(key: str) -> str:
    """`counts.<key>` is absent, or a JSON number that is a whole number in [0, COUNT_MAX]. A
    CASE, so the cast runs only on a number (an AND does not fix the order of evaluation)."""
    value = f"CAST(counts ->> '{key}' AS numeric)"
    return (
        f"CASE WHEN counts -> '{key}' IS NULL THEN true"
        f" WHEN jsonb_typeof(counts -> '{key}') <> 'number' THEN false"
        f" ELSE {value} BETWEEN 0 AND {COUNT_MAX} AND scale({value}) = 0 END"
    )


def counts_check() -> str:
    """An object whose keys are all in `COUNT_KEYS` (removing them leaves `{}`), each value a
    whole number in range."""
    keys = f"CAST(ARRAY[{_one_of(COUNT_KEYS)}] AS text[])"
    rules = " AND ".join(f"({_count_rule(key)})" for key in COUNT_KEYS)
    return (
        f"CONSTRAINT {COUNTS_CHECK} CHECK (jsonb_typeof(counts) = 'object'"
        f" AND (counts - {keys}) = CAST('{{}}' AS jsonb) AND {rules})"
    )


CREATE_TABLE: Final = f"""
    CREATE TABLE {TABLE} (
        business_id text NOT NULL
            CHECK (business_id ~ '{BUSINESS_ID}' AND length(business_id) BETWEEN 3 AND 40),
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        actor text NOT NULL CHECK (actor ~ '{ACTOR}' AND length(actor) BETWEEN 2 AND 40),
        command text NOT NULL CHECK (command IN ({_one_of(COMMANDS)})),
        outcome text NOT NULL CHECK (outcome IN ({_one_of(OUTCOMES)})),
        counts jsonb NOT NULL DEFAULT CAST('{{}}' AS jsonb) {counts_check()},
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (business_id, id)
    )
    """

# plpgsql. No `%` (a driver's paramstyle could double it) and no `::` (SQLAlchemy's text() reads
# `:name`): the message is concatenated instead.
CREATE_FUNCTION: Final = f"""
    CREATE FUNCTION {FUNCTION}() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path = pg_catalog
    AS $$
    BEGIN
        RAISE EXCEPTION USING MESSAGE = '{REFUSAL}' || TG_OP || ' refused';
    END
    $$
    """

UPGRADE: Final = (
    CREATE_TABLE,
    f"CREATE INDEX owner_audit_business_created ON {TABLE} (business_id, created_at)",
    f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY",
    f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY business_isolation ON {TABLE}"
    f" USING (business_id = {CURRENT_BUSINESS})"
    f" WITH CHECK (business_id = {CURRENT_BUSINESS})",
    CREATE_FUNCTION,
    f"REVOKE ALL ON FUNCTION {FUNCTION}() FROM PUBLIC",
    f"CREATE TRIGGER {TRIGGER} BEFORE UPDATE OR DELETE OR TRUNCATE ON {TABLE}"
    f" FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
    f"ALTER TABLE {TABLE} ENABLE ALWAYS TRIGGER {TRIGGER}",
    f"REVOKE ALL ON {TABLE} FROM PUBLIC",
)
"""No GRANT: neither the app role nor any purge role gets a privilege (module docstring)."""
DOWNGRADE: Final = (
    f"DROP TABLE {TABLE}",
    f"DROP FUNCTION {FUNCTION}()",
)
"""The upgrade undone (module docstring): the table first, then the function its trigger used."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
