"""The export's and the purge's statements against Postgres, as the owner (M8 PR 3, part 3b; S11,
cut 5). Integration.

Two fictional businesses, each planted by the owner with the same shapes, its texts its own
canary: a reviewer; a live labelled hand-off; an expired labelled hand-off with a message,
guidance and a reply, claimed, raised and pressed (so the purge's "keeps every other column" has
values to keep, noah's PR 3 review); a live hand-off with text and no label; a live extraction
with one field in review decided twice (corrected, then confirmed: the second is current); an
extraction whose file is a **fixture** dataset document (a temporary folder with made-up bytes,
never the real dataset); and an expired extraction with a decision.

- **The export** (`run_with_owner(ExportCandidates)`, then `build_export`): business A's lines
  only, the live labelled hand-off with its masked message, each field's latest decision, the
  dataset document's extraction left out and counted, nothing expired.
- **The purge** (`run_with_owner(PurgeHandoffs)`): A's expired hand-off loses its message,
  guidance and reply (and the reply's time) and **keeps its label** and every other column of the
  table, read from the catalog (the claim, the raise, the press, the session and trace ids
  included); A's live hand-offs and every row of B stay byte for byte; a second purge
  changes nothing. The red proof: without its business clause, the same purge on the owner's
  connection reaches B's expired row too (rolled back).

Each planted business is removed afterwards, children first.
"""

import hashlib
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.canary.sessions import SESSION_UPROOT
from tests.conftest import integration
from tests.owner.audit_db import AuditRow, audit_rows, forget_audit
from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import business_transaction
from vectapilot_api.staff import purge as staff_purge
from vectapilot_api.staff.cli import ExportCandidates, PurgeHandoffs, run_with_owner
from vectapilot_api.staff.export import (
    DATASET_DIR,
    Candidates,
    Provenance,
    build_export,
    dataset_hashes,
)

pytestmark = [integration, pytest.mark.anyio]

DOCUMENT: Final = b"%PDF a fixture dataset document for the exclusion test"
SET_BUSINESS_LOCAL: Final = text("SELECT set_config('app.business_id', :b, true)")

STAFF: Final = text(
    "INSERT INTO staff_users (business_id, display_name, role)"
    " VALUES (:b, :canary, 'reviewer') RETURNING id"
)
SESSION: Final = text(
    "INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language, expires_at)"
    " VALUES (:b, 'customer', :sha256, 'web', 'en', now() + interval '1 hour') RETURNING id"
)
HANDOFF: Final = text(
    "INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, guidance_shown, message_masked, status, resolved_by, resolved_at, staff_label,"
    " reply, replied_at, retention_days, created_at, claimed_by, claimed_at, raised_at,"
    " pressed_at)"
    " VALUES (:b, :session, :trace, 'turn', 'other', 'normal', 'web', 'en',"
    " ARRAY[CAST(:canary AS text)], :canary, CAST(:status AS text), :staff,"
    " CASE WHEN CAST(:status AS text) = 'resolved'"
    " THEN now() - make_interval(days => :age) + interval '1 minute' END,"
    " :label, CAST(:reply AS text),"
    " CASE WHEN CAST(:reply AS text) IS NOT NULL"
    " THEN now() - make_interval(days => :age) + interval '1 minute' END,"
    " 30, now() - make_interval(days => :age),"
    " CASE WHEN CAST(:worked AS boolean) THEN CAST(:staff AS uuid) END,"
    " CASE WHEN CAST(:worked AS boolean)"
    " THEN now() - make_interval(days => :age) + interval '30 seconds' END,"
    " CASE WHEN CAST(:worked AS boolean)"
    " THEN now() - make_interval(days => :age) + interval '10 seconds' END,"
    " CASE WHEN CAST(:worked AS boolean)"
    " THEN now() - make_interval(days => :age) + interval '20 seconds' END) RETURNING id"
)
"""One hand-off as the owner plants it: resolved (with its time, its member and its label) or
open, with a reply (and its time) or none, `age` days old; `worked`: also claimed, raised and
pressed (0009's CHECKs pair each)."""
EXTRACTION: Final = text(
    "INSERT INTO extractions (business_id, kind, template_version, prompt_version,"
    " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days,"
    " created_at)"
    " VALUES (:b, 'vaccination_record', 1, 'extract-fields.1', 'extraction-rules.1',"
    " 'needs_review', :sha256, 1, '{}', repeat('c', 32), 30, now() - make_interval(days => :age))"
    " RETURNING id"
)
FIELD: Final = text(
    "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level, reasons,"
    " value, span, page) VALUES (:b, :e, 'pet_name', 'review', 'medium', ARRAY['always_review'],"
    " to_jsonb(CAST(:canary AS text)), 'Pet name', 1)"
)
DECISION: Final = text(
    "INSERT INTO extraction_reviews (business_id, extraction_id, field, decision, value,"
    " decided_by) VALUES (:b, :e, 'pet_name', :decision, :value, :staff)"
)
ROWS: Final = text("SELECT * FROM handoffs WHERE business_id = :b ORDER BY id")


@dataclass(frozen=True)
class Planted:
    business_id: str
    canary: str
    staff: UUID
    live_labelled: UUID
    expired_labelled: UUID
    live_unlabelled: UUID
    live_extraction: UUID
    dataset_extraction: UUID
    expired_extraction: UUID


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


async def plant(owner: AsyncEngine, letter: str) -> Planted:
    business_id = f"export-{letter}-{secrets.token_hex(4)}"
    canary = f"canary-{secrets.token_hex(8)}"
    base = {"b": business_id, "canary": canary}
    async with business_transaction(owner, business_id) as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), base)
        staff = await connection.scalar(STAFF, base)

        async def handoff(
            *, age: int, label: str | None, reply: str | None, worked: bool = False
        ) -> UUID:
            session = await connection.scalar(SESSION, {**base, "sha256": secrets.token_hex(32)})
            resolved = label is not None
            found = await connection.scalar(
                HANDOFF,
                {
                    **base,
                    "session": session,
                    "trace": secrets.token_hex(16),
                    "status": "resolved" if resolved else "open",
                    "staff": staff if resolved else None,
                    "label": label,
                    "reply": reply,
                    "age": age,
                    "worked": worked,
                },
            )
            assert isinstance(found, UUID)
            return found

        live_labelled = await handoff(age=0, label="needed", reply=None)
        expired_labelled = await handoff(age=40, label="not_needed", reply=canary, worked=True)
        live_unlabelled = await handoff(age=0, label=None, reply=None)

        async def extraction(sha256: str, age: int, decisions: tuple[tuple[str, Any], ...]) -> UUID:
            found = await connection.scalar(EXTRACTION, {**base, "sha256": sha256, "age": age})
            await connection.execute(FIELD, {**base, "e": found})
            for decision, value in decisions:
                await connection.execute(
                    DECISION,
                    {**base, "e": found, "decision": decision, "value": value, "staff": staff},
                )
            assert isinstance(found, UUID)
            return found

        live_extraction = await extraction(
            "a" * 64, 0, (("corrected", f"{canary}-old"), ("confirmed", None))
        )
        dataset_extraction = await extraction(
            hashlib.sha256(DOCUMENT).hexdigest(), 0, (("rejected", None),)
        )
        expired_extraction = await extraction("b" * 64, 40, (("confirmed", None),))
    assert isinstance(staff, UUID)
    return Planted(
        business_id,
        canary,
        staff,
        live_labelled,
        expired_labelled,
        live_unlabelled,
        live_extraction,
        dataset_extraction,
        expired_extraction,
    )


@pytest.fixture
async def planted(owner: AsyncEngine) -> AsyncIterator[tuple[Planted, Planted]]:
    seeded: list[Planted] = []
    try:
        seeded.append(await plant(owner, "a"))
        seeded.append(await plant(owner, "b"))
        yield seeded[0], seeded[1]
    finally:
        for business in seeded:
            async with business_transaction(owner, business.business_id) as connection:
                for statement in (
                    text("DELETE FROM extractions WHERE business_id = :b"),
                    *SESSION_UPROOT,
                    text("DELETE FROM businesses WHERE business_id = :b"),
                ):
                    await connection.execute(statement, {"b": business.business_id})
        await forget_audit(owner, *(business.business_id for business in seeded))


async def rows(owner: AsyncEngine, business_id: str) -> list[dict[str, Any]]:
    async with business_transaction(owner, business_id) as connection:
        return [dict(row._mapping) for row in await connection.execute(ROWS, {"b": business_id})]


# ── The export ───────────────────────────────────────────────────────────────────────────────


async def test_the_export_reads_one_businesss_labels_and_latest_decisions_inside_retention(
    planted: tuple[Planted, Planted], owner: AsyncEngine, tmp_path: Path
) -> None:
    a, b = planted
    dataset = tmp_path / DATASET_DIR / "v9.9" / "documents"
    dataset.mkdir(parents=True)
    (dataset / "fixture.pdf").write_bytes(DOCUMENT)
    hashed = dataset_hashes(tmp_path / DATASET_DIR)

    found = await run_with_owner(
        owner_url(), ExportCandidates(a.business_id), "test", actor="test-suite"
    )
    assert isinstance(found, Candidates)
    export = build_export(
        a.business_id,
        found,
        dataset=hashed,
        provenance=Provenance("0" * 40, False, datetime.now(UTC)),
    )

    assert [row.id for row in found.handoffs] == [a.live_labelled]  # expired and unlabelled out
    assert {row.extraction_id for row in found.decisions} == {
        a.live_extraction,
        a.dataset_extraction,
    }  # the expired extraction's decision is out
    [handoff, decision] = export.lines
    assert (handoff["source_id"], handoff["label"], handoff["message_masked"]) == (
        str(a.live_labelled),
        "needed",
        a.canary,
    )
    assert handoff["labeller_role"] == "reviewer"
    # The latest decision wins: the confirm after the correction.
    assert (decision["extraction_id"], decision["decision"], decision["value"]) == (
        str(a.live_extraction),
        "confirmed",
        None,
    )
    assert decision["stored_value"] == a.canary
    assert (export.decision_lines, export.excluded_extractions) == (1, 1)
    shown = repr(export.lines)
    assert b.canary not in shown and b.business_id not in shown
    # M10 PR 8: the read is audited with counts of the rows it read (local only: R11).
    assert await audit_rows(owner, a.business_id) == [
        AuditRow(
            "staff-export-candidates",
            "ok",
            "test-suite",
            {"handoffs": len(found.handoffs), "decisions": len(found.decisions)},
        )
    ]


# ── The purge ────────────────────────────────────────────────────────────────────────────────

PURGED: Final = frozenset(
    {"message_masked", "guidance_shown", "reply", "replied_at", "client_group"}
)
"""What the purge may change: S11's text columns, the reply's time with the reply, and the queue's
network key (ledger N5, migration 0019)."""
METADATA: Final = frozenset(
    {
        "staff_label",
        "reason",
        "priority",
        "origin",
        "intent",
        "status",
        "count",
        "resolved_by",
        "resolved_at",
        "created_at",
        "expires_at",
        "channel",
        "ui_language",
        "claimed_by",
        "claimed_at",
        "raised_at",
        "pressed_at",
        "session_id",
        "trace_id",
    }
)
"""Columns the plan names as metadata the purge keeps: each must be among the compared ones."""


async def test_the_purge_nulls_expired_text_keeps_labels_and_touches_nothing_else(
    planted: tuple[Planted, Planted], owner: AsyncEngine
) -> None:
    a, b = planted
    before_a = {row["id"]: row for row in await rows(owner, a.business_id)}
    before_b = await rows(owner, b.business_id)

    purged = await run_with_owner(owner_url(), PurgeHandoffs(a.business_id), "test", actor="ci")
    again = await run_with_owner(owner_url(), PurgeHandoffs(a.business_id), "test", actor="ci")

    after_a = {row["id"]: row for row in await rows(owner, a.business_id)}
    assert (purged, again) == (1, 0)
    expired, old = after_a[a.expired_labelled], before_a[a.expired_labelled]
    assert (old["message_masked"], old["reply"]) == (a.canary, a.canary)  # it had text to lose
    assert (expired["message_masked"], expired["guidance_shown"], expired["reply"]) == (
        None,
        None,
        None,
    )
    assert expired["replied_at"] is None  # with its reply (0009's CHECK pairs them)
    assert set(staff_purge.BLANKED_COLUMNS) == PURGED
    kept = set(old) - PURGED  # every other column of the table, as `SELECT *` reads it
    assert kept >= METADATA
    for column in ("claimed_by", "claimed_at", "raised_at", "pressed_at"):
        assert old[column] is not None, column  # values to keep (the positive control)
    assert {column: expired[column] for column in kept} == {column: old[column] for column in kept}
    assert expired["staff_label"] == "not_needed"  # the label outlives retention (S11)
    for live in (a.live_labelled, a.live_unlabelled):
        assert after_a[live] == before_a[live]
    assert await rows(owner, b.business_id) == before_b  # B byte for byte
    assert [r.counts for r in await audit_rows(owner, a.business_id)] == [
        {"handoffs": 1},
        {"handoffs": 0},
    ]


async def test_red_proof_the_purge_without_its_business_clause_reaches_the_other_business(
    planted: tuple[Planted, Planted], owner: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = planted
    clause = "business_id = :business_id AND "
    statement = str(staff_purge.PURGE_HANDOFFS.text)
    assert statement.count(clause) == 1, "the clause changed: update this proof"
    monkeypatch.setattr(staff_purge, "PURGE_HANDOFFS", text(statement.replace(clause, "")))
    read_b = text("SELECT message_masked FROM handoffs WHERE business_id = :b AND id = :id")

    async with owner.connect() as connection:
        try:
            await connection.execute(SET_BUSINESS_LOCAL, {"b": a.business_id})
            purged = await staff_purge.purge_expired_handoffs(connection, a.business_id)
            b_text = await connection.scalar(read_b, {"b": b.business_id, "id": b.expired_labelled})
        finally:
            await connection.rollback()

    assert purged >= 2  # A's expired row and B's (and any other business's on this database)
    assert b_text is None  # only the clause kept B out
