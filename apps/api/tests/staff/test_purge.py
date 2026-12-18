"""The owner's purge of expired hand-offs' text without a database (M8 PR 3, part 3b; S11):
`staff.purge`. Against Postgres (labels kept, other businesses untouched, the red proof without
the business clause): `test_export_db.py`."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import TextClause
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.auth.fakes import BUSINESS
from vectapilot_api.staff.purge import (
    PURGE_HANDOFFS,
    PURGE_REFUSED,
    TEXT_COLUMNS,
    PurgeRefused,
    purge_expired_handoffs,
)

pytestmark = pytest.mark.anyio


@dataclass
class OwnerConnection:
    """`scalar` answers the transaction's business; `execute` records and reports `rowcount`."""

    business: str | None
    rowcount: int = 2
    executed: list[tuple[str, Mapping[str, Any]]] = field(default_factory=list)

    async def scalar(self, statement: TextClause) -> str | None:
        return self.business

    async def execute(self, statement: TextClause, params: Mapping[str, Any]) -> SimpleNamespace:
        self.executed.append((statement.text, dict(params)))
        return SimpleNamespace(rowcount=self.rowcount)


def test_the_statement_nulls_the_text_columns_only_on_expired_rows_of_one_business() -> None:
    sql = PURGE_HANDOFFS.text
    assert sql.startswith("UPDATE handoffs SET ")
    assert sql.count("business_id = :business_id AND ") == 1
    assert "expires_at < now()" in sql
    assigned = set(re.findall(r"(\w+) = NULL", sql.split(" WHERE ")[0]))
    # S11's three text columns, the reply's time with the reply (migration 0009's CHECK), and the
    # queue's network key (ledger N5, migration 0019; Q-N5-3 (a)).
    assert assigned == {*TEXT_COLUMNS, "replied_at", "client_group"}
    for kept in ("staff_label", "reason", "priority", "origin", "status", "resolved_at"):
        assert f"{kept} =" not in sql.split(" WHERE ")[0], kept
    assert "DELETE" not in sql.upper()


async def test_the_purge_runs_once_in_its_businesss_transaction_and_counts() -> None:
    connection = OwnerConnection(BUSINESS, rowcount=4)

    purged = await purge_expired_handoffs(cast(AsyncConnection, connection), BUSINESS)

    assert purged == 4
    assert connection.executed == [(PURGE_HANDOFFS.text, {"business_id": BUSINESS})]


@pytest.mark.parametrize("business", [None, "", "sunrise-clinic"])
async def test_a_connection_set_to_another_business_or_none_is_refused_first(
    business: str | None,
) -> None:
    connection = OwnerConnection(business)

    with pytest.raises(PurgeRefused, match=PURGE_REFUSED):
        await purge_expired_handoffs(cast(AsyncConnection, connection), BUSINESS)

    assert connection.executed == []
