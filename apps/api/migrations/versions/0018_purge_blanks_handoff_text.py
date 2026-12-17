"""The purge role blanks expired hand-offs' text (M10 release blocker E3b; zara S5 on PR 11's
review, her design; ADR 0021 D13 (a), ADR 0019's hand-off retention, ADR 0009).

A hand-off's purge is not a DELETE: the owner's `staff purge-handoffs` (M8, `staff.purge`) NULLs
the text of a business's expired hand-offs and keeps every other column, so labels outlive
retention for M11 (S11) and customer text does not. That command stays local, test and ci; on a
deployed environment the scheduled purge (`python -m vectapilot_api.retention purge`, M10 PR 11)
does it as `vectapilot_purge`, the narrow role of migration 0017. This migration gives that role
exactly what the UPDATE takes, and no way to write anything but NULL:

- **UPDATE on the blanked columns only** (`BLANKED_COLUMNS`, `staff.purge.BLANKED_COLUMNS`, a test
  compares): the masked message, the guidance shown, the staff reply and the reply's time, the
  four columns the owner's purge NULLs (0009's CHECK ties `replied_at` to `reply`). Never
  `business_id`, a status, a label, an id or a time the staff side wrote.
- **SELECT on the keys and the expiry only** (`SELECT_COLUMNS`): the statement's WHERE reads
  `business_id` and `expires_at`; never a text column, so the role cannot read what it blanks.
  `id` serves the tests' targeting of one row; it is a random uuid the database draws, so it
  reveals nothing beyond which expired rows exist, which `expires_at` already shows.
- **A RESTRICTIVE `FOR UPDATE` policy** (`BLANK_POLICY`), AND-ed with the table's permissive
  `business_isolation` (0009: no `FOR`, no `TO`, so it already gives every role, this one included,
  its UPDATE path, scoped to the current business; no permissive policy is added here):
  - `USING`: the row has expired **and still holds text** (`HOLDS_TEXT`, the owner's statement's
    own filter). An unexpired hand-off does not exist for the role's UPDATE, whatever its statement
    says. The text part is here, not in the statement, because the statement cannot read the text
    columns (no SELECT, above) while a policy expression is not checked against the role's column
    privileges; it keeps the count the owner's purge reports and makes a second run change nothing
    instead of rewriting every blank row each day [proposal, accepted in zara's review: her design
    said `USING (expires_at < now())`; this narrows it];
  - `WITH CHECK`: every blanked column IS NULL in the new row (`BLANKED`), so the role can only
    blank them, never rewrite them; an UPDATE that leaves any of them non-NULL is refused (42501).
- **A RESTRICTIVE `FOR SELECT` policy** (`SEE_POLICY`, `USING (expires_at < now())`) [proposal, not
  in zara's design, accepted in her review]: as on 0017's tables, an unexpired hand-off does not
  exist for the role's reads either, so its key and expiry grants show only expired rows. It is
  `FOR SELECT`, not `FOR ALL`, so the UPDATE policy alone fences a statement that reads no column
  (a bare UPDATE): the red proof in tests/test_migration_0018.py drops that policy's USING and
  shows it.


Nothing else: no DELETE on `handoffs`, nothing on any other table, no change to the app role's
policies (`hidden_at_expiry`, `resolved_is_final` are `TO vectapilot_app` and do not apply here).
A resolved hand-off's reply is blanked too: the owner's purge does the same.

**Known limit** (zara N2 on E3b, as 0017's N5): row-level security hides values, not row counts or
refusals. For each of its business's expired hand-offs the role can learn whether the row still
holds text (an UPDATE's row count, since the policy reaches only rows holding text) and, through a
partial blank that the `WITH CHECK` refuses, whether a reply or guidance is present. It never
learns any content, and the row is blanked by the same run.

**Safe with the previous release: yes** (R4). The previous release never names the role's new
privileges or policies: a restrictive policy `TO vectapilot_purge` changes nothing the app role or
the owner sees, and the previous scheduled purge sends no UPDATE.

**The downgrade** revokes the role's privileges on `handoffs` (a table's REVOKE ALL takes its
column privileges with it) and drops both policies, so 0017's downgrade can drop the role after it.
Local, test and ci only (R4: a marked database is never downgraded,
`db_provision.migration_guard`).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-17
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PURGE_ROLE: Final = "vectapilot_purge"
"""Written out here (migrations are frozen in time); a test checks it equals `db.PURGE_ROLE`."""
TABLE: Final = "handoffs"
BLANK_POLICY: Final = "purge_blanks_expired_text"
SEE_POLICY: Final = "purge_sees_expired"
"""0017's name for the same rule on its tables (policy names are per table)."""

# ── Frozen at 0018: a change to a list below is a NEW migration. ─────────────────────────────

BLANKED_COLUMNS: Final = ("message_masked", "guidance_shown", "reply", "replied_at")
"""What the owner's purge NULLs (`staff.purge.BLANKED_COLUMNS`), in its order."""
TEXT_COLUMNS: Final = ("message_masked", "guidance_shown", "reply")
"""S11's text columns (`staff.purge.TEXT_COLUMNS`): a row holds text while one is not NULL."""
SELECT_COLUMNS: Final = ("business_id", "id", "expires_at")
"""The key and the expiry: never a text column."""

# ── End of the frozen lists. ─────────────────────────────────────────────────────────────────

EXPIRED: Final = "expires_at < now()"
HOLDS_TEXT: Final = "(" + " OR ".join(f"{column} IS NOT NULL" for column in TEXT_COLUMNS) + ")"
BLANKED: Final = " AND ".join(f"{column} IS NULL" for column in BLANKED_COLUMNS)


def _columns(columns: Sequence[str]) -> str:
    return ", ".join(columns)


POLICIES: Final = (
    f"CREATE POLICY {BLANK_POLICY} ON {TABLE} AS RESTRICTIVE FOR UPDATE TO {PURGE_ROLE}"
    f" USING ({EXPIRED} AND {HOLDS_TEXT}) WITH CHECK ({BLANKED})",
    f"CREATE POLICY {SEE_POLICY} ON {TABLE} AS RESTRICTIVE FOR SELECT TO {PURGE_ROLE}"
    f" USING ({EXPIRED})",
)
GRANTS: Final = (
    f"GRANT SELECT ({_columns(SELECT_COLUMNS)}) ON {TABLE} TO {PURGE_ROLE}",
    f"GRANT UPDATE ({_columns(BLANKED_COLUMNS)}) ON {TABLE} TO {PURGE_ROLE}",
)

UPGRADE: Final = (*POLICIES, *GRANTS)
DOWNGRADE: Final = (
    f"REVOKE ALL ON {TABLE} FROM {PURGE_ROLE}",
    f"DROP POLICY {SEE_POLICY} ON {TABLE}",
    f"DROP POLICY {BLANK_POLICY} ON {TABLE}",
)
"""The upgrade undone, in reverse: privileges (with their column privileges), then the policies."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
