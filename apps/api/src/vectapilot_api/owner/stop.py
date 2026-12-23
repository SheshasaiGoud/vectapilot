"""`paid-calls|tool-writes disable --all-configured`: the global stop (ledger E5; decided by shesha
2026-12-23, Q-E5-1 to Q-E5-8 each as recommended, and zara's review the same day, Q-B1, Q-S1 and
Q-S2 each (a); ADR 0021 D4 (a), D17 (a) and D11 (a) as amended that day).

The per-business switches (migration 0016, `owner.switches`) set to `disabled` for every business
the corpus manifests name (`deploy.preflight.manifest_businesses`, read by the CLI), never from
the `businesses` table, which FORCE RLS hides from a deployed owner with no business set. Its
coverage is the manifests it was run with: the runbook runs it from `main` and, when the deployed
SHA differs, from a checkout of that SHA too (Q-S1 (a)).

- **One owner transaction and one `owner_audit` row per business**, exactly as the single-business
  command writes them (`audited`; the commands `paid-calls-disable` and `tool-writes-disable`;
  `{}`), on **one engine for the whole loop** (`create_command_engine`: the transport is checked
  once, before any business, and the marker on every connection). No new state: no migration, no
  API change, and every image since PR 10 reads the switch, so the rows hold across a rollback.
- **Bounded** (Q-S2 (a); every number a proposal): each connection attempt within 5 s and each
  statement within 10 s on the client (`CONNECT_TIMEOUT_S`, `COMMAND_TIMEOUT_S`), and the body's
  first statements set `lock_timeout` 2 s and `statement_timeout` 5 s for its transaction
  (`LIMITS`). `audited` is never wrapped in a cancelling timeout: a cancel would skip the
  business's failed row, while these limits raise an error that `audited` records.
- **Sorted order, and a failure does not stop the loop** (a stop should stop as much as it can):
  the business's failed row is written by `audited` (or `AuditUnwritten` says it could not be),
  its line names the error's type and SQLSTATE only, and the next business runs. A re-run is
  idempotent. **Each business's line is handed to `on_result` as it finishes**, so the CLI
  prints it at once (Q-S2 (a)).
- **A `DeploymentMismatch` ends the loop**, unaudited (another environment's database, a marker
  that cannot be read): it is the wrong database for every business. The businesses after it are
  reported as not attempted.
- **A configured business that is not registered** gets its refused row, as the single command
  writes it: it cannot serve (a session needs a registered business), so it does not make the
  stop incomplete [proposal]. **But a run that stopped no business at all is not a stop**
  (zara's B1, Q-B1 (a)): when every configured business is unregistered, the folder or the
  database is the wrong one, and the verdict is `NOTHING STOPPED`, exit 1. On staging and
  production a complete verdict names the unregistered businesses.
- **The database server's time** is read once after the loop (`clock_timestamp()`), after the
  last commit, for the drill's timing [proposal]; a failed read is reported and changes no
  verdict.

**The report** (fixed text, never a URL or a row's value): one line per business as it finishes
(`business_line`); then (`summary`) the "when it acts" sentence once, the server's time, the
**resume block** (an `enable --business` line for exactly the businesses this run changed, and
the ones already disabled named to be left off) and the verdict as the last line. There is no
`enable --all-configured` (Q-E5-3 (a)): a stop that reaches too far only hands off, a resume
that reaches too far spends money.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vectapilot_api.config import Environment
from vectapilot_api.db import DeploymentMismatch, create_command_engine
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.switches import SwitchName
from vectapilot_api.owner.audit import (
    AuditUnwritten,
    Done,
    Refused,
    Transaction,
    audited,
    error_name,
    transactions,
)
from vectapilot_api.owner.switches import COMMANDS, SwitchRefused, SwitchSet, set_switch

CONNECT_TIMEOUT_S: Final = 5.0
"""Each connection attempt, on the client (asyncpg's `timeout`) [proposal; Q-S2 (a)]."""
COMMAND_TIMEOUT_S: Final = 10.0
"""Each statement, on the client (asyncpg's `command_timeout`), the marker's read included
[proposal; Q-S2 (a)]: above `statement_timeout`, so the server's own limit acts first."""
LIMITS: Final[tuple[TextClause, ...]] = (
    text("SET LOCAL lock_timeout = '2s'"),
    text("SET LOCAL statement_timeout = '5s'"),
)
"""The body's first statements, for its transaction only [proposals; Q-S2 (a)]: a row lock held
by another session, or a slow statement, fails this business in seconds instead of hanging the
stop."""
SERVER_TIME: Final = text("SELECT clock_timestamp()")
"""The server's clock now, not the transaction's start: read after the last commit."""
RESUME_PROGRAM: Final = "uv run python -m vectapilot_api.owner"
"""How the runbook runs the owner commands (section 6), for the resume block's lines."""
NEXT_STEP: Final[dict[SwitchName, str]] = {
    "paid_calls": "re-run it, then deactivate the keys (runbook 7.4)",
    "tool_writes": "re-run it; until it passes, their confirms can still write (runbook 7)",
}
"""The verdict's next step when a business failed. Key deactivation stops model calls only: a
confirm calls no model, so it is never the advice for `tool_writes`."""
REFUSED_NEXT_STEP: Final[dict[SwitchName, str]] = {
    "paid_calls": (
        "fix what the refusal names, then re-run; else deactivate the keys (runbook 7.4)"
    ),
    "tool_writes": (
        "fix what the refusal names, then re-run; until then their confirms can still write"
        " (runbook 7)"
    ),
}
"""The next step after a refusal (zara's N2): a plain re-run would be refused again."""
LAST_RUNG: Final[dict[SwitchName, str]] = {"paid_calls": "runbook 7.4", "tool_writes": "runbook 7"}
"""Where the stop ladder goes when this command cannot stop anything."""


@dataclass(frozen=True)
class BusinessStop:
    """What the stop did for one business."""

    business_id: BusinessId
    outcome: SwitchSet | None
    """`CHANGED`, `UNCHANGED` (already disabled) or `UNREGISTERED`; None when it failed."""
    failure: str | None = None
    """Why it failed, as fixed text: the error's type and SQLSTATE, or `AuditUnwritten`'s or
    `SwitchRefused`'s own text. Never an error's message."""


OnResult = Callable[[BusinessStop], None]
"""Told each business's result as soon as it is known (the CLI prints it, flushed)."""


@dataclass(frozen=True)
class StopRun:
    """One run of the stop over `configured` (sorted)."""

    configured: tuple[BusinessId, ...]
    results: tuple[BusinessStop, ...]
    """In `configured`'s order; shorter than it only when `refused` ended the loop."""
    refused: str | None = None
    """A `DeploymentMismatch`'s fixed text: the loop ended there, nothing more was written."""
    server_time: datetime | None = None
    time_failure: str | None = None
    """Why the server's time could not be read (type and SQLSTATE only)."""

    def not_attempted(self) -> tuple[BusinessId, ...]:
        return self.configured[len(self.results) :]

    def not_stopped(self) -> int:
        failed = sum(1 for result in self.results if result.outcome is None)
        return failed + len(self.not_attempted())

    def stopped(self) -> int:
        """Registered businesses whose switch is now disabled (changed now, or already)."""
        kept = (SwitchSet.CHANGED, SwitchSet.UNCHANGED)
        return sum(1 for result in self.results if result.outcome in kept)

    def complete(self) -> bool:
        """No refusal, every business stopped or unregistered, and at least one stopped
        (Q-B1 (a): a run that stopped nothing is the wrong folder or the wrong database)."""
        return self.refused is None and self.not_stopped() == 0 and self.stopped() > 0


Apply = Callable[[AsyncConnection, BusinessId], Awaitable[SwitchSet]]
"""Set one business's switch to `disabled` on its own transaction's connection."""
Clock = Callable[[], Awaitable[datetime]]
"""The database server's time."""


def _body(
    apply: Apply, business_id: BusinessId
) -> Callable[[AsyncConnection], Awaitable[Done[SwitchSet] | Refused[SwitchSet]]]:
    async def body(connection: AsyncConnection) -> Done[SwitchSet] | Refused[SwitchSet]:
        for limit in LIMITS:
            await connection.execute(limit)
        outcome = await apply(connection, business_id)
        if outcome is SwitchSet.UNREGISTERED:
            return Refused(outcome)  # rolled back, then its refused row
        return Done(outcome)

    return body


async def stop_each(
    transaction: Transaction,
    businesses: Sequence[BusinessId],
    *,
    actor: str,
    name: SwitchName,
    clock: Clock,
    apply: Apply | None = None,
    on_result: OnResult | None = None,
) -> StopRun:
    """Disable `name` for each of `businesses`, sorted, each in its own audited transaction,
    telling `on_result` each result as it is known (module docstring). `apply` stands in for
    `set_switch` in tests."""
    command = COMMANDS[(name, "disabled")]

    async def disable(connection: AsyncConnection, business_id: BusinessId) -> SwitchSet:
        return await set_switch(connection, business_id, name, "disabled")

    one: Apply = apply or disable
    configured = tuple(sorted(set(businesses)))
    results: list[BusinessStop] = []
    for business_id in configured:
        try:
            outcome = await audited(
                transaction,
                business_id=business_id,
                command=command,
                actor=actor,
                body=_body(one, business_id),
                refusals=(SwitchRefused,),  # its own guard: audited as refused
            )
        except DeploymentMismatch as mismatch:
            return StopRun(configured, tuple(results), refused=str(mismatch))
        except (AuditUnwritten, SwitchRefused) as error:  # fixed texts
            result = BusinessStop(business_id, None, str(error))
        except Exception as error:  # audited as failed; a cancel is not an Exception
            result = BusinessStop(business_id, None, error_name(error))
        else:
            result = BusinessStop(business_id, outcome)
        results.append(result)
        if on_result is not None:
            with contextlib.suppress(OSError):  # a closed terminal must not end the stop
                on_result(result)
    try:
        now = await clock()
    except Exception as error:  # the stop is done or not: the time changes no verdict
        return StopRun(configured, tuple(results), time_failure=error_name(error))
    return StopRun(configured, tuple(results), server_time=now)


async def server_time(engine: AsyncEngine) -> datetime:
    """The database server's time now (`SERVER_TIME`), on a connection of its own."""
    async with engine.connect() as connection:
        value = await connection.scalar(SERVER_TIME)
    if not isinstance(value, datetime):
        raise TypeError("the server's time is not a timestamp")
    return value


async def stop_with_owner(
    url: str,
    businesses: Sequence[BusinessId],
    environment: Environment,
    *,
    actor: str,
    name: SwitchName,
    on_result: OnResult | None = None,
) -> StopRun:
    """`stop_each` on one owner engine, which checks the URL's transport before it exists (an
    `InsecureTransport` propagates, nothing attempted, as from every owner command), the
    database's marker on every connection (a `refused` run), and bounds each connection and
    statement (`CONNECT_TIMEOUT_S`, `COMMAND_TIMEOUT_S`)."""
    engine = create_command_engine(
        url,
        environment=environment,
        connect_timeout_s=CONNECT_TIMEOUT_S,
        command_timeout_s=COMMAND_TIMEOUT_S,
    )

    async def clock() -> datetime:
        return await server_time(engine)

    try:
        return await stop_each(
            transactions(engine),
            businesses,
            actor=actor,
            name=name,
            clock=clock,
            on_result=on_result,
        )
    finally:
        await engine.dispose()


GlobalStop = Callable[[str, Sequence[BusinessId], Environment, str, SwitchName, OnResult], StopRun]
"""(the owner's URL, the configured businesses, the environment, the actor, the switch, the
per-business callback) -> the run. The CLI's seam for `run_global_stop`."""


def run_global_stop(
    url: str,
    businesses: Sequence[BusinessId],
    environment: Environment,
    actor: str,
    name: SwitchName,
    on_result: OnResult,
) -> StopRun:
    return asyncio.run(
        stop_with_owner(url, businesses, environment, actor=actor, name=name, on_result=on_result)
    )


_LINES: Final[dict[SwitchSet, str]] = {
    SwitchSet.CHANGED: "now disabled (owner_audit row written)",
    SwitchSet.UNCHANGED: "already disabled, nothing changed (owner_audit row written)",
    SwitchSet.UNREGISTERED: (
        "not registered: it cannot serve, nothing to stop (owner_audit refused row written)"
    ),
}


def business_line(result: BusinessStop, *, group: str) -> str:
    """One business's line. A failure says "failed", never "nothing changed" (zara's N4): a
    commit in flight may have landed, and a re-run shows its state."""
    label = f"{group} disable"
    if result.outcome is None:
        return f"{label}: {result.business_id}: failed: {result.failure} (a re-run shows its state)"
    return f"{label}: {result.business_id}: {_LINES[result.outcome]}"


def summary(
    run: StopRun, *, group: str, name: SwitchName, takes_effect: str, deployed: bool
) -> list[str]:
    """The lines after the per-business ones, the verdict last (module docstring). `group` is the
    CLI's (`paid-calls`, `tool-writes`); `takes_effect` the stop's "when it acts" sentence;
    `deployed` whether the verdict names unregistered businesses."""
    label = f"{group} disable"
    lines: list[str] = []
    if run.refused is not None:
        lines.append(f"{label} refused: {run.refused}")
        lines.extend(
            f"{label}: {business_id}: not attempted, nothing changed"
            for business_id in run.not_attempted()
        )
    if run.stopped():
        lines.append(takes_effect)
    if run.server_time is not None:
        lines.append(
            "database time after the last commit:"
            f" {run.server_time.isoformat(timespec='milliseconds')}"
        )
    elif run.time_failure is not None:
        lines.append(f"database time after the last commit: not read ({run.time_failure})")
    lines.extend(_resume_block(run, group=group, name=name))
    lines.append(verdict(run, name=name, deployed=deployed))
    return lines


def _resume_block(run: StopRun, *, group: str, name: SwitchName) -> list[str]:
    changed = [r.business_id for r in run.results if r.outcome is SwitchSet.CHANGED]
    already = [r.business_id for r in run.results if r.outcome is SwitchSet.UNCHANGED]
    lines: list[str] = []
    if changed:
        lines.append(
            f"To resume {name}: one business at a time, only those you mean to resume (this run"
            " changed them; keep this list):"
        )
        lines.extend(
            f"  {RESUME_PROGRAM} {group} enable --business {business_id}" for business_id in changed
        )
    else:
        lines.append(f"To resume {name}: nothing to resume from this run (it changed no business)")
    if already:
        lines.append(
            "Already disabled before this run: leave them off, unless an earlier run of the stop"
            " listed them to resume:"
        )
        lines.extend(f"  {business_id}" for business_id in already)
    return lines


def verdict(run: StopRun, *, name: SwitchName, deployed: bool) -> str:
    """The last line: complete; `INCOMPLETE` with how many are not stopped and the next step;
    or `NOTHING STOPPED` when every configured business is unregistered (Q-B1 (a))."""
    total = len(run.configured)
    if run.refused is not None or run.not_stopped():
        step = REFUSED_NEXT_STEP[name] if run.refused is not None else NEXT_STEP[name]
        return (
            f"global stop: INCOMPLETE: {name} not disabled for {run.not_stopped()} of {total}"
            f" configured businesses; {step}"
        )
    if not run.stopped():
        return (
            f"global stop: NOTHING STOPPED: none of the {total} configured businesses is"
            f" registered in this database (wrong --corpus-dir or database?); {LAST_RUNG[name]}"
        )
    changed = sum(1 for r in run.results if r.outcome is SwitchSet.CHANGED)
    already = sum(1 for r in run.results if r.outcome is SwitchSet.UNCHANGED)
    unregistered = [r.business_id for r in run.results if r.outcome is SwitchSet.UNREGISTERED]
    named = f": {', '.join(unregistered)}" if deployed and unregistered else ""
    return (
        f"global stop: {name} disabled for every configured business ({total}: {changed} changed,"
        f" {already} already, {len(unregistered)} not registered{named})"
    )
