"""`owner_audit` helpers for the integration tests (M10 PR 8, migration 0015).

`audit_rows` reads a business's rows on the owner's connection (the bootstrap superuser locally and
in CI, so RLS does not apply; the query names the business itself). `forget_audit` removes a test
business's rows afterwards: the table is append-only by a trigger, a fence against mistakes only,
which the owner can lift. Here it is lifted for one statement inside one transaction, and put back
`ENABLE ALWAYS` in that same transaction, so no other session ever sees it off.

`become_scratch_owner` stands in for a deployed owner (NOSUPERUSER, NOBYPASSRLS, CREATEROLE,
D10 (a)) inside one rolled-back transaction, where FORCE RLS is the fence.
"""

import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

TRIGGER: Final = "owner_audit_append_only"
READ_ROWS: Final = text(
    "SELECT command, outcome, actor, counts FROM owner_audit"
    " WHERE business_id = :b ORDER BY created_at, id"
)
DISABLE: Final = f"ALTER TABLE owner_audit DISABLE TRIGGER {TRIGGER}"
ENABLE_ALWAYS: Final = f"ALTER TABLE owner_audit ENABLE ALWAYS TRIGGER {TRIGGER}"


@dataclass(frozen=True)
class AuditRow:
    command: str
    outcome: str
    actor: str
    counts: Mapping[str, int]


async def audit_rows(owner: AsyncEngine, business_id: str) -> list[AuditRow]:
    async with owner.connect() as connection:
        rows = (await connection.execute(READ_ROWS, {"b": business_id})).all()
    return [AuditRow(r.command, r.outcome, r.actor, dict(r.counts)) for r in rows]


async def forget_audit(owner: AsyncEngine, *business_ids: str) -> None:
    """Delete these test businesses' audit rows (module docstring)."""
    async with owner.begin() as connection:
        await connection.exec_driver_sql(DISABLE)
        for business_id in business_ids:
            await connection.execute(
                text("DELETE FROM owner_audit WHERE business_id = :b"), {"b": business_id}
            )
        await connection.exec_driver_sql(ENABLE_ALWAYS)


SCRATCH_ATTRIBUTES: Final = "NOLOGIN NOSUPERUSER CREATEROLE NOBYPASSRLS NOINHERIT"
"""A deployed owner's attributes (D10 (a)): not a superuser and no BYPASSRLS, so FORCE RLS binds
it; CREATEROLE as the provisioning needs. NOLOGIN: it is only ever entered with SET ROLE."""
SCRATCH_FACTS: Final = text(
    "SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname = :r"
)


async def become_scratch_owner(connection: AsyncConnection, tables: Iterable[str]) -> str:
    """Inside the caller's transaction on the bootstrap owner's connection (which the caller
    rolls back): create a scratch role with a deployed owner's attributes, make it the owner of
    `tables`, and `SET LOCAL ROLE` to it. Role, ownership and role switch all end with the
    rollback (role and ownership changes are transactional in Postgres). Returns the role's name."""
    role = f"pr8_scratch_owner_{secrets.token_hex(4)}"
    await connection.exec_driver_sql(f"CREATE ROLE {role} {SCRATCH_ATTRIBUTES}")
    facts = (await connection.execute(SCRATCH_FACTS, {"r": role})).one()
    assert tuple(facts) == (False, False, True), "the scratch owner is not a deployed owner"
    for table in tables:
        await connection.exec_driver_sql(f"ALTER TABLE {table} OWNER TO {role}")
    await connection.exec_driver_sql(f"SET LOCAL ROLE {role}")
    assert await connection.scalar(text("SELECT current_user")) == role
    return role


async def set_business(connection: AsyncConnection, business_id: str) -> None:
    """`db.business_transaction`'s setting, on a connection already inside a transaction."""
    await connection.execute(
        text("SELECT set_config('app.business_id', :b, true)"), {"b": business_id}
    )
