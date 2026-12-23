"""Migration 0019: a hand-off's network key, for grouping an urgent-queue flood (M10 ledger N5,
decided by shesha 2026-12-18, Q-N5-1 to Q-N5-6 as recommended; ADR 0009).

Without a database: its statements, that its values are the code's (`guards.clients`,
`staff.purge`) and 0018's (the policy it alters and the downgrade restores, exactly), that it
grants the app role INSERT on the key and never UPDATE and the purge role UPDATE on it only, that
it creates no index on the key (zara N2, and the cost redesign's: measured unused) and one for the
arrival order on the queue's own rank expression, and that the downgrade undoes it all in order.

With `RUN_INTEGRATION=1` (`make up`, migrations at head), each test in one transaction that is
rolled back:
1. the round trip to the same catalog (the app role's and the purge role's grants and policies,
   the column and its CHECK, the arrival index; no index names the key), with 0018's policy text
   and no arrival index in between;
2. the CHECK takes 16 lowercase hex characters or NULL, and nothing else;
3. as the app role: S17's insert stores a key and a raise keeps the first one; an UPDATE of the
   key is refused (42501, no privilege), red with a grant;
4. as the purge role: this release's statement NULLs the key with the text on the business's
   expired rows only (a row the previous release blanked but whose key it left included), counts
   what the owner's statement counts, and a second run changes nothing;
5. R4: the previous release's statement (0018's, written out) still runs on an expired row
   holding a key, blanks its text and leaves the key, which this release's then NULLs; the cost
   of that choice (the role may write a 16-hex key into an expired row beside a full blank) is
   pinned, so the stricter alternative is a visible change (zara's review);
6. red proof: with 0018's policy restored, a row holding only a key is never reached.
"""

import json
import re
import secrets
from typing import Final
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.conftest import integration
from tests.test_migration_0017 import purge_catalog
from tests.test_migration_0018 import (
    as_purge_role,
    owners_count,
    refusal,
)
from tests.test_migrations import (
    MIGRATION_0019,
    SESSION_FOR,
    RecordingOp,
    as_app,
    catalog_rows,
    fresh_token,
    migration_0009,
    migration_0018,
    migration_0019,
    new_business,
    owner_rolled_back,
    refused_sqlstate,
)
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.db import APP_ROLE, PURGE_ROLE
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.guards.clients import CLIENT_GROUP_PATTERN, ClientGroup
from vectapilot_api.handoffs import store as handoff_store
from vectapilot_api.intents.policy import Priority
from vectapilot_api.staff import purge as staff_purge
from vectapilot_api.staff.handoffs import RANK_SQL

KEY: Final = ClientGroup("0123456789abcdef")
OTHER_KEY: Final = ClientGroup("fedcba9876543210")
PREVIOUS_RELEASE_BLANK: Final = (
    "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
    " replied_at = NULL WHERE business_id = :business_id AND expires_at < now()"
)
"""The previous release's scheduled purge statement (`staff.purge.PURGE_ROLE_HANDOFFS` at 0018),
written out: R4 is about the release that does not know the key."""

# ── Without a database ───────────────────────────────────────────────────────────────────────


def test_migration_0019_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0019()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0019", "0018")
    assert SCHEMA_HISTORY[SCHEMA_HISTORY.index("0019") - 1] == "0018"  # in the image, in order
    assert MIGRATION_0019.name == "0019_handoff_client_group.py"
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        assert text(statement).compile(dialect=dialect).params == {}, statement


def test_migration_0019s_values_are_the_codes_and_0018s() -> None:
    module, previous = migration_0019(), migration_0018()

    assert (module.APP_ROLE, module.PURGE_ROLE) == (APP_ROLE, PURGE_ROLE)
    assert module.TABLE == previous.TABLE == "handoffs"
    assert module.BLANK_POLICY == previous.BLANK_POLICY
    assert f"^{CLIENT_GROUP_PATTERN.pattern}$" == module.GROUP_PATTERN
    assert module.COLUMN == staff_purge.KEY_COLUMN == "client_group"
    assert module.TEXT_COLUMNS == previous.TEXT_COLUMNS == staff_purge.TEXT_COLUMNS
    assert module.HELD_COLUMNS == staff_purge.HELD_COLUMNS
    assert module.HOLDS == staff_purge.HOLDS
    assert (module.BLANKED_0018, module.HOLDS_0018) == (previous.BLANKED, previous.HOLDS_TEXT)
    assert module.EXPIRED == previous.EXPIRED
    created = migration_0009().CREATE_TABLES[0]
    assert f"\n        {module.COLUMN} " not in created  # new here, not 0009's


def test_the_downgrade_restores_0018s_policy_exactly() -> None:
    module = migration_0019()
    created = migration_0018().POLICIES[0]
    clauses = created.split(f" TO {PURGE_ROLE} ", 1)[1]

    assert f"ALTER POLICY {module.BLANK_POLICY} ON handoffs {clauses}" == module.POLICY_DOWNGRADE
    # The upgrade widens the USING by the key only, and keeps the WITH CHECK (R4).
    upgraded = module.POLICY_UPGRADE.split(" WITH CHECK ")
    restored = module.POLICY_DOWNGRADE.split(" WITH CHECK ")
    assert upgraded[1] == restored[1] == f"({module.BLANKED_0018})"
    assert upgraded[0] == restored[0].replace(
        "reply IS NOT NULL)", "reply IS NOT NULL OR client_group IS NOT NULL)"
    )
    assert "client_group" not in upgraded[1]  # R4: the key is free in the check (docstring)


def test_the_app_role_may_insert_the_key_and_never_update_it() -> None:
    module = migration_0019()

    assert (f"GRANT INSERT (client_group) ON handoffs TO {APP_ROLE}",) == module.APP_GRANTS
    assert (f"GRANT UPDATE (client_group) ON handoffs TO {PURGE_ROLE}",) == module.PURGE_GRANTS
    for statement in module.UPGRADE:
        words = statement.split()
        for word in ("DELETE", "TRUNCATE", "ALL", "SELECT", "REFERENCES", "TRIGGER"):
            assert word not in words, statement
        if statement.startswith("GRANT ") and APP_ROLE in words:
            assert "UPDATE" not in words, statement
    # S17's raise never names the key, so the row keeps its first one.
    raise_clause = handoff_store.STORE_HANDOFF.text.split(" DO UPDATE SET ", 1)[1]
    assert "client_group" not in raise_clause
    assert "client_group" not in handoff_store.PRESS_BUTTON.text.split(" DO UPDATE SET ", 1)[1]


def test_the_column_no_index_on_the_key_and_one_for_the_arrival_order() -> None:
    module = migration_0019()

    assert module.ADD_COLUMN == (
        'ALTER TABLE handoffs ADD COLUMN client_group text COLLATE "C"'
        " CONSTRAINT handoffs_client_group_form CHECK (client_group ~ '^[0-9a-f]{16}$')"
    )
    assert " DEFAULT " not in module.ADD_COLUMN and " NOT NULL" not in module.ADD_COLUMN
    # zara N2 and the cost redesign: an index on the key served no read (module docstring), so
    # none; the fallback's arrival order has one, on the queue's own rank expression.
    assert (
        f"CREATE INDEX handoffs_queue_arrival ON handoffs (business_id, {RANK_SQL}, created_at, id)"
    ) == module.CREATE_INDEX
    assert module.RANK_EXPRESSION == RANK_SQL  # Postgres matches an index by its expression
    indexes = [s for s in (*module.UPGRADE, *module.DOWNGRADE) if "INDEX" in s]
    assert indexes == [module.CREATE_INDEX, "DROP INDEX handoffs_queue_arrival"]
    assert not any("client_group" in statement for statement in indexes)
    assert " CONCURRENTLY" not in module.CREATE_INDEX  # inside the migration's transaction


def test_the_downgrade_undoes_the_upgrade_in_reverse() -> None:
    module = migration_0019()

    assert (
        module.POLICY_DOWNGRADE,
        f"REVOKE UPDATE (client_group) ON handoffs FROM {PURGE_ROLE}",
        f"REVOKE INSERT (client_group) ON handoffs FROM {APP_ROLE}",
        "DROP INDEX handoffs_queue_arrival",
        "ALTER TABLE handoffs DROP COLUMN client_group",
    ) == module.DOWNGRADE
    assert (
        module.LOCK_TIMEOUT,
        module.ADD_COLUMN,
        module.CREATE_INDEX,
        *module.APP_GRANTS,
        *module.PURGE_GRANTS,
        module.POLICY_UPGRADE,
        module.LOCK_TIMEOUT_DEFAULT,
    ) == module.UPGRADE
    # zara's re-review N5: the wait for the table's lock is bounded, for this migration only.
    assert module.LOCK_TIMEOUT == "SET LOCAL lock_timeout = '2s'"
    assert module.LOCK_TIMEOUT_DEFAULT == "SET LOCAL lock_timeout TO DEFAULT"


# ── With a database ──────────────────────────────────────────────────────────────────────────

KEYED_HANDOFF: Final = text(
    "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, guidance_shown, message_masked, retention_days, created_at, client_group)"
    " VALUES (:b, :s, :t, 'turn', 'safety', 'urgent', 'web', 'en',"
    " CASE WHEN CAST(:canary AS text) IS NOT NULL THEN ARRAY[CAST(:canary AS text)] END,"
    " :canary, :days, now() - make_interval(days => :age), :key) RETURNING id"
)
ROWS: Final = text(
    "SELECT id::text, row_to_json(h)::text FROM handoffs AS h WHERE business_id = :b"
)
POLICY_TEXT: Final = text(
    "SELECT qual, with_check FROM pg_catalog.pg_policies"
    " WHERE tablename = 'handoffs' AND policyname = :name"
)


async def session_of(connection: AsyncConnection, business: str) -> object:
    return await connection.scalar(
        SESSION_FOR, {"b": business, "sha256": fresh_token(business).sha256}
    )


async def keyed(
    connection: AsyncConnection,
    business: str,
    *,
    key: str | None,
    days: int = 1,
    age: int = 2,
    text_held: bool = True,
) -> str:
    """As the owner: one hand-off of `business` with `key`, expired by default, on a session of
    its own; `text_held=False` stores it with its text already blank (the previous release's
    purge's work)."""
    values = {
        "b": business,
        "s": await session_of(connection, business),
        "t": secrets.token_hex(16),
        "days": days,
        "age": age,
        "key": key,
        "canary": f"n5 canary {business}" if text_held else None,
    }
    return str(await connection.scalar(KEYED_HANDOFF, values))


async def rows_of(connection: AsyncConnection, business: str) -> dict[str, dict[str, object]]:
    result = await connection.execute(ROWS, {"b": business})
    return {row[0]: json.loads(row[1]) for row in result}


async def schema_0019(connection: AsyncConnection) -> dict[str, list[tuple[object, ...]]]:
    return {**await catalog_rows(connection, ("handoffs",)), **await purge_catalog(connection)}


@integration
@pytest.mark.anyio
async def test_migration_0019_downgrades_and_upgrades_to_the_same_catalog() -> None:
    module = migration_0019()
    async with owner_rolled_back() as connection:
        before = await schema_0019(connection)
        at_head = (await connection.execute(POLICY_TEXT, {"name": module.BLANK_POLICY})).one()
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        between = await schema_0019(connection)
        restored = (await connection.execute(POLICY_TEXT, {"name": module.BLANK_POLICY})).one()
        for statement in module.UPGRADE:
            await connection.execute(text(statement))
        after = await schema_0019(connection)

    columns = {row[1] for row in before["columns"] if row[0] == "handoffs"}
    assert "client_group" in columns  # positive control: at head
    assert before["indexes"] and not [
        row for row in before["indexes"] if "client_group" in str(row)
    ]
    assert [row for row in before["indexes"] if "handoffs_queue_arrival" in str(row)]
    assert "client_group" not in {row[1] for row in between["columns"] if row[0] == "handoffs"}
    assert not [row for row in between["indexes"] if "handoffs_queue_arrival" in str(row)]
    assert "client_group IS NOT NULL" in at_head.qual and "client_group" not in at_head.with_check
    assert "client_group" not in restored.qual and restored.with_check == at_head.with_check
    assert after == before


@integration
@pytest.mark.anyio
async def test_the_key_is_16_lowercase_hex_or_null() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        stored = [await keyed(connection, a, key=value) for value in (KEY, None)]
        refused = {}
        for value in ("0123456789ABCDEF", "0123456789abcde", "0123456789abcdef0", "", "g" * 16):
            refused[value] = await refused_sqlstate(
                connection,
                KEYED_HANDOFF,
                {
                    "b": a,
                    "s": await session_of(connection, a),
                    "t": secrets.token_hex(16),
                    "days": 1,
                    "age": 0,
                    "key": value,
                    "canary": "x",
                },
            )
        rows = await rows_of(connection, a)

    assert [rows[row]["client_group"] for row in stored] == [KEY, None]
    assert set(refused.values()) == {"23514"}  # check_violation, every one


def new_handoff(
    business: str, session: UUID, *, key: str, priority: Priority
) -> handoff_store.NewHandoff:
    reason = HandoffReason.SAFETY if priority is Priority.URGENT else HandoffReason.OTHER
    return handoff_store.NewHandoff(
        business_id=business,
        session_id=session,
        trace_id=secrets.token_hex(16),
        origin=handoff_store.Origin.TURN,
        reason=reason,
        priority=priority,
        intent=None,
        ui_language="en",
        guidance_shown=(),
        message_masked=None,
        retention_days=30,
        client_group=ClientGroup(key),
    )


@integration
@pytest.mark.anyio
async def test_the_app_role_stores_a_key_once_and_can_never_change_it() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        session = await session_of(connection, a)
        assert isinstance(session, UUID)
        await as_app(connection, a)
        first = new_handoff(a, session, key=KEY, priority=Priority.NORMAL)
        raised = new_handoff(a, session, key=OTHER_KEY, priority=Priority.URGENT)
        stored = await handoff_store.store_handoff(connection, first)
        again = await handoff_store.store_handoff(connection, raised)
        update = text("UPDATE handoffs SET client_group = :key WHERE id = :id")
        refused = await refused_sqlstate(connection, update, {"key": OTHER_KEY, "id": stored.id})
        blank = text("UPDATE handoffs SET client_group = NULL WHERE id = :id")
        refused_blank = await refused_sqlstate(connection, blank, {"id": stored.id})
        await connection.exec_driver_sql("RESET ROLE")
        row = (await rows_of(connection, a))[str(stored.id)]
        # Red proof: grant the app role UPDATE on the key, and the same statement runs.
        await connection.exec_driver_sql(f"GRANT UPDATE (client_group) ON handoffs TO {APP_ROLE}")
        await as_app(connection, a)
        moved = (await connection.execute(update, {"key": OTHER_KEY, "id": stored.id})).rowcount

    assert again.id == stored.id and again.priority is Priority.URGENT  # raised in place (S17)
    assert row["client_group"] == KEY  # the first key kept
    assert (refused, refused_blank) == ("42501", "42501")  # no UPDATE privilege on the key
    assert moved == 1  # the missing grant is the fence


@integration
@pytest.mark.anyio
async def test_the_purge_role_nulls_the_key_with_the_text_on_expired_rows_only() -> None:
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        mine = {
            "expired keyed": await keyed(connection, a, key=KEY),
            "expired key only": await keyed(connection, a, key=KEY, text_held=False),
            "expired nothing": await keyed(connection, a, key=None, text_held=False),
            "live keyed": await keyed(connection, a, key=KEY, days=30, age=0),
        }
        await keyed(connection, b, key=KEY)
        a_before, b_before = await rows_of(connection, a), await rows_of(connection, b)
        owners = await owners_count(connection, a)
        await as_purge_role(connection, a)
        blank = staff_purge.PURGE_ROLE_HANDOFFS
        first = (await connection.execute(blank, {"business_id": a})).rowcount
        second = (await connection.execute(blank, {"business_id": a})).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        a_after, b_after = await rows_of(connection, a), await rows_of(connection, b)

    key_only = a_before[mine["expired key only"]]
    assert [key_only[column] for column in (*staff_purge.TEXT_COLUMNS, "client_group")] == [
        None,
        None,
        None,
        KEY,
    ]  # positive control: the previous release's purge's work, the key left
    assert (first, second) == (2, 0)  # keyed and key-only; a second run changes nothing
    assert first == owners  # the count the owner's purge reports
    for name in ("expired keyed", "expired key only"):
        expected = dict(a_before[mine[name]]) | dict.fromkeys(staff_purge.BLANKED_COLUMNS)
        assert a_after[mine[name]] == expected, name  # key and text NULL, the rest kept
    for name in ("expired nothing", "live keyed"):
        assert a_after[mine[name]] == a_before[mine[name]], name
    assert b_after == b_before


@integration
@pytest.mark.anyio
async def test_r4_the_previous_releases_purge_still_runs_and_leaves_only_the_key() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        expired = await keyed(connection, a, key=KEY)
        before = (await rows_of(connection, a))[expired]
        await as_purge_role(connection, a)
        previous = await refusal(connection, PREVIOUS_RELEASE_BLANK, {"business_id": a})
        previous_again = await refusal(connection, PREVIOUS_RELEASE_BLANK, {"business_id": a})
        await connection.exec_driver_sql("RESET ROLE")
        between = (await rows_of(connection, a))[expired]
        await as_purge_role(connection, a)
        current = (
            await connection.execute(staff_purge.PURGE_ROLE_HANDOFFS, {"business_id": a})
        ).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        after = (await rows_of(connection, a))[expired]

    # The previous release's purge is never refused (its business's transaction would roll back),
    # blanks the text and leaves the key; it reports the row again while the key is held (the
    # overcount the migration's docstring states). This release's NULLs the key.
    assert (previous, previous_again) == ("ran 1", "ran 1")
    assert between == dict(before) | {
        "message_masked": None,
        "guidance_shown": None,
        "reply": None,
        "replied_at": None,
    }
    assert between["client_group"] == KEY
    assert current == 1 and after == dict(between) | {"client_group": None}


@integration
@pytest.mark.anyio
async def test_r4s_stated_cost_the_role_may_write_a_key_beside_a_full_blank_and_nothing_else() -> (
    None
):
    # Pinned on purpose (zara's review): the stricter `WITH CHECK` (the key NULL too) would turn
    # "write key" into a 42501, and with it refuse the previous release's purge (test above).
    every_null = ", ".join(f"{column} = NULL" for column in staff_purge.TEXT_COLUMNS)
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        expired = {"id": await keyed(connection, a, key=KEY)}
        live = {"id": await keyed(connection, a, key=KEY, days=30, age=0)}
        await as_purge_role(connection, a)
        outcomes = {
            "write key": await refusal(
                connection,
                f"UPDATE handoffs SET client_group = '{OTHER_KEY}', {every_null},"  # noqa: S608
                " replied_at = NULL WHERE id = :id",
                expired,
            ),
            "write text": await refusal(
                connection,
                "UPDATE handoffs SET client_group = NULL, message_masked = 'x' WHERE id = :id",
                expired,
            ),
            "not a key": await refusal(
                connection,
                f"UPDATE handoffs SET client_group = 'x', {every_null} WHERE id = :id",  # noqa: S608
                expired,
            ),
            "live": await refusal(
                connection, "UPDATE handoffs SET client_group = NULL WHERE id = :id", live
            ),
            "read key": await refusal(connection, "SELECT client_group FROM handoffs", {}),
        }

    assert outcomes == {
        "write key": "ran 1",  # the stated cost
        "write text": "42501 rls",  # the text can still only be NULLed
        "not a key": "23514 other",  # the column's CHECK
        "live": "ran 0",  # no unexpired row
        "read key": "42501 privilege",  # never read
    }


@integration
@pytest.mark.anyio
async def test_red_proof_under_0018s_policy_a_row_holding_only_a_key_is_never_reached() -> None:
    module = migration_0019()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        key_only = await keyed(connection, a, key=KEY, text_held=False)
        await connection.execute(text(module.POLICY_DOWNGRADE))
        await as_purge_role(connection, a)
        reached = (
            await connection.execute(staff_purge.PURGE_ROLE_HANDOFFS, {"business_id": a})
        ).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        after = (await rows_of(connection, a))[key_only]

    assert reached == 0 and after["client_group"] == KEY  # the widened USING is what reaches it


def test_the_pattern_is_one_regex_on_both_sides() -> None:
    module = migration_0019()
    for value, valid in (("0123456789abcdef", True), ("0123456789ABCDEF", False), ("", False)):
        assert bool(re.fullmatch(module.GROUP_PATTERN.strip("^$"), value)) is valid
        assert bool(CLIENT_GROUP_PATTERN.fullmatch(value)) is valid
