"""Migration 0013: untraced app errors in `trace_drops` (M10 PR 12, ADR 0021 D28 (a); O1, R4,
noah F4).

Without a database: its statements, that its lists are the code's and 0012's, that it grants an
insert on one column only, and that its pattern holds a class name and never a sentence. With
`RUN_INTEGRATION=1` (`make up`, migrations at head): its downgrade and upgrade round-trip to the
same catalog with an `app_error` row present, and the app role, under RLS, may store a class name
and a count for its own business only. 0012's own tests step down and up through 0013 (in
tests/test_migrations.py, whose helpers this module reuses).
"""

import re
from typing import Final, get_args

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from tests.conftest import integration
from tests.test_migrations import (
    MIGRATION_0013,
    RecordingOp,
    as_app,
    catalog_rows,
    migration_0012,
    migration_0013,
    new_business,
    new_business_as_owner,
    owner_rolled_back,
    privileged_roles_of,
    refused_sqlstate,
)
from vectapilot_api.db import APP_ROLE, PURGE_ROLE

TABLE: Final = ("trace_drops",)
APP_ERROR_AS_OWNER: Final = text(
    "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, error_type)"
    " VALUES (:b, 'app_error', 1, now(), now(), 'RuntimeError')"
)
DROP_AS_APP: Final = text(
    "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, retention_days,"
    " error_type) VALUES (:b, :reason, :count, now(), now(), 90, :error_type)"
)


def test_migration_0013_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0013()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0013", "0012")
    assert MIGRATION_0013.name == "0013_untraced_app_errors.py"
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert (compiled.params, str(compiled)) == ({}, statement)


def test_migration_0013s_lists_are_the_codes_and_0012s() -> None:
    from vectapilot_api.trace import writer
    from vectapilot_api.trace.types import ClassName, StoredDrop

    module, earlier = migration_0013(), migration_0012()

    assert tuple(reason.value for reason in StoredDrop) == module.DROP_REASONS  # in its order
    assert module.PREVIOUS_DROP_REASONS == earlier.DROP_REASONS
    assert StoredDrop.APP_ERROR.value == module.APP_ERROR
    assert module.LIST_CHECKS == {"trace_drops_reason": module.DROP_REASONS}
    assert get_args(ClassName)[1].pattern == module.CLASS_NAME
    assert module.APP_ROLE == APP_ROLE
    assert (*earlier.DROP_INSERT_COLUMNS, *module.DROP_INSERT_COLUMNS) == writer.DROP_COLUMNS
    # The downgrade restores 0012's CHECK as 0012 wrote it (same name, same list).
    restored = (
        f"CONSTRAINT trace_drops_reason CHECK (reason IN ({earlier._one_of(earlier.DROP_REASONS)}))"
    )
    assert restored in module.DOWNGRADE[-1]
    assert sum(restored in statement for statement in earlier.CREATE_TABLES) == 1


def test_migration_0013_grants_one_insert_column_and_nothing_else() -> None:
    module = migration_0013()

    grants = [s for s in module.UPGRADE if s.startswith(("GRANT", "REVOKE"))]
    assert grants == [f"GRANT INSERT (error_type) ON trace_drops TO {APP_ROLE}"]
    joined = " ".join(module.UPGRADE)
    for word in ("UPDATE", "DELETE", "TRUNCATE", " ALL ", "DISABLE", "NO FORCE", "POLICY"):
        assert word not in joined, word  # RLS, FORCE and the policies stay 0012's
    assert module.DOWNGRADE[0] == "DELETE FROM trace_drops WHERE reason = 'app_error'"


def test_the_class_name_pattern_holds_names_and_never_a_sentence() -> None:
    pattern = re.compile(migration_0013().CLASS_NAME)

    for name in ("RuntimeError", "TimeoutError", "_Private", "E" + "a" * 99, "HTTPException2"):
        assert pattern.fullmatch(name), name
    for refused in ("", "E" + "a" * 100, "call me on +91", "a.b", "Error: boom", "9Lives", "é"):
        assert not pattern.fullmatch(refused), refused


@integration
@pytest.mark.anyio
async def test_migration_0013_downgrades_and_upgrades_to_the_same_schema() -> None:
    # CI ran `alembic upgrade head`. Its own downgrade and upgrade SQL in one rolled-back
    # transaction, with an `app_error` row present (the downgrade deletes it: 0012's CHECK would
    # refuse it); the catalog afterwards equals the one before.
    module = migration_0013()
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        await connection.execute(APP_ERROR_AS_OWNER, {"b": business})
        before = await catalog_rows(connection, TABLE)
        for statement in module.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        gone = await catalog_rows(connection, TABLE)
        left = await connection.scalar(
            text("SELECT count(*) FROM trace_drops WHERE business_id = :b"), {"b": business}
        )
        for statement in module.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        after = await catalog_rows(connection, TABLE)

    assert before["tables"] == [("trace_drops", True, True)]  # RLS enabled and forced
    assert "error_type" in {row[1] for row in before["columns"]}
    assert "error_type" not in {row[1] for row in gone["columns"]}
    assert ("trace_drops", "error_type", "INSERT") not in set(gone["column_grants"])
    assert left == 0
    assert after == before


@integration
@pytest.mark.anyio
async def test_migration_0013_lets_the_app_store_a_class_name_and_a_count_for_its_business() -> (
    None
):
    async with owner_rolled_back() as connection:
        business = await new_business(connection)
        granted = await privileged_roles_of(connection, TABLE)
        await as_app(connection, business)

        good = {"b": business, "reason": "app_error", "count": 3, "error_type": "RuntimeError"}
        await connection.execute(DROP_AS_APP, good)
        await connection.execute(DROP_AS_APP, good | {"error_type": None})  # not class-shaped
        await connection.execute(DROP_AS_APP, good | {"reason": "queue_full", "error_type": None})
        for bad in (
            {"error_type": "call me on +91 00000 20777"},  # a message, never stored
            {"error_type": "E" + "a" * 100},
            {"reason": "queue_full"},  # a class name on another reason
            {"reason": "crashed"},  # not a stored reason
            {"count": 0},
        ):
            assert await refused_sqlstate(connection, DROP_AS_APP, good | bad) == "23514", bad
        for sql in (
            "UPDATE trace_drops SET count = count + 1 WHERE business_id = :b",
            "UPDATE trace_drops SET error_type = 'KeyError' WHERE business_id = :b",
            "DELETE FROM trace_drops WHERE business_id = :b",
        ):
            assert await refused_sqlstate(connection, text(sql), {"b": business}) == "42501", sql
        other = await new_business_as_owner(connection)  # RLS: never another business's row
        assert await refused_sqlstate(connection, DROP_AS_APP, good | {"b": other}) == "42501"
        seen = (
            await connection.execute(
                text("SELECT business_id, reason, error_type, count FROM trace_drops")
            )
        ).all()

    assert granted == {"trace_drops": {APP_ROLE, PURGE_ROLE}}  # M10 PR 11: 0017's DELETE
    assert sorted((tuple(row) for row in seen), key=repr) == sorted(
        [
            (business, "app_error", "RuntimeError", 3),
            (business, "app_error", None, 3),
            (business, "queue_full", None, 3),
        ],
        key=repr,
    )
