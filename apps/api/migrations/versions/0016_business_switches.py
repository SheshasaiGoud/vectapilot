"""The per-business switches, `business_switches`, and their owner commands in `owner_audit` (M10
PR 10; ADR 0021 D17 (a), leo M2; ADR 0016 and 0018 as amended 2026-12-09).

One row per business, two switches, each `enabled` or `disabled` (`vectapilot_api.guards.switches`):

- `paid_calls`: the guarded routes' paid calls (a model step, the router's fallback, an answer,
  an embedding), read by the app role before each budget reservation, cached for a bounded time
  (`guards.paid_calls`). Disabled: a hand-off with the business's guidance, no provider call.
- `tool_writes`: the confirm route's writes, read inside the confirm's own transaction after the
  action lock, never cached (`actions.confirm`). Disabled: the action is finished `failed` with
  `writes_disabled`, no write row and one `tool_audit` row.

**No row means enabled** [proposal]: both are kill switches, so a business nobody switched off
behaves as before this migration. The defaults below say the same for a row the owner inserts
with one switch only. `updated_at` is when the owner last wrote the row; the history is
`owner_audit`'s (who, which command, when).

**Isolation, as every business table (R12; ADR 0004, 0009).** `business_id` is the primary key
(first, and only, column of it) and a foreign key into the registry; RLS ENABLED and FORCED with
the one `business_isolation` policy, so a non-superuser owner (D10 (a)) writes a row only inside
that business's transaction, and the app role reads only its own business's row. The canary
suite finds the table by its `business_id` column and plants a row in it (`tests/canary`).

**Grants, least privilege.** The app role may only SELECT (the whole row: the canary suite reads
every business table in full as the app role). No INSERT, UPDATE, DELETE or TRUNCATE: only the
owner, who owns the table, writes it, through the owner CLI.

**`owner_audit`'s command CHECK** (0015's `owner_audit_command_check`, the name Postgres gave its
column CHECK) is dropped and re-added with the four switch commands appended, in
`owner.audit.AuditCommand`'s order: 0015's rule, a further command is a new migration, never an
edit of 0015. No count key is added: a switch command's row carries `{}`; its command names the
value it set.

**Safe with the previous release: yes** (R4). The previous release never names
`business_switches`, writes none of the four new commands, and its confirm never reads a switch;
`owner_audit`'s CHECK only widens. This release needs 0016 before it serves: its confirm reads
`tool_writes` and its budget reads `paid_calls` (the release task migrates first; a missing
table fails closed, never open: a confirm rolls back, a paid call hands off).

**Checks mirror the code** (written out: migrations are frozen in time; tests compare them with
`vectapilot_api.guards.switches` and `vectapilot_api.owner.audit`). Frozen once merged.

**The downgrade** drops the table (its policy goes with it), deletes the `owner_audit` rows of
the four switch commands (0015's CHECK refuses them; the append-only trigger is disabled for that
one statement and re-enabled `ALWAYS`, as 0015 left it), then restores 0015's CHECK. Local, test
and ci only, as the owner who is the bootstrap superuser there: under FORCE RLS a non-superuser
owner would see no row to delete, and re-adding 0015's CHECK would then fail and stop the
downgrade (never silently). Never on a deployed database (R4, `db_provision.migration_guard`).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-16
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
TABLE: Final = "business_switches"
CURRENT_BUSINESS: Final = "nullif(current_setting('app.business_id', true), '')"

# ── Frozen at 0016: a change to a list below is a NEW migration. ─────────────────────────────

SWITCHES: Final = ("paid_calls", "tool_writes")
"""`switches.SwitchName`, in its order: one column each."""
VALUES: Final = ("enabled", "disabled")
"""`switches.SwitchValue`, in its order."""
DEFAULT: Final = "enabled"
"""A switch nobody set (module docstring: no row, or a column left out, means enabled)."""
COMMANDS_0015: Final = (
    "business-register",
    "staff-add",
    "staff-issue-link",
    "staff-disable",
    "staff-export-candidates",
    "staff-purge-handoffs",
    "sandbox-reset",
)
"""0015's `COMMANDS`, written out again (migrations are frozen in time; a test compares)."""
SWITCH_COMMANDS: Final = (
    "paid-calls-enable",
    "paid-calls-disable",
    "tool-writes-enable",
    "tool-writes-disable",
)
"""The owner's switch commands, appended to 0015's list (`owner.audit.AuditCommand`)."""
COMMANDS: Final = (*COMMANDS_0015, *SWITCH_COMMANDS)
"""`owner.audit.AuditCommand`, in its order."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────

AUDIT: Final = "owner_audit"
COMMAND_CHECK: Final = "owner_audit_command_check"
AUDIT_TRIGGER: Final = "owner_audit_append_only"


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _switch_column(name: str) -> str:
    return (
        f"{name} text NOT NULL DEFAULT '{DEFAULT}'"
        f" CONSTRAINT {TABLE}_{name} CHECK ({name} IN ({_one_of(VALUES)}))"
    )


CREATE_TABLE: Final = f"""
    CREATE TABLE {TABLE} (
        business_id text PRIMARY KEY REFERENCES businesses (business_id),
        {", ".join(_switch_column(name) for name in SWITCHES)},
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """


def _command_check(commands: Sequence[str]) -> str:
    return (
        f"ALTER TABLE {AUDIT} ADD CONSTRAINT {COMMAND_CHECK}"
        f" CHECK (command IN ({_one_of(commands)}))"
    )


UPGRADE: Final = (
    CREATE_TABLE,
    f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY",
    f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY business_isolation ON {TABLE}"
    f" USING (business_id = {CURRENT_BUSINESS})"
    f" WITH CHECK (business_id = {CURRENT_BUSINESS})",
    f"REVOKE ALL ON {TABLE} FROM PUBLIC",
    f"GRANT SELECT ON {TABLE} TO {APP_ROLE}",
    f"ALTER TABLE {AUDIT} DROP CONSTRAINT {COMMAND_CHECK}",
    _command_check(COMMANDS),
)
DOWNGRADE: Final = (
    f"DROP TABLE {TABLE}",
    f"ALTER TABLE {AUDIT} DISABLE TRIGGER {AUDIT_TRIGGER}",
    f"DELETE FROM {AUDIT} WHERE command IN ({_one_of(SWITCH_COMMANDS)})",  # noqa: S608 (constants)
    f"ALTER TABLE {AUDIT} ENABLE ALWAYS TRIGGER {AUDIT_TRIGGER}",
    f"ALTER TABLE {AUDIT} DROP CONSTRAINT {COMMAND_CHECK}",
    _command_check(COMMANDS_0015),
)
"""The upgrade undone (module docstring)."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
