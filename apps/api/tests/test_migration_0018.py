"""Migration 0018: the purge role blanks expired hand-offs' text (M10 release blocker E3b; zara S5
on PR 11; ADR 0021 D13 (a), ADR 0009).

Without a database: its statements, that its lists are the owner's purge's (`staff.purge`) and
0009's columns, that it grants UPDATE on the blanked columns and SELECT on the key and expiry only,
that both policies are RESTRICTIVE and name the role (the blank's `WITH CHECK` requires every
blanked column NULL), that 0009's permissive policy is the UPDATE path they narrow, and that the
downgrade undoes it all.

With `RUN_INTEGRATION=1` (`make up`, migrations at head), as the purge role entered with
`SET LOCAL ROLE` from the owner's connection (no login: local and CI never provision its
password), each test in one transaction that is rolled back:
1. the scheduled purge's statement blanks the business's expired hand-offs that hold text, a
   resolved and labelled one included (zara S2: no policy filters resolved rows), keeps their other
   columns, leaves unexpired ones and already-blank ones alone, counts what the owner's statement
   counts, and a second run changes nothing;
2. the role cannot write a non-NULL value (the `WITH CHECK` refuses, 42501 naming the blank
   policy), cannot update any other column even beside a full blank (42501, permission denied; red
   with a grant), reaches no unexpired row (0 rows), reads no text and deletes nothing;
3. with `app.business_id` unset, a bare UPDATE blanks nothing anywhere;
4. no other business is touched;
5. red proofs: without the `WITH CHECK` a rewrite succeeds; without the `USING` a bare UPDATE
   blanks an unexpired hand-off; without the `FOR SELECT` policy the role reads unexpired keys.
The round trip compares the catalog before and after. The scheduled loop over both businesses,
with the M11 hold, is in tests/canary/test_leakage.py.

M10 N5: migration 0019 adds the hand-offs' network key, blanked with the text (the purges' lists
are 0018's and the key), widens this blank policy's `USING` to rows holding text or a key and
keeps its `WITH CHECK` (R4), and grants the role UPDATE on the key. The checks here that read the
database at head therefore expect that, and the round trip steps down through 0019 first and back
up through it last, as alembic would (tests/test_migration_0019.py).
"""

import json
import secrets
from collections.abc import Mapping
from typing import Final

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.conftest import integration
from tests.test_migration_0017 import purge_catalog
from tests.test_migrations import (
    HANDOFF_AS_OWNER,
    MIGRATION_0018,
    RESOLVE,
    SESSION_FOR,
    SET_BUSINESS,
    STAFF,
    RecordingOp,
    fresh_token,
    migration_0009,
    migration_0017,
    migration_0018,
    migration_0019,
    new_business,
    owner_rolled_back,
)
from vectapilot_api.db import PURGE_ROLE
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.retention.purge import BLANK_STATEMENTS, HANDOFFS
from vectapilot_api.staff import purge as staff_purge

# ── Without a database ───────────────────────────────────────────────────────────────────────


def test_migration_0018_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0018()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0018", "0017")
    assert SCHEMA_HISTORY[SCHEMA_HISTORY.index("0018") - 1] == "0017"  # in the image, in order
    assert MIGRATION_0018.name == "0018_purge_blanks_handoff_text.py"
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        assert text(statement).compile(dialect=dialect).params == {}, statement


def test_migration_0018s_lists_are_the_owners_purges_and_0009s_columns() -> None:
    module = migration_0018()
    created = migration_0009().CREATE_TABLES[0]

    assert module.PURGE_ROLE == PURGE_ROLE == migration_0017().PURGE_ROLE
    assert module.TABLE == HANDOFFS == "handoffs"
    key = migration_0019().COLUMN  # N5: the purges blank the network key with the text
    assert (*module.BLANKED_COLUMNS, key) == staff_purge.BLANKED_COLUMNS
    assert module.TEXT_COLUMNS == staff_purge.TEXT_COLUMNS
    assert BLANK_STATEMENTS == ((HANDOFFS, staff_purge.PURGE_ROLE_HANDOFFS),)
    for column in (*module.BLANKED_COLUMNS, *module.SELECT_COLUMNS):
        assert f"\n        {column} " in created, column  # a column of 0009's `handoffs`
    assert not set(module.SELECT_COLUMNS) & set(module.BLANKED_COLUMNS)  # never reads its text
    # The owner's purge's own text filter (`staff.purge.PURGE_HANDOFFS`), written out here: 0018's
    # text, and since N5 the key (0019's `HOLDS`).
    assert module.HOLDS_TEXT == migration_0019().HOLDS_0018
    assert staff_purge.PURGE_HANDOFFS.text.endswith(f" AND {migration_0019().HOLDS}")


def test_it_grants_update_on_the_blanked_columns_and_select_on_key_and_expiry_only() -> None:
    module = migration_0018()

    assert (
        f"GRANT SELECT (business_id, id, expires_at) ON handoffs TO {PURGE_ROLE}",
        f"GRANT UPDATE (message_masked, guidance_shown, reply, replied_at) ON handoffs"
        f" TO {PURGE_ROLE}",
    ) == module.GRANTS
    for statement in module.GRANTS:
        for word in ("INSERT", "DELETE", "TRUNCATE", "ALL", "REFERENCES", "TRIGGER"):
            assert word not in statement.split(), statement
        assert statement.split(" ON ")[1].split()[0] == "handoffs"  # no other table


def test_both_policies_are_restrictive_for_the_role_and_the_blank_can_only_null() -> None:
    module = migration_0018()
    blank, see = module.POLICIES

    assert blank == (
        f"CREATE POLICY purge_blanks_expired_text ON handoffs AS RESTRICTIVE FOR UPDATE"
        f" TO {PURGE_ROLE}"
        " USING (expires_at < now() AND (message_masked IS NOT NULL OR guidance_shown IS NOT NULL"
        " OR reply IS NOT NULL))"
        " WITH CHECK (message_masked IS NULL AND guidance_shown IS NULL AND reply IS NULL"
        " AND replied_at IS NULL)"
    )
    assert see == (
        f"CREATE POLICY purge_sees_expired ON handoffs AS RESTRICTIVE FOR SELECT TO {PURGE_ROLE}"
        " USING (expires_at < now())"
    )
    assert (*module.POLICIES, *module.GRANTS) == module.UPGRADE
    for column in module.BLANKED_COLUMNS:  # every blanked column, and only NULL, in the check
        assert f"{column} IS NULL" in blank.split(" WITH CHECK ")[1], column
    assert "PERMISSIVE" not in " ".join(module.POLICIES)


def test_0009s_permissive_policy_is_the_update_path_the_restrictive_ones_narrow() -> None:
    # A restrictive policy only narrows: the role's UPDATE needs a permissive one too. 0009's
    # `business_isolation` has no FOR (every command) and no TO (every role), so it is that path,
    # scoped to the current business; 0018 adds no permissive policy.
    isolation = migration_0009().row_security("handoffs")[2]

    assert isolation.startswith("CREATE POLICY business_isolation ON handoffs USING (")
    assert " FOR " not in isolation and " TO " not in isolation
    assert "AS RESTRICTIVE" in " ".join(migration_0018().POLICIES)


def test_the_downgrade_undoes_every_grant_and_policy_before_0017s_role_drop() -> None:
    module = migration_0018()

    assert (
        f"REVOKE ALL ON handoffs FROM {PURGE_ROLE}",
        "DROP POLICY purge_sees_expired ON handoffs",
        "DROP POLICY purge_blanks_expired_text ON handoffs",
    ) == module.DOWNGRADE


# ── With a database ──────────────────────────────────────────────────────────────────────────

HANDOFF_WITH_TEXT: Final = text(
    "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, guidance_shown, message_masked, reply, replied_at, retention_days, created_at)"
    " VALUES (:b, :s, :t, 'turn', 'safety', 'urgent', 'web', 'en', ARRAY[CAST(:canary AS text)],"
    " :canary, :canary, now(), :days, now() - make_interval(days => :age)) RETURNING id"
)
ROWS: Final = text(
    "SELECT id::text, row_to_json(h)::text FROM handoffs AS h WHERE business_id = :b"
)
BLANK: Final = staff_purge.PURGE_ROLE_HANDOFFS
OTHER_COLUMNS: Final = {
    "status": "status = 'open'",
    "staff_label": "staff_label = NULL",
    "priority": "priority = 'urgent'",
    "retention_days": "retention_days = 1",
    "created_at": "created_at = now() - interval '2 days'",
}
"""A column the role may not update, with a literal its CHECKs accept on the expired row holding
text (open, unlabelled, urgent, created 2 days ago with 1 day's retention: unchanged or valid)."""
BARE_BLANK: Final = text(
    "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
    " replied_at = NULL"
)
"""No WHERE: no column read, so only the role's grants and policies decide what it reaches."""


async def plant(connection: AsyncConnection, business: str) -> dict[str, str]:
    """As the owner: `business`'s expired hand-off holding text, its expired hand-off already
    blank, its live hand-off holding text, and (zara S2) an expired one holding text and a reply
    that a staff member resolved with a label, each on a session of its own (one open per
    session)."""
    planted: dict[str, str] = {}
    rows = (
        ("expired text", HANDOFF_WITH_TEXT, {"days": 1, "age": 2}),
        ("expired blank", HANDOFF_AS_OWNER, {"days": 1, "age": 2}),
        ("live text", HANDOFF_WITH_TEXT, {"days": 30, "age": 0}),
        ("expired resolved", HANDOFF_WITH_TEXT, {"days": 1, "age": 2}),
    )
    for name, statement, ages in rows:
        session = await connection.scalar(
            SESSION_FOR, {"b": business, "sha256": fresh_token(business).sha256}
        )
        values = {"b": business, "s": session, "t": secrets.token_hex(16), **ages}
        if statement is HANDOFF_WITH_TEXT:
            values["canary"] = f"e3b canary {business} {name}"
        planted[name] = str(await connection.scalar(statement, values))
    staff = await connection.scalar(STAFF, {"b": business})
    resolved = {"b": business, "id": planted["expired resolved"], "staff": staff}
    assert await connection.scalar(RESOLVE, resolved) is not None  # resolved, labelled 'needed'
    return planted


async def rows_of(connection: AsyncConnection, business: str) -> dict[str, dict[str, object]]:
    """Every hand-off of `business`, every column, read as the owner (who skips RLS)."""
    result = await connection.execute(ROWS, {"b": business})
    return {row[0]: json.loads(row[1]) for row in result}


def blanked(row: Mapping[str, object]) -> dict[str, object]:
    return dict(row) | dict.fromkeys(staff_purge.BLANKED_COLUMNS)


async def as_purge_role(connection: AsyncConnection, business: str | None) -> None:
    if business is not None:
        await connection.execute(SET_BUSINESS, {"b": business})
    # Postgres's messages in English, whatever the server's locale (`refusal` reads them); set as
    # the owner, since only a superuser may set lc_messages.
    await connection.exec_driver_sql("SET LOCAL lc_messages = 'C'")
    await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")


async def owners_count(connection: AsyncConnection, business: str) -> int:
    """What the owner's own statement would change, in a savepoint rolled back."""
    savepoint = await connection.begin_nested()
    count = (
        await connection.execute(staff_purge.PURGE_HANDOFFS, {"business_id": business})
    ).rowcount
    await savepoint.rollback()
    return int(count)


async def refusal(connection: AsyncConnection, sql: str, params: Mapping[str, object]) -> str:
    """'<SQLSTATE> <kind>' for a refused statement inside a savepoint, kind telling the blank
    policy's `WITH CHECK` (its name in the message) from a missing privilege by Postgres's own
    message (never a row value), or 'ran <rowcount>' when it runs."""
    try:
        async with connection.begin_nested():
            result = await connection.execute(text(sql), params)
    except DBAPIError as refused:
        state = getattr(refused.orig, "sqlstate", None)
        message = str(refused.orig)
        kind = "other"
        if f'policy "{migration_0018().BLANK_POLICY}"' in message:
            kind = "rls"
        elif "permission denied" in message:
            kind = "privilege"
        return f"{state} {kind}"
    return f"ran {result.rowcount}"


@integration
@pytest.mark.anyio
async def test_migration_0018_downgrades_and_upgrades_to_the_same_catalog() -> None:
    module, latest = migration_0018(), migration_0019()  # N5: 0019 down first, up last
    async with owner_rolled_back() as connection:
        before = await purge_catalog(connection)
        for statement in (*latest.DOWNGRADE, *module.DOWNGRADE):
            await connection.execute(text(statement))  # as op.execute does
        between = await purge_catalog(connection)
        for statement in (*module.UPGRADE, *latest.UPGRADE):
            await connection.execute(text(statement))
        after = await purge_catalog(connection)

    assert [row for row in before["columns"] if row[0] == "handoffs"]  # positive control
    for name in ("tables", "columns", "policies"):  # 0018's own rows gone, 0017's kept
        assert between[name] == [row for row in before[name] if row[0] != "handoffs"], name
    assert after == before


@integration
@pytest.mark.anyio
async def test_the_role_blanks_only_its_businesss_expired_text_and_keeps_every_other_column() -> (
    None
):
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        mine, other = await plant(connection, a), await plant(connection, b)
        a_before, b_before = await rows_of(connection, a), await rows_of(connection, b)
        owners = await owners_count(connection, a)
        await as_purge_role(connection, a)
        first = (await connection.execute(BLANK, {"business_id": a})).rowcount
        second = (await connection.execute(BLANK, {"business_id": a})).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        a_after, b_after = await rows_of(connection, a), await rows_of(connection, b)

    expired, resolved = mine["expired text"], mine["expired resolved"]
    assert a_before[expired]["message_masked"] and a_before[expired]["reply"]  # held text
    labelled = {key: a_before[resolved][key] for key in ("status", "staff_label")}
    assert labelled == {"status": "resolved", "staff_label": "needed"}  # zara S2's row
    assert a_before[resolved]["reply"] and a_before[resolved]["resolved_by"]
    assert (first, second) == (2, 0)  # both blanked; a second run changes nothing
    assert first == owners  # the count the owner's purge reports
    assert a_after[expired] == blanked(a_before[expired])  # text NULL, every other column kept
    # Resolved and labelled: blanked too (no `status <> 'resolved'` policy filters it out), and
    # its status, label, resolver and resolve time kept for M11.
    assert a_after[resolved] == blanked(a_before[resolved])
    for kept in ("live text", "expired blank"):
        assert a_after[mine[kept]] == a_before[mine[kept]], kept
    assert b_after == b_before and set(b_before) == set(other.values())  # (4) b untouched


@integration
@pytest.mark.anyio
async def test_a_bare_update_as_the_role_still_reaches_only_expired_rows_holding_text() -> None:
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        mine = await plant(connection, a)
        await plant(connection, b)
        a_before, b_before = await rows_of(connection, a), await rows_of(connection, b)
        await as_purge_role(connection, a)
        reached = (await connection.execute(BARE_BLANK)).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        a_after, b_after = await rows_of(connection, a), await rows_of(connection, b)

    assert reached == 2  # the expired open and resolved ones holding text
    assert a_after == a_before | {
        mine[name]: blanked(a_before[mine[name]]) for name in ("expired text", "expired resolved")
    }
    assert b_after == b_before


@integration
@pytest.mark.anyio
async def test_the_role_can_only_null_its_columns_and_reaches_no_unexpired_row() -> None:
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        mine = await plant(connection, a)
        before = await rows_of(connection, a)
        await as_purge_role(connection, a)
        expired, live = {"id": mine["expired text"]}, {"id": mine["live text"]}
        every_null = ", ".join(f"{c} = NULL" for c in staff_purge.BLANKED_COLUMNS)
        outcomes = {
            # The WITH CHECK: a non-NULL value, or a partial blank, is a new row it refuses.
            "rewrite": await refusal(
                connection, "UPDATE handoffs SET message_masked = 'x' WHERE id = :id", expired
            ),
            "rewrite reply": await refusal(
                connection,
                "UPDATE handoffs SET reply = 'x', replied_at = now() WHERE id = :id",
                expired,
            ),
            "partial": await refusal(
                connection, "UPDATE handoffs SET message_masked = NULL WHERE id = :id", expired
            ),
            # No UPDATE privilege on any other column (zara S1): a literal each, valid under
            # every CHECK, beside the full blank on the expired row holding text, so only the
            # missing UPDATE privilege can refuse it (red with a grant: below).
            **{
                f"update {column}": await refusal(
                    connection,
                    f"UPDATE handoffs SET {other}, {every_null} WHERE id = :id",  # noqa: S608
                    expired,
                )
                for column, other in OTHER_COLUMNS.items()
            },
            # `WHERE id` reads a column, so the SELECT policies apply too: either policy hides
            # the unexpired row here. The bare-UPDATE red proof is what isolates the UPDATE USING.
            "live": await refusal(
                connection,
                f"UPDATE handoffs SET {every_null} WHERE id = :id",  # noqa: S608
                live,
            ),
            # Reads: no text column, no RETURNING of one; delete, insert and truncate refused.
            "read text": await refusal(connection, "SELECT message_masked FROM handoffs", {}),
            "read row": await refusal(connection, "SELECT row_to_json(h) FROM handoffs h", {}),
            "returning": await refusal(
                connection,
                f"UPDATE handoffs SET {every_null} WHERE id = :id RETURNING reply",  # noqa: S608
                expired,
            ),
            "delete": await refusal(connection, "DELETE FROM handoffs", {}),
            "truncate": await refusal(connection, "TRUNCATE handoffs", {}),
        }
        seen = set(await connection.scalars(text("SELECT id::text FROM handoffs")))
        await connection.exec_driver_sql("RESET ROLE")
        after = await rows_of(connection, a)

    assert outcomes == {
        "rewrite": "42501 rls",
        "rewrite reply": "42501 rls",
        "partial": "42501 rls",
        **{f"update {column}": "42501 privilege" for column in OTHER_COLUMNS},
        "live": "ran 0",
        "read text": "42501 privilege",
        "read row": "42501 privilege",
        "returning": "42501 privilege",
        "delete": "42501 privilege",
        "truncate": "42501 privilege",
    }
    expired_keys = {mine[name] for name in ("expired text", "expired blank", "expired resolved")}
    assert seen == expired_keys  # keys of expired rows only
    assert after == before  # every attempt above was refused or reached nothing


@integration
@pytest.mark.anyio
async def test_with_no_business_set_a_bare_update_blanks_nothing_anywhere() -> None:
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        await plant(connection, a)
        await plant(connection, b)
        before = {business: await rows_of(connection, business) for business in (a, b)}
        setting = await connection.scalar(text("SELECT current_setting('app.business_id', true)"))
        await as_purge_role(connection, None)
        reached = (await connection.execute(BARE_BLANK)).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        after = {business: await rows_of(connection, business) for business in (a, b)}

    assert setting in (None, "")  # positive control: really unset
    assert reached == 0
    assert after == before


# ── Red proofs, each in the rolled-back transaction (DDL included) ───────────────────────────


async def replace_blank_policy(connection: AsyncConnection, clauses: str) -> None:
    module = migration_0018()
    await connection.execute(text(f"DROP POLICY {module.BLANK_POLICY} ON handoffs"))
    await connection.execute(
        text(
            f"CREATE POLICY {module.BLANK_POLICY} ON handoffs AS RESTRICTIVE FOR UPDATE"
            f" TO {PURGE_ROLE} {clauses}"
        )
    )


@integration
@pytest.mark.anyio
async def test_red_proof_without_the_with_check_the_role_could_rewrite_text() -> None:
    module = migration_0018()
    rewrite = text("UPDATE handoffs SET message_masked = 'rewritten' WHERE id = :id")
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        expired = (await plant(connection, a))["expired text"]
        await replace_blank_policy(connection, f"USING ({module.EXPIRED} AND {module.HOLDS_TEXT})")
        await as_purge_role(connection, a)
        rewritten = (await connection.execute(rewrite, {"id": expired})).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        after = (await rows_of(connection, a))[expired]

    assert rewritten == 1 and after["message_masked"] == "rewritten"  # the check is the fence


@integration
@pytest.mark.anyio
async def test_red_proof_without_the_using_the_role_would_blank_a_live_hand_off() -> None:
    module = migration_0018()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        mine = await plant(connection, a)
        before = await rows_of(connection, a)
        await replace_blank_policy(connection, f"WITH CHECK ({module.BLANKED})")
        await as_purge_role(connection, a)
        reached = (await connection.execute(BARE_BLANK)).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        after = await rows_of(connection, a)

    live = mine["live text"]
    assert reached == 4  # every hand-off of a, not 2 (the same statement under the real policy)
    assert after[live] == blanked(before[live]) != before[live]  # the live text went: red


@integration
@pytest.mark.anyio
async def test_red_proof_with_an_update_grant_on_status_the_same_statement_runs() -> None:
    # zara S1: the "other column" refusal above is the missing UPDATE privilege and nothing else:
    # grant it, and the very same statement (status beside the full blank) runs.
    every_null = ", ".join(f"{c} = NULL" for c in staff_purge.BLANKED_COLUMNS)
    statement = f"UPDATE handoffs SET {OTHER_COLUMNS['status']}, {every_null} WHERE id = :id"  # noqa: S608
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        expired = (await plant(connection, a))["expired text"]
        await connection.exec_driver_sql(f"GRANT UPDATE (status) ON handoffs TO {PURGE_ROLE}")
        await as_purge_role(connection, a)
        outcome = await refusal(connection, statement, {"id": expired})

    assert outcome == "ran 1"


@integration
@pytest.mark.anyio
async def test_red_proof_without_its_select_policy_the_role_would_read_live_keys() -> None:
    module = migration_0018()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        mine = await plant(connection, a)
        await connection.execute(text(f"DROP POLICY {module.SEE_POLICY} ON handoffs"))
        await as_purge_role(connection, a)
        seen = set(await connection.scalars(text("SELECT id::text FROM handoffs")))

    assert mine["live text"] in seen  # the policy is what hides it
