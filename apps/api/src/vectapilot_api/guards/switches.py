"""The per-business switches, `business_switches` (migration 0016; M10 PR 10, ADR 0021 D17 (a)).

Two switches per business, each `enabled` or `disabled`, written only by the owner
(`python -m vectapilot_api.owner paid-calls|tool-writes enable|disable --business <id>`, audited
in `owner_audit`) and read by the app role under RLS:

- **`paid_calls`**: whether the business's guarded routes may make a paid call at all (a model
  step, the router's fallback, an answer, an embedding). Read before every budget reservation
  through `guards.paid_calls`, cached for a bounded time [proposal]. Disabled: a hand-off with
  the business's guidance and no provider call.
- **`tool_writes`**: whether a confirm may write (D17, leo M2). Read inside the confirm's own
  transaction after the action lock, never cached (`actions.confirm`, which keeps its own copy of
  `READ_TOOL_WRITES` and of `is_enabled`'s rule: `actions/` never imports this package, G13; a
  test compares them). Disabled: the action is finished as `failed` with `writes_disabled`, no
  write row, one `tool_audit` row.

**No row means enabled** [proposal, shesha to confirm]: the switches are kill switches, so a
business nobody switched off behaves exactly as before this migration. Every other control
(the day's budget, `api_allow_paid_llm`, the provider's spend limit) still applies.

This module holds the closed vocabulary and the app role's read statements only; the owner's
write is `owner.switches`. Nothing here logs.
"""

from typing import Final, Literal

from sqlalchemy import text

TABLE: Final = "business_switches"
SwitchName = Literal["paid_calls", "tool_writes"]
"""Migration 0016's switch columns, in its order (a test compares)."""
SwitchValue = Literal["enabled", "disabled"]
"""Migration 0016's CHECK on each switch column, in its order (a test compares)."""
ENABLED: Final = "enabled"
DISABLED: Final = "disabled"

READ_PAID_CALLS: Final = text(
    "SELECT business_id, paid_calls FROM business_switches WHERE business_id = :business_id"
)
"""The app role's read of one business's `paid_calls` (under RLS and its own clause)."""
READ_TOOL_WRITES: Final = text(
    "SELECT business_id, tool_writes FROM business_switches WHERE business_id = :business_id"
)
"""The app role's read of one business's `tool_writes`, inside the confirm's transaction."""


def is_enabled(value: object) -> bool:
    """A switch read from the database: True for `enabled` or no row (None), False for
    `disabled`. Any other value (impossible under the CHECK) is False: fail closed."""
    return value is None or value == ENABLED
