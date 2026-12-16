"""A stand-in for a business's transaction (`owner.audit.Transaction`) without a database.

`FakeTransactions` opens a `FakeConnection` per transaction and logs what happened, in order:
`("begin", business_id)`, each statement's parameters, then `("commit", business_id)` or
`("rollback", business_id)`. A transaction can be told to fail on its audit insert (by number),
so the refusal and failure rows' own transaction can fail in a test.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncConnection


class FakeConnection:
    def __init__(self, log: list[tuple[str, Any]], fail_insert: BaseException | None) -> None:
        self.log = log
        self.fail_insert = fail_insert

    async def execute(self, statement: object, params: Mapping[str, Any] | None = None) -> None:
        if "owner_audit" in str(statement):
            if self.fail_insert is not None:
                raise self.fail_insert
            self.log.append(("audit", dict(params or {})))
        else:
            self.log.append(("statement", str(statement)))


class FakeTransactions:
    def __init__(self, *, fail_inserts: Mapping[int, BaseException] | None = None) -> None:
        self.log: list[tuple[str, Any]] = []
        self.opened = 0
        self.fail_inserts = dict(fail_inserts or {})

    def __call__(self, business_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
        return self._open(business_id)

    @asynccontextmanager
    async def _open(self, business_id: str) -> AsyncIterator[AsyncConnection]:
        self.opened += 1
        fail = self.fail_inserts.get(self.opened)
        self.log.append(("begin", business_id))
        try:
            yield cast(AsyncConnection, FakeConnection(self.log, fail))
        except BaseException:
            self.log.append(("rollback", business_id))
            raise
        self.log.append(("commit", business_id))

    def audits(self) -> list[dict[str, Any]]:
        return [entry for kind, entry in self.log if kind == "audit"]
