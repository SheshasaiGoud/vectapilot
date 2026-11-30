"""Extraction review decisions, append-only, under forced row-level security (ADR 0019, M8 PR 3,
part 3b; ADR 0017 E7, E10; migration M8-c of the plan).

M6 stores the review queue and does not work it: the app role cannot UPDATE `extraction_fields`
(migration 0007: "M8's review decisions get their own migration"). One table:

- `extraction_reviews`: one row per staff decision on one field of one extraction: `confirmed`
  (the stored value, or its absence, is right), `corrected` (the right value is `value`),
  `rejected` (the stored value is wrong and the reviewer gives none) or `withdrawn` (the field's
  current decision is taken back: the field is undecided again, ananya's PR 3 review), who
  decided (a staff member of the same business) and when. **Append-only**: the latest row per
  field wins, a change of mind is a new row, and an undo is a `withdrawn` row [proposal].
  "Latest" is `decided_at`, the database's `clock_timestamp()` when the row was written (not the
  transaction's start, so two decisions in one transaction still order), then `id`.

**Isolation, as 0006-0009.** A non-null `business_id` leads the primary key, RLS ENABLED and
FORCED, the one `business_isolation` policy. The id is a uuid the database draws. Both
references are composite foreign keys that pair the business (foreign-key checks ignore RLS):
the field, `(business_id, extraction_id, field)` into `extraction_fields` **`ON DELETE CASCADE`**,
so the owner's purge of expired extractions (`python -m vectapilot_api.extraction purge`, one
statement on `extractions`) still works and takes the decisions with their fields; and the staff
member, `(business_id, decided_by)` into `staff_users` (no cascade: staff rows are never deleted
by the app, and the owner deletes children first).

**Hidden when the parent extraction expires (E10, 0007's pattern).** A restrictive `SELECT`
policy for the app role, `hidden_at_expiry`, with an `EXISTS` on the parent extraction, so a
decision is visible exactly while its extraction is: one expiry, never two that could disagree.

**Written only on a field of a live extraction, and `confirmed` only on one in review**
[proposal]: a restrictive `INSERT` policy for the app role, `decided_on_a_live_field`, whose
`WITH CHECK` requires the field's extraction to be unexpired and, for `confirmed`, the field to be
in `review`, by the database's own rule. An accepted or absent field takes `corrected`,
`rejected` or `withdrawn` (ananya's PR 3 review): a wrong accepted value or a wrongly absent
field is ADR 0017's silent error, the routing mistake that matters most, and its correction is
the most useful eval candidate. Nobody needs to confirm such a field, so it cannot be. The
route's statement (`staff.extractions.DECIDE`) carries the same conditions in its `SELECT`, so it
inserts nothing rather than being refused; the policy is the second fence for any later
statement.

**Grants, least privilege (S12).** `SELECT`, and `INSERT` on named columns only: never the id or
`decided_at` (the database's). No `UPDATE`, `DELETE` or `TRUNCATE`: a decision is never changed or
removed by the app (append-only), only the owner's purge removes rows, through the cascade.

**Checks mirror the code** (written out here: migrations are frozen in time;
tests/test_migrations.py compares them with `vectapilot_api.staff.extractions` and with 0007):
the decisions, the field's name (0007's snake case), a corrected value's bound (0007's
`VALUE_MAX`, the longest stored value), and a value exactly on a `corrected` row.

**The downgrade** drops the table (its policies, grants and index go with it). It deletes every
decision: tested only inside a rolled-back transaction (`tests/test_migrations.py`), never run on
a database whose rows matter.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-30
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
CURRENT_BUSINESS: Final = "nullif(current_setting('app.business_id', true), '')"

TABLE: Final = "extraction_reviews"
DECISIONS: Final = ("confirmed", "corrected", "rejected", "withdrawn")
"""`staff.extractions.Decision`, in its order."""
CONFIRMED: Final = "confirmed"
CORRECTED: Final = "corrected"
SNAKE: Final = "^[a-z][a-z0-9]*(_[a-z0-9]+)*$"
"""Migration 0007's `SNAKE` (a field's name)."""
SNAKE_LENGTH: Final = (2, 40)
"""Migration 0007's `SNAKE_LENGTH`."""
VALUE_MAX: Final = 200
"""Migration 0007's `VALUE_MAX` (`service.STORED_VALUE_MAX`): a corrected value is no longer than
the longest value the extraction could have stored."""
REVIEW_STATUS: Final = "review"
"""Migration 0007's field status a `confirmed` decision may be written on."""


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _snake(column: str) -> str:
    low, high = SNAKE_LENGTH
    return f"{column} ~ '{SNAKE}' AND length({column}) BETWEEN {low} AND {high}"


# One statement per op.execute: asyncpg sends each through the extended protocol, which takes one.
CREATE_TABLE: Final = f"""
    CREATE TABLE {TABLE} (
        business_id text NOT NULL REFERENCES businesses (business_id),
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        extraction_id uuid NOT NULL,
        field text NOT NULL CHECK ({_snake("field")}),
        decision text NOT NULL CHECK (decision IN ({_one_of(DECISIONS)})),
        value text CHECK (length(value) BETWEEN 1 AND {VALUE_MAX}),
        decided_by uuid NOT NULL,
        decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (business_id, id),
        FOREIGN KEY (business_id, extraction_id, field)
            REFERENCES extraction_fields (business_id, extraction_id, field) ON DELETE CASCADE,
        FOREIGN KEY (business_id, decided_by) REFERENCES staff_users (business_id, id),
        CHECK ((decision = '{CORRECTED}') = (value IS NOT NULL))
    )
    """
# The latest decision per field (the review routes and the export), `business_id` first.
CREATE_INDEX: Final = (
    f"CREATE INDEX extraction_reviews_latest ON {TABLE}"
    " (business_id, extraction_id, field, decided_at DESC, id DESC)"
)

INSERT_COLUMNS: Final = ("business_id", "extraction_id", "field", "decision", "value", "decided_by")
"""Never `id` or `decided_at`: the database draws the id and its clock sets the time."""

GRANTS: Final = (
    f"GRANT SELECT ON {TABLE} TO {APP_ROLE}",
    f"GRANT INSERT ({', '.join(INSERT_COLUMNS)}) ON {TABLE} TO {APP_ROLE}",
)

EXPIRY_POLICY: Final = "hidden_at_expiry"
PARENT_NOT_EXPIRED: Final = (
    "EXISTS (SELECT 1 FROM extractions e WHERE e.business_id = extraction_reviews.business_id"
    " AND e.id = extraction_reviews.extraction_id AND e.expires_at > now())"
)
"""Migration 0007's pattern: a decision is visible only while its extraction is."""
INSERT_POLICY: Final = "decided_on_a_live_field"
FIELD_ON_LIVE_EXTRACTION: Final = (
    "EXISTS (SELECT 1 FROM extraction_fields f JOIN extractions e"  # noqa: S608 (constants only)
    " ON e.business_id = f.business_id AND e.id = f.extraction_id"
    " WHERE f.business_id = extraction_reviews.business_id"
    " AND f.extraction_id = extraction_reviews.extraction_id"
    " AND f.field = extraction_reviews.field"
    f" AND (extraction_reviews.decision <> '{CONFIRMED}' OR f.status = '{REVIEW_STATUS}')"
    " AND e.expires_at > now())"
)
"""[proposal] A decision is written only on a field of a live extraction, and `confirmed` only on
a field in review."""
POLICIES: Final = (
    f"CREATE POLICY {EXPIRY_POLICY} ON {TABLE} AS RESTRICTIVE FOR SELECT TO {APP_ROLE}"
    f" USING ({PARENT_NOT_EXPIRED})",
    f"CREATE POLICY {INSERT_POLICY} ON {TABLE} AS RESTRICTIVE FOR INSERT TO {APP_ROLE}"
    f" WITH CHECK ({FIELD_ON_LIVE_EXTRACTION})",
)


def row_security(table: str) -> tuple[str, ...]:
    """0002's three statements for one table: RLS on, forced, and the one business policy."""
    return (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY business_isolation ON {table}"
        f" USING (business_id = {CURRENT_BUSINESS})"
        f" WITH CHECK (business_id = {CURRENT_BUSINESS})",
    )


UPGRADE: Final = (CREATE_TABLE, CREATE_INDEX, *row_security(TABLE), *POLICIES, *GRANTS)
DOWNGRADE: Final = (f"DROP TABLE {TABLE}",)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
