"""App errors that leave no trace, counted per business in `trace_drops` (ADR 0021 D28 (a), M10
PR 12; ADR 0020 O1, O3, noah F2 (c), F4).

A request an exception ends before its response starts has no `X-Trace-Id`, so M9 stores none of
its spans or rows (`trace.types.Untraced.APP_ERROR`: a log line only; a crashed widget turn, for
example). From this migration the trace writer stores a count of them for their verified business,
beside its other stored drops:

- `trace_drops_reason` (0012's named CHECK) is dropped and re-added with one more reason,
  `app_error` (`trace.types.StoredDrop`, in its order): noah F4's rule, a new reason is a new
  migration, never an edit of 0012.
- `error_type`, a new nullable column: the exception's class name (`trace.types.ClassName`'s shape,
  `CLASS_NAME`: letters, digits and `_`, no space, at most 100 characters), on an `app_error` row
  only (`trace_drops_error_type_reason`); None on every other reason, and on an `app_error` whose
  name was not class-shaped. A class name and a count, never a message, traceback or any id beyond
  `business_id` (O1).

**Isolation, retention and the purge are 0012's, unchanged.** No new table: `trace_drops` keeps
its `business_id`-first keys, RLS ENABLED and FORCED, the `business_isolation` policy, the
restrictive `hidden_at_expiry` policy (90 days by default) and the owner's purge (`python -m
vectapilot_api.trace purge`, which deletes every expired row of the business, whatever its
reason). The canary suite finds the table by its `business_id` column, as before.

**Grants, least privilege.** The app role may also insert `error_type` (a column grant added to
0012's list); still no UPDATE, DELETE or TRUNCATE. Each row is inserted, never updated, so counts
from concurrent writers add up as rows (the reader sums them).

**Safe with the previous release: yes** (R4). The previous release inserts 0012's columns only and
never `app_error`, which both CHECKs allow; its readers name their columns, and they label a reason
they do not know by its code (`unknown` units). This release needs 0013 before it starts: its drop
insert names `error_type` (the release task migrates first).

**Checks mirror the code** (written out: migrations are frozen in time; tests compare them with
`vectapilot_api.trace`). Frozen once merged (noah F4): a further reason is a NEW migration that
drops and re-adds `trace_drops_reason` again.

**The downgrade** deletes the `app_error` rows (0012's CHECK refuses them), then restores 0012's
CHECK, grant and columns. Local, test and ci only, as the owner who is the bootstrap superuser
there: under FORCE RLS a non-superuser owner would see no row to delete, and re-adding 0012's CHECK
would then fail and stop the downgrade (never silently). Never on a deployed database (R4).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-11
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"

# ── Frozen at 0013 (noah F4): a change to a list below is a NEW migration. ───────────────────

PREVIOUS_DROP_REASONS: Final = (
    "queue_full",
    "writer_not_running",
    "write_failed",
    "write_timeout",
    "records_dropped",
)
"""0012's `DROP_REASONS` (written out): what the downgrade restores."""
APP_ERROR: Final = "app_error"
DROP_REASONS: Final = (*PREVIOUS_DROP_REASONS, APP_ERROR)
"""`trace.types.StoredDrop`, in its order."""
CLASS_NAME: Final = "^[A-Za-z_][A-Za-z0-9_]{0,99}$"
"""`trace.types.ClassName`'s pattern: an exception's class name, never its message."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────

REASON_CHECK: Final = "trace_drops_reason"
ERROR_TYPE_CHECK: Final = "trace_drops_error_type"
ERROR_TYPE_REASON_CHECK: Final = "trace_drops_error_type_reason"
DROP_INSERT_COLUMNS: Final = ("error_type",)
"""Added to 0012's `DROP_INSERT_COLUMNS` (the writer's `DROP_COLUMNS` names both, a test
compares)."""
LIST_CHECKS: Final = {REASON_CHECK: DROP_REASONS}
"""The named list CHECK this migration re-adds, and its list: tests read it back from the database
at head (noah F4)."""


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _reason_check(reasons: Sequence[str]) -> str:
    return (
        f"ALTER TABLE trace_drops ADD CONSTRAINT {REASON_CHECK}"
        f" CHECK (reason IN ({_one_of(reasons)}))"
    )


# Plain concatenation for the pattern: its braces would be an f-string's.
UPGRADE: Final = (
    f"ALTER TABLE trace_drops DROP CONSTRAINT {REASON_CHECK}",
    _reason_check(DROP_REASONS),
    "ALTER TABLE trace_drops ADD COLUMN error_type text CONSTRAINT "
    + ERROR_TYPE_CHECK
    + " CHECK (error_type ~ '"
    + CLASS_NAME
    + "')",
    f"ALTER TABLE trace_drops ADD CONSTRAINT {ERROR_TYPE_REASON_CHECK}"
    f" CHECK (error_type IS NULL OR reason = '{APP_ERROR}')",
    f"GRANT INSERT ({', '.join(DROP_INSERT_COLUMNS)}) ON trace_drops TO {APP_ROLE}",
)
DOWNGRADE: Final = (
    "DELETE FROM trace_drops WHERE reason = 'app_error'",  # `APP_ERROR`, written out (S608)
    f"REVOKE INSERT ({', '.join(DROP_INSERT_COLUMNS)}) ON trace_drops FROM {APP_ROLE}",
    f"ALTER TABLE trace_drops DROP CONSTRAINT {ERROR_TYPE_REASON_CHECK}",
    "ALTER TABLE trace_drops DROP COLUMN error_type",
    f"ALTER TABLE trace_drops DROP CONSTRAINT {REASON_CHECK}",
    _reason_check(PREVIOUS_DROP_REASONS),
)
"""The upgrade undone, in reverse (module docstring)."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
