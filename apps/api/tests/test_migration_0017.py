"""Migration 0017: the narrow purge role (M10 PR 11; ADR 0021 D13 (a), ADR 0009).

Without a database: its statements, the role it creates, that it grants DELETE on the closed list
only and SELECT on keys and expiry only, that every policy is RESTRICTIVE and names the role, and
that the downgrade undoes all of it. With `RUN_INTEGRATION=1` (`make up`, migrations at head): the
round trip to the same catalog, the role's grants and attributes as the database holds them, and
on real rows, as the role: it sees and deletes only its business's expired rows (red without the
policy), an expired extraction's fields and review decisions go with it (also under an owner that
cannot skip RLS), and it can read no value column and touch no unlisted table (red with a grant).
The scheduled purge's own loop is in tests/canary/test_leakage.py; earlier migrations' round
trips step down and up through this one (tests/test_migrations.py, whose helpers this reuses).

M10 E3b: migration 0018 gives the same role UPDATE on expired hand-offs' text and SELECT on their
key and expiry (tests/test_migration_0018.py). The checks here that read the database at head
therefore expect 0018's column grants and policies on `handoffs` as well, and
this file's round trip steps down through 0018 first and back up through it last, as alembic would
(0018's grants and policies name the role 0017's downgrade drops). M10 N5: migration 0019 adds
UPDATE on the hand-offs' network key (its blank with the text) and alters 0018's blank policy, so
the same holds for it (`tests.test_migrations.purge_role_steps`).

M10 N10 (migration 0020) changes one rule here **on purpose**: the purge role may now read three
columns of `business_switches` (`business_id`, `m11_hold`, `m11_hold_since`), its own business's
row only (FORCE RLS), because 0020's trigger reads the hold as the invoker and the purge reports
its age. It still writes nothing there and reads no switch. So `column_grants_at_head` includes
those columns, `business_switches` joins the role's privileged relations, the probe that its
SELECT is refused now expects it to run (its DELETE is still refused), and the red proof of an
unlisted grant uses `sessions` instead.
"""

from collections.abc import Mapping
from typing import Final

import pytest
from sqlalchemy import TextClause, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.conftest import integration
from tests.owner.audit_db import become_scratch_owner
from tests.test_migrations import (
    AGE,
    MIGRATION_0017,
    NEW_EXTRACTION,
    RAW_DECISION,
    REVIEW_FIELD,
    SET_BUSINESS,
    STAFF,
    RecordingOp,
    migration_0017,
    migration_0018,
    migration_0019,
    migration_0020,
    new_business,
    owner_rolled_back,
    purge_role_steps,
    refused_sqlstate,
)
from vectapilot_api.db import APP_ROLE, PURGE_ROLE, role_problems
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.retention.purge import (
    CASCADED,
    NEVER_PURGED,
    PURGE_ROLE_TABLES,
    ROLE_REFUSED,
    PurgeRoleRefused,
    require_purge_role,
)
from vectapilot_api.retention.purge import ROLE_FACTS as PURGE_ROLE_FACTS

# ── Without a database ───────────────────────────────────────────────────────────────────────


def test_migration_0017_upgrade_and_downgrade_run_their_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = migration_0017()
    recorder = RecordingOp()
    monkeypatch.setattr(module, "op", recorder)

    module.upgrade()
    module.downgrade()

    assert recorder.executed == [*module.UPGRADE, *module.DOWNGRADE]
    assert (module.revision, module.down_revision) == ("0017", "0016")
    assert SCHEMA_HISTORY[SCHEMA_HISTORY.index("0017") - 1] == "0016"  # in the image, in order
    assert MIGRATION_0017.name == "0017_purge_role.py"
    # `op.execute` wraps each string in `text()`: no ":name" in it may turn into a bind.
    dialect = postgresql.asyncpg.dialect()  # type: ignore[no-untyped-call]
    for statement in (*module.UPGRADE, *module.DOWNGRADE):
        compiled = text(statement).compile(dialect=dialect)
        assert compiled.params == {}, statement


def test_the_role_is_the_codes_and_created_without_any_power() -> None:
    module = migration_0017()
    created = module.create_role_sql(module.PURGE_ROLE)

    assert module.PURGE_ROLE == PURGE_ROLE
    assert module.UPGRADE[0] == created
    for attribute in ("NOLOGIN", "NOSUPERUSER", "NOBYPASSRLS", "NOCREATEDB", "NOCREATEROLE"):
        assert attribute in created, attribute
    assert "NOINHERIT" in created and "NOREPLICATION" in created
    assert "RAISE EXCEPTION" in created  # an existing SUPERUSER or BYPASSRLS role is refused
    assert "PASSWORD" not in " ".join(module.UPGRADE)  # never a secret in a migration
    assert module.DOWNGRADE[-1] == module.drop_role_sql(module.PURGE_ROLE)
    assert module.CREATED_HERE in module.drop_role_sql(module.PURGE_ROLE)


def test_it_grants_delete_on_the_closed_list_and_select_on_keys_and_expiry_only() -> None:
    module = migration_0017()
    granted = [statement.split() for statement in module.GRANTS]

    assert module.PURGED_TABLES == PURGE_ROLE_TABLES
    assert granted[0] == ["GRANT", "USAGE", "ON", "SCHEMA", "public", "TO", PURGE_ROLE]
    deletes = [g for g in granted if g[1] == "DELETE"]
    selects = [statement for statement in module.GRANTS if " SELECT (" in statement]
    assert [g[3] for g in deletes] == list(module.PURGED_TABLES)
    assert len(granted) == 1 + 2 * len(module.PURGED_TABLES)
    assert selects == [
        f"GRANT SELECT ({', '.join(module.SELECT_COLUMNS[t])}) ON {t} TO {PURGE_ROLE}"
        for t in module.PURGED_TABLES
    ]
    for statement in module.GRANTS:
        for word in ("INSERT", "UPDATE", "TRUNCATE", "ALL", "REFERENCES", "TRIGGER"):
            assert word not in statement.split(), statement
    every_column = {c for columns in module.SELECT_COLUMNS.values() for c in columns}
    assert every_column == {"business_id", "expires_at", "session_id", "trace_id"}
    named = {statement.split(" ON ")[-1].split()[0] for statement in module.GRANTS[1:]}
    assert named == set(module.PURGED_TABLES)
    assert not named & (NEVER_PURGED | set(CASCADED))


def test_every_policy_is_restrictive_for_the_role_and_shows_only_expired_rows() -> None:
    module = migration_0017()

    assert len(module.POLICIES) == len(module.PURGED_TABLES)
    for table, policy in zip(module.PURGED_TABLES, module.POLICIES, strict=True):
        assert policy.startswith(
            f"CREATE POLICY purge_sees_expired ON {table} AS RESTRICTIVE FOR ALL TO {PURGE_ROLE}"
            " USING ("
        ), policy
        assert "expires_at < now()" in policy
        assert "PERMISSIVE" not in policy and "WITH CHECK" not in policy
    rating = module.POLICIES[module.PURGED_TABLES.index("turn_feedback")]
    for join in ("t.business_id = turn_feedback.business_id", "t.session_id", "t.trace_id"):
        assert join in rating, join
    assert "t.expires_at < now()" in rating


def test_the_downgrade_undoes_every_grant_and_policy() -> None:
    module = migration_0017()
    revoked = {s.split()[3] for s in module.DOWNGRADE if s.startswith("REVOKE ALL ON ")}
    dropped = {s.split()[-1] for s in module.DOWNGRADE if s.startswith("DROP POLICY ")}

    assert revoked == dropped == set(module.PURGED_TABLES)
    assert f"REVOKE USAGE ON SCHEMA public FROM {PURGE_ROLE}" in module.DOWNGRADE
    # Privileges and policies name the role: both go before the role does.
    assert max(module.DOWNGRADE.index(s) for s in module.DOWNGRADE[:-1]) < len(module.DOWNGRADE) - 1


# ── With a database ──────────────────────────────────────────────────────────────────────────

ROLE_FACTS: Final = text(
    "SELECT rolsuper, rolbypassrls, rolinherit, rolcreaterole, rolcreatedb, rolreplication,"
    " shobj_description(oid, 'pg_authid') AS comment,"
    " EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid) AS member,"
    " EXISTS (SELECT 1 FROM pg_catalog.pg_class c WHERE c.relowner = r.oid) AS owns"
    " FROM pg_catalog.pg_roles r WHERE rolname = :role"
)
PURGE_GRANTS: Final = {
    "tables": text(
        "SELECT table_name::text, privilege_type::text FROM information_schema.role_table_grants"
        " WHERE grantee = :role ORDER BY 1, 2"
    ),
    "columns": text(
        "SELECT table_name::text, column_name::text, privilege_type::text"
        " FROM information_schema.column_privileges WHERE grantee = :role ORDER BY 1, 2, 3"
    ),
    "policies": text(
        "SELECT tablename::text, policyname::text, permissive, roles::text[], cmd, qual,"
        " with_check FROM pg_catalog.pg_policies WHERE :role = ANY(roles) ORDER BY 1, 2"
    ),
    "schema": text("SELECT has_schema_privilege(:role, 'public', 'USAGE')"),
}


async def purge_catalog(connection: AsyncConnection) -> dict[str, list[tuple[object, ...]]]:
    """Everything the database grants the purge role, and every policy naming it."""
    params = {"role": PURGE_ROLE}
    rows = {
        name: [tuple(row) for row in (await connection.execute(query, params)).all()]
        for name, query in PURGE_GRANTS.items()
        if name != "schema"
    }
    exists = await connection.scalar(
        text("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :role"), params
    )
    if exists:
        rows["schema"] = [(await connection.scalar(PURGE_GRANTS["schema"], params),)]
    return rows


@integration
@pytest.mark.anyio
async def test_migration_0017_downgrades_and_upgrades_to_the_same_catalog() -> None:
    # 0019 and 0018 down first, up last (docstring): the three as alembic steps through them.
    module, steps = migration_0017(), purge_role_steps()
    async with owner_rolled_back() as connection:
        facts = (await connection.execute(ROLE_FACTS, {"role": PURGE_ROLE})).one()
        before = await purge_catalog(connection)
        for statement in steps.DOWNGRADE:
            await connection.execute(text(statement))  # as op.execute does
        gone = await purge_catalog(connection)
        role_after_downgrade = await connection.scalar(
            text("SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = :role"),
            {"role": PURGE_ROLE},
        )
        for statement in steps.UPGRADE:
            await connection.execute(text(statement))  # as op.execute does
        after = await purge_catalog(connection)

    assert facts.comment == module.CREATED_HERE  # CI's role is the migration's own
    assert role_after_downgrade == 0
    assert gone == {"tables": [], "columns": [], "policies": []}
    assert after == before


def column_grants_at_head() -> set[tuple[str, str, str]]:
    """Every column privilege the role holds at head: 0017's SELECT on keys and expiry, and 0018's
    SELECT on the hand-offs' key and expiry and UPDATE on their blanked columns (E3b), 0019's
    UPDATE on their network key (N5), and 0020's SELECT on the hold's columns (N10)."""
    module, later, latest = migration_0017(), migration_0018(), migration_0019()
    hold = migration_0020()
    return (
        {
            (table, column, "SELECT")
            for table, columns in module.SELECT_COLUMNS.items()
            for column in columns
        }
        | {(later.TABLE, column, "SELECT") for column in later.SELECT_COLUMNS}
        | {(later.TABLE, column, "UPDATE") for column in later.BLANKED_COLUMNS}
        | {(latest.TABLE, latest.COLUMN, "UPDATE")}
        | {(hold.TABLE, column, "SELECT") for column in hold.PURGE_COLUMNS}
    )


@integration
@pytest.mark.anyio
async def test_migration_0017s_role_and_grants_are_the_decided_ones() -> None:
    module, later = migration_0017(), migration_0018()
    async with owner_rolled_back() as connection:
        facts = (await connection.execute(ROLE_FACTS, {"role": PURGE_ROLE})).one()
        catalog = await purge_catalog(connection)

    assert (facts.rolsuper, facts.rolbypassrls, facts.rolinherit) == (False, False, False)
    assert (facts.rolcreaterole, facts.rolcreatedb, facts.rolreplication) == (False, False, False)
    assert (facts.member, facts.owns) == (False, False)  # no inherited power, owns nothing
    # Table-wide: DELETE on 0017's list only (0018 grants columns only, never a table privilege).
    assert set(catalog["tables"]) == {(table, "DELETE") for table in module.PURGED_TABLES}
    assert set(catalog["columns"]) == column_grants_at_head()
    assert catalog["schema"] == [(True,)]
    policies = [(p[0], p[1], p[2], p[3], p[4], p[6] is not None) for p in catalog["policies"]]
    assert sorted(policies) == sorted(
        [
            *(
                (table, "purge_sees_expired", "RESTRICTIVE", [PURGE_ROLE], "ALL", False)
                for table in module.PURGED_TABLES
            ),
            # E3b (0018): the blank, with its WITH CHECK, and the reads of expired rows only.
            (later.TABLE, later.BLANK_POLICY, "RESTRICTIVE", [PURGE_ROLE], "UPDATE", True),
            (later.TABLE, later.SEE_POLICY, "RESTRICTIVE", [PURGE_ROLE], "SELECT", False),
        ]
    )


async def plant_extractions(connection: AsyncConnection, business: str) -> dict[str, object]:
    """As the owner: an expired and a live extraction of `business`, each with a review field and
    a confirm decision by a staff member (0011)."""
    member = await connection.scalar(STAFF, {"b": business})
    expired = (await connection.execute(NEW_EXTRACTION, {"b": business, "days": 7})).one()
    live = (await connection.execute(NEW_EXTRACTION, {"b": business, "days": 30})).one()
    for row in (expired, live):
        await connection.execute(REVIEW_FIELD, {"b": business, "e": row.id, "field": "pet_name"})
        decision = {"b": business, "e": row.id, "field": "pet_name", "decision": "confirmed"}
        await connection.execute(RAW_DECISION, decision | {"value": None, "staff": member})
    assert await connection.scalar(AGE, {"b": business, "id": expired.id, "days": 8}) is True
    return {"expired": expired.id, "live": live.id}


COUNTS: Final = {
    table: text(f"SELECT count(*) FROM {table} WHERE business_id = :b")  # noqa: S608
    for table in ("extractions", "extraction_fields", "extraction_reviews")
}


async def counts(connection: AsyncConnection, business: str) -> dict[str, int]:
    return {
        table: int(await connection.scalar(query, {"b": business}) or 0)
        for table, query in COUNTS.items()
    }


async def as_purge_role(connection: AsyncConnection, business: str) -> None:
    await connection.execute(SET_BUSINESS, {"b": business})
    await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")


VISIBLE: Final = text("SELECT business_id, expires_at < now() AS expired FROM extractions")


@integration
@pytest.mark.anyio
async def test_the_purge_role_sees_and_deletes_only_its_businesss_expired_rows() -> None:
    async with owner_rolled_back() as connection:
        a, b = await new_business(connection), await new_business(connection)
        for business in (a, b):
            await plant_extractions(connection, business)
        b_before = await counts(connection, b)
        await as_purge_role(connection, a)
        seen = sorted(tuple(row) for row in (await connection.execute(VISIBLE)).all())
        # No clause at all: the role's policies alone decide what goes.
        deleted = (await connection.execute(text("DELETE FROM extractions"))).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        a_after, b_after = await counts(connection, a), await counts(connection, b)

    assert seen == [(a, True)]  # a's live row and every row of b do not exist for the role
    assert deleted == 1
    # The expired extraction went with its field and its decision; the live one kept both.
    assert a_after == {"extractions": 1, "extraction_fields": 1, "extraction_reviews": 1}
    assert (
        b_after == b_before == {"extractions": 2, "extraction_fields": 2, "extraction_reviews": 2}
    )


@integration
@pytest.mark.anyio
async def test_red_proof_without_its_policy_the_purge_role_would_see_live_rows() -> None:
    module = migration_0017()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await plant_extractions(connection, a)
        await connection.execute(text(f"DROP POLICY {module.POLICY} ON extractions"))
        await as_purge_role(connection, a)
        seen = sorted(tuple(row) for row in (await connection.execute(VISIBLE)).all())

    assert seen == [(a, False), (a, True)]  # the live row shows: the policy is what hides it


@integration
@pytest.mark.anyio
async def test_the_cascade_runs_under_an_owner_that_cannot_skip_rls() -> None:
    # On a deployed database the tables' owner is no superuser and has no BYPASSRLS. A cascade
    # runs as the referencing table's owner with row-level security set aside, so the purge role
    # needs nothing on the fields or the decisions: here with a scratch owner of that kind.
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        planted = await plant_extractions(connection, a)
        await become_scratch_owner(connection, ("extractions", *CASCADED))
        await connection.exec_driver_sql("RESET ROLE")
        await as_purge_role(connection, a)
        deleted = (
            await connection.execute(
                text("DELETE FROM extractions WHERE business_id = :b AND expires_at < now()"),
                {"b": a},
            )
        ).rowcount
        await connection.exec_driver_sql("RESET ROLE")
        left = await counts(connection, a)
        kept = await connection.scalar(
            text("SELECT id FROM extractions WHERE business_id = :b"), {"b": a}
        )

    assert deleted == 1
    assert left == {"extractions": 1, "extraction_fields": 1, "extraction_reviews": 1}
    assert kept == planted["live"]


EFFECTIVE: Final = text(
    """
    SELECT n.nspname::text AS schema, c.relname::text AS name, c.relkind::text AS kind,
           CASE WHEN c.relkind = 'S'
                THEN has_sequence_privilege(:role, c.oid, 'USAGE,SELECT,UPDATE')
                ELSE has_table_privilege(
                         :role, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                     OR has_any_column_privilege(:role, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
           END AS any_privilege,
           c.relkind <> 'S' AND has_table_privilege(:role, c.oid, 'DELETE') AS can_delete,
           c.relkind <> 'S' AND has_table_privilege(
               :role, c.oid, 'SELECT,INSERT,UPDATE,TRUNCATE,REFERENCES,TRIGGER') AS other_table
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE NOT starts_with(n.nspname, 'pg_') AND n.nspname <> 'information_schema'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    """
)
"""Every relation outside the pg_* schemas and information_schema, with the purge role's
EFFECTIVE privileges (zara S4 (b)): grants to PUBLIC and through memberships count, so a table
added later (PR 10's `business_switches` included) is covered without being named."""
COLUMN_PRIVILEGES: Final = text(
    """
    SELECT c.relname::text AS name, a.attname::text AS column_name,
           has_column_privilege(:role, c.oid, a.attnum, 'SELECT') AS can_select,
           has_column_privilege(:role, c.oid, a.attnum, 'UPDATE') AS can_update,
           has_column_privilege(:role, c.oid, a.attnum, 'INSERT,REFERENCES') AS can_insert
    FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
    WHERE c.relname = ANY(CAST(:tables AS text[])) AND a.attnum > 0 AND NOT a.attisdropped
    """
)


async def effective(connection: AsyncConnection) -> list[tuple[object, ...]]:
    return [tuple(r) for r in (await connection.execute(EFFECTIVE, {"role": PURGE_ROLE})).all()]


async def sqlstate_of(connection: AsyncConnection, statement: TextClause) -> str | None:
    """The SQLSTATE `statement` fails with inside a savepoint, or None when it runs (the red
    proofs need the second answer, which `refused_sqlstate` treats as a failure)."""
    try:
        async with connection.begin_nested():
            await connection.execute(statement)
    except DBAPIError as refused:
        return getattr(refused.orig, "sqlstate", None)
    return None


async def probes(connection: AsyncConnection, tables: tuple[str, ...]) -> Mapping[str, object]:
    found: dict[str, object] = {}
    for table in tables:
        select = text(f"SELECT count(*) FROM {table}")  # noqa: S608
        delete = text(f"DELETE FROM {table}")  # noqa: S608
        found[f"select {table}"] = await sqlstate_of(connection, select)
        found[f"delete {table}"] = await sqlstate_of(connection, delete)
    return found


@integration
@pytest.mark.anyio
async def test_the_purge_role_holds_privileges_on_exactly_the_closed_list() -> None:
    # The closed list at head: 0017's tables (DELETE), `handoffs` (0018, E3b: column grants
    # only) and `business_switches` (0020, N10: SELECT on the hold's three columns only). By
    # effective privilege, PUBLIC and memberships included (zara S4 (b)).
    module, later, hold = migration_0017(), migration_0018(), migration_0020()
    listed = {*module.PURGED_TABLES, later.TABLE, hold.TABLE}
    async with owner_rolled_back() as connection:
        relations = await effective(connection)
        columns = (
            await connection.execute(
                COLUMN_PRIVILEGES, {"role": PURGE_ROLE, "tables": sorted(listed)}
            )
        ).all()
        # Red proof: a grant to PUBLIC on an unlisted table shows in the same enumeration.
        await connection.exec_driver_sql("GRANT SELECT ON sessions TO PUBLIC")
        widened = {r[1] for r in await effective(connection) if r[3]}

    privileged = {(r[0], r[1]) for r in relations if r[3]}
    assert len(relations) > len(listed)  # positive control: every relation listed
    assert privileged == {("public", table) for table in listed}
    assert {r[1] for r in relations if r[4]} == set(module.PURGED_TABLES)  # DELETE there only
    assert not [r for r in relations if r[5]]  # no table-wide SELECT, INSERT, ... anywhere
    granted = {
        (r.name, r.column_name, privilege)
        for r in columns
        for privilege, held in (("SELECT", r.can_select), ("UPDATE", r.can_update))
        if held
    }
    assert granted == column_grants_at_head()
    assert not [r for r in columns if r.can_insert]
    assert widened == listed | {"sessions"}


@integration
@pytest.mark.anyio
async def test_the_purge_role_reads_no_value_column_and_writes_nothing_but_deletes() -> None:
    module = migration_0017()
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await plant_extractions(connection, a)
        await as_purge_role(connection, a)
        refusals: dict[str, object] = {}
        for table in module.PURGED_TABLES:
            refusals[f"value of {table}"] = await refused_sqlstate(
                connection,
                text(f"SELECT row_to_json(t) FROM {table} AS t"),  # noqa: S608
                {},
            )
            refusals[f"update {table}"] = await refused_sqlstate(
                connection,
                text(f"UPDATE {table} SET business_id = business_id"),  # noqa: S608
                {},
            )
        refusals["insert extractions"] = await refused_sqlstate(
            connection, NEW_EXTRACTION, {"b": a, "days": 1}
        )
        refusals["truncate extractions"] = await refused_sqlstate(
            connection, text("TRUNCATE extractions"), {}
        )
        # `handoffs` is 0018's now (its own refusals: tests/test_migration_0018.py).
        unlisted = ("tool_audit", "owner_audit", "business_switches")
        refusals.update(await probes(connection, unlisted))

    # Deliberately changed by ledger N10 (module docstring): 0020 lets the role read three
    # columns of its own business's `business_switches` row (the trigger reads the hold as the
    # invoker), so `SELECT count(*)` there now runs; its DELETE is still refused, and it may read
    # no switch (tests/test_migration_0020.py).
    assert refusals.pop("select business_switches") is None
    assert refusals == dict.fromkeys(refusals, "42501")  # insufficient_privilege, every one


@integration
@pytest.mark.anyio
async def test_red_proof_a_grant_on_an_unlisted_table_is_caught() -> None:
    # N10: `sessions`, not `business_switches`, whose SELECT 0020 now grants (docstring).
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await connection.exec_driver_sql(f"GRANT SELECT, DELETE ON sessions TO {PURGE_ROLE}")
        await as_purge_role(connection, a)
        refusals = await probes(connection, ("sessions",))

    assert (
        refusals
        == {"select sessions": None, "delete sessions": None}
        != dict.fromkeys(refusals, "42501")
    )


@integration
@pytest.mark.anyio
async def test_the_app_role_still_cannot_delete_and_never_sees_expired_rows() -> None:
    # 0017 adds nothing for the app role: its expiry policies and its missing DELETE hold.
    async with owner_rolled_back() as connection:
        a = await new_business(connection)
        await plant_extractions(connection, a)
        await connection.execute(SET_BUSINESS, {"b": a})
        await connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        seen = sorted(tuple(row) for row in (await connection.execute(VISIBLE)).all())
        refused = await refused_sqlstate(connection, text("DELETE FROM extractions"), {})
        member = await connection.scalar(
            text("SELECT pg_has_role(current_user, :purge, 'MEMBER')"), {"purge": PURGE_ROLE}
        )

    assert seen == [(a, False)]
    assert refused == "42501"
    assert member is False


# ── zara S3: a membership in any role is refused, by the job and by the migration ───────────


@integration
@pytest.mark.anyio
async def test_a_purge_role_with_any_membership_is_refused_by_the_jobs_check() -> None:
    async with owner_rolled_back() as connection:
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        await require_purge_role(connection, timeouts=False)  # positive control: passes as made
        await connection.exec_driver_sql("RESET ROLE")
        await connection.exec_driver_sql(f"GRANT pg_read_all_data TO {PURGE_ROLE}")
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        facts = (await connection.execute(PURGE_ROLE_FACTS)).one()
        # What the membership adds: the right to `SET ROLE pg_read_all_data`. NOINHERIT keeps its
        # privileges off until that SET ROLE, and this session's user is the owner (who may SET
        # ROLE to anything), so a read here would prove nothing: ask Postgres for the membership.
        widened = await connection.scalar(
            text("SELECT pg_has_role(:purge, 'pg_read_all_data', 'MEMBER')"),
            {"purge": PURGE_ROLE},
        )
        with pytest.raises(PurgeRoleRefused) as refused:
            await require_purge_role(connection, timeouts=False)

    # Red without the S3 check: the earlier checks alone pass this role.
    assert facts.name == PURGE_ROLE and facts.member_of_any is True
    assert not role_problems(
        superuser=bool(facts.rolsuper),
        bypassrls=bool(facts.rolbypassrls),
        member_of_privileged=bool(facts.member_of_privileged),
        owns_relations=bool(facts.owns_relations),
    )
    assert widened is True  # the membership really lets the role become a reader of all data
    assert str(refused.value) == ROLE_REFUSED


@integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    "widen",
    [
        f"GRANT pg_read_all_data TO {PURGE_ROLE}",
        f"ALTER ROLE {PURGE_ROLE} CREATEROLE",
        f"ALTER ROLE {PURGE_ROLE} REPLICATION",
    ],
    ids=["membership", "createrole", "replication"],
)
async def test_the_migration_refuses_an_existing_role_with_a_power_or_membership(
    widen: str,
) -> None:
    module = migration_0017()
    create = text(module.create_role_sql(PURGE_ROLE))
    async with owner_rolled_back() as connection:
        as_made = await sqlstate_of(connection, create)  # positive control: the role as made
        await connection.exec_driver_sql(widen)
        widened = await sqlstate_of(connection, create)

    assert as_made is None
    assert widened == "P0001"  # raise_exception: the role is refused, never kept as it is
