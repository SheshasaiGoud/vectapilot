"""The owner CLI's statements against Postgres (M8 PR 1; S5, D4 (a), migration 0008). Integration.

`run_with_owner` runs each command in one owner transaction of its business, as
`python -m vectapilot_api.staff` does: add a member, issue a link (only its hash stored, its expiry
from the database's clock), disable the member (their live sessions revoked, other members'
left; a link for them is then refused), and the
refusals the database decides (an unregistered business, a member of another business). A planted
business is removed afterwards, its rows first.

M10 PR 8: every command writes one `owner_audit` row (migration 0015): `ok` with its counts in
the command's transaction, `refused` or `failed` in a transaction of its own after the rollback;
never a name, a staff id, a token or a token's hash. The test businesses' audit rows are removed
afterwards (`tests.owner.audit_db.forget_audit`).
"""

import secrets
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Final
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.sessions import SESSION_UPROOT
from tests.conftest import integration
from tests.owner.audit_db import AuditRow, audit_rows, forget_audit
from vectapilot_api.auth.store import SessionKind, StaffRole, insert_session
from vectapilot_api.auth.tokens import make_token, parse_token, token_sha256
from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import business_transaction
from vectapilot_api.staff.cli import Add, Disable, IssueLink, run_with_owner
from vectapilot_api.staff.owner import IssuedLink

pytestmark = [integration, pytest.mark.anyio]

ORIGIN: Final = "https://api.vectapilot.example"
ACTOR: Final = "test-suite"


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def businesses(owner: AsyncEngine) -> AsyncIterator[tuple[str, str]]:
    """Two registered fictional businesses, removed afterwards with their 0008 rows."""
    ids = (f"staffcli-a-{secrets.token_hex(4)}", f"staffcli-b-{secrets.token_hex(4)}")
    try:
        for business_id in ids:
            async with business_transaction(owner, business_id) as connection:
                await connection.execute(
                    text("INSERT INTO businesses (business_id) VALUES (:b)"), {"b": business_id}
                )
        yield ids
    finally:
        for business_id in ids:
            async with business_transaction(owner, business_id) as connection:
                for statement in (
                    *SESSION_UPROOT,
                    text("DELETE FROM businesses WHERE business_id = :b"),
                ):
                    await connection.execute(statement, {"b": business_id})
        await forget_audit(owner, *ids)


async def staff_session(engine: AsyncEngine, business_id: str, staff_id: UUID) -> UUID:
    """A live staff session for `staff_id`, stored through `auth.store` (as a login would)."""
    async with business_transaction(engine, business_id) as connection:
        stored = await insert_session(
            connection,
            parse_token(make_token(business_id)),
            kind=SessionKind.STAFF,
            lifetime_s=28_800,
            staff_id=staff_id,
        )
    return stored.session_id


async def revoked(engine: AsyncEngine, business_id: str, session_id: UUID) -> bool:
    async with business_transaction(engine, business_id) as connection:
        value = await connection.scalar(
            text("SELECT revoked_at IS NOT NULL FROM sessions WHERE business_id = :b AND id = :id"),
            {"b": business_id, "id": session_id},
        )
    return bool(value)


async def test_add_issue_and_disable_as_the_owner(
    owner: AsyncEngine, businesses: tuple[str, str]
) -> None:
    a, _ = businesses
    url = owner_url()

    staff_id = await run_with_owner(
        url, Add(a, "Synthetic Reviewer", StaffRole.REVIEWER), "test", actor=ACTOR
    )
    assert isinstance(staff_id, UUID)
    issued = await run_with_owner(url, IssueLink(a, staff_id, 900, ORIGIN), "test", actor=ACTOR)

    assert isinstance(issued, IssuedLink)
    assert parse_token(issued.token).business_id == a
    async with business_transaction(owner, a) as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT staff_id, token_sha256, expires_at - created_at AS span, used_at"
                    " FROM staff_login_links WHERE business_id = :b"
                ),
                {"b": a},
            )
        ).one()
        member = (
            await connection.execute(
                text("SELECT display_name, role, disabled_at FROM staff_users WHERE id = :id"),
                {"id": staff_id},
            )
        ).one()
    assert (row.staff_id, row.token_sha256) == (staff_id, token_sha256(issued.token))
    assert (row.span, row.used_at) == (timedelta(seconds=900), None)  # the database's clock
    assert (member.display_name, member.role, member.disabled_at) == (
        "Synthetic Reviewer",
        "reviewer",
        None,
    )

    # Zara's review: disabling revokes the member's live sessions, and only theirs.
    other = await run_with_owner(
        url, Add(a, "Synthetic Admin", StaffRole.ADMIN), "test", actor=ACTOR
    )
    assert isinstance(other, UUID)
    sessions = {member: await staff_session(owner, a, member) for member in (staff_id, other)}

    assert await run_with_owner(url, Disable(a, staff_id), "test", actor=ACTOR) is True
    assert await run_with_owner(url, Disable(a, staff_id), "test", actor=ACTOR) is False
    assert (
        await run_with_owner(url, IssueLink(a, staff_id, 900, ORIGIN), "test", actor=ACTOR) is None
    )
    assert {member: await revoked(owner, a, sessions[member]) for member in sessions} == {
        staff_id: True,
        other: False,
    }
    # M10 PR 8: one row per command, counts only: the link's row holds neither the token nor its
    # hash, and no row holds a name or a staff id.
    rows = await audit_rows(owner, a)
    assert rows == [
        AuditRow("staff-add", "ok", ACTOR, {"members": 1}),
        AuditRow("staff-issue-link", "ok", ACTOR, {"links": 1}),
        AuditRow("staff-add", "ok", ACTOR, {"members": 1}),
        AuditRow("staff-disable", "ok", ACTOR, {"members": 1}),
        AuditRow("staff-disable", "refused", ACTOR, {}),
        AuditRow("staff-issue-link", "refused", ACTOR, {}),
    ]
    shown = repr(rows)
    for secret in (issued.token, token_sha256(issued.token), str(staff_id), "Synthetic"):
        assert secret not in shown


async def test_a_member_of_another_business_gets_no_link(
    owner: AsyncEngine, businesses: tuple[str, str]
) -> None:
    a, b = businesses
    url = owner_url()
    staff_id = await run_with_owner(
        url, Add(a, "Synthetic Admin", StaffRole.ADMIN), "test", actor=ACTOR
    )
    assert isinstance(staff_id, UUID)

    assert (
        await run_with_owner(url, IssueLink(b, staff_id, 900, ORIGIN), "test", actor=ACTOR) is None
    )
    assert await run_with_owner(url, Disable(b, staff_id), "test", actor=ACTOR) is False
    assert (
        await run_with_owner(url, IssueLink(a, uuid4(), 900, ORIGIN), "test", actor=ACTOR) is None
    )
    # M10 PR 8: an audit row for each refused command, in its own business; nothing was written
    # (the refused link inserted no row: the transaction rolled back before the refused row).
    assert [r.outcome for r in await audit_rows(owner, b)] == ["refused", "refused"]
    assert await audit_rows(owner, a) == [
        AuditRow("staff-add", "ok", ACTOR, {"members": 1}),
        AuditRow("staff-issue-link", "refused", ACTOR, {}),
    ]
    async with business_transaction(owner, b) as connection:
        links = await connection.scalar(
            text("SELECT count(*) FROM staff_login_links WHERE business_id = :b"), {"b": b}
        )
    assert links == 0


async def test_an_unregistered_business_is_refused_by_the_database(owner: AsyncEngine) -> None:
    unregistered = f"staffcli-none-{secrets.token_hex(4)}"
    with pytest.raises(IntegrityError) as refused:
        await run_with_owner(
            owner_url(),
            Add(unregistered, "X", StaffRole.REVIEWER),
            "test",
            actor=ACTOR,
        )

    assert getattr(refused.value.orig, "sqlstate", None) == "23503"  # the registry's foreign key
    # M10 PR 8: the failure is audited after the rollback, in a transaction of its own (no foreign
    # key on owner_audit: a row may name a business the registry does not hold).
    try:
        assert await audit_rows(owner, unregistered) == [AuditRow("staff-add", "failed", ACTOR, {})]
    finally:
        await forget_audit(owner, unregistered)
