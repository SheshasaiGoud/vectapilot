"""A hand-off's network key, for grouping an urgent-queue flood (ledger N5, decided by shesha
2026-12-18, Q-N5-1 to Q-N5-6 as recommended; D19 (b), zara's PR 9 review; ADR 0009, 0019).

One nullable column, `handoffs.client_group`: 16 hex characters of
`guards.clients.ClientHasher.network_key` (an HMAC of the customer's IPv4 address or IPv6 /48
under the limiter's hourly in-memory key, domain-separated), written once at insert by the
widget routes, after the guarded response, or NULL (no IP client, or any failure: I1). The staff
queue orders each rank by a hand-off's place among its network's unresolved items
(`staff.handoffs`, fair order, every row kept), so a flood from one network cannot push another
network's urgent item off page 1. The key is never
sent, logged, traced, exported or counted (Q-N5-1 (a)); it links one network's rows of one hour
only, and nothing can reverse it once the process's key is gone.

- **The column** (`COLUMN`): `text`, NULL allowed, a named CHECK (`CHECK_NAME`) of exactly 16
  lowercase hex characters (`GROUP_PATTERN`, `guards.clients.CLIENT_GROUP_PATTERN`; a test
  compares). Adding a nullable column without a default changes no row and rewrites nothing,
  but Postgres checks a new CHECK against every existing row (a scan of `handoffs`, never a
  rewrite; all NULL, so it cannot fail) under the table's ACCESS EXCLUSIVE lock, **which the
  migration holds until it commits, through the index build below** (zara's re-review N5): every
  read of `handoffs` (the staff queue, the widget's polls) and every write waits meanwhile, and a
  hand-off stored past `handoff_store_timeout_seconds` (2 s) is `queued: false` with no row
  (runbook 4.5, zara N4). The wait for that lock is bounded (`LOCK_TIMEOUT`, 2 s [proposal]): the
  upgrade fails rather than queue every reader behind a long one.
- **The app role: INSERT, never UPDATE** (`APP_GRANTS`). 0009's grants on `handoffs` are per
  column, so a new column has no privilege until one is granted here: INSERT on it, and no UPDATE,
  so S17's raise (`INSERT ... ON CONFLICT DO UPDATE`, which never names it) keeps the row's first
  key and no app statement can move a row between groups.
- **No index on the key** (zara N2, measured 2026-12-18, and again 2026-12-20). The draft's
  partial index on `(business_id, client_group, created_at, id)` served one statement only,
  `URGENT_BURST` with every row under one key, and saved 0.6 ms there (8.4 against 9.0 ms, median
  of 21) and nothing on the page (93 against 94 ms, median of 9) at 20,000 unresolved urgent rows.
  The cost redesign's partial index on `(business_id, client_group, rank, created_at, id)` was
  read by no plan of the fair statement at 259,200 rows (the window sorts instead), so it is not
  created either.
- **One index, for the arrival order** (`CREATE_INDEX`, N5's cost redesign, shesha 2026-12-19):
  `handoffs_queue_arrival` on `(business_id, rank, created_at, id)`, the rank as the queue's own
  expression (`RANK_EXPRESSION`, pinned equal to `staff.handoffs.RANK_SQL`). The queue falls
  back to the order before N5 when its fair read passes its budget (`staff.handoffs`), and reads
  that page and its marks from this index (an index scan of the page's rows, 0.1 to 0.3 ms by
  `EXPLAIN (ANALYZE, BUFFERS)` at 259,200 rows: the plan's N5 "Built"). It names no key. Built
  inside the migration's transaction (not `CONCURRENTLY`), while the column's ACCESS EXCLUSIVE
  lock is still held: reads and writes of `handoffs` wait for the build (runbook 4.5).
- **The key is blanked with the text at expiry** (Q-N5-3 (a)), by both purges: the owner's
  `staff purge-handoffs` and the scheduled purge as `vectapilot_purge` (`staff.purge`). So:
  - `PURGE_GRANTS`: UPDATE on the column for `vectapilot_purge` (its SET names it), and no SELECT
    (its statement's WHERE never reads it; a policy expression is not checked against column
    privileges);
  - `POLICY_UPGRADE`: 0018's `purge_blanks_expired_text` altered in place (`ALTER POLICY`, no
    window without it): its `USING` becomes expired **and holding text or a key** (`HOLDS`), so
    a row the previous release blanked but whose key is left is still reached, and a second run
    still changes nothing.
- **R4, kept by shesha 2026-12-18 on zara's review** (the plan's §2 had left it to her): the
  `WITH CHECK` stays 0018's (`BLANKED_0018`, the four text columns NULL) and **leaves the key
  free**, instead of also requiring `client_group IS NULL`. Why: the previous release's scheduled
  purge sends 0018's statement, which never names the key; under a `WITH CHECK` that requires
  it NULL, every expired row holding a key would refuse that statement (42501), and the whole
  business's purge (deletes included, one transaction) would roll back on every run until the
  rollback ended.
  With the key free, the previous release's purge still blanks the text; it leaves the key (an
  expired row no app path reads: the app role's `hidden_at_expiry` hides it, and the queue writes
  `expires_at > now()` itself), and this release's purge NULLs it after the roll-forward. The cost,
  stated: the purge role could write a 16-hex value (the column's CHECK) into the key of an
  expired row it reaches, beside a full blank of the text; it still cannot keep or write text,
  reach an unexpired row, or read anything but the key and expiry columns 0018 grants. The
  previous release's purge also counts, on each run, the expired rows whose key it left (it
  changes nothing on them). The contract step is ledgered (N15): once no rollback can reach a
  release older than 0019 (after PR 17's rollback drill), a new migration adds `client_group IS
  NULL` to the `WITH CHECK`, restoring 0018's blank-only rule at no cost (this release's purge
  NULLs the key); `tests/test_migration_0019.py`'s stated-cost test turns red then.

**Safe with the previous release: yes** (R4). It never names the column: its inserts leave it NULL
(a group of one: today's order, I5), its reads never select it, and its purge still runs (above).

**The downgrade** restores 0018's policy exactly (`POLICY_DOWNGRADE`, 0018's own `USING` and
`WITH CHECK`, written out again: migrations are frozen in time; a test compares them with 0018's
`POLICIES`), revokes both column grants and drops the column (its CHECK with it).
It forgets every stored key: local, test and ci only (R4: a marked database is never downgraded,
`db_provision.migration_guard`).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-18
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE: Final = "vectapilot_app"
PURGE_ROLE: Final = "vectapilot_purge"
"""Written out here (migrations are frozen in time); tests check they equal `db`'s."""
TABLE: Final = "handoffs"
COLUMN: Final = "client_group"
CHECK_NAME: Final = "handoffs_client_group_form"
BLANK_POLICY: Final = "purge_blanks_expired_text"
"""0018's blank policy, altered here and restored by the downgrade."""

# ── Frozen at 0019: a change to a value below is a NEW migration. ────────────────────────────

GROUP_PATTERN: Final = "^[0-9a-f]{16}$"
"""`guards.clients.CLIENT_GROUP_PATTERN`, anchored."""
TEXT_COLUMNS: Final = ("message_masked", "guidance_shown", "reply")
"""0018's `TEXT_COLUMNS`: S11's text columns."""
BLANKED_0018: Final = (
    "message_masked IS NULL AND guidance_shown IS NULL AND reply IS NULL AND replied_at IS NULL"
)
"""0018's `WITH CHECK` (`BLANKED`), kept (R4, module docstring)."""
HOLDS_0018: Final = (
    "(message_masked IS NOT NULL OR guidance_shown IS NOT NULL OR reply IS NOT NULL)"
)
"""0018's `HOLDS_TEXT`, restored by the downgrade."""
RANK_EXPRESSION: Final = (
    "(CASE WHEN priority = 'urgent' THEN 0"
    " WHEN (reason IN ('guard_error', 'guards_not_configured', 'not_covered_language')) THEN 1"
    " WHEN priority = 'high' THEN 2 WHEN priority = 'normal' THEN 3 END)"
)
"""The staff queue's rank (`staff.handoffs.RANK_SQL` at 0019; a test pins them equal): Postgres
uses an expression index only for the same expression, so a change of the rank rule is a new
migration that rebuilds the index below."""

# ── End of the frozen values. ────────────────────────────────────────────────────────────────

EXPIRED: Final = "expires_at < now()"
HELD_COLUMNS: Final = (*TEXT_COLUMNS, COLUMN)
"""What a purge removes and a row may still hold: the text, and now the key."""
HOLDS: Final = "(" + " OR ".join(f"{column} IS NOT NULL" for column in HELD_COLUMNS) + ")"
"""The row still holds text or a key (`staff.purge.HOLDS`; a test compares)."""

ADD_COLUMN: Final = (
    f'ALTER TABLE {TABLE} ADD COLUMN {COLUMN} text COLLATE "C"'
    f" CONSTRAINT {CHECK_NAME} CHECK ({COLUMN} ~ '{GROUP_PATTERN}')"
)
"""`COLLATE "C"`: the key is 16 hex characters, so byte order is the only order it needs (the
queue's window partitions by it and the burst count sorts by it, module docstring)."""
ARRIVAL_INDEX: Final = "handoffs_queue_arrival"
CREATE_INDEX: Final = (
    f"CREATE INDEX {ARRIVAL_INDEX} ON {TABLE} (business_id, {RANK_EXPRESSION}, created_at, id)"
)
"""The arrival order's index (module docstring): the fallback reads a page and its marks in
(rank, age) order from it, in a time that does not grow with the queue."""
APP_GRANTS: Final = (f"GRANT INSERT ({COLUMN}) ON {TABLE} TO {APP_ROLE}",)
PURGE_GRANTS: Final = (f"GRANT UPDATE ({COLUMN}) ON {TABLE} TO {PURGE_ROLE}",)
POLICY_UPGRADE: Final = (
    f"ALTER POLICY {BLANK_POLICY} ON {TABLE}"
    f" USING ({EXPIRED} AND {HOLDS}) WITH CHECK ({BLANKED_0018})"
)
POLICY_DOWNGRADE: Final = (
    f"ALTER POLICY {BLANK_POLICY} ON {TABLE}"
    f" USING ({EXPIRED} AND {HOLDS_0018}) WITH CHECK ({BLANKED_0018})"
)
"""0018's policy exactly (its `USING` and `WITH CHECK`; its name, command, role and RESTRICTIVE
are never changed by `ALTER POLICY`)."""

LOCK_TIMEOUT: Final = "SET LOCAL lock_timeout = '2s'"
"""How long the upgrade waits for `handoffs`' lock before it fails instead [proposal: 2 s, the
store's own bound, zara's re-review N5]: while `ADD COLUMN` waits for its ACCESS EXCLUSIVE lock
(behind a long reader such as the scheduled purge), every later reader and writer queues behind
it, so an unbounded wait would stop the queue and every hand-off store. A failed wait rolls the
whole migration run back (one transaction, `db_provision.migration_guard`); it can be run again."""
LOCK_TIMEOUT_DEFAULT: Final = "SET LOCAL lock_timeout TO DEFAULT"
"""Back to the default for the rest of the run's one transaction (a later migration's steps)."""

UPGRADE: Final = (
    LOCK_TIMEOUT,
    ADD_COLUMN,
    CREATE_INDEX,
    *APP_GRANTS,
    *PURGE_GRANTS,
    POLICY_UPGRADE,
    LOCK_TIMEOUT_DEFAULT,
)
DOWNGRADE: Final = (
    POLICY_DOWNGRADE,
    f"REVOKE UPDATE ({COLUMN}) ON {TABLE} FROM {PURGE_ROLE}",
    f"REVOKE INSERT ({COLUMN}) ON {TABLE} FROM {APP_ROLE}",
    f"DROP INDEX {ARRIVAL_INDEX}",
    f"ALTER TABLE {TABLE} DROP COLUMN {COLUMN}",
)
"""The upgrade undone, in reverse: the policy first (it names the column), then the grants, the
index, and the column with its CHECK."""


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
