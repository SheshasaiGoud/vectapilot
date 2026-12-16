"""`business register`: the registry row of one configured business (M10 PR 8; D11 (a)).

The registry (`businesses`, migration 0002) is the owner's to write: the app role may only read
its own row. Registering is **insert only and idempotent**: `INSERT ... ON CONFLICT DO NOTHING`,
so a second run changes nothing and says so, and nothing here can update or delete a business.

It runs inside `db.business_transaction` for that business, so under a non-superuser owner FORCE
RLS admits the one row (WITH CHECK), and the statement names the business itself too (the owner is
the bootstrap superuser locally and in CI, where RLS never applies). `register_business` refuses a
connection set to another business, or none, before it sends anything else.
"""

from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.gateway.types import BusinessId

_CURRENT_BUSINESS: Final = text("SELECT current_setting('app.business_id', true)")
REGISTER_BUSINESS: Final = text(
    "INSERT INTO businesses (business_id) VALUES (:business_id)"
    " ON CONFLICT (business_id) DO NOTHING RETURNING business_id"
)
"""Insert only: a row that exists stays as it is (no row returned)."""


class RegisterRefused(RuntimeError):
    """The registration would run outside its business's transaction. Fixed text."""


async def register_business(connection: AsyncConnection, business_id: BusinessId) -> bool:
    """Register `business_id` on `connection`, an owner connection inside
    `business_transaction(engine, business_id)` (the caller commits). Whether it was registered
    now (False: it already was, and nothing changed)."""
    if await connection.scalar(_CURRENT_BUSINESS) != business_id:
        raise RegisterRefused("the registration runs inside its own business's transaction")
    row = (await connection.execute(REGISTER_BUSINESS, {"business_id": business_id})).one_or_none()
    return row is not None
