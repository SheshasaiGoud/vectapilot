"""A resolved decision hand-off always carries its label (ADR 0019, M8 PR 3, part 3a; noah's PR 2
review, the plan's optional CHECK).

M11's escalation precision counts labelled decision hand-offs a turn made (`origin = 'turn'`, a
reason outside the system set). Migration 0009 already refuses a label where none belongs (on a
system reason, a button press, or a row that is not resolved). This CHECK adds the other half: a
resolved decision row a turn made **must** carry a label, so "unlabelled resolved decision rows"
is provably 0, by the database's own rule, whatever a later route does:

    CHECK (status <> 'resolved' OR origin <> 'turn' OR reason IN (<system reasons>)
           OR staff_label IS NOT NULL)

Together with 0009's `LABEL_CHECK`, a resolved row has a label exactly when it is a decision a
turn made. The resolve (`staff.handoffs.RESOLVE`) checks the same rule against the row in its own
`UPDATE` (a claimed row can still be raised by S17, which can turn a system row into a decision
row), so the route answers a typed 422 before this CHECK would refuse the statement.

No row breaks it today: no route resolved a hand-off before this migration (PR 3 adds the first),
and the constraint is validated when added, so an older database with such a row stops the
upgrade instead of hiding it.

**Checks mirror the code** (written out here, as 0009: migrations are frozen in time;
tests/test_migrations.py compares the system set with `staff.handoffs.SYSTEM_REASONS` and with
0009's `SYSTEM_REASONS`).

**The downgrade** drops the constraint only; no row changes.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-30
"""

from collections.abc import Sequence
from typing import Final

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM_REASONS: Final = (
    "agent_error",
    "budget",
    "guard_error",
    "guard_output",
    "guards_not_configured",
    "invalid_model_output",
    "model_unavailable",
    "not_configured",
    "not_covered_language",
    "proposal_not_stored",
    "router_failed",
    "safety_floor_off",
    "step_cap",
    "tool_failure",
    "turn_timeout",
)
"""`tooleval.metrics.INFRASTRUCTURE_HANDOFF_REASONS`, sorted (migration 0009's copy)."""
CONSTRAINT: Final = "handoffs_decision_label_at_resolve"


def _one_of(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


LABEL_REQUIRED: Final = (
    f"status <> 'resolved' OR origin <> 'turn' OR reason IN ({_one_of(SYSTEM_REASONS)})"
    " OR staff_label IS NOT NULL"
)

UPGRADE: Final = (f"ALTER TABLE handoffs ADD CONSTRAINT {CONSTRAINT} CHECK ({LABEL_REQUIRED})",)
DOWNGRADE: Final = (f"ALTER TABLE handoffs DROP CONSTRAINT {CONSTRAINT}",)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
