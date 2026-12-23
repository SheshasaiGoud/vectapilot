"""The owner's audit log, `owner_audit` (migration 0015; M10 PR 8, ADR 0021 D11 (a), leo M4).

One metadata-only row per owner command, mirroring `tool_audit`'s W12:

- **A success row in the command's own transaction** (`audited`): the command's statements and
  its row commit together, or neither does.
- **A refusal or failure row in a short transaction of its own, after the rollback**
  (`record_alone`). A refusal is the database answering "no" (no enabled member, no member left
  to disable: the body returns `Refused`), a command's own guard refusing inside its transaction
  (one of `audited`'s `refusals`: `SandboxRefused`, `PurgeRefused`, `RegisterRefused`), or a
  command refused by its environment before it ran (`record_refusal`: `export-candidates` on
  staging, the sandbox reset in production). A failure is any other exception. If that insert
  fails too, `AuditUnwritten` replaces the command's own error, and the command fails closed
  (exit 1, saying the audit is missing).
- **Never audited:** a database the command may not write, which is the point of the refusal:
  another environment's marker or no readable one, or a URL without the transport its
  environment requires (`db.DeploymentMismatch` and its subclasses), and a refusal before any
  database is named (no environment, an invalid business id, no owner URL, an invalid file).

**What a row holds** (`AuditEntry`): the business, a self-asserted actor label, the command, the
outcome and counts. The actor is `VECTAPILOT_OWNER_ACTOR`: whoever runs the command names
themselves; nothing checks it (the owner's credential is the real identity, and it is shared by
whoever holds it). It is a lowercase slug of 2-40 characters, so never an e-mail address, and
`local` (the label local, test and ci default to) is refused on a deployed environment. Counts
use a closed list of keys (`CountKey`) and say how many rows, never which: `issue-link` records
`{"links": 1}`, never the link, its token or the token's hash.

**Isolation.** Every row is written inside `db.business_transaction` for its own business, so
FORCE RLS binds a non-superuser owner (D10 (a)) as it binds the app role, and the insert names
`business_id` itself too (the owner is the bootstrap superuser locally and in CI, where RLS never
applies). The app role has no privilege on the table at all.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vectapilot_api.config import (
    LOCAL_ENVIRONMENTS,
    Environment,
    VectaPilotSettings,
)
from vectapilot_api.db import DeploymentMismatch, business_transaction, create_command_engine
from vectapilot_api.gateway.types import BusinessId

AuditCommand = Literal[
    "business-register",
    "staff-add",
    "staff-issue-link",
    "staff-disable",
    "staff-export-candidates",
    "staff-purge-handoffs",
    "sandbox-reset",
    "paid-calls-enable",
    "paid-calls-disable",
    "tool-writes-enable",
    "tool-writes-disable",
    "m11-hold-open",
    "m11-hold-close",
]
"""Migration 0015's `command` CHECK, with migration 0016's four switch commands appended (M10 PR
10) and migration 0020's two hold commands (ledger N10), in its order (a test compares each
migration's list)."""
AuditOutcome = Literal["ok", "refused", "failed"]
"""Migration 0015's `outcome` CHECK, in its order."""
CountKey = Literal[
    "registered",
    "members",
    "links",
    "handoffs",
    "decisions",
    "slots",
    "bookings",
    "orders",
]
"""Migration 0015's closed list of count keys, in its order."""

ACTOR_PATTERN: Final = r"^[a-z0-9]+(-[a-z0-9]+)*$"
"""Migration 0015's actor CHECK: lowercase letters and digits in hyphen-joined words."""
ActorLabel = Annotated[str, Field(min_length=2, max_length=40, pattern=ACTOR_PATTERN)]
"""A self-asserted label for who ran a command (module docstring). Never an e-mail (no `@`)."""
LOCAL_ACTOR: Final = "local"
"""The label when none is set in local, test and ci. A deployed environment requires one."""
COUNT_MAX: Final = 1_000_000_000
"""Migration 0015's sanity cap on one count."""

ACTOR_REQUIRED: Final = (
    "set VECTAPILOT_OWNER_ACTOR on a deployed environment: a label for who runs the command,"
    " written to owner_audit (self-asserted; 2-40 lowercase letters, digits and single hyphens,"
    " never an e-mail, and not `local`)"
)
ACTOR_INVALID: Final = (
    "VECTAPILOT_OWNER_ACTOR is 2-40 lowercase letters, digits and single hyphens (never an e-mail)"
)

INSERT_AUDIT: Final = text(
    "INSERT INTO owner_audit (business_id, actor, command, outcome, counts)"
    " VALUES (:business_id, :actor, :command, :outcome, CAST(:counts AS jsonb))"
)
"""The one statement this module sends; it names `business_id` itself (module docstring)."""


class OwnerActorSettings(VectaPilotSettings):
    """The base of every owner command's settings: its environment (required: these commands hold
    the owner's credential, so a shell that says nothing must not pass a guard) and the actor."""

    environment: Environment
    owner_actor: ActorLabel | None = None
    """`VECTAPILOT_OWNER_ACTOR` (module docstring). Optional in local, test and ci
    (`LOCAL_ACTOR`), required on every other environment."""

    def actor(self) -> str | None:
        """The label to write, or None when this environment requires one and none is set, or
        when a deployed environment names `LOCAL_ACTOR` (zara's PR 8 review, N3: a deployed row
        must name someone)."""
        local = self.environment in LOCAL_ENVIRONMENTS
        if self.owner_actor is not None:
            return self.owner_actor if local or self.owner_actor != LOCAL_ACTOR else None
        return LOCAL_ACTOR if local else None


def invalid_fields(error: ValidationError) -> frozenset[str]:
    """The top-level settings a `ValidationError` names (a CLI refuses by name, never by value)."""
    return frozenset(str(e["loc"][0]) for e in error.errors() if e["loc"])


class AuditEntry(BaseModel):
    """One `owner_audit` row, validated before the database (migration 0015's CHECKs)."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    business_id: BusinessId
    actor: ActorLabel
    command: AuditCommand
    outcome: AuditOutcome
    counts: Mapping[CountKey, Annotated[NonNegativeInt, Field(le=COUNT_MAX)]] = Field(
        default_factory=dict
    )

    def params(self) -> dict[str, str]:
        return {
            "business_id": self.business_id,
            "actor": self.actor,
            "command": self.command,
            "outcome": self.outcome,
            "counts": json.dumps(dict(self.counts), sort_keys=True),
        }


async def record(connection: AsyncConnection, entry: AuditEntry) -> None:
    """Insert `entry` on `connection`, inside `db.business_transaction` for its business."""
    await connection.execute(INSERT_AUDIT, entry.params())


class AuditUnwritten(RuntimeError):
    """A refusal or failure row could not be written: the command fails closed. Fixed text: the
    command's and the insert's error types and SQLSTATEs, never a message, a value or a URL."""


def error_name(error: BaseException) -> str:
    """An error's type and SQLSTATE only, never its text (a row's values could be in it)."""
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    return type(error).__name__ + (f" (SQLSTATE {state})" if state else "")


@dataclass(frozen=True)
class Done[T]:
    """A command body that did its work: its value and what to count."""

    value: T
    counts: Mapping[CountKey, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Refused[T]:
    """A command body the database said no to: nothing it wrote may stay (the transaction rolls
    back), and `value` is what the command returns (None, False) after its refusal row."""

    value: T


Transaction = Callable[[str], AbstractAsyncContextManager[AsyncConnection]]
"""A business's transaction (`db.business_transaction` on one engine): committed on success,
rolled back on an exception."""


def transactions(engine: AsyncEngine) -> Transaction:
    def open_(business_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(engine, business_id)

    return open_


class _RollBack(Exception):
    """Raised inside the transaction to roll back a `Refused` body's work."""


async def record_alone(
    transaction: Transaction,
    entry: AuditEntry,
    *,
    command_error: BaseException | None = None,
) -> None:
    """Write `entry` (a refusal or failure) in a transaction of its own. `AuditUnwritten` if it
    cannot be written, naming `command_error` (the command's own error) too when there is one. A
    `DeploymentMismatch` (another environment's database, or no readable marker) propagates as it
    is: that database is not this command's to write, so nothing is missing from its audit."""
    try:
        async with transaction(entry.business_id) as connection:
            await record(connection, entry)
    except DeploymentMismatch:
        raise
    except Exception as error:  # any other failure to write is the same refusal
        failed = f"the {entry.outcome} row could not be written to owner_audit: {error_name(error)}"
        if command_error is not None:
            failed = f"{error_name(command_error)}, and {failed}"
        unwritten = AuditUnwritten(failed)
    else:
        return
    raise unwritten from None  # nothing (no message, no URL) is chained or shown with it


async def audited[T](
    transaction: Transaction,
    *,
    business_id: BusinessId,
    command: AuditCommand,
    actor: str,
    body: Callable[[AsyncConnection], Awaitable[Done[T] | Refused[T]]],
    refusals: tuple[type[Exception], ...] = (),
) -> T:
    """Run `body` in `business_id`'s transaction and audit it (module docstring): `Done` commits
    with its ok row; `Refused` rolls back, then writes a refused row and returns its value; one of
    `refusals` (the command's own guard) rolls back, writes a refused row and propagates; any
    other exception but a `DeploymentMismatch` rolls back, writes a failed row and propagates (or
    `AuditUnwritten` when that row cannot be written). The entries are validated before the
    database is touched: an invalid actor raises `ValidationError` and runs nothing."""
    ok = AuditEntry(business_id=business_id, actor=actor, command=command, outcome="ok")
    refused = ok.model_copy(update={"outcome": "refused"})
    failed = ok.model_copy(update={"outcome": "failed"})
    result: Done[T] | Refused[T] | None = None
    try:
        async with transaction(business_id) as connection:
            result = await body(connection)
            if isinstance(result, Refused):
                raise _RollBack
            entry = AuditEntry.model_validate({**ok.model_dump(), "counts": result.counts})
            await record(connection, entry)
    except _RollBack:
        await record_alone(transaction, refused)
    except DeploymentMismatch:
        raise  # not this command's database to write: never audited (module docstring)
    except refusals as error:
        await record_alone(transaction, refused, command_error=error)
        raise
    except Exception as error:
        await record_alone(transaction, failed, command_error=error)
        raise
    if result is None:  # pragma: no cover (the body returned, or the try raised)
        raise RuntimeError("the audited command returned nothing")
    return result.value


async def record_refusal(
    url: str,
    environment: Environment,
    *,
    business_id: BusinessId,
    command: AuditCommand,
    actor: str,
) -> None:
    """A command refused by its environment before it ran: one refused row in its own
    transaction, on the command's own engine. One connection is opened and closed first, so the
    URL's transport and the database's marker are checked before any transaction: a
    `DeploymentMismatch` propagates unaudited, never as `AuditUnwritten` (zara's PR 8 review, S2).
    Any other failure to connect or write is `AuditUnwritten`."""
    entry = AuditEntry(business_id=business_id, actor=actor, command=command, outcome="refused")
    engine = create_command_engine(url, environment=environment)
    try:
        try:
            async with engine.connect():
                pass  # the marker and transport are checked on connect (db.create_command_engine)
        except DeploymentMismatch:
            raise
        except Exception as error:  # cannot connect: the refused row cannot be written
            raise AuditUnwritten(
                f"the refused row could not be written to owner_audit: {error_name(error)}"
            ) from None
        await record_alone(transactions(engine), entry)
    finally:
        await engine.dispose()


RecordRefusal = Callable[[str, Environment, BusinessId, AuditCommand, str], None]
"""(the owner's URL, the environment, the business, the command, the actor) -> None; raises
`AuditUnwritten` or `DeploymentMismatch`. The CLIs' seam for `record_refusal`."""


def record_refusal_now(
    url: str, environment: Environment, business_id: BusinessId, command: AuditCommand, actor: str
) -> None:
    """`record_refusal`, from synchronous code."""
    asyncio.run(
        record_refusal(url, environment, business_id=business_id, command=command, actor=actor)
    )
