"""The app role may read the schema's revision (`alembic_version`), for the API's startup schema
check (M10 PR 7; ADR 0021 D9 (a), R4).

The API connects as `vectapilot_app` and never as the owner (ADR 0009), so it can only compare the
database's revision with its own migration history (`deploy.schema.SCHEMA_HISTORY`) if that role
may read the one-row table Alembic keeps it in:

- **SELECT only**, on `alembic_version` alone: no INSERT, UPDATE, DELETE or TRUNCATE, so the app
  role still cannot change the revision; only `alembic`, as the owner, writes it.
- **Nothing tenant-related.** The table holds one revision id (`version_num`) and no
  `business_id`, so it needs no row-level security: every business's API reads the same schema.
  The canary suite finds business tables by their `business_id` column and skips this one, as it
  skips every table without one.
- **Unqualified, as Alembic names it.** `env.py` sets no `version_table_schema`, so Alembic
  creates the table in the owner's default schema (`public`); the API reads it the same way.

**Before this migration** the app role gets SQLSTATE 42501 on the read: the startup check takes
that as a database behind this image's head (`deploy.schema.read_schema_revision`), which it is.

**Safe with the previous release: yes** (R4). The previous release never reads `alembic_version`;
a grant it does not use changes nothing for it.

**The downgrade** revokes the grant. Local, test and ci only (R4: a marked database is never
downgraded, `db_provision.migration_guard`).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-11
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
VERSION_TABLE: Final = "alembic_version"

# Written out (S608 reads an f-string with SELECT as a query built from input); a test compares
# them with `APP_ROLE` and `VERSION_TABLE`.
UPGRADE: Final = ("GRANT SELECT ON alembic_version TO vectapilot_app",)
DOWNGRADE: Final = ("REVOKE SELECT ON alembic_version FROM vectapilot_app",)
"""The upgrade undone."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
