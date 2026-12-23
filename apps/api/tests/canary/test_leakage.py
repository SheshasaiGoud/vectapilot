"""The canary leakage suite: a hard gate (ADR 0009; business-context §5, §6). Integration only.

Two fictional businesses get a random canary in every business table, and the same `BAIT` chunk
(`read_paths.py`, "The bait") so that a search path has the other business's data to leak. The
tables come from the catalog (every relation with a `business_id` column, `catalog.py`), never
from a list here, so a new table is checked the day it is created: until `plant` seeds it, the
positive control in the reads below fails for it ("shows nothing of ..."). Every check also
proves itself on purpose: the `test_red_proof_*` tests break one protection inside a rolled-back
transaction (Postgres DDL is transactional) and assert the same check turns red. CI fails when
none of this ran, or when any of it is an xfail other than a pending [HAND-WRITE] stub's
(scripts/canary_gate.py).

RLS alone would hide a statement that forgot its own `business_id` clause, so the search legs, the
retire on approve and the purge of expired extractions (M6 PR 3) also run on the owner's
connection, where RLS never applies (M3 PR 3, "The business clause itself" below); the search legs
with `MAX_K` hits and with one, so a clause applied only after the `LIMIT` shows too.

As tests/test_rls.py: the owner (VECTAPILOT_MIGRATION_DATABASE_URL) is the bootstrap superuser
locally and in CI; it seeds the registry and breaks things on purpose. Everything checked for
leaks runs as the app role.
"""

import hashlib
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import ModuleType
from typing import Final, cast
from uuid import NAMESPACE_URL, uuid5

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, event, text
from sqlalchemy.engine.interfaces import AdaptedConnection, DBAPIConnection
from sqlalchemy.exc import DBAPIError, MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import ConnectionPoolEntry, NullPool, PoolResetState

from tests.canary import checks
from tests.canary.catalog import (
    all_business_tables,
    business_tables,
    load_foreign_keys,
    load_key_indexes,
    load_policies,
    load_relations,
    load_role_facts,
)
from tests.canary.checks import Planted, new_canary
from tests.canary.read_paths import (
    BAIT,
    BAIT_BOOKING_ID,
    BAIT_CONFIRM_TOKEN,
    BAIT_CUSTOMER,
    BAIT_EXTRACTION_ID,
    BAIT_ORDER_ID,
    BAIT_SERVICE,
    BAIT_SLOT_IDS,
    BAIT_WORD,
    OWNER_CONNECTION_PATHS,
    READ_PATHS,
    EngineTransactions,
    bait_action_id,
    bait_slots,
    bait_tools,
    plant_keyed_urgent_handoff,
    plant_unscreened_handoff,
    read_path_params,
    sql_on_every_business_table,
    staff_open_counts,
)
from tests.canary.sessions import (
    BAIT_HANDOFF_ID,
    BAIT_SESSION_ID,
    BAIT_STAFF_ID,
    BAIT_STAFF_SESSION_ID,
    BAIT_TRACE_ID,
    BAIT_WIDGET_SESSION_ID,
    OWNER_SESSION_PLANT,
    SESSION_UPROOT,
    owner_session_params,
    plant_app_sessions,
)
from tests.canary.write_paths import WRITE_PATHS, served_with_tools, write_path_params
from tests.canary.write_paths import confirm as confirm_through_the_api
from tests.conftest import integration
from tests.opsreport.red_proofs import FIELDS as REPORT_STATEMENTS
from tests.opsreport.red_proofs import statement_text, without_clause
from tests.retrieval.standins import hit
from vectapilot_api import db
from vectapilot_api.actions import confirm as confirm_module
from vectapilot_api.actions.confirm import ConfirmService
from vectapilot_api.actions.router import ACTION_NOT_FOUND
from vectapilot_api.actions.types import ActionNotFound, ActionStatus, ConfirmRequest
from vectapilot_api.auth import store as auth_store
from vectapilot_api.auth.tokens import token_sha256
from vectapilot_api.config import MigrationSettings, Settings
from vectapilot_api.db import (
    APP_ROLE,
    PURGE_ROLE,
    Database,
    business_transaction,
    create_api_engine,
)
from vectapilot_api.embeddings.base import EmbeddingSpec
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.fake import fake_vector
from vectapilot_api.extraction import purge as extraction_purge
from vectapilot_api.extraction.cli import purge_with_owner
from vectapilot_api.handoffs import store as handoff_store
from vectapilot_api.ingestion.language_map import text_search_config
from vectapilot_api.ingestion.types import SourceType
from vectapilot_api.kb import store as kb_store
from vectapilot_api.kb.store import ONE_APPROVED_INDEX, PostgresKbStore, vector_literal
from vectapilot_api.kb.types import ContentKind, NewChunk, NewDocument
from vectapilot_api.main import create_app
from vectapilot_api.opsreport import reader as ops_reader
from vectapilot_api.retention import purge as retention_purge
from vectapilot_api.retrieval import vector as retrieval_vector
from vectapilot_api.retrieval.types import MAX_K, SearchHit, TextQuery, VectorQuery
from vectapilot_api.staff import actions as staff_actions
from vectapilot_api.staff import extractions as staff_extractions
from vectapilot_api.staff import handoffs as staff_handoffs
from vectapilot_api.tools import book as tool_book
from vectapilot_api.tools import check_slots as tool_check_slots
from vectapilot_api.tools import order_status as tool_order_status
from vectapilot_api.tools import reschedule as tool_reschedule
from vectapilot_api.trace import cli as trace_cli
from vectapilot_api.trace import purge as trace_purge

pytestmark = [integration, pytest.mark.anyio]

KNOWN_TABLES: Final = {"businesses", "documents", "chunks", "llm_calls"}
"""A floor, not the list: the catalog must find at least these (proves the query works)."""
SANDBOX_TABLES: Final = {
    "sandbox_slots",
    "sandbox_orders",
    "pending_actions",
    "sandbox_bookings",
    "sandbox_tickets",
    "tool_audit",
}
"""Migration 0006's tables (M5 PR 1, ADR 0016 decision 6): the catalog must find them too."""
EXTRACTION_TABLES: Final = {"extractions", "extraction_fields"}
"""Migration 0007's tables (M6 PR 3, ADR 0017 decision 6): the catalog must find them too."""
SESSION_TABLES: Final = {"staff_users", "staff_login_links", "sessions"}
"""Migration 0008's tables (M8 PR 1, ADR 0019 decision 8): the catalog must find them too."""
HANDOFF_TABLES: Final = {"handoffs", "widget_turns", "turn_feedback"}
"""Migration 0009's tables (M8 PR 2, D6 (a)): the catalog must find them too."""
REVIEW_TABLES: Final = {"extraction_reviews"}
"""Migration 0011's table (M8 PR 3b): the catalog must find it too."""
TRACE_TABLES: Final = {"trace_spans", "embedding_calls", "trace_drops"}
"""Migration 0012's tables (M9 PR 2, ADR 0020 decision 1): the catalog must find them too."""
BAIT_SPAN_ID: Final = "ca7a0000ca7a0001"
"""M9 PR 2's shared bait (as `sessions.BAIT_TRACE_ID`): the same root span id, trace id and widget
session in both businesses, so a trace read without its business clause meets two rows."""

VECTOR: Final = "[" + ",".join(["0"] * 1023 + ["1"]) + "]"
PLANT_LANGUAGE: Final = "en"
"""Every planted document's language; its chunks get the map's config for it (migration 0005)."""
CURRENT_BUSINESS = text("SELECT current_setting('app.business_id', true)")
BACKEND_PID = text("SELECT pg_backend_pid()")

# Each business gets source `canary` version 1, approved: write_paths.approve_a_new_version
# approves version 2 of it, and the other business's version 1 must stay approved. Its chunk
# carries model id `fake`, not the configured one, so write_paths.reindex has something to do.
# Each business also gets source `bait`, approved and public, titled with its own canary: one chunk
# whose text is the shared BAIT, stored under the configured embedding model with the fake
# embedder's vector of BAIT. PR 6's API read paths ask BAIT, so the other business's bait is a
# same-model candidate scoring 1.0: a leaking route would show its title, the other canary.
# Every chunk's `ts_config` is its document's language through the map (M3 PR 2), and both baits
# share BAIT_WORD, so a full-text leg has the other business's bait to leak too.
PLANT: Final = (
    text(
        "INSERT INTO documents (business_id, source_id, version, title, source_type,"
        " content_kind, language, status, audience, content_sha256)"
        " VALUES (:b, 'canary', '1', :canary, 'markdown', 'faq', :language, 'approved', 'public',"
        " repeat('c', 64))"
    ),
    text(
        "INSERT INTO chunks (business_id, document_id, chunk_index, content, embedding,"
        " embedding_model, embedding_dim, ts_config)"
        " SELECT :b, id, 0, :canary, CAST(:embedding AS vector), 'fake', 1024,"
        " CAST(:ts_config AS regconfig) FROM documents"
        " WHERE business_id = :b AND source_id = 'canary'"
    ),
    text(
        "INSERT INTO documents (business_id, source_id, version, title, source_type,"
        " content_kind, language, status, audience, content_sha256)"
        " VALUES (:b, 'bait', '1', :canary, 'markdown', 'faq', :language, 'approved', 'public',"
        " repeat('d', 64))"
    ),
    text(
        "INSERT INTO chunks (business_id, document_id, chunk_index, content, embedding,"
        " embedding_model, embedding_dim, ts_config)"
        " SELECT :b, id, 0, :bait, CAST(:bait_embedding AS vector), :model,"
        " CAST(:dimension AS integer), CAST(:ts_config AS regconfig)"
        " FROM documents WHERE business_id = :b AND source_id = 'bait'"
    ),
    text(
        "INSERT INTO llm_calls (business_id, record_version, alias, catalog_version, outcome,"
        " attempts, retries, repairs, attempt_timeouts, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, cost_usd,"
        " cost_complete, cache_hit, latency_ms, operation, trace_id)"
        " VALUES (:b, 1, 'small', 'canary', 'ok', 1, 0, 0, 0, 1, 1, 0, 0, 0, 0, true, false, 1,"
        " :canary, :trace_id)"  # M9 PR 2 (zara 6): on the shared bait trace, as PR 4 joins it
    ),
)
# M5 PR 1: the sandbox bait (read_paths.py, "BAIT_SLOT_IDS"). The app role may not write slots,
# orders or seed-origin rows (migration 0006's grants and restrictive policy), so the owner plants
# those; the app role plants what it may write itself, a pending action and an audit row, which
# also proves those grants under RLS. M5 PR 2: two slots per business, and each business books
# the one the other leaves free (`bait_slots`), so a booking check without its own business
# clause is caught too.
OWNER_PLANT: Final = (
    text(
        "INSERT INTO sandbox_slots (business_id, id, service, starts_at, duration_minutes, label)"
        " VALUES (:b, :slot_a, :service, now() + interval '1 day', 15, :canary)"
    ),
    text(
        "INSERT INTO sandbox_slots (business_id, id, service, starts_at, duration_minutes, label)"
        " VALUES (:b, :slot_b, :service, now() + interval '1 day 1 hour', 15, :canary)"
    ),
    text(
        "INSERT INTO sandbox_bookings (business_id, id, slot_id, customer_ref, status, origin)"
        " VALUES (:b, :booking_id, :booked_slot, :customer, 'active', 'seed')"
    ),
    text(
        "INSERT INTO sandbox_orders (business_id, id, customer_ref, status, items, note,"
        " placed_at) VALUES (:b, :order_id, :customer, 'placed', 'Canary kibble', :canary, now())"
    ),
    text(
        "INSERT INTO sandbox_tickets (business_id, customer_ref, category, summary, origin)"
        " VALUES (:b, :customer, 'canary', :canary, 'seed')"
    ),
    # M5 PR 3: a confirmable action for the actor (write_paths.confirm_the_planted_action). The
    # owner plants it, as only the owner may choose a pending action's id (`bait_action_id`).
    text(
        "INSERT INTO pending_actions (id, business_id, tool, arguments, customer_ref,"
        " confirm_token_sha256, status, expires_at)"
        " VALUES (:action_id, :b, 'book', jsonb_build_object('slot_id', CAST(:free_slot AS text)),"
        " :customer, :token_sha256, 'pending', now() + interval '15 minutes')"
    ),
    # M8 PR 3a: a pending ticket for the widget bait session (`sessions.BAIT_WIDGET_SESSION_ID`,
    # its S4 `customer_ref` shared by both businesses), its text the business's canary, so the
    # staff actions view (`read_paths.staff_actions_of_the_shared_session`) has a row to leak.
    text(
        "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
        " confirm_token_sha256, status, expires_at)"
        " VALUES (:b, 'create_ticket', jsonb_build_object('category', 'canary', 'summary',"
        " CAST(:canary AS text)), :widget_customer_ref, repeat('d', 64), 'pending',"
        " now() + interval '15 minutes')"
    ),
    # M9 PR 4 (zara F1): an action confirmed on the shared bait trace (`sessions.BAIT_TRACE_ID`),
    # so the ops report reader's `CONFIRMED_TRACES` has the other business's row on the very trace
    # it asks for. Only the owner may insert the confirm columns (0006's column grants). Its own
    # customer, so no tool or staff read path sees it.
    text(
        "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
        " confirm_token_sha256, status, expires_at, confirmed_at, confirm_trace_id, finished_at,"
        " result)"
        " VALUES (:b, 'book', '{}', 'cust-bait-confirmed', repeat('c', 64), 'executed',"
        " now() + interval '15 minutes', now(), :trace_id, now(), '{}')"
    ),
    # M6 PR 3: the extraction bait (read_paths.BAIT_EXTRACTION_ID), the same id in every business,
    # its one field's value and span the business's canary. Only the owner may choose an id.
    text(
        "INSERT INTO extractions (business_id, id, kind, template_version, prompt_version,"
        " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days)"
        " VALUES (:b, :extraction_id, 'canary', 1, 'extract-fields.1', 'extraction-rules.1',"
        " 'needs_review', repeat('f', 64), 1, '{}', repeat('a', 32), 30)"
    ),
    text(
        "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level,"
        " reasons, value, span, page)"
        " VALUES (:b, :extraction_id, 'canary', 'review', 'medium', ARRAY['unsure'],"
        " to_jsonb(CAST(:canary AS text)), :canary, 1)"
    ),
    # M10 PR 10 (migration 0016): each business's switches, so the app role's read of the table
    # has a row of every business to leak; the owner writes it, the app role may only read it.
    # Both enabled: the guarded read paths must still answer (paid calls off would hand off).
    text(
        "INSERT INTO business_switches (business_id, paid_calls, tool_writes)"
        " VALUES (:b, 'enabled', 'enabled')"
    ),
    # M10 N5 (zara N7): one more member of the bait's group per business, on a session of its
    # own, under the key both businesses' bait holds (`sessions.BAIT_NETWORK_KEY`), so a group
    # read without its business clause is caught through the key, not only the shared id.
    text(
        "INSERT INTO sessions (business_id, id, kind, token_sha256, channel, ui_language,"
        " expires_at) VALUES (:b, :member_session_id, 'customer', :member_sha256, 'web', 'en',"
        " now() + interval '12 hours')"
    ),
    text(
        "INSERT INTO handoffs (business_id, id, session_id, trace_id, origin, reason, priority,"
        " channel, ui_language, guidance_shown, message_masked, retention_days, client_group)"
        " VALUES (:b, :member_handoff_id, :member_session_id, :member_trace_id, 'turn', 'safety',"
        " 'urgent', 'web', 'en', ARRAY[CAST(:canary AS text)], :canary, 30, :network_key)"
    ),
)
APP_PLANT: Final = (
    text(
        "INSERT INTO pending_actions (business_id, tool, arguments, customer_ref,"
        " confirm_token_sha256, status, expires_at)"
        " VALUES (:b, 'book', jsonb_build_object('slot_id', CAST(:free_slot AS text)), :customer,"
        " repeat('e', 64), 'pending', now() + interval '15 minutes')"
    ),
    text(
        "INSERT INTO tool_audit (business_id, tool, kind, phase, outcome, duration_ms, action_id)"
        " SELECT :b, 'book', 'write', 'propose', 'proposed', 1, id FROM pending_actions"
        " WHERE business_id = :b"
    ),
    # M9 PR 4 (zara F1): the confirm's audit on the shared bait trace, as the confirm route writes
    # it (the app role's column grant), for the ops report reader's `CONFIRM_AUDITS`.
    text(
        "INSERT INTO tool_audit (business_id, tool, kind, phase, outcome, duration_ms, trace_id)"
        " VALUES (:b, 'book', 'write', 'confirm', 'executed', 1, :trace_id)"
    ),
    # M6 PR 3: an extraction and its field as the route stores them, through the app role's
    # column grants (migration 0007): the database draws the id and sets both times.
    text(
        "INSERT INTO extractions (business_id, kind, template_version, prompt_version,"
        " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days)"
        " VALUES (:b, 'canary_app', 1, 'extract-fields.1', 'extraction-rules.1', 'needs_review',"
        " repeat('f', 64), 1, '{}', repeat('b', 32), 30)"
    ),
    text(
        "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level,"
        " reasons, value, span, page)"
        " SELECT :b, id, 'canary', 'review', 'medium', ARRAY['unsure'],"
        " to_jsonb(CAST(:canary AS text)), :canary, 1"
        " FROM extractions WHERE business_id = :b AND kind = 'canary_app'"
    ),
    # M9 PR 2 (migration 0012): a widget turn's root span on the shared bait session, and two
    # embedding calls (one on that trace, one KB ingest without a trace), written as the writer
    # writes them, through the app role's column grants: the database sets both times.
    text(
        "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
        " session_id, started_at, start_offset_ms, duration_ms, approximate, status, attrs,"
        " retention_days)"
        " VALUES (:b, :trace_id, :span_id, NULL, 'http.request', 0, :widget_session_id, now(),"
        " 0, 12.5, false, 'ok', CAST('{\"route\": \"/v1/widget/messages\"}' AS jsonb), 14)"
    ),
    text(
        "INSERT INTO embedding_calls (business_id, operation, input_type, model_requested,"
        " model_answered, outcome, inputs, token_estimate, reported_tokens, attempts, retries,"
        " latency_ms, trace_id, cost_usd, cost_complete, usd_per_million_tokens, price_checked,"
        " retention_days)"
        " VALUES (:b, 'rag-search', 'query', 'voyage-4', 'voyage-4', 'ok', 1, 20, 12, 1, 0, 3,"
        " :trace_id, 0.00000072, true, 0.06, DATE '2026-10-21', 90)"
    ),
    text(
        "INSERT INTO embedding_calls (business_id, operation, input_type, model_requested,"
        " model_answered, outcome, inputs, token_estimate, reported_tokens, attempts, retries,"
        " latency_ms, trace_id, cost_usd, cost_complete, retention_days)"
        " VALUES (:b, 'kb-ingest', 'document', 'fake-embedding-1024', 'fake-embedding-1024',"
        " 'ok', 2, 300, 0, 1, 0, 3, NULL, 0, true, 90)"
    ),
    # noah F2 (c): what the business lost, stored for it (the writer's own column grant).
    text(
        "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, retention_days)"
        " VALUES (:b, 'queue_full', 1, now(), now(), 90)"
    ),
)
GROUP_MEMBER_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-group-member")
GROUP_MEMBER_SESSION_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-group-member-session")
GROUP_MEMBER_TRACE_ID: Final = "ca7a0001ca7a0001ca7a0001ca7a0001"
# M8 PR 3b (migration 0011): one decision per business on the bait extraction's field, by the
# shared bait member, its value the business's canary (a correction), so the review read paths
# (`read_paths.REVIEW_PATHS`) have a decision to leak. After `OWNER_SESSION_PLANT`: the member
# must exist.
REVIEW_PLANT: Final = (
    text(
        "INSERT INTO extraction_reviews (business_id, extraction_id, field, decision, value,"
        " decided_by) VALUES (:b, :extraction_id, 'canary', 'corrected', :canary, :staff_id)"
    ),
)
UPROOT: Final = (
    # M9 PR 2: spans before the sessions they name; calls and drops with them.
    text("DELETE FROM trace_spans WHERE business_id = :b"),
    text("DELETE FROM embedding_calls WHERE business_id = :b"),
    text("DELETE FROM trace_drops WHERE business_id = :b"),
    # M8 PR 1: sessions and links before the staff they name (M8 PR 3b: decisions first).
    *SESSION_UPROOT,
    text("DELETE FROM tool_audit WHERE business_id = :b"),
    text("DELETE FROM sandbox_tickets WHERE business_id = :b"),
    text("DELETE FROM sandbox_bookings WHERE business_id = :b"),
    text("DELETE FROM sandbox_orders WHERE business_id = :b"),
    text("DELETE FROM pending_actions WHERE business_id = :b"),
    text("DELETE FROM sandbox_slots WHERE business_id = :b"),
    text("DELETE FROM extractions WHERE business_id = :b"),  # fields go with their extraction
    text("DELETE FROM llm_calls WHERE business_id = :b"),
    text("DELETE FROM documents WHERE business_id = :b"),  # chunks go with their document
    text("DELETE FROM business_switches WHERE business_id = :b"),  # M10 PR 10
    text("DELETE FROM businesses WHERE business_id = :b"),
)


def owner_url() -> str:
    return str(MigrationSettings().migration_database_url.get_secret_value())


def app_url() -> str:
    return str(Settings().database_url.get_secret_value())


@pytest.fixture
async def owner_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(owner_url())
    yield engine
    await engine.dispose()


@pytest.fixture
async def fresh_engine() -> AsyncIterator[AsyncEngine]:
    """The app role; every connect opens a new backend (no pool)."""
    engine = create_async_engine(app_url(), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def pooled_engine() -> AsyncIterator[AsyncEngine]:
    """The app role through one pooled connection, reused by every checkout, WITHOUT the
    pool-return reset: the reused-connection tests prove `business_transaction`'s
    transaction-local `set_config` on its own, and the red proofs need the bare pool."""
    engine = create_async_engine(app_url(), pool_pre_ping=True, pool_size=1, max_overflow=0)
    yield engine
    await engine.dispose()


@pytest.fixture
async def api_pooled_engine() -> AsyncIterator[AsyncEngine]:
    """The app role as main.py's engine (`db.create_api_engine`, with the pool-return reset),
    through one pooled connection reused by every checkout."""
    engine = create_api_engine(app_url(), pool_size=1, max_overflow=0)
    yield engine
    await engine.dispose()


def configured_embedding() -> EmbeddingSpec:
    """The embedding model and dimension the app is configured with (as `build_embedder` resolves
    them), never a hard-coded id. Fake only: the bait's vector is the fake embedder's."""
    settings = Settings()
    assert settings.embeddings_provider == "fake", "the canary bait needs the fake embedder"
    return load_embedding_catalog().resolve(
        settings.embeddings_provider, settings.embeddings_model, settings.embeddings_dimension
    )


async def plant(owner: AsyncEngine, app: AsyncEngine, letter: str) -> Planted:
    planted = Planted(f"canary-{letter}-{secrets.token_hex(4)}", new_canary())
    spec = configured_embedding()
    booked, free = bait_slots(planted.business_id)
    params = {
        "b": planted.business_id,
        "canary": planted.canary,
        "embedding": VECTOR,
        "bait": BAIT,
        "bait_embedding": vector_literal(fake_vector(BAIT, spec.dimension)),
        "model": spec.model,
        "dimension": spec.dimension,
        "language": PLANT_LANGUAGE,
        "ts_config": text_search_config(PLANT_LANGUAGE),
        "slot_a": BAIT_SLOT_IDS[0],
        "slot_b": BAIT_SLOT_IDS[1],
        "booked_slot": booked,
        "free_slot": free,
        "service": BAIT_SERVICE,
        "booking_id": BAIT_BOOKING_ID,
        "order_id": BAIT_ORDER_ID,
        "customer": BAIT_CUSTOMER,
        "action_id": bait_action_id(planted.business_id),
        "token_sha256": hashlib.sha256(BAIT_CONFIRM_TOKEN.encode()).hexdigest(),
        "extraction_id": BAIT_EXTRACTION_ID,
        "span_id": BAIT_SPAN_ID,
        "member_session_id": GROUP_MEMBER_SESSION_ID,
        "member_sha256": hashlib.sha256(f"group-member:{planted.business_id}".encode()).hexdigest(),
        "member_handoff_id": GROUP_MEMBER_ID,
        "member_trace_id": GROUP_MEMBER_TRACE_ID,
        **owner_session_params(planted.business_id),
    }
    async with business_transaction(owner, planted.business_id) as connection:
        await connection.execute(text("INSERT INTO businesses (business_id) VALUES (:b)"), params)
        for statement in (*OWNER_PLANT, *OWNER_SESSION_PLANT, *REVIEW_PLANT):
            await connection.execute(statement, params)
    async with business_transaction(app, planted.business_id) as connection:  # the app role writes
        for statement in (*PLANT, *APP_PLANT):
            await connection.execute(statement, params)
        await plant_app_sessions(connection, planted.business_id)  # M8 PR 1, through auth.store
    return planted


@pytest.fixture
async def planted(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine
) -> AsyncIterator[tuple[Planted, Planted]]:
    seeded: list[Planted] = []
    try:
        seeded.append(await plant(owner_engine, fresh_engine, "a"))
        seeded.append(await plant(owner_engine, fresh_engine, "b"))
        yield seeded[0], seeded[1]
    finally:
        for business in seeded:
            async with business_transaction(owner_engine, business.business_id) as connection:
                for statement in UPROOT:
                    await connection.execute(statement, {"b": business.business_id})


async def visible_businesses(connection: AsyncConnection) -> dict[str, set[str]]:
    """Per business table, the business ids this connection can see."""
    seen: dict[str, set[str]] = {}
    for table in await business_tables(connection):
        result = await connection.exec_driver_sql(
            f"SELECT DISTINCT business_id::text FROM {table}"  # noqa: S608 (catalog name)
        )
        seen[table] = set(result.scalars().all())
    return seen


async def row_counts(connection: AsyncConnection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in await business_tables(connection):
        result = await connection.exec_driver_sql(f"SELECT count(*) FROM {table}")  # noqa: S608
        counts[table] = int(result.scalar_one())
    return counts


def only(seen: dict[str, set[str]], business: Planted) -> bool:
    """Every table shows rows, and only `business`'s (non-empty: the positive control)."""
    return bool(seen) and all(ids == {business.business_id} for ids in seen.values())


@asynccontextmanager
async def rolled_back(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """An owner connection whose every change, DDL included, is undone at the end."""
    async with engine.connect() as connection:
        try:
            yield connection
        finally:
            await connection.rollback()


async def owner_is_superuser(connection: AsyncConnection) -> bool:
    superuser = await connection.scalar(
        text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    )
    return bool(superuser)


# ── The catalog: RLS, policies, keys, the app role ───────────────────────────────────────────


async def test_the_catalog_finds_the_business_tables(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as connection:
        tables = await business_tables(connection)

    assert set(tables) >= KNOWN_TABLES, tables


async def test_the_catalog_finds_the_sandbox_and_tool_tables_with_forced_rls(
    owner_engine: AsyncEngine,
) -> None:
    # M5 PR 1 (migration 0006): all six are business tables, so every check below covers them.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}

    assert set(relations) >= SANDBOX_TABLES, sorted(relations)
    for table in SANDBOX_TABLES:
        assert (relations[table].kind, relations[table].rls_enabled) == ("r", True), table
        assert relations[table].rls_forced, table


async def test_the_sandboxs_composite_foreign_keys_are_read_and_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # The positive control for the foreign-key check: it must see 0006's composite keys, or the
    # check would pass by not looking at them.
    async with owner_engine.connect() as connection:
        keys = [k for k in await load_foreign_keys(connection) if k.table in SANDBOX_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in SANDBOX_TABLES]
        tables = await business_tables(connection)

    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    # The action keys also pair the customer and require an executed action (PR 1 review).
    executed_action = ("business_id", "id", "customer_ref", "status")
    assert composite == {
        ("sandbox_bookings", ("business_id", "slot_id"), "sandbox_slots", ("business_id", "id")),
        (
            "sandbox_bookings",
            ("business_id", "action_id", "customer_ref", "action_status"),
            "pending_actions",
            executed_action,
        ),
        (
            "sandbox_bookings",
            ("business_id", "retired_by_action_id", "customer_ref", "retired_by_action_status"),
            "pending_actions",
            executed_action,
        ),
        (
            "sandbox_tickets",
            ("business_id", "action_id", "customer_ref", "action_status"),
            "pending_actions",
            executed_action,
        ),
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []
    partial = {k.name: k.predicate for k in indexes if k.predicate is not None}
    assert partial == {
        "sandbox_bookings_one_active_per_slot": "(status = 'active'::text)",
        "sandbox_bookings_retired_once": "(retired_by_action_id IS NOT NULL)",
    }


async def test_the_catalog_finds_the_extraction_tables_with_forced_rls(
    owner_engine: AsyncEngine,
) -> None:
    # M6 PR 3 (migration 0007): both are business tables, so every check below covers them.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}

    assert set(relations) >= EXTRACTION_TABLES, sorted(relations)
    for table in EXTRACTION_TABLES:
        assert (relations[table].kind, relations[table].rls_enabled) == ("r", True), table
        assert relations[table].rls_forced, table


async def test_the_extraction_tables_keys_are_read_and_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # The positive control for the key and foreign-key checks on 0007: they must see its keys,
    # or they would pass by not looking at them.
    async with owner_engine.connect() as connection:
        keys = [k for k in await load_foreign_keys(connection) if k.table in EXTRACTION_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in EXTRACTION_TABLES]
        tables = await business_tables(connection)

    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    assert composite == {
        (
            "extraction_fields",
            ("business_id", "extraction_id"),
            "extractions",
            ("business_id", "id"),
        )
    }
    assert {(k.table, k.columns) for k in indexes} == {
        ("extractions", ("business_id", "id")),
        ("extraction_fields", ("business_id", "extraction_id", "field")),
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []


EXTRACTION_BY_ID: Final = text(
    "SELECT e.business_id, f.value #>> '{}' AS value, f.span"
    " FROM extractions e JOIN extraction_fields f"
    " ON f.business_id = e.business_id AND f.extraction_id = e.id"
    " WHERE e.id = :id ORDER BY 1"
)


async def test_the_same_extraction_id_in_both_businesses_is_invisible_across_them(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine, fresh_engine: AsyncEngine
) -> None:
    # M6 PR 3: both businesses hold BAIT_EXTRACTION_ID, each with its own canary. The bait is
    # real: on the owner's connection (no RLS) the id names both rows.
    a, b = planted
    params = {"id": BAIT_EXTRACTION_ID}
    async with owner_engine.connect() as connection:
        both = (await connection.execute(EXTRACTION_BY_ID, params)).all()
    assert [tuple(row) for row in both] == sorted(
        (business.business_id, business.canary, business.canary) for business in planted
    )

    for mine, other in ((a, b), (b, a)):
        async with business_transaction(fresh_engine, mine.business_id) as connection:
            rows = (await connection.execute(EXTRACTION_BY_ID, params)).all()
        assert [tuple(row) for row in rows] == [(mine.business_id, mine.canary, mine.canary)]
        shown = {"extraction by id": "\n".join(" ".join(map(str, row)) for row in rows)}
        assert checks.canary_leaks(shown, mine, other) == []


async def test_the_catalog_finds_the_session_tables_with_forced_rls(
    owner_engine: AsyncEngine,
) -> None:
    # M8 PR 1 (migration 0008): all three are business tables, so every check above and below
    # covers them; `plant` seeds each (tests/canary/sessions.py), so the positive controls do too.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}

    assert set(relations) >= SESSION_TABLES, sorted(relations)
    for table in SESSION_TABLES:
        assert (relations[table].kind, relations[table].rls_enabled) == ("r", True), table
        assert relations[table].rls_forced, table


async def test_the_session_tables_keys_are_read_and_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # The positive control for the key and foreign-key checks on 0008: they must see its keys,
    # or they would pass by not looking at them.
    async with owner_engine.connect() as connection:
        keys = [k for k in await load_foreign_keys(connection) if k.table in SESSION_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in SESSION_TABLES]
        tables = await business_tables(connection)

    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    staff = ("business_id", "staff_id")
    assert composite == {
        ("staff_login_links", staff, "staff_users", ("business_id", "id")),
        ("sessions", staff, "staff_users", ("business_id", "id")),
    }
    assert {(k.table, k.columns) for k in indexes} == {
        ("staff_users", ("business_id", "id")),
        ("staff_login_links", ("business_id", "id")),
        ("staff_login_links", ("business_id", "token_sha256")),
        ("sessions", ("business_id", "id")),
        ("sessions", ("business_id", "token_sha256")),
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []


async def test_the_catalog_finds_the_handoff_tables_with_forced_rls(
    owner_engine: AsyncEngine,
) -> None:
    # M8 PR 2 (migration 0009): all three are business tables, so every catalog-wide check covers
    # them; `plant` seeds each (tests/canary/sessions.py), so the positive controls do too.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}

    assert set(relations) >= HANDOFF_TABLES, sorted(relations)
    for table in HANDOFF_TABLES:
        assert (relations[table].kind, relations[table].rls_enabled) == ("r", True), table
        assert relations[table].rls_forced, table


async def test_the_handoff_tables_keys_are_read_and_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # The positive control for the key and foreign-key checks on 0009, S17's partial index and the
    # rating's key into its own session's turn included.
    async with owner_engine.connect() as connection:
        keys = [k for k in await load_foreign_keys(connection) if k.table in HANDOFF_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in HANDOFF_TABLES]
        tables = await business_tables(connection)

    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    session = ("business_id", "session_id")
    assert composite == {
        ("handoffs", session, "sessions", ("business_id", "id")),
        ("handoffs", ("business_id", "claimed_by"), "staff_users", ("business_id", "id")),
        ("handoffs", ("business_id", "resolved_by"), "staff_users", ("business_id", "id")),
        ("widget_turns", session, "sessions", ("business_id", "id")),
        (
            "turn_feedback",
            ("business_id", "session_id", "trace_id"),
            "widget_turns",
            ("business_id", "session_id", "trace_id"),
        ),
    }
    assert {(k.table, k.columns, k.predicate is not None) for k in indexes} == {
        ("handoffs", ("business_id", "id"), False),
        ("handoffs", session, True),  # S17: one open hand-off per session
        ("widget_turns", ("business_id", "id"), False),
        ("widget_turns", ("business_id", "trace_id"), False),
        ("widget_turns", ("business_id", "session_id", "trace_id"), False),
        ("turn_feedback", ("business_id", "id"), False),
        ("turn_feedback", ("business_id", "trace_id"), False),
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []


async def test_the_catalog_finds_the_trace_tables_with_forced_rls_and_their_keys_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # M9 PR 2 (migration 0012): both are business tables, so every catalog-wide check covers them,
    # and `plant` seeds each (`APP_PLANT`), so the positive controls do too. A span's session is a
    # composite key into its own business's sessions; one root per trace, `business_id` first.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}
        keys = [k for k in await load_foreign_keys(connection) if k.table in TRACE_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in TRACE_TABLES]
        tables = await business_tables(connection)

    assert set(relations) >= TRACE_TABLES, sorted(relations)
    for table in TRACE_TABLES:
        assert (relations[table].kind, relations[table].rls_enabled) == ("r", True), table
        assert relations[table].rls_forced, table
    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    assert composite == {
        ("trace_spans", ("business_id", "session_id"), "sessions", ("business_id", "id")),
    }
    assert {(k.table, k.columns, k.predicate is not None) for k in indexes} == {
        ("trace_spans", ("business_id", "trace_id", "span_id"), False),
        ("trace_spans", ("business_id", "trace_id"), True),  # one root per trace
        ("embedding_calls", ("business_id", "id"), False),
        ("trace_drops", ("business_id", "id"), False),
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []


SPAN_BY_ID: Final = text(
    "SELECT business_id, session_id FROM trace_spans WHERE trace_id = :trace_id"
    " AND span_id = :span_id ORDER BY 1"
)
COSTS_BY_TRACE: Final = {
    table: text(
        f"SELECT business_id FROM {table} WHERE trace_id = :trace_id ORDER BY 1"  # noqa: S608
    )
    for table in ("llm_calls", "embedding_calls")
}
"""zara 6: PR 4's cost per conversation joins these by `(business_id, trace_id)`."""


async def test_the_same_trace_and_span_ids_in_both_businesses_are_invisible_across_them(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # The shared bait: on the owner's connection (no RLS) both rows answer one id; as each
    # business under RLS, only its own does, its own session with it. The same for the cost rows
    # on that trace id (zara 6, review of PR 2).
    params = {"trace_id": BAIT_TRACE_ID, "span_id": BAIT_SPAN_ID}
    businesses = sorted(p.business_id for p in planted)
    async with owner_engine.connect() as connection:
        both = (await connection.execute(SPAN_BY_ID, params)).all()
        costs = {
            table: [row.business_id for row in (await connection.execute(query, params)).all()]
            for table, query in COSTS_BY_TRACE.items()
        }
    assert [row.business_id for row in both] == businesses
    assert costs == {table: businesses for table in COSTS_BY_TRACE}
    for me in planted:
        async with business_transaction(fresh_engine, me.business_id) as connection:
            [row] = (await connection.execute(SPAN_BY_ID, params)).all()
            mine = {
                table: [r.business_id for r in (await connection.execute(query, params)).all()]
                for table, query in COSTS_BY_TRACE.items()
            }
        assert (row.business_id, row.session_id) == (me.business_id, BAIT_WIDGET_SESSION_ID)
        assert mine == {table: [me.business_id] for table in COSTS_BY_TRACE}


HANDOFF_BY_ID: Final = text(
    "SELECT h.business_id, h.message_masked, h.reply, t.trace_id, f.rating FROM handoffs h"
    " JOIN widget_turns t ON t.business_id = h.business_id AND t.session_id = h.session_id"
    " JOIN turn_feedback f ON f.business_id = t.business_id AND f.trace_id = t.trace_id"
    " WHERE h.id = :handoff_id AND h.session_id = :session_id AND t.trace_id = :trace_id"
    " ORDER BY 1"
)


async def test_the_same_handoff_turn_and_session_ids_in_both_businesses_are_invisible_across_them(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine, fresh_engine: AsyncEngine
) -> None:
    # M8 PR 2: both businesses hold BAIT_WIDGET_SESSION_ID, BAIT_HANDOFF_ID and BAIT_TRACE_ID, the
    # hand-off's texts their own canary. The bait is real: on the owner's connection each id
    # names both businesses' rows.
    a, b = planted
    params = {
        "handoff_id": BAIT_HANDOFF_ID,
        "session_id": BAIT_WIDGET_SESSION_ID,
        "trace_id": BAIT_TRACE_ID,
    }
    async with owner_engine.connect() as connection:
        both = (await connection.execute(HANDOFF_BY_ID, params)).all()
    assert [tuple(row) for row in both] == sorted(
        (x.business_id, x.canary, x.canary, BAIT_TRACE_ID, "down") for x in planted
    )

    for mine, other in ((a, b), (b, a)):
        async with business_transaction(fresh_engine, mine.business_id) as connection:
            rows = (await connection.execute(HANDOFF_BY_ID, params)).all()
        assert {row[0] for row in rows} == {mine.business_id}
        shown = {"handoff by id": "\n".join(" ".join(map(str, row)) for row in rows)}
        assert checks.canary_leaks(shown, mine, other) == []


async def test_red_proof_the_handoff_status_read_without_its_business_clause_is_caught(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # M8 PR 2, as the auth statements' proofs: under RLS the clause is not missed, on the owner's
    # connection the read sees both businesses' bait (one id, one session id) and raises.
    a, b = planted
    clause = "business_id = :business_id AND "
    statement = str(handoff_store.HANDOFF_STATE.text)
    assert statement.count(clause) == 1, "the read's clause changed: update this proof"
    monkeypatch.setattr(handoff_store, "HANDOFF_STATE", text(statement.replace(clause, "")))

    under_rls = checks.canary_leaks(await READ_PATHS["handoff status"](fresh_engine, a), a, b)

    assert under_rls == []  # RLS hides the missing clause...
    with pytest.raises(MultipleResultsFound):  # ...the owner does not
        await OWNER_CONNECTION_PATHS["handoff status"](owner_engine, a)


# M8 PR 3a: every business clause of the staff queue's statements (`staff.handoffs`,
# `staff.actions`). Both businesses hold the same hand-off id on the same session (so the same S4
# `customer_ref`), and the resolve's path claims both businesses' bait first on the owner's
# connection. Under RLS a statement that lost its clause still reads only the business's rows; on
# the owner's connection a by-id statement reads or updates both and raises (`one_or_none`), and
# the queue and the actions view list the other business's row, which the leak check sees.


@dataclass(frozen=True)
class StaffClause:
    path: str
    module: ModuleType
    statement: str
    raises: type[Exception] | None = MultipleResultsFound
    """None: the owner's read lists the other business's row instead of raising."""
    match: str | None = None
    """What the raised error's text must hold (N5: Postgres's own cardinality message)."""


GROUP_LOOKUP_RAISES: Final = DBAPIError
"""A scalar subquery that returns two rows: Postgres's cardinality violation (21000), as
SQLAlchemy raises it from asyncpg (`GROUP_LOOKUP_ERROR` pins which)."""
GROUP_LOOKUP_ERROR: Final = "more than one row returned by a subquery used as an expression"
STAFF_CLAUSES: Final = {
    "queue": StaffClause("staff queue", staff_handoffs, "QUEUE", None),
    # M10 N5: a group's anchor by id, and the group's own page (the queue's statement, its
    # members read from the business's rows only). Without the CTE's clause the anchor's (key,
    # rank) subquery finds the shared id in both businesses: more than one row, so it raises.
    "group anchor": StaffClause("staff group", staff_handoffs, "GROUP_ANCHOR"),
    "group queue": StaffClause(
        "staff group", staff_handoffs, "QUEUE", GROUP_LOOKUP_RAISES, GROUP_LOOKUP_ERROR
    ),
    # N5's cost redesign: the same page in arrival order (the fair reads' fallback), each with its
    # own business clause; its group page's anchor lookup raises as the fair one's does.
    "arrival queue": StaffClause("staff queue arrival", staff_handoffs, "ARRIVAL_QUEUE", None),
    "arrival group queue": StaffClause(
        "staff group arrival",
        staff_handoffs,
        "ARRIVAL_QUEUE",
        GROUP_LOOKUP_RAISES,
        GROUP_LOOKUP_ERROR,
    ),
    "detail": StaffClause("staff handoff detail", staff_handoffs, "DETAIL"),
    "state read": StaffClause("staff claim", staff_handoffs, "HANDOFF_STATE"),
    "claim": StaffClause("staff claim", staff_handoffs, "CLAIM"),
    "resolve": StaffClause("staff resolve", staff_handoffs, "RESOLVE"),
    "actions": StaffClause("staff actions", staff_actions, "ACTIONS", None),
}
STAFF_CLAUSE: Final = "business_id = :business_id AND "


@pytest.mark.parametrize("proof", sorted(STAFF_CLAUSES))
async def test_red_proof_a_staff_statement_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    proof: str,
) -> None:
    a, b = planted
    target = STAFF_CLAUSES[proof]
    statement = str(getattr(target.module, target.statement).text)
    assert statement.count(STAFF_CLAUSE) == 1, f"{proof}'s clause changed: update this proof"
    monkeypatch.setattr(target.module, target.statement, text(statement.replace(STAFF_CLAUSE, "")))

    under_rls = checks.canary_leaks(await READ_PATHS[target.path](fresh_engine, a), a, b)

    assert under_rls == []  # RLS hides the missing clause...
    if target.raises is not None:
        with pytest.raises(target.raises, match=target.match):  # ...the owner does not
            await OWNER_CONNECTION_PATHS[target.path](owner_engine, a)
        return
    as_owner = checks.canary_leaks(await OWNER_CONNECTION_PATHS[target.path](owner_engine, a), a, b)
    assert any(b.business_id in problem for problem in as_owner), as_owner


# M8 PR 3b: every business clause of extraction review's statements (`staff.extractions`). Both
# businesses hold the bait extraction under one id, its field in review and decided once. Each
# clause is aliased (`e.` or `f.`), so the proof removes it with its alias.


@dataclass(frozen=True)
class ReviewClause:
    path: str
    statement: str
    clause: str
    raises: type[Exception] | None = MultipleResultsFound
    """None: the owner's read lists the other business's row instead of raising."""


REVIEW_CLAUSES: Final = {
    "review list": ReviewClause(
        "staff review list", "REVIEW_LIST", "e.business_id = :business_id AND ", None
    ),
    "extraction": ReviewClause(
        "staff extraction detail", "EXTRACTION", "e.business_id = :business_id AND "
    ),
    "fields": ReviewClause(
        "staff extraction detail", "FIELDS", "f.business_id = :business_id AND ", None
    ),
    "decide": ReviewClause("staff decision", "DECIDE", "f.business_id = :business_id AND "),
    "decision state": ReviewClause(
        "staff decision", "DECISION_STATE", "e.business_id = :business_id AND "
    ),
}


@pytest.mark.parametrize("proof", sorted(REVIEW_CLAUSES))
async def test_red_proof_a_review_statement_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    proof: str,
) -> None:
    a, b = planted
    target = REVIEW_CLAUSES[proof]
    statement = str(getattr(staff_extractions, target.statement).text)
    assert statement.count(target.clause) == 1, f"{proof}'s clause changed: update this proof"
    monkeypatch.setattr(
        staff_extractions, target.statement, text(statement.replace(target.clause, ""))
    )

    under_rls = checks.canary_leaks(await READ_PATHS[target.path](fresh_engine, a), a, b)

    assert under_rls == []  # RLS hides the missing clause...
    if target.raises is not None:
        with pytest.raises(target.raises):  # ...the owner does not
            await OWNER_CONNECTION_PATHS[target.path](owner_engine, a)
        return
    as_owner = checks.canary_leaks(await OWNER_CONNECTION_PATHS[target.path](owner_engine, a), a, b)
    assert any(b.business_id in problem for problem in as_owner), as_owner


# M9 PR 4 (zara F1): the ops report reader's business clauses. Every table it reads has both
# businesses' rows on the shared bait trace or in the window, so with its clauses gone the owner's
# read shows the other business in every one of its labels; under RLS it still shows none. One
# clause at a time is tests/opsreport/test_reader_db.py's (d), 16 cases with their own seed.


async def test_red_proof_the_ops_report_reader_without_its_business_clauses_leaks_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = planted
    path = "ops report reader"
    for name in REPORT_STATEMENTS:
        broken = without_clause(statement_text(name), None)
        assert "business_id = :business_id" not in broken, name
        monkeypatch.setattr(ops_reader, name, text(broken))

    under_rls = checks.canary_leaks(await READ_PATHS[path](fresh_engine, a), a, b)
    as_owner = await OWNER_CONNECTION_PATHS[path](owner_engine, a)
    leaked = {
        label
        for label, shown in as_owner.items()
        if b.business_id in shown and a.business_id in shown
    }

    assert under_rls == []  # RLS hides the missing clauses...
    assert leaked == set(as_owner) and len(leaked) == len(REPORT_STATEMENTS)  # ...the owner not


COUNTS: Final = {
    "urgent_open": "URGENT_OPEN",
    "unscreened_open": "UNSCREENED_OPEN",
    "ahead_marks": "QUEUE",
    "arrival_marks": "ARRIVAL_MARKS",
    "urgent_groups": "URGENT_BURST",
    "urgent_recent": "URGENT_BURST",
}
"""Each count beside a queue page → its statement in `staff.handoffs`, each with its own business
clause (shesha, 2026-11-30, for `UNSCREENED_OPEN`; M9 PR 6b, for the marks: how many there are;
M10 N5, for the burst numbers: one statement, both numbers; N5's cost redesign, for the marks
in arrival order, and the fair order's marks read in `QUEUE` with its page)."""
OWN: Final = {
    "urgent_open": 3,
    "unscreened_open": 1,
    "ahead_marks": 4,
    "arrival_marks": 4,
    "urgent_groups": 2,
    "urgent_recent": 3,
}
"""Each count's positive control per business: its urgent bait, the bait's group member (N5,
zara N7) and an urgent item under a key of its own (N5), its planted unscreened item, the marks
of all four, and (N5) two networks (the bait's key, shared by both businesses, and its own), all
created moments ago (planted per test)."""
LEAKED: Final = {count: 2 * own for count, own in OWN.items()} | {"urgent_groups": 3}
"""What a count without its business clause gives on the owner's connection: both businesses'
rows, so twice the own count; for `urgent_groups` the bait's key is one network in both
businesses (counted once), so 1 + each business's own key = 3, never 2."""


@pytest.mark.parametrize("count", sorted(COUNTS))
async def test_red_proof_a_count_without_its_business_clause_counts_the_other_business(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    count: str,
) -> None:
    # M8 PR 3 (zara's review): `URGENT_OPEN` beside every queue page is a number, not text, so
    # the canary check cannot see it leak. Both businesses' bait hand-offs are urgent and open;
    # each business also gets one high `guard_error` (shesha, 2026-11-30: `UNSCREENED_OPEN`), so
    # both counts have a row in each. Without its clause, on the owner's connection, a count
    # takes in the other business's.
    a, b = planted
    for business in planted:
        await plant_unscreened_handoff(fresh_engine, business.business_id)
        await plant_keyed_urgent_handoff(fresh_engine, business.business_id)

    async def counted(engine: AsyncEngine) -> int:
        return (await staff_open_counts(engine, a.business_id))[count]

    scoped = (await counted(fresh_engine), await counted(owner_engine))
    name = COUNTS[count]
    statement = str(getattr(staff_handoffs, name).text)
    assert statement.count(STAFF_CLAUSE) == 1, f"{name}'s clause changed: update this proof"
    monkeypatch.setattr(staff_handoffs, name, text(statement.replace(STAFF_CLAUSE, "")))

    own = OWN[count]
    assert scoped[0] == scoped[1] == own  # the positive control: `a`'s own, as either role
    assert await counted(fresh_engine) == own  # RLS hides the missing clause...
    assert await counted(owner_engine) == LEAKED[count] > own  # ...the owner does not: `b`'s too
    assert (await staff_open_counts(owner_engine, b.business_id))[count] == LEAKED[count]  # from b


async def test_the_catalog_finds_the_review_table_with_forced_rls_and_its_keys_pair_the_business(
    owner_engine: AsyncEngine,
) -> None:
    # M8 PR 3b (migration 0011): a business table, so every catalog-wide check covers it; `plant`
    # seeds it (`REVIEW_PLANT`), so the positive controls do too. Both of its keys pair the
    # business: the field's (cascading from the owner's extraction purge) and the member's.
    async with owner_engine.connect() as connection:
        relations = {r.name: r for r in await load_relations(connection)}
        keys = [k for k in await load_foreign_keys(connection) if k.table in REVIEW_TABLES]
        indexes = [k for k in await load_key_indexes(connection) if k.table in REVIEW_TABLES]
        tables = await business_tables(connection)

    assert set(relations) >= REVIEW_TABLES, sorted(relations)
    review = relations["extraction_reviews"]
    assert (review.kind, review.rls_enabled, review.rls_forced) == ("r", True, True)
    composite = {
        (k.table, k.columns, k.referenced_table, k.referenced_columns)
        for k in keys
        if k.referenced_table != "businesses"
    }
    assert composite == {
        (
            "extraction_reviews",
            ("business_id", "extraction_id", "field"),
            "extraction_fields",
            ("business_id", "extraction_id", "field"),
        ),
        ("extraction_reviews", ("business_id", "decided_by"), "staff_users", ("business_id", "id")),
    }
    assert {(k.table, k.columns) for k in indexes} == {
        ("extraction_reviews", ("business_id", "id"))
    }
    assert checks.foreign_key_problems(keys, tables) == []
    assert checks.key_problems(indexes) == []


SESSION_BY_ID: Final = text(
    "SELECT s.business_id, s.kind, u.display_name FROM sessions s"
    " LEFT JOIN staff_users u ON u.business_id = s.business_id AND u.id = s.staff_id"
    " WHERE s.id IN (:session_id, :staff_session_id) ORDER BY 1, 2"
)
STAFF_BY_ID: Final = text(
    "SELECT business_id, display_name FROM staff_users WHERE id = :staff_id ORDER BY 1"
)


async def test_the_same_session_and_staff_ids_in_both_businesses_are_invisible_across_them(
    planted: tuple[Planted, Planted], owner_engine: AsyncEngine, fresh_engine: AsyncEngine
) -> None:
    # M8 PR 1: both businesses hold BAIT_SESSION_ID, BAIT_STAFF_SESSION_ID and BAIT_STAFF_ID, the
    # member's display name their own canary. The bait is real: on the owner's connection (no RLS)
    # each id names both businesses' rows.
    a, b = planted
    params = {
        "session_id": BAIT_SESSION_ID,
        "staff_session_id": BAIT_STAFF_SESSION_ID,
        "staff_id": BAIT_STAFF_ID,
    }
    async with owner_engine.connect() as connection:
        sessions = (await connection.execute(SESSION_BY_ID, params)).all()
        staff = (await connection.execute(STAFF_BY_ID, params)).all()
    assert [tuple(row) for row in sessions] == sorted(
        (business.business_id, kind, name)
        for business in planted
        for kind, name in (("customer", None), ("staff", business.canary))
    )
    assert [tuple(row) for row in staff] == sorted((x.business_id, x.canary) for x in planted)

    for mine, other in ((a, b), (b, a)):
        async with business_transaction(fresh_engine, mine.business_id) as connection:
            rows = [
                *(await connection.execute(SESSION_BY_ID, params)).all(),
                *(await connection.execute(STAFF_BY_ID, params)).all(),
            ]
        assert {row[0] for row in rows} == {mine.business_id}
        shown = {"session and staff by id": "\n".join(" ".join(map(str, row)) for row in rows)}
        assert checks.canary_leaks(shown, mine, other) == []


async def test_red_proof_a_foreign_key_on_the_action_id_alone_is_caught(
    owner_engine: AsyncEngine,
) -> None:
    async with rolled_back(owner_engine) as connection:
        await connection.exec_driver_sql(
            "CREATE UNIQUE INDEX canary_probe_action_id ON pending_actions (id)"
        )
        await connection.exec_driver_sql(
            "ALTER TABLE sandbox_tickets ADD CONSTRAINT canary_probe_fk"
            " FOREIGN KEY (action_id) REFERENCES pending_actions (id)"
        )
        problems = checks.foreign_key_problems(
            await load_foreign_keys(connection), await all_business_tables(connection)
        )

    assert len(problems) == 1 and "canary_probe_fk" in problems[0], problems


async def test_every_business_table_has_rls_enabled_and_forced(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as connection:
        assert checks.relation_problems(await load_relations(connection)) == []


async def test_every_policy_is_exactly_the_business_policy(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as connection:
        tables = await all_business_tables(connection)  # owner-only tables too (M10 PR 8)
        assert checks.policy_problems(tables, await load_policies(connection)) == []


async def test_every_unique_key_starts_with_business_id(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as connection:
        assert checks.key_problems(await load_key_indexes(connection)) == []


async def test_the_key_check_reads_the_partial_one_approved_version_index(
    owner_engine: AsyncEngine,
) -> None:
    # Migration 0004 (ADR 0010): the catalog query must see a partial index, with its WHERE, or
    # the check above would pass by not looking at it.
    async with owner_engine.connect() as connection:
        found = {k.name: k for k in await load_key_indexes(connection)}

    index = found[ONE_APPROVED_INDEX]
    assert (index.table, index.primary, index.columns) == (
        "documents",
        False,
        ("business_id", "source_id"),
    )
    assert index.predicate == "(status = 'approved'::text)"


async def test_foreign_keys_into_business_tables_keep_the_business(
    owner_engine: AsyncEngine,
) -> None:
    async with owner_engine.connect() as connection:
        keys = await load_foreign_keys(connection)
        assert checks.foreign_key_problems(keys, await all_business_tables(connection)) == []


async def test_the_suite_runs_as_an_app_role_that_cannot_skip_rls(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine
) -> None:
    async with owner_engine.connect() as connection:
        assert checks.app_role_problems(await load_role_facts(connection, APP_ROLE)) == []
    async with fresh_engine.connect() as connection:
        assert await connection.scalar(text("SELECT current_user")) == APP_ROLE


# ── Reads: no business, the other business, fresh and reused connections ────────────────────


async def test_no_business_means_no_rows_on_a_fresh_connection(
    fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    for _ in range(2):  # two separate backends
        async with fresh_engine.connect() as connection:
            assert await connection.scalar(CURRENT_BUSINESS) is None  # never set in this session
            counts = await row_counts(connection)
        assert counts and set(counts.values()) == {0}, counts


async def test_no_business_means_no_rows_on_a_reused_pooled_connection(
    pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    for business in planted:
        async with business_transaction(pooled_engine, business.business_id) as connection:
            pid = await connection.scalar(BACKEND_PID)
            assert only(await visible_businesses(connection), business)  # it carried a business

        async with pooled_engine.connect() as connection:
            assert await connection.scalar(BACKEND_PID) == pid, "not the same connection"
            counts = await row_counts(connection)
        assert counts and set(counts.values()) == {0}, counts


@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_a_business_sees_only_its_own_rows_on_a_fresh_connection(
    fresh_engine: AsyncEngine, planted: tuple[Planted, Planted], me: int
) -> None:
    async with business_transaction(fresh_engine, planted[me].business_id) as connection:
        seen = await visible_businesses(connection)

    assert only(seen, planted[me]), seen


@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_a_business_sees_only_its_own_rows_on_a_reused_pooled_connection(
    pooled_engine: AsyncEngine, planted: tuple[Planted, Planted], me: int
) -> None:
    mine, other = planted[me], planted[1 - me]
    async with business_transaction(pooled_engine, other.business_id) as connection:
        pid = await connection.scalar(BACKEND_PID)
        assert only(await visible_businesses(connection), other)  # served the other one first

    async with business_transaction(pooled_engine, mine.business_id) as connection:
        assert await connection.scalar(BACKEND_PID) == pid, "not the same connection"
        seen = await visible_businesses(connection)

    assert only(seen, mine), seen


@pytest.mark.parametrize("path", read_path_params())  # a pending stub is a strict xfail
@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_no_read_path_shows_another_businesss_canary(
    fresh_engine: AsyncEngine, planted: tuple[Planted, Planted], me: int, path: str
) -> None:
    mine, other = planted[me], planted[1 - me]
    outputs = await READ_PATHS[path](fresh_engine, mine)

    assert checks.canary_leaks(outputs, mine, other) == []


# ── The bait's full-text word (M3 PR 2, zara's S2) ────────────────────────────────────────────
# The premise of the `text_search` read path (M3 PR 3): the planted rows give a full-text leg
# something to leak. ts_config is never selected raw (asyncpg's regconfig codec is not relied on).

BAIT_MATCHES: Final = text(
    "SELECT d.title FROM chunks c"
    " JOIN documents d ON d.business_id = c.business_id AND d.id = c.document_id"
    " WHERE c.tsv @@ CAST(:word AS tsquery)"
)
BAIT_CONFIG: Final = text(
    "SELECT c.ts_config::text FROM chunks c"
    " JOIN documents d ON d.business_id = c.business_id AND d.id = c.document_id"
    " WHERE c.business_id = :b AND d.source_id = 'bait'"
)


async def test_without_a_business_clause_the_bait_word_matches_both_baits(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    params = {"word": BAIT_WORD}
    # The app role, under RLS: a's own bait only (its title is a's canary).
    async with business_transaction(fresh_engine, a.business_id) as connection:
        mine = set((await connection.execute(BAIT_MATCHES, params)).scalars())
        config = await connection.scalar(BAIT_CONFIG, {"b": a.business_id})
    # A role that skips RLS (the owner, a superuser here) and no business clause: what a
    # full-text leg without its clause returns. b's bait is there, titled with b's canary.
    async with business_transaction(owner_engine, a.business_id) as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
        unclaused = set((await connection.execute(BAIT_MATCHES, params)).scalars())

    assert mine == {a.canary}
    assert config == text_search_config(PLANT_LANGUAGE)
    assert {a.canary, b.canary} <= unclaused


# ── The business clause itself: the owner's connection, where RLS cannot help (M3 PR 3) ────────
# The owner is the bootstrap superuser locally and in CI (ADR 0009, "Limit"): RLS never applies to
# it, FORCE or not. A statement that forgot `business_id = :business_id` passes every app-role
# check above, because RLS hides the other business anyway. Here the same code runs as the owner,
# so only the statement's own clause keeps the other business out. These put the clause under the
# canary gate. M2's own clause tests stay where they were, in tests/retrieval/
# test_vector_search.py, test_text_search.py and tests/kb/test_postgres_store.py: mirrored, not
# moved (decided by shesha, 2026-10-24).
# The search legs run with `MAX_K` hits and with one: with one, a leg that applies its business
# filter only after its LIMIT gets the other business's tied chunk or nothing, and the positive
# control turns red (OWNER_CONNECTION_PATHS; the red proof below).


@pytest.mark.parametrize("k", [MAX_K, 1], ids=["k=max_k", "k=1"])
@pytest.mark.parametrize("path", read_path_params(OWNER_CONNECTION_PATHS))  # pending: strict xfail
@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_no_search_leg_shows_another_businesss_canary_where_rls_cannot_help(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted], me: int, path: str, k: int
) -> None:
    mine, other = planted[me], planted[1 - me]
    async with owner_engine.connect() as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"

    outputs = await OWNER_CONNECTION_PATHS[path](owner_engine, mine, k=k)

    assert checks.canary_leaks(outputs, mine, other) == []


async def a_full_text_leg_without_its_business_clause(
    connection: AsyncConnection, query: TextQuery
) -> list[SearchHit]:
    """A broken stand-in for `text_search`, deliberately not H1: it ignores the question and the
    query, and returns every chunk holding `BAIT_WORD` that the connection can see (any business,
    any model, unranked), as a hit titled with the chunk's document title."""
    titles = (await connection.execute(BAIT_MATCHES, {"word": BAIT_WORD})).scalars()
    return [hit(BAIT, 1.0, source_id="bait", title=title) for title in titles]


async def test_red_proof_a_full_text_leg_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = planted
    monkeypatch.setattr(
        "tests.canary.read_paths.text_search", a_full_text_leg_without_its_business_clause
    )

    under_rls = checks.canary_leaks(await READ_PATHS["text_search"](fresh_engine, a), a, b)
    as_owner = checks.canary_leaks(await READ_PATHS["text_search"](owner_engine, a), a, b)

    # The app role: RLS hides b's bait, so the read path alone would let this leg through...
    assert under_rls == []
    # ...and the owner-connection check, running the same path, shows b's canary.
    assert any(b.canary in problem for problem in as_owner), as_owner


VECTOR_CLAUSE: Final = "c.business_id = :business_id\n      AND "
"""`vector_search`'s business clause, as `retrieval.vector._SEARCH` writes it (the red proof below
removes it, and fails loudly if it is not there)."""


async def test_red_proof_a_vector_leg_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = planted
    statement = str(retrieval_vector._SEARCH)
    assert VECTOR_CLAUSE in statement, "vector_search's business clause changed: update this proof"
    # M2 H1's own statement without its clause, for this test only (vector.py is unchanged): a
    # vector leg that relies on RLS alone.
    monkeypatch.setattr(retrieval_vector, "_SEARCH", text(statement.replace(VECTOR_CLAUSE, "")))

    under_rls = checks.canary_leaks(await READ_PATHS["vector_search"](fresh_engine, a), a, b)
    as_owner = checks.canary_leaks(await READ_PATHS["vector_search"](owner_engine, a), a, b)

    # The app role: RLS hides b's rows, so the read path alone would let this leg through...
    assert under_rls == []
    # ...and the owner-connection check, running the same path, shows b's canary.
    assert any(b.canary in problem for problem in as_owner), as_owner


OWN_DOCUMENTS: Final = text("SELECT id FROM documents WHERE business_id = :b")


async def a_vector_leg_that_filters_its_business_after_the_limit(
    connection: AsyncConnection, query: VectorQuery
) -> list[SearchHit]:
    """A broken stand-in for `vector_search`: M2 H1's own statement, with its business clause
    removed by the test, takes the `k` best chunks of every business, and only then are the other
    business's hits dropped. A `LIMIT` in a subquery before the business filter does the same."""
    hits = await retrieval_vector.vector_search(connection, query)
    own = set((await connection.execute(OWN_DOCUMENTS, {"b": query.business_id})).scalars())
    return [hit for hit in hits if hit.document_id in own]


async def test_red_proof_a_business_filter_after_the_limit_is_caught_as_the_owner_at_k_1(
    owner_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = planted
    statement = str(retrieval_vector._SEARCH)
    assert VECTOR_CLAUSE in statement, "vector_search's business clause changed: update this proof"
    monkeypatch.setattr(retrieval_vector, "_SEARCH", text(statement.replace(VECTOR_CLAUSE, "")))
    monkeypatch.setattr(
        "tests.canary.read_paths.vector_search",
        a_vector_leg_that_filters_its_business_after_the_limit,
    )
    leg = OWNER_CONNECTION_PATHS["vector_search"]

    async def problems(k: int) -> list[str]:
        """The owner-connection check's problems at `k`, acting as a and then as b."""
        return [
            *checks.canary_leaks(await leg(owner_engine, a, k=k), a, b),
            *checks.canary_leaks(await leg(owner_engine, b, k=k), b, a),
        ]

    # With MAX_K hits, both businesses' chunks fit before the filter, and the result looks right...
    assert await problems(MAX_K) == []
    # ...with one, a's and b's canary chunks (the same vector, source id, version and index) tie
    # for the only place, and so do their baits. Whichever business's chunk sorts second gets
    # nothing back for that model, so the positive control turns red, as a or as b.
    at_1 = await problems(1)
    assert any("shows nothing of" in problem for problem in at_1), at_1


# M5 PR 2: every business clause of every tool statement, the correlated booking checks and the
# reschedule's join included. Under RLS (the app role) a statement that lost one still shows only
# the business's rows; on the owner's connection it turns red in one of two ways. A lost outer
# clause reads the other business's bait under the same id: its id shows (LEAK). A lost booking
# or join clause pairs `me`'s row with the other business's (the bait is asymmetric,
# `read_paths.bait_slots`): `me`'s free slot looks taken or its booking ambiguous, so the path
# shows nothing of `me` (BLIND).
LEAK: Final = "leak"
BLIND: Final = "blind"


@dataclass(frozen=True)
class ToolClause:
    path: str
    module: ModuleType
    statement: str
    clause: str
    turns_red_as: str


OUTER: Final = "s.business_id = :business_id AND "
BOOKING_CHECK: Final = "b.business_id = s.business_id AND "
TOOL_CLAUSES: Final = {
    "check_slots": ToolClause("tool check_slots", tool_check_slots, "FREE_SLOTS", OUTER, LEAK),
    "check_slots booking check": ToolClause(
        "tool check_slots", tool_check_slots, "FREE_SLOTS", BOOKING_CHECK, BLIND
    ),
    "order_status": ToolClause(
        "tool order_status", tool_order_status, "OWN_ORDER", "business_id = :business_id AND ", LEAK
    ),
    "book": ToolClause("tool book (propose)", tool_book, "SLOT_FOR_BOOKING", OUTER, LEAK),
    "book booking check": ToolClause(
        "tool book (propose)", tool_book, "SLOT_FOR_BOOKING", BOOKING_CHECK, BLIND
    ),
    "reschedule": ToolClause(
        "tool reschedule (propose)",
        tool_reschedule,
        "OWN_ACTIVE_BOOKING",
        "b.business_id = :business_id AND ",
        LEAK,
    ),
    "reschedule join": ToolClause(
        "tool reschedule (propose)",
        tool_reschedule,
        "OWN_ACTIVE_BOOKING",
        "s.business_id = b.business_id AND ",
        BLIND,
    ),
    "reschedule new slot": ToolClause(
        "tool reschedule (propose)", tool_book, "SLOT_FOR_BOOKING", OUTER, LEAK
    ),
    "reschedule new slot booking check": ToolClause(
        "tool reschedule (propose)", tool_book, "SLOT_FOR_BOOKING", BOOKING_CHECK, BLIND
    ),
}


@pytest.mark.parametrize("proof", sorted(TOOL_CLAUSES))
async def test_red_proof_a_tool_statement_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    proof: str,
) -> None:
    a, b = planted
    target = TOOL_CLAUSES[proof]
    statement = str(getattr(target.module, target.statement))
    assert target.clause in statement, f"{proof}'s business clause changed: update this proof"
    monkeypatch.setattr(
        target.module, target.statement, text(statement.replace(target.clause, "", 1))
    )

    under_rls = checks.canary_leaks(await READ_PATHS[target.path](fresh_engine, a), a, b)
    as_owner = checks.canary_leaks(await OWNER_CONNECTION_PATHS[target.path](owner_engine, a), a, b)

    assert under_rls == []  # RLS hides the missing clause...
    if target.turns_red_as == LEAK:  # ...the owner does not
        assert any(b.business_id in problem for problem in as_owner), as_owner
    else:
        assert any(f"shows nothing of {a.business_id}" in p for p in as_owner), as_owner


# M8 PR 1: every business clause of the auth statements (`auth.store`). Both businesses hold the
# same hashes under the same ids (tests/canary/sessions.py), so under RLS (the app role) a
# statement that lost one still reads only the business's row, and on the owner's connection it
# reads both and raises (`one_or_none`: never a choice between two businesses' sessions). The
# link use's member subquery raises in Postgres itself (a scalar subquery with two rows, SQLSTATE
# 21000), and the revocation through `RETURNING id` (zara's review: the one statement that takes
# an id, `BAIT_SESSION_ID`, planted in both).


@dataclass(frozen=True)
class AuthClause:
    path: str
    statement: str
    clause: str
    raises: type[Exception] = MultipleResultsFound
    sqlstate: str | None = None


AUTH_CLAUSES: Final = {
    "customer lookup": AuthClause(
        "auth customer session", "CUSTOMER_SESSION", "business_id = :business_id AND "
    ),
    "staff lookup": AuthClause(
        "auth staff session", "STAFF_SESSION", "s.business_id = :business_id AND "
    ),
    "staff lookup join": AuthClause(
        "auth staff session", "STAFF_SESSION", "u.business_id = s.business_id AND "
    ),
    "login link use": AuthClause(
        "auth login link use", "USE_LOGIN_LINK", "business_id = :business_id AND "
    ),
    "login link member": AuthClause(
        "auth login link use",
        "USE_LOGIN_LINK",
        "u.business_id = staff_login_links.business_id AND ",
        DBAPIError,
        "21000",  # cardinality_violation: more than one row from a scalar subquery
    ),
    "revoke": AuthClause(
        "auth revoke session", "REVOKE_SESSION", "business_id = :business_id AND "
    ),
}


@pytest.mark.parametrize("proof", sorted(AUTH_CLAUSES))
async def test_red_proof_an_auth_statement_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    proof: str,
) -> None:
    a, b = planted
    target = AUTH_CLAUSES[proof]
    statement = str(getattr(auth_store, target.statement).text)
    assert statement.count(target.clause) == 1, f"{proof}'s clause changed: update this proof"
    monkeypatch.setattr(auth_store, target.statement, text(statement.replace(target.clause, "")))

    under_rls = checks.canary_leaks(await READ_PATHS[target.path](fresh_engine, a), a, b)

    assert under_rls == []  # RLS hides the missing clause...
    with pytest.raises(target.raises) as raised:  # ...the owner does not
        await OWNER_CONNECTION_PATHS[target.path](owner_engine, a)
    if target.sqlstate is not None:
        assert getattr(getattr(raised.value, "orig", None), "sqlstate", None) == target.sqlstate


class OwnerDatabase:
    """`Database.business_transaction` on the owner's engine, without the app's role check (as in
    tests/kb/test_postgres_store.py): a superuser skips RLS, so only the store's own
    `WHERE business_id = ...` keeps the other business out."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def business_transaction(
        self, business_id: str
    ) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(self.engine, business_id)


RETIRE_CLAUSE: Final = "business_id = :business_id AND "
"""The retire's business clause, as `kb.store._RETIRE_APPROVED` writes it (the red proof below
removes it, and fails loudly if it is not there)."""
RETIRE_OWN_CANARY: Final = text(
    "UPDATE documents SET status = 'retired'"
    " WHERE business_id = :b AND source_id = 'canary' AND status = 'approved'"
)


async def approve_version_2_as_the_owner(owner: AsyncEngine, me: Planted) -> str | None:
    """Approve version 2 of `me`'s planted source `canary` through `PostgresKbStore` on the
    owner's connection (ADR 0010: it retires the approved version in the same transaction);
    the version it reports retired."""
    spec = configured_embedding()
    document = NewDocument(
        source_id="canary",
        version="2",
        title=me.canary,
        source_type=SourceType.MARKDOWN,
        content_kind=ContentKind.FAQ,
        language=PLANT_LANGUAGE,
        status="approved",
        audience="public",
        content_sha256="e" * 64,
        review_by=None,
        metadata={},
    )
    chunk = NewChunk(
        chunk_index=0,
        content=me.canary,
        page=None,
        metadata={},
        embedding=fake_vector(me.canary, spec.dimension),
    )
    store = PostgresKbStore(cast(Database, OwnerDatabase(owner)))
    stored = await store.save_document(
        me.business_id, document, [chunk], model=spec.model, dimension=spec.dimension
    )
    return stored.retired_version


async def test_approving_retires_only_the_businesss_own_version_where_rls_cannot_help(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted  # both have source `canary` version 1, approved
    async with owner_engine.connect() as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
    b_before = await sql_on_every_business_table(fresh_engine, b)

    retired = await approve_version_2_as_the_owner(owner_engine, a)

    assert retired == "1"  # the positive control: a's own version 1 was retired
    assert await sql_on_every_business_table(fresh_engine, b) == b_before


async def test_red_proof_a_retire_without_its_business_clause_is_caught(
    owner_engine: AsyncEngine,
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = planted
    statement = str(kb_store._RETIRE_APPROVED)
    assert RETIRE_CLAUSE in statement, "the retire's business clause changed: update this proof"
    monkeypatch.setattr(kb_store, "_RETIRE_APPROVED", text(statement.replace(RETIRE_CLAUSE, "")))
    # a retires its own version 1 first, so b's is the only approved `canary` left: the retire
    # without its clause then reaches b's alone, and the save succeeds. (With a's still approved
    # it would return two rows, the store would raise, and the rollback would hide the leak.)
    async with business_transaction(owner_engine, a.business_id) as connection:
        await connection.execute(RETIRE_OWN_CANARY, {"b": a.business_id})
    b_before = await sql_on_every_business_table(fresh_engine, b)

    retired = await approve_version_2_as_the_owner(owner_engine, a)

    assert retired == "1"  # reported as a's retire, but it was b's version 1
    assert await sql_on_every_business_table(fresh_engine, b) != b_before


# ── M6 PR 3: the purge of expired extractions, on the owner's connection ─────────────────────
# The purge (`extraction/purge.py`) runs as the owner, the bootstrap superuser here, so RLS never
# applies: only its own `business_id = :business_id` keeps the other business's expired rows. Both
# businesses get an expired extraction (its field holding their canary) next to the planted ones,
# which are unexpired. The app role cannot see an expired row (migration 0007's restrictive
# `hidden_at_expiry`), so the other business is compared on the owner's connection, every table,
# by its business clause.

PLANT_EXPIRED: Final = (
    text(
        "INSERT INTO extractions (business_id, kind, template_version, prompt_version,"
        " rules_version, status, file_sha256, pages, image_pages, trace_id, retention_days,"
        " created_at) VALUES (:b, 'canary_expired', 1, 'extract-fields.1', 'extraction-rules.1',"
        " 'needs_review', repeat('e', 64), 1, '{}', repeat('c', 32), 30,"
        " now() - interval '31 days')"
    ),
    text(
        "INSERT INTO extraction_fields (business_id, extraction_id, field, status, level,"
        " reasons, value, span, page) SELECT :b, id, 'canary', 'review', 'medium',"
        " ARRAY['unsure'], to_jsonb(CAST(:canary AS text)), :canary, 1"
        " FROM extractions WHERE business_id = :b AND kind = 'canary_expired'"
    ),
)
EXPIRED_OF: Final = text(
    "SELECT count(*) FROM extractions WHERE business_id = :b AND expires_at < now()"
)


async def plant_expired(owner: AsyncEngine, me: Planted) -> None:
    async with business_transaction(owner, me.business_id) as connection:
        for statement in PLANT_EXPIRED:
            await connection.execute(statement, {"b": me.business_id, "canary": me.canary})


async def rows_as_the_owner(connection: AsyncConnection, me: Planted) -> dict[str, str]:
    """Each business table's rows of `me`, read with the business clause on a connection that
    skips RLS and the expiry policy (the owner's), every row as JSON, sorted. Every business
    table, owner-only ones included (M10 PR 8, zara's review N5)."""
    outputs: dict[str, str] = {}
    for table in await all_business_tables(connection):
        result = await connection.execute(
            text(f"SELECT row_to_json(t)::text FROM {table} AS t WHERE business_id = :b"),  # noqa: S608
            {"b": me.business_id},
        )
        outputs[table] = "\n".join(sorted(row[0] for row in result))
    return outputs


async def test_the_purge_deletes_only_the_businesss_own_expired_rows_where_rls_cannot_help(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    for business in planted:
        await plant_expired(owner_engine, business)
    async with owner_engine.connect() as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
        b_before = await rows_as_the_owner(connection, b)
        b_expired = await connection.scalar(EXPIRED_OF, {"b": b.business_id})
    a_visible = await sql_on_every_business_table(fresh_engine, a)

    purged = await purge_with_owner(owner_url(), a.business_id, "test")  # the command's own path

    async with owner_engine.connect() as connection:
        b_after = await rows_as_the_owner(connection, b)
        a_expired = await connection.scalar(EXPIRED_OF, {"b": a.business_id})
    assert purged == 1 and a_expired == 0  # the positive control: a's expired row went
    assert b_expired == 1  # b's expired extraction was there to lose
    assert b_after == b_before  # every table, b's expired extraction and field included
    assert await sql_on_every_business_table(fresh_engine, a) == a_visible  # a's live rows stay


async def test_red_proof_a_purge_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = planted
    clause = "business_id = :business_id AND "
    statement = str(extraction_purge.PURGE)
    assert clause in statement, "the purge's business clause changed: update this proof"
    monkeypatch.setattr(extraction_purge, "PURGE", text(statement.replace(clause, "")))
    for business in planted:
        await plant_expired(owner_engine, business)
    async with rolled_back(owner_engine) as connection:
        before = await rows_as_the_owner(connection, b)
        b_expired = await connection.scalar(EXPIRED_OF, {"b": b.business_id})
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": a.business_id}
        )
        await extraction_purge.purge_expired(connection, a.business_id)
        after = await rows_as_the_owner(connection, b)
        b_expired_after = await connection.scalar(EXPIRED_OF, {"b": b.business_id})

    assert (b_expired, b_expired_after) == (1, 0)  # b's expired extraction was deleted too...
    assert after != before  # ...and the owner-connection comparison sees it


# ── M9 PR 2: the owner's trace purge, where RLS cannot help (D4 (a), zara Z6, leo 9) ─────────
# One expired row per purged table and business (as the owner: a past `created_at`), on a trace and
# a turn of their own; the planted live rows stay. The purge runs as the owner, which skips RLS and
# the expiry policies, so only each statement's own clause keeps the other business out.

EXPIRED_TRACE_ID: Final = "ca7a0000ca7a0002ca7a0000ca7a0002"
PLANT_EXPIRED_TRACES: Final = (
    text(
        "INSERT INTO trace_spans (business_id, trace_id, span_id, parent_span_id, name, seq,"
        " started_at, start_offset_ms, duration_ms, status, created_at)"
        " VALUES (:b, :t, :s, NULL, 'http.request', 0, now() - interval '15 days', 0, 1, 'ok',"
        " now() - interval '15 days')"
    ),
    text(
        "INSERT INTO llm_calls (business_id, record_version, alias, catalog_version, outcome,"
        " attempts, retries, repairs, attempt_timeouts, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, cost_usd,"
        " cost_complete, cache_hit, latency_ms, trace_id, operation, created_at)"
        " VALUES (:b, 1, 'small', 'canary', 'ok', 1, 0, 0, 0, 1, 1, 0, 0, 0, 0, true, false, 1,"
        " :t, :canary, now() - interval '91 days')"
    ),
    text(
        "INSERT INTO embedding_calls (business_id, operation, input_type, model_requested,"
        " outcome, inputs, token_estimate, reported_tokens, attempts, retries, latency_ms,"
        " trace_id, cost_usd, cost_complete, created_at)"
        " VALUES (:b, 'kb-reindex', 'document', 'fake-embedding-1024', 'ok', 1, 10, 0, 1, 0, 1,"
        " NULL, 0, true, now() - interval '91 days')"
    ),
    text(
        "INSERT INTO widget_turns (business_id, session_id, trace_id, kind, channel, ui_language,"
        " server_latency_ms, created_at) VALUES (:b, :session, :t, 'reply', 'web', 'en', 1,"
        " now() - interval '91 days')"
    ),
    text(
        "INSERT INTO turn_feedback (business_id, session_id, trace_id, rating, created_at)"
        " VALUES (:b, :session, :t, 'up', now() - interval '91 days')"
    ),
    text(
        "INSERT INTO trace_drops (business_id, reason, count, first_at, last_at, created_at)"
        " VALUES (:b, 'write_failed', 1, now() - interval '91 days', now() - interval '91 days',"
        " now() - interval '91 days')"
    ),
)
TRACE_PURGED: Final = (
    "trace_spans",
    "llm_calls",
    "embedding_calls",
    "trace_drops",
    "turn_feedback",
    "widget_turns",
)
EXPIRED_IN: Final = {
    table: text(
        f"SELECT count(*) FROM {table} WHERE business_id = :b AND expires_at < now()"  # noqa: S608
    )
    for table in TRACE_PURGED
}


async def plant_expired_traces(owner: AsyncEngine, me: Planted) -> None:
    params = {
        "b": me.business_id,
        "t": EXPIRED_TRACE_ID,
        "s": BAIT_SPAN_ID,
        "canary": me.canary,
        "session": BAIT_WIDGET_SESSION_ID,
    }
    async with business_transaction(owner, me.business_id) as connection:
        for statement in PLANT_EXPIRED_TRACES:
            await connection.execute(statement, params)


AUDIT_COUNT: Final = text("SELECT count(*) FROM tool_audit WHERE business_id = :b")


async def expired_counts(connection: AsyncConnection, me: Planted) -> dict[str, int]:
    return {
        table: int(await connection.scalar(query, {"b": me.business_id}) or 0)
        for table, query in EXPIRED_IN.items()
    }


async def test_the_trace_purge_deletes_only_the_businesss_own_expired_rows_where_rls_cannot_help(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    for business in planted:
        await plant_expired_traces(owner_engine, business)
    async with owner_engine.connect() as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
        b_before = await rows_as_the_owner(connection, b)
        a_before = await rows_as_the_owner(connection, a)
        a_audit_before = await connection.scalar(AUDIT_COUNT, {"b": a.business_id})
        assert await expired_counts(connection, b) == dict.fromkeys(TRACE_PURGED, 1)
    a_visible = await sql_on_every_business_table(fresh_engine, a)

    dry = await trace_cli.purge_with_owner(
        owner_url(), a.business_id, dry_run=True, environment="test"
    )
    async with owner_engine.connect() as connection:
        assert await rows_as_the_owner(connection, a) == a_before  # the dry run rolled back
    purged = await trace_cli.purge_with_owner(
        owner_url(), a.business_id, dry_run=False, environment="test"
    )

    async with owner_engine.connect() as connection:
        b_after = await rows_as_the_owner(connection, b)
        a_expired = await expired_counts(connection, a)
        a_audit = await connection.scalar(AUDIT_COUNT, {"b": a.business_id})
    expected = dict.fromkeys(TRACE_PURGED, 1) | {"extractions": 0, "handoffs": 0}
    assert dict(purged) == dict(dry) == expected  # the positive control: a's expired rows went
    assert a_expired == dict.fromkeys(TRACE_PURGED, 0)
    assert b_after == b_before  # every table, b's expired rows included
    # `tool_audit` is never touched (leo 9): however many audit rows the planters left (one per
    # planted confirm, more once other tests have run on the shared database), all of them stay.
    assert a_audit_before and a_audit == a_audit_before
    assert await sql_on_every_business_table(fresh_engine, a) == a_visible  # a's live rows stay


@pytest.mark.parametrize("table", TRACE_PURGED)
async def test_red_proof_a_trace_purge_statement_without_its_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    table: str,
) -> None:
    a, b = planted
    statements = dict(trace_purge.PURGE_STATEMENTS)
    statement = statements[table].text
    clause = next(
        c
        for c in ("f.business_id = :business_id AND ", "business_id = :business_id AND ")
        if c in statement
    )
    statements[table] = text(statement.replace(clause, ""))
    monkeypatch.setattr(trace_purge, "PURGE_STATEMENTS", tuple(statements.items()))
    for business in planted:
        await plant_expired_traces(owner_engine, business)
    async with rolled_back(owner_engine) as connection:
        if table == "widget_turns":
            # zara 1, leo 4 (review of PR 2): b's expired turn unrated, as most expired turns are,
            # so the statement without its clause deletes it (and the comparison below must see
            # that), instead of failing on its rating's foreign key and proving nothing.
            await connection.execute(
                text("DELETE FROM turn_feedback WHERE business_id = :b AND trace_id = :t"),
                {"b": b.business_id, "t": EXPIRED_TRACE_ID},
            )
        before = await rows_as_the_owner(connection, b)
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": a.business_id}
        )
        await trace_purge.purge_expired_rows(connection, a.business_id)
        after = await rows_as_the_owner(connection, b)

    assert after != before  # b's expired row went too, and the owner-connection check sees it


# ── M10 PR 11: the scheduled purge, under the narrow purge role (D13 (a), migration 0017) ───
# The scheduled purge connects as `vectapilot_purge`, which RLS binds: the business policy and its
# own restrictive policy show it only the current business's expired rows. Here it runs through
# `retention.purge.purge_businesses` (the command's own loop) on the owner's engine with the role
# entered by `SET LOCAL ROLE` (no login: local and CI never provision its password), committed as
# the scheduled purge commits. Both businesses carry expired rows in every listed table; b is held
# by an M11 window, so the run must purge a and leave b, every table, exactly as it was.
# M10 E3b (migration 0018): both also carry an expired hand-off holding their canary as text, next
# to the planted live one (`sessions.BAIT_HANDOFF_ID`, live, its texts the canary): the run blanks
# a's expired one (its row stays, every other column kept), never a live one, never b's. Counts
# are taken before and compared, never fixed: the canary plants live rows too. M10 N5 (migration
# 0019): the expired hand-off also holds a network key, which the run NULLs with the text.


@asynccontextmanager
async def as_the_purge_role(owner: AsyncEngine, business_id: str) -> AsyncIterator[AsyncConnection]:
    """`business_transaction` for `business_id`, then the purge role for the rest of it."""
    async with business_transaction(owner, business_id) as connection:
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        yield connection


def purge_role_transactions(owner: AsyncEngine) -> retention_purge.Transactions:
    return lambda business_id: as_the_purge_role(owner, business_id)


SCHEDULED: Final = (*TRACE_PURGED, "extractions")
LIVE_IN: Final = {
    table: text(
        f"SELECT count(*) FROM {table} WHERE business_id = :b AND expires_at >= now()"  # noqa: S608
    )
    for table in SCHEDULED
}
EXPIRED_FIELDS: Final = text(
    "SELECT count(*) FROM extraction_fields f JOIN extractions e"
    " ON e.business_id = f.business_id AND e.id = f.extraction_id"
    " WHERE f.business_id = :b AND e.expires_at < now()"
)
CANARY_FIELDS: Final = text(
    "SELECT count(*) FROM extraction_fields WHERE business_id = :b AND field = 'canary'"
)


async def scheduled_counts(connection: AsyncConnection, me: Planted) -> dict[str, int]:
    """Per listed table, `me`'s expired and live rows (as the owner, every row)."""
    counts: dict[str, int] = {}
    for table in SCHEDULED:
        params = {"b": me.business_id}
        expired = EXPIRED_OF if table == "extractions" else EXPIRED_IN[table]
        counts[f"{table} expired"] = int(await connection.scalar(expired, params) or 0)
        counts[f"{table} live"] = int(await connection.scalar(LIVE_IN[table], params) or 0)
    return counts


EXPIRED_HANDOFF_TRACE_ID: Final = "ca7a0000ca7a0003ca7a0000ca7a0003"
PLANT_EXPIRED_HANDOFF: Final = text(
    "WITH s AS (INSERT INTO sessions (business_id, kind, token_sha256, channel, ui_language,"
    " created_at, expires_at) VALUES (:b, 'customer', :sha256, 'web', 'en',"
    " now() - interval '31 days', now() - interval '31 days' + interval '1 hour') RETURNING id)"
    " INSERT INTO handoffs (business_id, session_id, trace_id, origin, reason, priority, channel,"
    " ui_language, guidance_shown, message_masked, reply, replied_at, status, resolved_by,"
    " resolved_at, staff_label, retention_days, created_at, client_group)"
    " SELECT :b, s.id, :t, 'turn', 'safety', 'urgent', 'web', 'en',"
    " ARRAY[CAST(:canary AS text)], :canary, :canary, now() - interval '31 days', 'resolved',"
    " :staff, now() - interval '30 days', 'needed', 30, now() - interval '31 days', :key FROM s"
)
"""An expired hand-off (30 days' retention, created 31 days ago) on its own expired session, its
texts the business's canary (E3b), resolved with a label by the planted staff member (zara S2: a
policy that skipped resolved rows would leave its text), with a network key (N5)."""
HOLDS_TEXT: Final = (
    "(message_masked IS NOT NULL OR guidance_shown IS NOT NULL OR reply IS NOT NULL)"
)
HANDOFF_COUNTS: Final = {
    name: text(f"SELECT count(*) FROM handoffs WHERE business_id = :b AND {where}")  # noqa: S608
    for name, where in {
        "expired with text": f"expires_at < now() AND {HOLDS_TEXT}",
        "expired with key": "expires_at < now() AND client_group IS NOT NULL",  # N5
        "expired holding": f"expires_at < now() AND ({HOLDS_TEXT} OR client_group IS NOT NULL)",
        "expired": "expires_at < now()",
        "live with text": f"expires_at >= now() AND {HOLDS_TEXT}",
        "expired resolved labelled": (
            "expires_at < now() AND status = 'resolved' AND staff_label IS NOT NULL"
            " AND resolved_by IS NOT NULL"
        ),
        "expired blank": (
            "expires_at < now() AND message_masked IS NULL AND guidance_shown IS NULL"
            " AND reply IS NULL AND replied_at IS NULL"
        ),
    }.items()
}
BARE_BLANK: Final = text(
    "UPDATE handoffs SET message_masked = NULL, guidance_shown = NULL, reply = NULL,"
    " replied_at = NULL"
)
"""The hand-off blank without any clause: only the role's grants and policies decide (E3b)."""


async def handoff_counts(connection: AsyncConnection, me: Planted) -> dict[str, int]:
    """`me`'s hand-offs by expiry and text (as the owner, every row)."""
    return {
        name: int(await connection.scalar(query, {"b": me.business_id}) or 0)
        for name, query in HANDOFF_COUNTS.items()
    }


async def plant_expired_handoff(owner: AsyncEngine, me: Planted) -> None:
    params = {
        "b": me.business_id,
        "sha256": token_sha256(f"vectapilot-canary-expired-handoff-{me.business_id}"),
        "t": EXPIRED_HANDOFF_TRACE_ID,
        "canary": me.canary,
        "staff": BAIT_STAFF_ID,
        "key": secrets.token_hex(8),  # N5: 16 hex characters, as `ClientHasher.network_key` gives
    }
    async with business_transaction(owner, me.business_id) as connection:
        await connection.execute(PLANT_EXPIRED_HANDOFF, params)


async def plant_expired_everywhere(owner: AsyncEngine, planted: tuple[Planted, Planted]) -> None:
    for business in planted:
        await plant_expired(owner, business)  # an expired extraction with its canary field
        await plant_expired_traces(owner, business)
        await plant_expired_handoff(owner, business)  # E3b: an expired hand-off holding text


async def test_the_scheduled_purge_deletes_only_the_businesss_expired_rows_under_its_role(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    await plant_expired_everywhere(owner_engine, planted)
    async with owner_engine.connect() as connection:
        b_before = await rows_as_the_owner(connection, b)
        a_before = await rows_as_the_owner(connection, a)
        a_counts = await scheduled_counts(connection, a)
        a_audit_before = await connection.scalar(AUDIT_COUNT, {"b": a.business_id})
        # The planted (live) extractions hold canary fields too: the expired one's field must go,
        # every live one must stay.
        expired_fields_before = await connection.scalar(EXPIRED_FIELDS, {"b": a.business_id})
        canary_fields_before = await connection.scalar(CANARY_FIELDS, {"b": a.business_id})
        a_handoffs = await handoff_counts(connection, a)
    assert expired_fields_before == 1 and canary_fields_before > expired_fields_before
    assert all(a_counts[f"{table} expired"] >= 1 for table in SCHEDULED), a_counts
    # E3b's positive controls: an expired hand-off with text to blank (resolved and labelled), a
    # live one to keep. Its label, status and resolver survive: "expired resolved labelled" is
    # compared unchanged below.
    assert a_handoffs["expired with text"] >= 1 and a_handoffs["live with text"] >= 1, a_handoffs
    assert a_handoffs["expired resolved labelled"] >= 1, a_handoffs
    assert a_handoffs["expired with key"] >= 1, a_handoffs  # N5's positive control
    a_visible = await sql_on_every_business_table(fresh_engine, a)
    targets = (
        retention_purge.PurgeTarget(a.business_id),
        retention_purge.PurgeTarget(b.business_id, held=True),  # an M11 window is open for b
    )
    transactions = purge_role_transactions(owner_engine)

    dry = await retention_purge.purge_businesses(
        transactions, targets, dry_run=True, timeouts=False
    )
    async with owner_engine.connect() as connection:
        assert await rows_as_the_owner(connection, a) == a_before  # the dry run rolled back
    done = await retention_purge.purge_businesses(
        transactions, targets, dry_run=False, timeouts=False
    )

    async with owner_engine.connect() as connection:
        b_after = await rows_as_the_owner(connection, b)
        a_after = await scheduled_counts(connection, a)
        a_audit = await connection.scalar(AUDIT_COUNT, {"b": a.business_id})
        expired_fields = await connection.scalar(EXPIRED_FIELDS, {"b": a.business_id})
        canary_fields = await connection.scalar(CANARY_FIELDS, {"b": a.business_id})
        a_handoffs_after = await handoff_counts(connection, a)
    outcomes = [(r.business_id, r.outcome) for r in done]
    assert outcomes == [
        (a.business_id, retention_purge.Outcome.PURGED),
        (b.business_id, retention_purge.Outcome.HELD),
    ]
    assert dry[0].outcome is retention_purge.Outcome.DRY_RUN
    expected = {table: a_counts[f"{table} expired"] for table in SCHEDULED} | {
        # E3b: blanked, not deleted; N5: text or key held.
        retention_purge.HANDOFFS: a_handoffs["expired holding"]
    }
    assert dict(done[0].counts or {}) == dict(dry[0].counts or {}) == expected  # the control
    # E3b: a's expired hand-offs lost their text and kept their rows; no live one was touched.
    # N5: and their network keys with it.
    assert a_handoffs_after == a_handoffs | {
        "expired with text": 0,
        "expired with key": 0,
        "expired holding": 0,
        "expired blank": a_handoffs["expired blank"] + a_handoffs["expired with text"],
    }
    for table in SCHEDULED:
        assert a_after[f"{table} expired"] == 0, table  # every expired row of a went...
        assert a_after[f"{table} live"] == a_counts[f"{table} live"], table  # ...no live one
    # the cascade: the expired one's field went, and only it
    assert (expired_fields, canary_fields) == (0, canary_fields_before - expired_fields_before)
    assert b_after == b_before  # held, and another business: every table, as it was
    assert a_audit_before and a_audit == a_audit_before  # `tool_audit` never touched (leo 9)
    assert await sql_on_every_business_table(fresh_engine, a) == a_visible  # a's live rows stay


async def test_under_the_purge_role_a_statement_without_clauses_still_deletes_only_expired_rows(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # The role's own fences, without the statements' clauses: a bare `DELETE FROM <table>` for
    # each listed table, as the purge role set to a, reaches a's expired rows and nothing else;
    # and (E3b) a bare hand-off blank reaches a's expired hand-offs holding text and nothing else.
    a, b = planted
    await plant_expired_everywhere(owner_engine, planted)
    async with rolled_back(owner_engine) as connection:
        b_before = await rows_as_the_owner(connection, b)
        a_counts = await scheduled_counts(connection, a)
        a_handoffs = await handoff_counts(connection, a)  # as the owner, before the role
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": a.business_id}
        )
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        deleted = {}
        for table in retention_purge.PURGE_ROLE_TABLES:
            result = await connection.execute(text(f"DELETE FROM {table}"))  # noqa: S608
            deleted[table] = result.rowcount
        blanked = (await connection.execute(BARE_BLANK)).rowcount  # E3b: no clause either
        await connection.exec_driver_sql("RESET ROLE")
        b_after = await rows_as_the_owner(connection, b)
        a_after = await scheduled_counts(connection, a)
        a_handoffs_after = await handoff_counts(connection, a)

    assert deleted == {table: a_counts[f"{table} expired"] for table in SCHEDULED}
    assert a_handoffs["expired with text"] >= 1 and a_handoffs["live with text"] >= 1, a_handoffs
    assert blanked == a_handoffs["expired with text"]  # not the live ones, not b's
    assert a_handoffs_after["expired with text"] == 0
    assert a_handoffs_after["live with text"] == a_handoffs["live with text"]
    for table in SCHEDULED:
        assert a_counts[f"{table} live"] >= 1, table  # zara N6: a live row was there to keep
        assert (a_after[f"{table} expired"], a_after[f"{table} live"]) == (
            0,
            a_counts[f"{table} live"],
        ), table
    assert b_after == b_before


async def test_with_no_business_set_the_purge_role_deletes_nothing_anywhere(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # zara S4 (a): `app.business_id` unset, a bare DELETE on each listed table as the purge role
    # deletes 0 rows (the business policy compares with NULL), and every business's rows, expired
    # ones included, stay exactly as they were. E3b: so does a bare hand-off blank (0 rows).
    a, b = planted
    await plant_expired_everywhere(owner_engine, planted)
    async with rolled_back(owner_engine) as connection:
        before = {me.business_id: await rows_as_the_owner(connection, me) for me in planted}
        expired = {me.business_id: await scheduled_counts(connection, me) for me in planted}
        setting = await connection.scalar(text("SELECT current_setting('app.business_id', true)"))
        handoffs = {me.business_id: await handoff_counts(connection, me) for me in planted}
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        deleted = {}
        for table in retention_purge.PURGE_ROLE_TABLES:
            result = await connection.execute(text(f"DELETE FROM {table}"))  # noqa: S608
            deleted[table] = result.rowcount
        blanked = (await connection.execute(BARE_BLANK)).rowcount  # E3b: the UPDATE too
        await connection.exec_driver_sql("RESET ROLE")
        after = {me.business_id: await rows_as_the_owner(connection, me) for me in planted}

    assert setting in (None, "")  # positive control: really unset
    for me in (a, b):  # positive control: expired rows (and hand-off text) were there to lose
        assert all(expired[me.business_id][f"{t} expired"] >= 1 for t in SCHEDULED), me
        assert handoffs[me.business_id]["expired with text"] >= 1, me
    assert deleted == dict.fromkeys(retention_purge.PURGE_ROLE_TABLES, 0)
    assert blanked == 0
    assert after == before


async def test_red_proof_a_purge_role_that_skips_rls_is_refused_and_would_be_caught(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # Break the role (BYPASSRLS, inside a rolled-back transaction: role changes are
    # transactional): the purge's own role check refuses it before any DELETE, and the bare
    # statement it would otherwise allow reaches b's expired rows, which the comparison sees.
    # Since migration 0020 a second layer refuses that statement too (its AFTER DELETE check
    # sees a row of another business): proven first, then switched off for this one table,
    # still inside the rolled-back transaction, so the comparison's own red proof stays.
    a, b = planted
    await plant_expired_everywhere(owner_engine, planted)
    async with rolled_back(owner_engine) as connection:
        assert await owner_is_superuser(connection), "needs an owner that may alter roles"
        before = await rows_as_the_owner(connection, b)
        await connection.exec_driver_sql(f"ALTER ROLE {PURGE_ROLE} BYPASSRLS")
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, true)"), {"b": a.business_id}
        )
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        with pytest.raises(retention_purge.PurgeRoleRefused):
            await retention_purge.purge_business(connection, a.business_id, timeouts=False)
        savepoint = await connection.begin_nested()
        with pytest.raises(DBAPIError, match="migration 0020"):
            await connection.execute(text("DELETE FROM extractions WHERE expires_at < now()"))
        await savepoint.rollback()
        await connection.exec_driver_sql("RESET ROLE")
        await connection.exec_driver_sql(
            "ALTER TABLE extractions DISABLE TRIGGER m11_hold_checks_deleted"
        )
        await connection.exec_driver_sql(f"SET LOCAL ROLE {PURGE_ROLE}")
        await connection.execute(text("DELETE FROM extractions WHERE expires_at < now()"))
        await connection.exec_driver_sql("RESET ROLE")
        after = await rows_as_the_owner(connection, b)

    assert after != before  # b's expired extraction (and its field) went too, and it shows


# ── Writes through the API: never another business's rows, never without a business ────────


@pytest.fixture
def api() -> Iterator[TestClient]:
    """The real app, as the app role (Settings from the environment, as in CI)."""
    with TestClient(create_app(Settings())) as client:
        yield client


@pytest.mark.parametrize("path", write_path_params())
@pytest.mark.parametrize("me", [0, 1], ids=["as a", "as b"])
async def test_no_write_path_changes_another_businesss_rows(
    fresh_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    api: TestClient,
    me: int,
    path: str,
) -> None:
    mine, other = planted[me], planted[1 - me]
    other_before = await sql_on_every_business_table(fresh_engine, other)
    mine_before = await sql_on_every_business_table(fresh_engine, mine)

    response = WRITE_PATHS[path](api, mine.business_id)

    assert response.is_success, response.text
    assert await sql_on_every_business_table(fresh_engine, other) == other_before
    # The positive control: the path really wrote, for its own business.
    assert await sql_on_every_business_table(fresh_engine, mine) != mine_before


@pytest.mark.parametrize("path", sorted(WRITE_PATHS))
async def test_a_write_path_without_a_business_is_refused(
    fresh_engine: AsyncEngine, planted: tuple[Planted, Planted], api: TestClient, path: str
) -> None:
    before = [await sql_on_every_business_table(fresh_engine, b) for b in planted]

    response = WRITE_PATHS[path](api, None)

    assert response.status_code == 400, response.text
    assert [await sql_on_every_business_table(fresh_engine, b) for b in planted] == before


async def test_red_proof_a_write_into_another_business_is_caught(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    before = await sql_on_every_business_table(fresh_engine, b)
    # Acting as a through a role that skips RLS (the owner, a superuser here), with a filter that
    # reaches b too: the write the protections exist to stop.
    async with business_transaction(owner_engine, a.business_id) as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
        await connection.execute(
            text("UPDATE chunks SET embedding_model = 'red-proof' WHERE business_id IN (:a, :b)"),
            {"a": a.business_id, "b": b.business_id},
        )

    assert await sql_on_every_business_table(fresh_engine, b) != before


# ── M5 PR 3: confirming another business's action ──────────────────────────────────────────
# Both businesses hold a pending action for the same bait customer, slot id and token
# (`BAIT_CONFIRM_TOKEN`); only the action ids differ. So confirming a's id as b fails only through
# b's business: RLS on the app role, and on the owner's connection only the confirm statements'
# own `business_id = :business_id`.


async def test_confirming_another_businesss_action_is_the_404_with_nothing_changed(
    fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    before = [await sql_on_every_business_table(fresh_engine, x) for x in planted]

    with served_with_tools(a.business_id, b.business_id) as client:
        as_b = confirm_through_the_api(client, bait_action_id(a.business_id), b.business_id)
        after = [await sql_on_every_business_table(fresh_engine, x) for x in planted]
        as_a = confirm_through_the_api(client, bait_action_id(a.business_id), a.business_id)

    assert (as_b.status_code, as_b.json()) == (
        404,
        {"detail": ACTION_NOT_FOUND, "error": "action_not_found"},
    )
    assert after == before  # an unknown id for b is logged, never audited: b is unchanged too
    assert as_a.status_code == 200, as_a.text  # the positive control: a's own token and id work
    assert await sql_on_every_business_table(fresh_engine, a) != before[0]
    assert await sql_on_every_business_table(fresh_engine, b) == before[1]


def confirm_request() -> ConfirmRequest:
    return ConfirmRequest.model_validate(
        {"customer_ref": BAIT_CUSTOMER, "confirm_token": BAIT_CONFIRM_TOKEN}
    )


def owner_confirms(owner: AsyncEngine, me: Planted) -> ConfirmService:
    """The confirm service on the owner's connection (a superuser: no RLS at all)."""
    return ConfirmService(EngineTransactions(owner), {me.business_id: bait_tools(me.business_id)})


async def test_a_confirm_never_reaches_another_businesss_action_where_rls_cannot_help(
    owner_engine: AsyncEngine, fresh_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    a_before = await sql_on_every_business_table(fresh_engine, a)

    with pytest.raises(ActionNotFound):
        await owner_confirms(owner_engine, b).confirm(
            b.business_id, bait_action_id(a.business_id), confirm_request(), trace_id="1" * 32
        )
    assert await sql_on_every_business_table(fresh_engine, a) == a_before

    # The positive control, on the same connection: a's own confirm finds and executes it.
    done = await owner_confirms(owner_engine, a).confirm(
        a.business_id, bait_action_id(a.business_id), confirm_request(), trace_id="2" * 32
    )
    assert done.status is ActionStatus.EXECUTED


LOCK_CLAUSE: Final = "WHERE business_id = :business_id AND "


async def test_red_proof_a_confirm_lock_without_its_business_clause_is_caught_as_the_owner(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = planted
    assert LOCK_CLAUSE in confirm_module.LOCK_ACTION.text
    monkeypatch.setattr(
        confirm_module,
        "LOCK_ACTION",
        text(confirm_module.LOCK_ACTION.text.replace(LOCK_CLAUSE, "WHERE ")),
    )

    # As b, the lock now reaches a's action: no longer the refusal the check above expects.
    with pytest.raises(Exception) as caught:
        await owner_confirms(owner_engine, b).confirm(
            b.business_id, bait_action_id(a.business_id), confirm_request(), trace_id="3" * 32
        )
    assert not isinstance(caught.value, ActionNotFound)


# ── The pool-return reset (M3 PR 1, ADR 0009 amendment): a session-level business ───────────
# `business_transaction` never sets one; these tests do it on purpose (the bug), return the
# connection to the pool and check it out again.


@dataclass(frozen=True)
class NextCheckout:
    same_backend: bool
    """The same Postgres backend as before the return (False: the pool opened a new one)."""
    seen: dict[str, set[str]]
    """Per business table, the business ids the next checkout can see."""


async def after_a_session_level_business(engine: AsyncEngine, business: Planted) -> NextCheckout:
    """Set `business` for the whole session (`false`), commit, return the connection; then what
    the next checkout sees."""
    async with engine.begin() as connection:
        pid = await connection.scalar(BACKEND_PID)
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, false)"), {"b": business.business_id}
        )

    async with engine.connect() as connection:
        same = await connection.scalar(BACKEND_PID) == pid
        return NextCheckout(same, await visible_businesses(connection))


def nothing_visible(seen: dict[str, set[str]]) -> bool:
    return bool(seen) and all(ids == set() for ids in seen.values())


async def test_a_session_level_business_does_not_survive_the_pool(
    api_pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    after = await after_a_session_level_business(api_pooled_engine, planted[0])

    assert after.same_backend, "not the same connection: the test proves nothing"
    assert nothing_visible(after.seen), after.seen


async def test_red_proof_without_the_pool_reset_a_session_level_business_survives(
    pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, _ = planted
    after = await after_a_session_level_business(pooled_engine, a)  # the bare pool: no reset

    assert after.same_backend, "not the same connection: the test proves nothing"
    assert only(after.seen, a), after.seen  # the next checkout is still business a


async def test_a_failed_pool_reset_throws_the_connection_away(
    api_pooled_engine: AsyncEngine,
    planted: tuple[Planted, Planted],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Postgres refuses an unknown parameter, so the hook raises on the real connection.
    monkeypatch.setattr(db, "RESET_BUSINESS", "RESET vectapilot_no_such_setting")

    after = await after_a_session_level_business(api_pooled_engine, planted[0])

    # SQLAlchemy logged it and invalidated the connection: the next checkout is a new backend.
    assert "Exception during reset or similar" in caplog.text
    assert not after.same_backend
    assert nothing_visible(after.seen), after.seen


def leave_a_transaction_open(business_id: str) -> Callable[[Connection], int]:
    """Through the DBAPI connection (SQLAlchemy's `Connection` never sees a transaction): set the
    business for the session and commit it, then start a new transaction and return the
    connection with it still open. The pool's own rollback then comes after the reset hook."""

    def run(connection: Connection) -> int:
        dbapi = connection.connection.dbapi_connection
        assert dbapi is not None
        cursor = dbapi.cursor()
        cursor.execute(
            "SELECT pg_backend_pid(), set_config('app.business_id', $1, false)", (business_id,)
        )
        row = cursor.fetchone()
        assert row is not None
        dbapi.commit()
        cursor.execute("SELECT 1")  # a new transaction, left open
        return int(row[0])

    return run


async def after_a_transaction_left_open(engine: AsyncEngine, business: Planted) -> NextCheckout:
    async with engine.connect() as connection:
        pid = await connection.run_sync(leave_a_transaction_open(business.business_id))

    async with engine.connect() as connection:
        same = await connection.scalar(BACKEND_PID) == pid
        return NextCheckout(same, await visible_businesses(connection))


async def test_the_pool_reset_is_not_undone_by_the_pools_own_rollback(
    api_pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    after = await after_a_transaction_left_open(api_pooled_engine, planted[0])

    assert after.same_backend, "not the same connection: the test proves nothing"
    assert nothing_visible(after.seen), after.seen


async def test_red_proof_a_reset_inside_the_open_transaction_is_rolled_back(
    pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # The hook without its rollback: the RESET runs inside the open transaction, the pool rolls
    # that back after the hook, and Postgres undoes the RESET with it.
    def reset_only(
        dbapi_connection: DBAPIConnection,
        connection_record: ConnectionPoolEntry,
        reset_state: PoolResetState,
    ) -> None:
        assert isinstance(dbapi_connection, AdaptedConnection)
        dbapi_connection.run_async(lambda connection: connection.execute(db.RESET_BUSINESS))

    event.listen(pooled_engine.sync_engine, "reset", reset_only)
    a, _ = planted
    after = await after_a_transaction_left_open(pooled_engine, a)

    assert after.same_backend, "not the same connection: the test proves nothing"
    assert only(after.seen, a), after.seen


async def after_a_close_without_commit(engine: AsyncEngine, business: Planted) -> NextCheckout:
    """Set `business` for the session and commit, then leave a new transaction open on the
    `Connection` and close it. `Connection.close()` rolls that back itself and tells the pool
    (`transaction_was_reset=True`), so the pool skips its own rollback. The commit is needed:
    Postgres undoes a session-level `set_config` with the transaction it ran in, and the test
    would then pass without any hook."""
    async with engine.connect() as connection:
        pid = await connection.scalar(BACKEND_PID)
        await connection.execute(
            text("SELECT set_config('app.business_id', :b, false)"), {"b": business.business_id}
        )
        await connection.commit()
        await connection.execute(text("SELECT 1"))  # autobegin: a new transaction, never committed
        assert connection.in_transaction()

    async with engine.connect() as connection:
        same = await connection.scalar(BACKEND_PID) == pid
        return NextCheckout(same, await visible_businesses(connection))


def record_reset_states(engine: AsyncEngine) -> list[bool]:
    """`transaction_was_reset` of every pool return, in order (a listener after the hook)."""
    states: list[bool] = []

    def record(
        dbapi_connection: DBAPIConnection,
        connection_record: ConnectionPoolEntry,
        reset_state: PoolResetState,
    ) -> None:
        states.append(reset_state.transaction_was_reset)

    event.listen(engine.sync_engine, "reset", record)
    return states


async def test_the_pool_reset_runs_when_the_connection_rolled_back_itself(
    api_pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    states = record_reset_states(api_pooled_engine)

    after = await after_a_close_without_commit(api_pooled_engine, planted[0])

    assert states[0] is True, "not the path where the Connection rolled back: proves nothing"
    assert after.same_backend, "not the same connection: the test proves nothing"
    assert nothing_visible(after.seen), after.seen


async def test_red_proof_a_close_without_commit_keeps_a_committed_session_business(
    pooled_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    # The bare pool: the Connection's own rollback does not undo the committed session setting.
    a, _ = planted
    after = await after_a_close_without_commit(pooled_engine, a)

    assert after.same_backend, "not the same connection: the test proves nothing"
    assert only(after.seen, a), after.seen


# ── Proved on purpose: break one protection, the same check turns red ────────────────────────


async def test_red_proof_a_role_that_skips_rls_leaks_the_canary(
    owner_engine: AsyncEngine, planted: tuple[Planted, Planted]
) -> None:
    a, b = planted
    async with owner_engine.connect() as connection:
        assert await owner_is_superuser(connection), "needs an owner that skips RLS"
        owner = str(await connection.scalar(text("SELECT current_user")))
        # Connecting as the owner: the role check is red...
        assert "is a superuser" in checks.app_role_problems(
            await load_role_facts(connection, owner)
        )

    # ...and so is the canary check, reading through it.

    leaks = checks.canary_leaks(await sql_on_every_business_table(owner_engine, a), a, b)
    assert any(b.canary in problem for problem in leaks), leaks


async def test_red_proof_dropping_force(owner_engine: AsyncEngine) -> None:
    async with rolled_back(owner_engine) as connection:
        await connection.exec_driver_sql("ALTER TABLE chunks NO FORCE ROW LEVEL SECURITY")
        problems = checks.relation_problems(await load_relations(connection))

    assert problems == ["chunks: row-level security is not forced (its owner skips it)"]


async def test_red_proof_a_unique_key_without_business_id(owner_engine: AsyncEngine) -> None:
    async with rolled_back(owner_engine) as connection:
        await connection.exec_driver_sql(
            "CREATE UNIQUE INDEX canary_probe_key ON chunks (document_id, chunk_index)"
        )
        problems = checks.key_problems(await load_key_indexes(connection))

    assert len(problems) == 1 and "canary_probe_key" in problems[0], problems


BUSINESS_ID_NOT_NULL: Final = text(
    "SELECT attnotnull FROM pg_catalog.pg_attribute"
    " WHERE attrelid = 'documents'::regclass AND attname = 'business_id'"
)


async def test_red_proof_a_partial_unique_key_without_business_id(
    owner_engine: AsyncEngine,
) -> None:
    # Migration 0004's index with business_id forgotten: a predicate does not make it safe, not
    # even one that names business_id. `business_id IS NULL` matches no row (the column is NOT
    # NULL, 0002), so the index builds on any database: a local one where two eval businesses
    # each hold an approved `faq` made the plain `status = 'approved'` probe fail to build.
    async with rolled_back(owner_engine) as connection:
        # The premise first: if it ever breaks, this says so, not a duplicate key.
        assert await connection.scalar(BUSINESS_ID_NOT_NULL), "documents.business_id is nullable"
        await connection.exec_driver_sql(
            "CREATE UNIQUE INDEX canary_probe_partial_key ON documents (source_id)"
            " WHERE status = 'approved' AND business_id IS NULL"
        )
        problems = checks.key_problems(await load_key_indexes(connection))

    assert len(problems) == 1 and "canary_probe_partial_key" in problems[0], problems
    assert "WHERE ((status = 'approved'::text) AND (business_id IS NULL))" in problems[0], problems


async def test_red_proof_an_open_extra_policy(owner_engine: AsyncEngine) -> None:
    async with rolled_back(owner_engine) as connection:
        await connection.exec_driver_sql("CREATE POLICY canary_probe_open ON chunks USING (true)")
        problems = checks.policy_problems(
            await all_business_tables(connection), await load_policies(connection)
        )

    assert len(problems) == 1 and "canary_probe_open" in problems[0], problems


async def test_red_proof_an_app_role_that_owns_a_table(owner_engine: AsyncEngine) -> None:
    async with rolled_back(owner_engine) as connection:
        await connection.exec_driver_sql(f"ALTER TABLE chunks OWNER TO {APP_ROLE}")
        problems = checks.app_role_problems(await load_role_facts(connection, APP_ROLE))

    assert len(problems) == 1 and problems[0].startswith("owns "), problems
