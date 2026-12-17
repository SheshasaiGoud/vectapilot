"""The narrow purge role, `vectapilot_purge` (M10 PR 11; ADR 0021 D13 (a), ADR 0020's retention,
ADR 0017 decision 6, ADR 0009).

The scheduled purge (`python -m vectapilot_api.retention purge`) deletes each business's expired
rows on a deployed environment without the owner's credential in a recurring job (D13 (b)
refused). This migration creates the role it logs in as and gives it exactly what that takes:

- **The role**: NOLOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, NOREPLICATION,
  NOINHERIT, owns nothing, marked `CREATED_HERE` (as 0002's app role), so no secret is ever in a
  migration: `vectapilot-db-provision` turns LOGIN on and sets its password from
  `VECTAPILOT_PURGE_DATABASE_URL`. An existing role is kept as it is, refused if it has SUPERUSER,
  BYPASSRLS, CREATEROLE, REPLICATION or a membership in any role.
- **DELETE on the closed list only** (`PURGED_TABLES`, `retention.purge.PURGE_ROLE_TABLES`, a
  test compares): the trace store's expired rows, the expired turns and their ratings, and
  `extractions`, whose fields (0007) and review decisions (0011, which may hold corrected values)
  go with it by `ON DELETE CASCADE`. A cascade runs as the referencing table's owner with
  row-level security set aside, so the role needs, and gets, nothing on `extraction_fields` or
  `extraction_reviews`. Never `tool_audit` (append-only, leo 9), `owner_audit` (0015), M10 PR
  10's `business_switches`, `handoffs` (whose purge is an UPDATE of its text columns), the
  sessions, the sandbox or the knowledge base: no grant at all there.
- **SELECT on the columns its statements name, nothing else** (`SELECT_COLUMNS`): a DELETE with a
  WHERE needs SELECT on the columns it reads. The keys and the expiry, never a value column; and
  on `widget_turns` the turn's key, which a rating's statement and policy match.
- **A policy that sees only expired rows** (`EXPIRED_ONLY`): one RESTRICTIVE policy per listed
  table, `FOR ALL TO vectapilot_purge`, AND-ed with each table's permissive
  `business_isolation` (which binds every role: the role is no owner, and FORCE RLS binds owners
  too). So the role sees, and can delete, only its current business's rows whose `expires_at` has
  passed; an unexpired row does not exist for it, whatever its statement says. A rating is
  expired with its own expiry or its turn's (the purge's own rule, `trace.purge`), so its policy
  reads the turn through `widget_turns`, where the same policy shows the role expired turns only.
  The app role's `hidden_at_expiry` policies are `TO vectapilot_app` and do not apply here.
- **USAGE on the schema**, as 0002 gives the app role.

The role's server-side limits (`statement_timeout`, `idle_in_transaction_session_timeout`, a
`CONNECTION LIMIT`) are set by provisioning on deployed databases, never here (M9 D19's reason).

**Safe with the previous release: yes** (R4). The previous release never names the role or its
policies: a restrictive policy `TO vectapilot_purge` changes nothing the app role or the owner
sees, and no previous code logs in as the role.

**The downgrade** revokes everything, drops the policies, and drops the role only when this
migration created it (`CREATED_HERE`); Postgres also removes the role's per-database settings with
it. Dropping fails loudly if another database on the same server still grants it anything. Local,
test and ci only (R4: a marked database is never downgraded, `db_provision.migration_guard`).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-16
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PURGE_ROLE: Final = "vectapilot_purge"
"""Written out here (migrations are frozen in time); a test checks it equals `db.PURGE_ROLE`."""
CREATED_HERE: Final = "created by vectapilot migration 0017"
POLICY: Final = "purge_sees_expired"

# ── Frozen at 0017: a change to a list below is a NEW migration. ─────────────────────────────

PURGED_TABLES: Final = (
    "trace_spans",
    "llm_calls",
    "embedding_calls",
    "trace_drops",
    "turn_feedback",
    "widget_turns",
    "extractions",
)
"""The closed list, in the purge's order (`retention.purge.PURGE_ROLE_TABLES`)."""
KEY_AND_EXPIRY: Final = ("business_id", "expires_at")
TURN_KEY_AND_EXPIRY: Final = ("business_id", "session_id", "trace_id", "expires_at")
SELECT_COLUMNS: Final = {
    "trace_spans": KEY_AND_EXPIRY,
    "llm_calls": KEY_AND_EXPIRY,
    "embedding_calls": KEY_AND_EXPIRY,
    "trace_drops": KEY_AND_EXPIRY,
    "turn_feedback": TURN_KEY_AND_EXPIRY,
    "widget_turns": TURN_KEY_AND_EXPIRY,
    "extractions": KEY_AND_EXPIRY,
}
"""What each listed table's statement and policy read: never a value column."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────

EXPIRED: Final = "expires_at < now()"
TURN_EXPIRED: Final = (
    "EXISTS (SELECT 1 FROM widget_turns t WHERE t.business_id = turn_feedback.business_id"
    " AND t.session_id = turn_feedback.session_id AND t.trace_id = turn_feedback.trace_id"
    " AND t.expires_at < now())"
)
"""A rating's turn has expired (0012's `TURN_NOT_EXPIRED`, negated): read as the purge role, so
`widget_turns`' own policy admits expired turns only."""
EXPIRED_ONLY: Final = {
    **{table: EXPIRED for table in PURGED_TABLES},
    "turn_feedback": f"{EXPIRED} OR {TURN_EXPIRED}",
}
"""Each listed table's restrictive USING: what the purge role may see and delete."""


def create_role_sql(role: str) -> str:
    """Create `role` NOLOGIN if missing, marked `CREATED_HERE`; refuse an existing unsafe one:
    SUPERUSER or BYPASSRLS (0002's rule, written out again: migrations are frozen in time), and
    CREATEROLE, REPLICATION or a membership in any role (zara S3: a predefined role such as
    `pg_read_all_data` would add reads). A function of the role name
    so a test can run it on a throwaway role. S608: `role` is the constant or a test's name."""
    return f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE
                    NOREPLICATION NOINHERIT;
                COMMENT ON ROLE {role} IS '{CREATED_HERE}';
            END IF;
            IF EXISTS (SELECT FROM pg_catalog.pg_roles
                       WHERE rolname = '{role}'
                         AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolreplication))
               OR EXISTS (SELECT FROM pg_catalog.pg_auth_members m
                          JOIN pg_catalog.pg_roles r ON r.oid = m.member
                          WHERE r.rolname = '{role}') THEN
                RAISE EXCEPTION 'role {role} exists with a power or a membership it must not have';
            END IF;
        END
        $$
        """  # noqa: S608


def drop_role_sql(role: str) -> str:
    """Drop `role` only if `create_role_sql` created it (it carries the `CREATED_HERE` mark)."""
    return f"""
        DO $$
        BEGIN
            IF shobj_description(
                   (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = '{role}'), 'pg_authid'
               ) = '{CREATED_HERE}' THEN
                DROP ROLE {role};
            END IF;
        END
        $$
        """  # noqa: S608


def _columns(columns: Sequence[str]) -> str:
    return ", ".join(columns)


GRANTS: Final = (
    f"GRANT USAGE ON SCHEMA public TO {PURGE_ROLE}",
    *(f"GRANT DELETE ON {table} TO {PURGE_ROLE}" for table in PURGED_TABLES),
    *(
        f"GRANT SELECT ({_columns(SELECT_COLUMNS[table])}) ON {table} TO {PURGE_ROLE}"
        for table in PURGED_TABLES
    ),
)
POLICIES: Final = tuple(
    f"CREATE POLICY {POLICY} ON {table} AS RESTRICTIVE FOR ALL TO {PURGE_ROLE}"
    f" USING ({EXPIRED_ONLY[table]})"
    for table in PURGED_TABLES
)

UPGRADE: Final = (create_role_sql(PURGE_ROLE), *POLICIES, *GRANTS)
DOWNGRADE: Final = (
    *(f"REVOKE ALL ON {table} FROM {PURGE_ROLE}" for table in reversed(PURGED_TABLES)),
    f"REVOKE USAGE ON SCHEMA public FROM {PURGE_ROLE}",
    *(f"DROP POLICY {POLICY} ON {table}" for table in reversed(PURGED_TABLES)),
    drop_role_sql(PURGE_ROLE),
)
"""The upgrade undone, in reverse: privileges (a table's REVOKE ALL takes its column privileges
with it), the policies (they name the role), then the role if this migration created it."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
