"""EXTENSION POINT: every way a business can read data, for the canary suite (ADR 0009).

A read path acts as one business and returns what it produced, as text per label. The canary test
(`test_no_read_path_shows_another_businesss_canary`) runs every entry of `READ_PATHS` as each
business and fails if the other business's id or canary appears, or if its own never does.

The paths: plain SQL on every business table, M2 H1's top-k vector search (`m2/retrieval`), M3
H1's full-text search (`text_search`, M3 PR 3), M3 PR 4's hybrid search (both legs and M3 H2's
`rrf_fuse` in one snapshot, `search.fused_search`), and PR 6's two routes that show chunk text
(`GET /v1/kb/search`, `POST /v1/answer`, through the real app with that business's
`X-Business-Id`, with `guard_answer = "off"` pinned), each in vector mode and in hybrid mode (M3
PR 4), the same two routes with `guard_answer = "on"` in both modes (M7 PR 8's guarded pipeline,
a PR 10 precondition: "M7's guarded routes" below), and M5 PR 2's tools (`check_slots`,
`order_status` and the `book` and `reschedule` proposal checks, through the executor, over the
sandbox bait), M7 PR 7's KB scan (`guards scan`), M8 PR 1's session lookups, login-link use
and revocation (`auth.store`, over `sessions.py`'s shared bait), and M8 PR 2's hand-off status
read (`handoffs.store`, the same shared bait) and `GET /v1/widget/handoffs/{id}` through the real
app with the business's own widget session, and M8 PR 3a's staff queue (`staff.handoffs`,
`staff.actions`: the queue, the detail, the actions view, the claim and the resolve) and its two
GET routes through the real app with the business's own staff session, and M8 PR 3b's extraction
review (`staff.extractions`: the review list, the detail and a decision with its state read) and
its two GET routes, and M9 PR 4's ops report reader (`opsreport.reader`, all seven statements in
one snapshot, over the trace bait), and M9 PR 6's `GET /v1/staff/metrics` through the real app with
the business's own admin session (the same reader without cost, then `build_report`). Add yours
here, with no other change.

**The business clause itself (M3 PR 3, ADR 0009 amendment).** Every path above runs as the app
role, under RLS, so it would pass with a search whose SQL forgot `c.business_id = :business_id`:
RLS hides the other business's rows anyway. The read paths in `OWNER_CONNECTION_PATHS` therefore
also run on the owner's connection (a superuser locally and in CI), where RLS never applies and
only the statement's own clause keeps the other business out
(`test_no_search_leg_shows_another_businesss_canary_where_rls_cannot_help`), with `MAX_K` hits and
with one, so a clause applied after the `LIMIT` shows too. The API routes cannot run there: the app
refuses a role that skips RLS (`db.verify_role`).

**The bait.** A search path is only a test if the other business's data could be returned. So
`test_leakage.plant` gives both businesses the same `BAIT` chunk (same text, the configured
embedding model, the fake embedder's vector of `BAIT`), titled with that business's own canary,
and PR 6's API paths ask `BAIT`. The other business's bait is then a same-model candidate that
scores 1.0, above any answer threshold: a route that leaked across businesses would return it,
and its title, the other canary, would show in the hits, the prompt and the sources. Since M3 PR 2
(migration 0005) each bait chunk also carries a `ts_config` (its document's language through the
platform map) and `BAIT` holds `BAIT_WORD`, a word no other chunk has, so a full-text leg (M3
H1's `text_search`, the `text_search` path below) has the other business's bait to leak as well
(zara's S2). `BAIT` also holds the word "canary", which each business's canary chunk (its text is
its canary, `canary-<hex>`) shares, so a working full-text search finds that chunk too.

**M7's guarded routes** (`guard_answer = "on"`, M7 PR 8; decided 2026-11-23 as PR 10's
precondition). The real app builds the guarded pipeline itself, as production does: the red-flag
screen, the limits and the budget on the real Redis (each test's planted business has fresh
windows; the limits and the budget are pinned to the test suite's, `GUARDED_LIMITS`), masking, a
separate `AnswerService` over the chunk-screening search and its own `BudgetedGateway`, and H3's
output check, with the real term files (`data/safety/`), where a planted business is unresolved
and gets every term (G4). Two stand-ins, so the paths do not wait on a
pending [HAND-WRITE]: a no-hit matcher (`LookupMatcher`, not H1) and a no-finding output check
(`FixedCheck`, not H3). Both are pure and only ever tighten (a hit drops a chunk or hands off, a
finding withholds an answer), so neither can move a read; with their stubs every request would be
a `guard_error` hand-off or a 503 and nothing of either business would show. H1 itself still runs
in the startup self-test (G14), as for the guarded extraction write path. The masked `BAIT` is
`BAIT` (no PII), so the embedder still asks the bait's own vector. Besides the leak check, each
path asserts it went through the guards (non-vacuity): exactly one `guard` record, for `me`, its
route and the response's trace id, that let the question through after the clean, red-flag,
language, limits, injection and mask steps; the answer path also that it made exactly one model
call, reserved on the guarded route's own budget (M3's gateway reserves nothing), and that H3's
seam saw the shown answer with every cited chunk's clean text (only this request's chunk screen
supplies one). Every metadata record the request logged (`guard`, `embedding_call`, `llm_call`,
`rag_answer`) is an output too, so a record written for the other business would show its id.

**A path that runs [HAND-WRITE] stubs** names them in `NEEDS_HAND_WRITE` (a set: PR 4's hybrid
paths run three), and a stub that still raises NotImplementedError is listed in
`PENDING_HAND_WRITE`. While any of a path's stubs is, the canary test marks the path
`xfail(strict=True, raises=NotImplementedError)` (`read_path_params`, via `pending_hand_writes`).
`scripts/canary_gate.py` allows that xfail, and only that one, as a recorded gap: the PR stays
green, and the path is wired so that it runs the moment the stub is replaced. Then the path's
canary tests show XPASS(strict), a failure on purpose, or FAILED if it leaks: either way CI is red
until the stub's name is removed from `PENDING_HAND_WRITE`, and from then on the path is checked
like any other. **One switch per stub:** the stub's own tests and every other test that runs it
use the same `pending_hand_write`, so removing its name turns on every check at once.

No other `xfail` belongs anywhere in tests/canary/: the gate refuses any other reason, and
`tests/test_canary_checks.py` refuses an `xfail` written outside `pending_hand_writes`.
"""

import functools
import hashlib
import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from scripts.canary_gate import pending_reason
from tests.answer.providers import CitingProvider
from tests.canary.catalog import business_tables
from tests.canary.checks import Planted
from tests.canary.sessions import (
    BAIT_HANDOFF_ID,
    BAIT_SESSION_ID,
    BAIT_STAFF_ID,
    BAIT_WIDGET_SESSION_ID,
    SHARED_CUSTOMER_SHA256,
    SHARED_LINK_SHA256,
    SHARED_STAFF_SHA256,
    Purpose,
    bait_token,
)
from tests.conftest import TEST_SETTINGS_FIELDS
from tests.guards.agent_helpers import FixedCheck, LookupMatcher
from tests.guards.helpers import SAFETY_DIR
from tests.tools.helpers import CORPUS_DIR
from tests.tools.sandbox_db import fresh_engine, owner_url
from vectapilot_api import main as api_main
from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.store import (
    SessionKind,
    customer_ref_for,
    find_customer_session,
    find_staff_session,
    insert_session,
    revoke_session,
    use_login_link,
)
from vectapilot_api.auth.tokens import ParsedToken, make_token, parse_token
from vectapilot_api.business import BUSINESS_HEADER
from vectapilot_api.config import Settings
from vectapilot_api.db import business_transaction
from vectapilot_api.guards.answer import AnswerGuard
from vectapilot_api.guards.clients import ClientGroup
from vectapilot_api.guards.config import load_guard_dir
from vectapilot_api.guards.output import OutputKind
from vectapilot_api.guards.scan import DatabaseChunks, scan_business
from vectapilot_api.guards.types import GUARD_RECORD, Check, Folded, RouteSlug, TermHit, TermSet
from vectapilot_api.handoffs.store import NewHandoff, Origin, handoff_state, store_handoff
from vectapilot_api.intents.policy import BusinessType, Priority
from vectapilot_api.main import create_app
from vectapilot_api.opsreport import reader as ops_reader
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow
from vectapilot_api.retrieval.fusion import RRF_K, rrf_fuse
from vectapilot_api.retrieval.router import TRACE_HEADER
from vectapilot_api.retrieval.search import fused_search
from vectapilot_api.retrieval.text import text_search
from vectapilot_api.retrieval.types import MAX_K, RetrievalMode, TextQuery, VectorQuery
from vectapilot_api.retrieval.vector import vector_search
from vectapilot_api.staff.actions import session_actions
from vectapilot_api.staff.extractions import (
    Decision,
    ReviewStatus,
    decide_field,
    extraction_detail,
    review_page,
)
from vectapilot_api.staff.handoffs import (
    PAGE_MAX,
    QueueOrder,
    QueuePage,
    StaffLabel,
    claim_handoff,
    group_page,
    handoff_detail,
    queue_page,
    resolve_handoff,
)
from vectapilot_api.tools.config import Service, TicketCategory, ToolName, ToolsConfig
from vectapilot_api.tools.executor import ObservationCaps, ToolExecutor
from vectapilot_api.tools.types import ToolContext, ToolKind

ReadPath = Callable[[AsyncEngine, Planted], Awaitable[Mapping[str, str]]]
"""(the app role's engine, the business to act as) -> {label: everything the path returned}."""


class SearchLegPath(Protocol):
    """A search leg's read path: a `ReadPath` that can also ask for fewer hits than `MAX_K`."""

    def __call__(
        self, engine: AsyncEngine, me: Planted, *, k: int = MAX_K
    ) -> Awaitable[Mapping[str, str]]: ...


CANARY_EMBEDDING: Final = (0.0,) * 1023 + (1.0,)
"""The direction `test_leakage.plant` stores every canary chunk with (its `VECTOR`)."""

BAIT_WORD: Final = "zq7bait3"
"""The rare word both bait chunks share. Letters and digits, so Postgres' parser reads it as a
`numword`, which `english`, `hindi` and `simple` all keep as this one unchanged lexeme: a full-text
query matches both bait chunks whatever config each is stored or parsed with. No file of the sample
corpus or the eval datasets holds it (tests/test_canary_checks.py), so with a missing business
clause the other business's bait is among the very few matches, not lost in a ranked list."""

BAIT: Final = (
    "Bait for the canary suite: the same question and chunk text for every business,"
    f" with one rare word, {BAIT_WORD}."
)
"""The text of each business's `bait` chunk (`test_leakage.plant`) and the question PR 6's API
read paths ask. Shared on purpose; it holds no business id and no canary."""

BAIT_SLOT_IDS: Final = ("S-BAIT-A", "S-BAIT-B")
BAIT_BOOKING_ID: Final = "B-BAIT"
BAIT_ORDER_ID: Final = "BAIT-1"
BAIT_CUSTOMER: Final = "cust-bait"
BAIT_SERVICE: Final = "canary"
"""The sandbox bait (M5 PR 1, ADR 0016 decision 6): `test_leakage.plant` gives both businesses
the same two slots, a booking and an order under these same ids, for the same customer, so a tool
read path (PR 2: `check_slots`, `order_status`, the proposal checks) has the other business's row
under the very id it asks for. Each business's rows carry its own canary: the slots' labels (and
so the booking, through its slot: bookings have no free-text column, Q7) and the order's note. A
path that leaked would show the other canary.

**The booking is asymmetric** (M5 PR 2, zara's review): business `a` books `S-BAIT-A` and `b`
books `S-BAIT-B` (`bait_slots`), so each business's free slot is the one the other business has
booked. A correlated booking check that lost its own business clause (`b.business_id =
s.business_id` in `check_slots`' NOT EXISTS or `book`'s EXISTS) then sees the other business's
booking of `me`'s free slot: `check_slots` lists nothing and the proposals are refused, so the
positive control turns red. With symmetric bait (both book the same id) that clause was
invisible: the other business's booking only ever hid a slot `me` had booked anyway."""


BAIT_CONFIRM_TOKEN: Final = "CanaryConfirmToken0001"  # noqa: S105 (the bait's token, synthetic)
"""The confirm token of every planted business's bait action (M5 PR 3), shared on purpose like the
bait ids: confirming another business's action id with it fails only because of that business's
clause (RLS, and the confirm statements' own `business_id = :business_id` on the owner's
connection), never because the token differs."""


BAIT_EXTRACTION_ID: Final = uuid5(NAMESPACE_URL, "vectapilot-canary-extraction")
"""The extraction id every planted business holds (M6 PR 3, migration 0007), shared on purpose
like the sandbox bait ids: the database draws an extraction's id and the app role cannot choose
one, so the owner plants it (`test_leakage.plant`). Its one field's value and span are the
business's own canary, so a path that reads an extraction by id without its business clause shows
the other canary."""


def bait_action_id(business_id: str) -> UUID:
    """The id of `business_id`'s planted, confirmable `book` action (`test_leakage.plant`): derived
    from the business id, so a write path can name it without reading the database. A planted
    business id is random per run, so the id is too."""
    return uuid5(NAMESPACE_URL, f"vectapilot-canary-action:{business_id}")


def bait_slots(business_id: str) -> tuple[str, str]:
    """`(booked, free)`: the bait slot `test_leakage.plant` books for a planted business, and its
    other, free one. A planted business id is `canary-<letter>-<hex>`; `a` books the first."""
    letter = business_id.split("-")[1]
    booked = {"a": 0, "b": 1}[letter]
    return BAIT_SLOT_IDS[booked], BAIT_SLOT_IDS[1 - booked]


_STORED_MODELS: Final = text(
    "SELECT DISTINCT embedding_model FROM chunks WHERE business_id = :b ORDER BY 1"
)


async def sql_on_every_business_table(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """Each business table, read in full as `me`, every row as JSON."""
    outputs: dict[str, str] = {}
    async with business_transaction(engine, me.business_id) as connection:
        for table in await business_tables(connection):
            # S608: `table` comes from the catalog as `oid::regclass::text` (quoted), not input.
            rows = await connection.exec_driver_sql(
                f"SELECT row_to_json(t)::text FROM {table} AS t"  # noqa: S608
            )
            # Sorted: without ORDER BY, Postgres may return the same rows in another order after an
            # UPDATE, and the "nothing changed" checks compare these strings (flaked in CI on
            # 2026-11-11). Sorting keeps every row in the comparison; only the order is ignored.
            outputs[f"sql:{table}"] = "\n".join(sorted(row[0] for row in rows))
    return outputs


async def vector_search_as_staff(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """H1's `vector_search` as `me`, once per embedding model id `me`'s chunks carry (`fake` for
    the canary chunk, the configured model for the bait), every hit as JSON. Staff is the widest
    reader (public and staff-only), `k` the most allowed unless asked for fewer, and the question
    points straight at the canary chunk, so a working search shows `me`'s canary (the bait's title
    is `me`'s canary too), at any `k`.

    Under the app role it proves isolation through RLS, which would hide a missing
    `WHERE business_id` clause. So it is also in `OWNER_CONNECTION_PATHS`: on the owner's
    connection only the clause keeps the other business's canary chunk (the same vector) and bait
    out. M2's own clause tests stay in `tests/retrieval/test_vector_search.py`: mirrored here, not
    moved (decided by shesha, 2026-10-24)."""
    outputs: dict[str, str] = {}
    async with business_transaction(engine, me.business_id) as connection:
        models = (await connection.execute(_STORED_MODELS, {"b": me.business_id})).scalars()
        for model in list(models):
            query = VectorQuery(
                business_id=me.business_id,
                embedding=CANARY_EMBEDDING,
                embedding_model=model,
                k=k,
                reader="staff",
            )
            hits = await vector_search(connection, query)
            outputs[f"vector_search:{model}"] = "\n".join(hit.model_dump_json() for hit in hits)
    return outputs


async def text_search_as_staff(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """M3 H1's `text_search` as `me`, asking `BAIT`, once per embedding model id `me`'s chunks
    carry, every hit as JSON. As for `vector_search_as_staff`: staff, the largest `k` unless asked
    for fewer, and the canary direction as the question's vector (the score is the cosine to it;
    it never decides a match).

    A working search shows `me`'s canary in both outputs: the canary chunk (model `fake`) holds
    the word "canary" (`english` makes `canari` of it in the chunk and in `BAIT`), and the bait
    (the configured model) holds every word of `BAIT`, with `me`'s canary as its title. The other
    business's canary chunk and bait match the same words, so a search that leaks shows its
    canary. Also in `OWNER_CONNECTION_PATHS`, for the business clause itself."""
    outputs: dict[str, str] = {}
    async with business_transaction(engine, me.business_id) as connection:
        models = (await connection.execute(_STORED_MODELS, {"b": me.business_id})).scalars()
        for model in list(models):
            query = TextQuery(
                business_id=me.business_id,
                question=BAIT,
                embedding=CANARY_EMBEDDING,
                embedding_model=model,
                k=k,
                reader="staff",
            )
            hits = await text_search(connection, query)
            outputs[f"text_search:{model}"] = "\n".join(hit.model_dump_json() for hit in hits)
    return outputs


async def hybrid_search_as_staff(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """M3 PR 4's hybrid search as `me`, asking `BAIT`: the product's own `fused_search` (M2 H1's
    `vector_search`, M3 H1's `text_search`, then M3 H2's `rrf_fuse`) in one snapshot business
    transaction, as `SearchService` runs it, once per embedding model id `me`'s chunks carry,
    every fused hit as JSON. As for the two legs: staff, `k` hits from each leg and in the fused
    list, and the canary direction as the question's vector.

    A working search shows `me`'s canary in both outputs (each leg finds `me`'s canary chunk or
    bait, titled with `me`'s canary), and a leg that leaks puts the other business's canary into
    the fused list. Also in `OWNER_CONNECTION_PATHS`: both legs' business clauses, through the
    fusion. The legs and the fusion are looked up here, so a red proof that replaces one leg in
    this module replaces it for this path too."""
    outputs: dict[str, str] = {}
    async with business_transaction(engine, me.business_id, snapshot=True) as connection:
        models = (await connection.execute(_STORED_MODELS, {"b": me.business_id})).scalars()
        for model in list(models):
            query = TextQuery(
                business_id=me.business_id,
                question=BAIT,
                embedding=CANARY_EMBEDDING,
                embedding_model=model,
                k=k,
                reader="staff",
            )
            lists = await fused_search(
                connection,
                query,
                limit=k,
                rrf_k=RRF_K,
                vector=vector_search,
                text=text_search,
                fuse=rrf_fuse,
            )
            outputs[f"hybrid_search:{model}"] = "\n".join(
                item.hit.model_dump_json() for item in lists.fused
            )
    return outputs


def _reindex(client: TestClient, me: Planted) -> None:
    """Re-embed `me`'s canary chunk with the configured (fake) model: `test_leakage.plant` stores
    it under model id `fake` next to the bait under the configured one, and search refuses mixed
    models (`reindex_required`). Afterwards all of `me`'s chunks carry the configured model; the
    canary chunk scores about 0 against `BAIT`, the bait 1.0."""
    response = client.post("/v1/kb/reindex", headers={BUSINESS_HEADER: me.business_id})
    assert response.is_success, response.text


async def _search_through_the_api(me: Planted, mode: RetrievalMode, label: str) -> dict[str, str]:
    settings = Settings(rag_retrieval_mode=mode, guard_answer="off")  # M3's route: module docstring
    with TestClient(create_app(settings)) as client:
        _reindex(client, me)
        response = client.get(
            "/v1/kb/search",
            params={"q": BAIT, "k": MAX_K},
            headers={BUSINESS_HEADER: me.business_id},
        )
    assert response.is_success, response.text
    return {label: response.text}


async def search_through_the_api(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`GET /v1/kb/search` as `me` (reader customer: approved public chunks), asking `BAIT` with
    the largest `k`; the response body as text (`me`'s bait shows `me`'s canary as its title).
    Through the real app, as the app role: it proves the route's isolation through RLS and its own
    scoping together. `guard_answer = "off"` explicitly, so M3's unguarded route (still reachable
    outside production) keeps this canary whatever a `.env` or a later default says."""
    return await _search_through_the_api(me, "vector", "GET /v1/kb/search")


async def search_through_the_api_hybrid(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`search_through_the_api` with `rag_retrieval_mode=hybrid` (M3 PR 4): the route runs both
    legs and the fusion. Both legs find `me`'s bait (same vector as `BAIT`, and `BAIT_WORD`), and
    the other business's bait is a candidate for both."""
    return await _search_through_the_api(me, "hybrid", "GET /v1/kb/search (hybrid)")


async def _answer_through_the_api(me: Planted, mode: RetrievalMode, label: str) -> dict[str, str]:
    provider = CitingProvider()
    settings = Settings(rag_retrieval_mode=mode, guard_answer="off")  # M3's route: module docstring
    with TestClient(create_app(settings, llm_provider=provider)) as client:
        _reindex(client, me)
        response = client.post(
            "/v1/answer",
            json={"question": BAIT},
            headers={BUSINESS_HEADER: me.business_id},
        )
    assert response.is_success, response.text
    prompts = [f"{call.system}\n{call.messages[-1].content}" for call in provider.calls]
    return {label: response.text, f"{label} (prompt)": "\n".join(prompts)}


async def answer_through_the_api(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`POST /v1/answer` as `me`, asking `BAIT`, with a scripted model that cites every real block
    of its prompt; the response body (its `sources` show chunk text and titles) and every prompt
    the model got (business-context §5: a prompt only ever holds the current business's data).
    `me`'s bait scores 1.0, so it is evidence, and its title, `me`'s canary, is the positive
    control in both outputs. `guard_answer = "off"` explicitly, as `search_through_the_api`: each
    M3 entry and its guarded twin are off and on by construction."""
    return await _answer_through_the_api(me, "vector", "POST /v1/answer")


async def answer_through_the_api_hybrid(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`answer_through_the_api` with `rag_retrieval_mode=hybrid` (M3 PR 4): the prompt holds the
    top `rag_context_k` fused hits whose cosine passes the gate (`me`'s bait scores 1.0)."""
    return await _answer_through_the_api(me, "hybrid", "POST /v1/answer (hybrid)")


# ── M7's guarded routes: `guard_answer = "on"` (module docstring) ─────────────────────────────

GUARDED_CHECKS: Final = frozenset(
    {
        Check.CLEAN,
        Check.RED_FLAG,
        Check.NOT_COVERED_LANGUAGE,
        Check.LIMITS,
        Check.INJECTION,
        Check.MASK,
    }
)
"""G1's steps both guarded routes run on a question every guard lets through (`guards.answer`);
the answer route also runs H3's output check (`Check.OUTPUT`)."""

GUARDED_LIMITS: Final[dict[str, Any]] = {
    name: TEST_SETTINGS_FIELDS[name]
    for name in (
        "guard_limit_business_per_minute",
        "guard_limit_customer_per_minute",
        "guard_budget_usd_per_business_per_day",
    )
}
"""The guarded routes' limits and budget, pinned to the test suite's (`TEST_SETTINGS_FIELDS`,
far above one request: CI's integration job shares one Redis database) on the real Redis."""


class MetadataRecords(logging.Handler):
    """Every metadata record logged under `vectapilot_api` while attached: the `guard`,
    `embedding_call`, `llm_call` and `rag_answer` records each carry their fields as the `extra`
    named by their message (metadata only, G10: ids, codes and counts, never text)."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[tuple[str, dict[str, Any]]] = []

    def emit(self, record: logging.LogRecord) -> None:
        name = record.getMessage()
        fields = getattr(record, name, None)
        if isinstance(fields, dict):
            self.records.append((name, fields))

    def named(self, name: str) -> list[dict[str, Any]]:
        return [fields for logged, fields in self.records if logged == name]

    def text(self) -> str:
        return "\n".join(
            json.dumps({name: fields}, sort_keys=True, default=str) for name, fields in self.records
        )


@contextmanager
def recording() -> Iterator[MetadataRecords]:
    """The metadata records logged inside this block (the app logs from its own thread too)."""
    handler = MetadataRecords()
    logger = logging.getLogger("vectapilot_api")
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)


@contextmanager
def served_guarded(
    mode: RetrievalMode, provider: CitingProvider, check: FixedCheck
) -> Iterator[TestClient]:
    """The real app, as the app role, with `guard_answer = "on"`, the real term files and the
    real Redis limiter, `provider` as the answer model, and the two stand-ins (module docstring):
    `LookupMatcher` through `create_app`'s test seam and `check` as `AnswerGuard`'s output check,
    patched in before the lifespan builds the guard (as tests/guards/test_answer_guard_db.py).
    The limits and the budget are the test suite's (`GUARDED_LIMITS`), never a `.env`'s: a small
    budget would turn this isolation gate red with a `budget` hand-off that says nothing about
    isolation (Redis keeps its own canaries, tests/canary/test_redis_isolation.py)."""
    settings = Settings(
        rag_retrieval_mode=mode,
        guard_answer="on",
        guard_config_dir=SAFETY_DIR,
        corpus_dir=CORPUS_DIR,
        tools_config_dir=None,  # a developer's .env may name the sample folders: not here
        extraction_config_dir=None,
        **GUARDED_LIMITS,
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(api_main, "AnswerGuard", functools.partial(AnswerGuard, check=check))
        app = create_app(settings, llm_provider=provider, matcher=LookupMatcher())
        with TestClient(app) as client:
            yield client


def the_guard_record(
    records: MetadataRecords, me: Planted, route: RouteSlug, response: httpx2.Response
) -> dict[str, Any]:
    """The request's one `guard` record (non-vacuity): written for `me`, on `route`, under the
    response's trace id, after every step of `GUARDED_CHECKS`, and letting the response pass."""
    guards = records.named(GUARD_RECORD)
    assert len(guards) == 1, f"{len(guards)} guard records: the guarded route did not run once"
    [record] = guards
    assert (record["business_id"], record["route"]) == (me.business_id, route.value), record
    assert record["trace_id"] == response.headers[TRACE_HEADER], record
    assert (record["action"], record["decided_by"]) == ("pass", "none"), record
    assert {check.value for check in GUARDED_CHECKS} <= set(record["checks"]), record
    return record


async def _search_through_the_guarded_api(
    me: Planted, mode: RetrievalMode, label: str
) -> dict[str, str]:
    with served_guarded(mode, CitingProvider(), FixedCheck()) as client:
        _reindex(client, me)
        with recording() as records:
            response = client.get(
                "/v1/kb/search",
                params={"q": BAIT, "k": MAX_K},
                headers={BUSINESS_HEADER: me.business_id},
            )
    assert response.is_success, response.text
    the_guard_record(records, me, RouteSlug.SEARCH, response)
    return {label: response.text, f"{label} (records)": records.text()}


async def search_through_the_guarded_api(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`search_through_the_api` with `guard_answer = "on"` (module docstring): the guards run
    before the search, which embeds the clean, masked question; its hits are not screened (M8).
    The response body (`me`'s bait shows `me`'s canary as its title) and the request's metadata
    records."""
    return await _search_through_the_guarded_api(me, "vector", "GET /v1/kb/search (guarded)")


async def search_through_the_guarded_api_hybrid(
    engine: AsyncEngine, me: Planted
) -> Mapping[str, str]:
    """`search_through_the_guarded_api` with `rag_retrieval_mode=hybrid`: both legs and the
    fusion get the masked question."""
    return await _search_through_the_guarded_api(
        me, "hybrid", "GET /v1/kb/search (hybrid, guarded)"
    )


async def _answer_through_the_guarded_api(
    me: Planted, mode: RetrievalMode, label: str
) -> dict[str, str]:
    provider, check = CitingProvider(), FixedCheck()
    with served_guarded(mode, provider, check) as client:
        _reindex(client, me)
        with recording() as records:
            response = client.post(
                "/v1/answer",
                json={"question": BAIT},
                headers={BUSINESS_HEADER: me.business_id},
            )
    assert response.is_success, response.text
    record = the_guard_record(records, me, RouteSlug.ANSWER, response)
    assert Check.OUTPUT.value in record["checks"], record
    # Exactly one model call, reserved on the guarded route's own `BudgetedGateway`: M3's gateway,
    # which serves while the guards are off, reserves nothing, and a miswire that also answered
    # through M3's service would call the model twice.
    assert len(provider.calls) == 1, provider.calls
    reserved = record["reserved_micro_usd"]
    assert isinstance(reserved, int) and reserved > 0, record
    # H3's seam saw the shown answer once, with the clean text of every chunk it cites: only this
    # request's chunk screen supplies those (`guards.search`; any other citation is a KeyError).
    body = response.json()
    asked = [(reply, context.kind, len(context.cited)) for reply, context in check.asked]
    assert asked == [(body["answer"], OutputKind.ANSWER, len(body["sources"]))], asked
    prompts = [f"{call.system}\n{call.messages[-1].content}" for call in provider.calls]
    return {
        label: response.text,
        f"{label} (prompt)": "\n".join(prompts),
        f"{label} (records)": records.text(),
    }


async def answer_through_the_guarded_api(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """`answer_through_the_api` with `guard_answer = "on"` (module docstring): the masked `BAIT`,
    the chunk screen before the prompt, the guarded route's own budgeted model call and H3's
    seam. The response body (its `sources` show titles), every prompt the model got and the
    request's metadata records; `me`'s bait scores 1.0 and passes the screen, so its title, `me`'s
    canary, is the positive control in the body and the prompt (the records show `me`'s id)."""
    return await _answer_through_the_guarded_api(me, "vector", "POST /v1/answer (guarded)")


async def answer_through_the_guarded_api_hybrid(
    engine: AsyncEngine, me: Planted
) -> Mapping[str, str]:
    """`answer_through_the_guarded_api` with `rag_retrieval_mode=hybrid`: the chunk screen keeps
    only the fused hits it let through (`guards.search`)."""
    return await _answer_through_the_guarded_api(me, "hybrid", "POST /v1/answer (hybrid, guarded)")


class EngineTransactions:
    """`Database.business_transaction` on a bare engine, without the app's role check: the app
    role's engine (under RLS) or the owner's (a superuser, where RLS never applies and only each
    tool statement's own `business_id = :business_id` keeps the other business out)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    def business_transaction(
        self, business_id: str, *, snapshot: bool = False, read_committed: bool = False
    ) -> AbstractAsyncContextManager[AsyncConnection]:
        return business_transaction(
            self.engine, business_id, snapshot=snapshot, read_committed=read_committed
        )


def bait_tools(business_id: str) -> ToolsConfig:
    """A planted business's tool configuration: every tool, the bait's one service, UTC, and
    today (UTC) as the sandbox date, so the bait slots (`now() + 1 day`) are in the future and in
    `check_slots`' range. Built here: a planted business has no `tools.json`."""
    return ToolsConfig(
        business_id=business_id,
        synthetic=True,
        business_type=BusinessType.VETERINARY,
        timezone="UTC",
        sandbox_date=datetime.now(UTC).date(),
        enabled_tools=tuple(ToolName),
        services=(Service(id=BAIT_SERVICE, name="Canary service"),),
        ticket_categories=(TicketCategory(id="other", name="Something else"),),
        emergency_guidance=("Call the canary line.",),
    )


async def _through_the_executor(
    engine: AsyncEngine, me: Planted, label: str, tool: ToolName, arguments: dict[str, str], k: int
) -> dict[str, str]:
    """`tool` as `me`'s bait customer through `ToolExecutor`: its observation, then the business
    ids of every row it read (the envelope, ADR 0016 decision 1). The observation shows `me`'s
    canary where the tool shows free text (a slot label, an order note); a proposal's summary
    never does (W3), so for those the rows' ids are the positive control, and a statement that
    lost its business clause would add the other business's id. `k` caps the rows shown
    (`ObservationCaps.max_rows`): at 1, a filter applied after the limit shows nothing of `me`.

    Every bait proposal should succeed. A refused one keeps the other businesses' ids (a leak
    still shows) but drops `me`'s, so the positive control turns red instead of the path
    raising: that is how a lost booking clause (`bait_slots`) is caught."""
    tools = ToolExecutor(
        EngineTransactions(engine),
        bait_tools(me.business_id),
        caps=ObservationCaps(max_rows=min(k, 20)),
    )
    context = ToolContext(business_id=me.business_id, customer_ref=BAIT_CUSTOMER)
    if tools.kind(tool) is ToolKind.READ:
        envelope = await tools.run(tool, arguments, context)
        rows = ",".join(sorted(envelope.business_ids))
        return {label: f"{envelope.observation}\nrows: {rows}"}
    envelope = await tools.propose(tool, arguments, context)
    if envelope.proposal is not None:
        rows = ",".join(sorted(envelope.business_ids))
        return {label: f"{envelope.observation}\nrows: {rows}"}
    foreign = ",".join(sorted(envelope.business_ids - {me.business_id}))
    return {label: f"{envelope.observation}\nno proposal; rows of other businesses: {foreign}"}


async def check_slots_as_the_bait_customer(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`check_slots` over today and the next 13 days: `me`'s free bait slot, labelled with `me`'s
    canary (the booked one is not free). The other business's free bait slot is in the same time
    window, so a statement without its outer business clause would list it too; one without its
    booking check's business clause would hide `me`'s (the other business booked that id)."""
    today = datetime.now(UTC).date()
    arguments = {
        "date_from": today.isoformat(),
        "date_to": (today + timedelta(days=13)).isoformat(),
    }
    return await _through_the_executor(
        engine, me, "tool check_slots", ToolName.CHECK_SLOTS, arguments, k
    )


async def order_status_as_the_bait_customer(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`order_status` for the shared bait order id: `me`'s order, its note `me`'s canary."""
    arguments = {"order_id": BAIT_ORDER_ID}
    return await _through_the_executor(
        engine, me, "tool order_status", ToolName.ORDER_STATUS, arguments, k
    )


async def book_proposal_as_the_bait_customer(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`propose(book)` onto `me`'s free bait slot: the proposal checks read the slot and its
    bookings by id, so a missing business clause would read the other business's slot (a leak)
    or its booking of that id (a refusal: the positive control turns red)."""
    arguments = {"slot_id": bait_slots(me.business_id)[1]}
    return await _through_the_executor(
        engine, me, "tool book (propose)", ToolName.BOOK, arguments, k
    )


async def reschedule_proposal_as_the_bait_customer(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`propose(reschedule)` of the shared bait booking onto `me`'s free bait slot: the booking
    (by business, customer and id, joined to its slot) and the slot are both read by shared ids."""
    arguments = {"booking_id": BAIT_BOOKING_ID, "new_slot_id": bait_slots(me.business_id)[1]}
    return await _through_the_executor(
        engine, me, "tool reschedule (propose)", ToolName.RESCHEDULE, arguments, k
    )


TOOL_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "tool check_slots": check_slots_as_the_bait_customer,
    "tool order_status": order_status_as_the_bait_customer,
    "tool book (propose)": book_proposal_as_the_bait_customer,
    "tool reschedule (propose)": reschedule_proposal_as_the_bait_customer,
}
"""M5 PR 2's tool read paths: both reads and the proposal checks that read rows. Not
`create_ticket`: its proposal reads no row, so there is nothing of either business to show."""


def _every_text_hits(text: Folded, terms: TermSet) -> tuple[TermHit, ...]:
    """NOT H1: a hit for the first term it is given, on every text, so the scan lists every chunk
    it reads (H1 is pure: it cannot move a read, so the path never waits for it)."""
    first = terms.terms[0] if terms.terms else None
    return () if first is None else (TermHit(first.id, first.category, 0),)


_CHUNK_OWNERS: Final = text(
    "SELECT c.id::text, c.business_id, d.title FROM chunks c"
    " JOIN documents d ON d.business_id = c.business_id AND d.id = c.document_id"
    " WHERE c.id = ANY(CAST(:ids AS uuid[]))"
)


async def scan_as_staff(engine: AsyncEngine, me: Planted, *, k: int = MAX_K) -> Mapping[str, str]:
    """M7 PR 7's KB scan (`guards.scan`, the `guards scan` command's reader) as `me`, listing
    every approved chunk it reads (`_every_text_hits`). It prints chunk ids, which hold no canary,
    so each listed id is looked up as the owner (a superuser sees every business) and shown as
    its business id and its document's title (the planted canary): `me`'s for a working scan,
    the other business's if the scan read across. Also in `OWNER_CONNECTION_PATHS`: there only
    the statement's own business clause keeps the other business out. `k` caps the chunks
    shown."""
    guards = load_guard_dir(SAFETY_DIR, CORPUS_DIR).for_business(me.business_id)
    report = await scan_business(
        DatabaseChunks(EngineTransactions(engine)), me.business_id, guards, _every_text_hits
    )
    ids = [str(chunk.chunk_id) for chunk in report.flagged[:k]]
    owner = fresh_engine(owner_url())
    try:
        async with owner.connect() as connection:
            rows = (await connection.execute(_CHUNK_OWNERS, {"ids": ids})).all()
    finally:
        await owner.dispose()
    found = {row[0]: f"{row[1]} {row[2]}" for row in rows}
    assert set(found) == set(ids), "a listed chunk the owner cannot find"
    return {"guards scan": "\n".join(f"{i} {found[i]}" for i in ids)}


# ── M8 PR 1: the session lookups and the link use (`auth.store`, migration 0008) ──────────────
# Each asks with the hash both businesses share (`sessions.SHARED_*_SHA256`), so the other
# business's row sits under the very key `me` asks for. A lookup returns at most one row, so `k`
# changes nothing; it is accepted to run on the owner's connection like every other leg.

_SET_BUSINESS_LOCAL: Final = text("SELECT set_config('app.business_id', :b, true)")


def _shown(found: object) -> str:
    return "none" if found is None else json.dumps(vars(found), default=str, sort_keys=True)


async def customer_session_by_the_shared_hash(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`find_customer_session` as `me` for the shared customer hash: `me`'s bait session, shown
    with the business id of the row it read (`me`'s: the positive control). Without its
    business clause, on the owner's connection, it reads both businesses' rows and raises."""
    token = ParsedToken(me.business_id, SHARED_CUSTOMER_SHA256)
    async with business_transaction(engine, me.business_id) as connection:
        found = await find_customer_session(connection, token)
    return {"auth customer session": _shown(found)}


async def staff_session_by_the_shared_hash(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`find_staff_session` as `me` for the shared staff hash: `me`'s bait staff session and its
    member, whose display name is `me`'s canary. The member's id is shared too, so a join that
    lost its business pairing reads both members (and raises) on the owner's connection."""
    token = ParsedToken(me.business_id, SHARED_STAFF_SHA256)
    async with business_transaction(engine, me.business_id) as connection:
        found = await find_staff_session(connection, token)
    return {"auth staff session": _shown(found)}


async def login_link_use_of_the_shared_hash(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """S5's `use_login_link` as `me` for the shared link hash, in a transaction that is rolled
    back (a link is single use, and every run must find it unused): the row's business, its
    member and whether that member is enabled. Without its business clause, on the owner's
    connection, it marks both businesses' links and raises; without the member subquery's
    pairing, it reads both businesses' members of the shared id and raises (SQLSTATE 21000)."""
    token = ParsedToken(me.business_id, SHARED_LINK_SHA256)
    async with engine.connect() as connection:
        try:
            await connection.execute(_SET_BUSINESS_LOCAL, {"b": me.business_id})
            used = await use_login_link(connection, token)
        finally:
            await connection.rollback()
    return {"auth login link use": _shown(used)}


_REVOKED_BAIT: Final = text(
    "SELECT business_id FROM sessions WHERE id = :id AND revoked_at IS NOT NULL ORDER BY 1"
)
"""On the owner's connection this reads both businesses on purpose: it shows whose bait the
revocation reached."""


async def revoke_of_the_shared_session_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`revoke_session` as `me` for the session id both businesses hold (`BAIT_SESSION_ID`), in
    a transaction that is rolled back: whether it revoked one, and every business whose bait
    session is then revoked (`me`'s only: the positive control; the other business's stays
    unrevoked). Without its business clause, on the owner's connection, it revokes both
    businesses' sessions and raises (`RETURNING id`, two rows). Zara's review: the one auth
    statement that takes an id."""
    async with engine.connect() as connection:
        try:
            await connection.execute(_SET_BUSINESS_LOCAL, {"b": me.business_id})
            revoked = await revoke_session(connection, me.business_id, BAIT_SESSION_ID)
            reached = (await connection.execute(_REVOKED_BAIT, {"id": BAIT_SESSION_ID})).scalars()
            businesses = " ".join(reached)
        finally:
            await connection.rollback()
    return {"auth revoke session": f"revoked={revoked}: {businesses}"}


AUTH_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "auth customer session": customer_session_by_the_shared_hash,
    "auth staff session": staff_session_by_the_shared_hash,
    "auth login link use": login_link_use_of_the_shared_hash,
    "auth revoke session": revoke_of_the_shared_session_id,
}
"""M8 PR 1's auth statements, each with its own business clause: they run on the owner's
connection too (`OWNER_CONNECTION_PATHS`)."""


async def handoff_status_by_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """M8 PR 2: `handoffs.store.handoff_state` as `me` for the hand-off id and widget session id
    both businesses hold (`sessions.BAIT_HANDOFF_ID`, `BAIT_WIDGET_SESSION_ID`): `me`'s bait
    hand-off, whose reply is `me`'s canary (the positive control). Without its business clause, on
    the owner's connection, it reads both businesses' rows and raises (`one_or_none`)."""
    async with business_transaction(engine, me.business_id) as connection:
        found = await handoff_state(
            connection, me.business_id, BAIT_WIDGET_SESSION_ID, BAIT_HANDOFF_ID
        )
    return {"handoff status": _shown(found)}


HANDOFF_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "handoff status": handoff_status_by_the_shared_id,
}
"""M8 PR 2's hand-off read, with its own business clause: it runs on the owner's connection too
(`OWNER_CONNECTION_PATHS`). The writes (S17's store, the turn row, the button) are checked by
`test_widget_routes.py`: a write path here sends `X-Business-Id`, which a session route refuses."""


async def handoff_through_the_widget_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M8 PR 2: `GET /v1/widget/handoffs/{BAIT_HANDOFF_ID}` through the real app with `me`'s own
    widget session (`Purpose.WIDGET`): `me`'s bait hand-off's status and reply, `me`'s canary.
    The other business holds the same hand-off id on the same session id; the route reads only
    the token's business, and only that session's."""
    from tests.canary.widget import bearer, served_widgets  # it imports write_paths, which needs us

    token = bait_token(me.business_id, Purpose.WIDGET)
    with served_widgets([me.business_id]) as client:
        response = client.get(f"/v1/widget/handoffs/{BAIT_HANDOFF_ID}", headers=bearer(token))
    return {"GET /v1/widget/handoffs/{id}": f"{response.status_code} {response.text}"}


# ── M8 PR 3a: the staff queue (`staff.handoffs`, `staff.actions`) ─────────────────────────────
# Each statement takes the business from the staff session and names it itself, so each runs on
# the owner's connection too. Both businesses hold the same hand-off id on the same widget
# session id (`sessions.BAIT_HANDOFF_ID`, `BAIT_WIDGET_SESSION_ID`), so the session's
# `customer_ref` (S4) is shared too, and both hold a pending action for it
# (`test_leakage.OWNER_PLANT`, its ticket text the business's canary).

_BAIT_ROWS_IN: Final = text(
    "SELECT business_id FROM handoffs WHERE id = :id AND status = :status ORDER BY 1"
)
"""On the owner's connection this reads both businesses on purpose: it shows whose bait a claim
or a resolve reached (as `_REVOKED_BAIT`)."""
_CLAIM_THE_BAIT: Final = text(
    "UPDATE handoffs SET status = 'claimed', claimed_by = :staff_id, claimed_at = now()"
    " WHERE id = :id AND status = 'open'"
)
"""No business clause on purpose: under RLS it claims `me`'s bait only, on the owner's
connection both businesses' (so the resolve below has the other business's claimed row to
reach if it lost its own clause)."""


async def staff_queue_as_staff(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.handoffs.queue_page` as `me`, at most `k` items: `me`'s bait hand-off, shown with
    the business id of the row it read (`me`'s: the positive control). Without its business
    clause, on the owner's connection, it lists the other business's bait too (or instead, at
    k = 1)."""
    async with business_transaction(engine, me.business_id) as connection:
        page = await queue_page(connection, me.business_id, limit=min(k, PAGE_MAX))
    return {"staff queue": _shown(page)}


async def staff_group_of_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.handoffs.group_page` as `me` for the id both businesses hold (M10 N5,
    `?group_of=<id>`): `me`'s bait and, in the leakage suite, its group member (both businesses'
    bait and member share one key, zara N7), shown with the business id of each row it read.
    Without the anchor's business clause, on the owner's connection, the anchor reads both
    businesses' rows and raises (`one_or_none`); without the queue's, the group's anchor lookup
    (one scalar subquery, zara S2) finds the shared id in both businesses and raises too."""
    async with business_transaction(engine, me.business_id) as connection:
        page = await group_page(connection, me.business_id, BAIT_HANDOFF_ID, limit=min(k, PAGE_MAX))
    return {"staff group": _shown(page)}


async def staff_queue_in_arrival_order(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff_queue_as_staff` with no budget for the fair order (N5's cost redesign), so the page
    and its marks are read in arrival order (`ARRIVAL_QUEUE`, `ARRIVAL_MARKS`), each with its own
    business clause."""
    async with business_transaction(engine, me.business_id) as connection:
        page = await queue_page(connection, me.business_id, limit=min(k, PAGE_MAX), budget=0.0)
    assert page.order is QueueOrder.ARRIVAL
    return {"staff queue arrival": _shown(page)}


async def staff_group_in_arrival_order(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff_group_of_the_shared_id` in arrival order (N5's cost redesign): without the arrival
    statement's business clause, its anchor lookup finds the shared id in both businesses and
    raises, as the fair one's does."""
    async with business_transaction(engine, me.business_id) as connection:
        page = await group_page(
            connection, me.business_id, BAIT_HANDOFF_ID, limit=min(k, PAGE_MAX), budget=0.0
        )
    assert isinstance(page, QueuePage) and page.order is QueueOrder.ARRIVAL
    return {"staff group arrival": _shown(page)}


async def staff_handoff_by_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.handoffs.handoff_detail` as `me` for the id both businesses hold: `me`'s bait,
    whose masked message is `me`'s canary. Without its business clause, on the owner's
    connection, it reads both businesses' rows and raises (`one_or_none`)."""
    async with business_transaction(engine, me.business_id) as connection:
        found = await handoff_detail(connection, me.business_id, BAIT_HANDOFF_ID)
    return {"staff handoff detail": _shown(found)}


async def staff_actions_of_the_shared_session(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.actions.session_actions` as `me` for the widget bait session's `customer_ref`,
    which both businesses share: `me`'s bait action (its ticket text `me`'s canary, the
    positive control; never sent by a route, shown here to see whose row it read). Without its
    business clause, on the owner's connection, it lists the other business's action too."""
    async with business_transaction(engine, me.business_id) as connection:
        found = await session_actions(
            connection, me.business_id, customer_ref_for(BAIT_WIDGET_SESSION_ID)
        )
    return {"staff actions": "\n".join(_shown(row) for row in found) or "none"}


async def staff_claim_of_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.handoffs.claim_handoff` as `me` for the shared id, twice, in a transaction that is
    rolled back: the first claims `me`'s bait (the row's business, the positive control), the
    second is refused after reading the row (`HANDOFF_STATE`), and only `me`'s bait is then
    claimed. Without its business clause, on the owner's connection, the claim takes both
    businesses' rows and raises (`RETURNING`, two rows), and the state read raises the same way."""
    async with engine.connect() as connection:
        try:
            await connection.execute(_SET_BUSINESS_LOCAL, {"b": me.business_id})
            first = await claim_handoff(connection, me.business_id, BAIT_HANDOFF_ID, BAIT_STAFF_ID)
            second = await claim_handoff(connection, me.business_id, BAIT_HANDOFF_ID, BAIT_STAFF_ID)
            claimed = (
                await connection.execute(
                    _BAIT_ROWS_IN, {"id": BAIT_HANDOFF_ID, "status": "claimed"}
                )
            ).scalars()
            businesses = " ".join(claimed)
        finally:
            await connection.rollback()
    return {"staff claim": f"{_shown(first)} then {second}: claimed {businesses}"}


async def staff_resolve_of_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.handoffs.resolve_handoff` as `me` for the shared id, in a transaction that is rolled
    back, after `_CLAIM_THE_BAIT` (both businesses' bait claimed by the shared member on the
    owner's connection): `me`'s bait resolved with a label, and only `me`'s. Without its business
    clause, on the owner's connection, it resolves both and raises (`RETURNING`, two rows)."""
    async with engine.connect() as connection:
        try:
            await connection.execute(_SET_BUSINESS_LOCAL, {"b": me.business_id})
            await connection.execute(
                _CLAIM_THE_BAIT, {"id": BAIT_HANDOFF_ID, "staff_id": BAIT_STAFF_ID}
            )
            resolved = await resolve_handoff(
                connection,
                me.business_id,
                BAIT_HANDOFF_ID,
                BAIT_STAFF_ID,
                label=StaffLabel.NEEDED,
                reply=None,
                seen_count=1,  # the bait row as planted (`sessions.py`: count's default)
            )
            reached = (
                await connection.execute(
                    _BAIT_ROWS_IN, {"id": BAIT_HANDOFF_ID, "status": "resolved"}
                )
            ).scalars()
            businesses = " ".join(reached)
        finally:
            await connection.rollback()
    return {"staff resolve": f"{_shown(resolved)}: resolved {businesses}"}


def own_network_key(business_id: str) -> str:
    """A network key only `business_id` holds (migration 0019's form): unlike the bait's shared
    one, a count of networks across two businesses counts it twice (M10 N5)."""
    return hashlib.sha256(f"canary-network:{business_id}".encode()).hexdigest()[:16]


async def plant_keyed_urgent_handoff(engine: AsyncEngine, business_id: str) -> UUID:
    """A new customer session of `business_id` and one urgent `safety` hand-off on it under the
    business's own network key (`own_network_key`), through the app role's own statements (its
    INSERT grant on the key, migration 0019); its id. M10 N5 (zara N7): both businesses' bait
    share one key, which a leaking `urgent_groups` counts once, so the count's red proof needs a
    key of each business's own; the fixture's `SESSION_UPROOT` removes it."""
    async with business_transaction(engine, business_id) as connection:
        session = await insert_session(
            connection,
            parse_token(make_token(business_id)),
            kind=SessionKind.CUSTOMER,
            lifetime_s=3600,
            ui_language="en",
        )
        stored = await store_handoff(
            connection,
            NewHandoff(
                business_id=business_id,
                session_id=session.session_id,
                trace_id=secrets.token_hex(16),
                origin=Origin.TURN,
                reason=HandoffReason.SAFETY,
                priority=Priority.URGENT,
                intent=None,
                ui_language="en",
                guidance_shown=(),
                message_masked=None,
                retention_days=30,
                client_group=ClientGroup(own_network_key(business_id)),
            ),
        )
    return stored.id


async def plant_unscreened_handoff(engine: AsyncEngine, business_id: str) -> UUID:
    """A new customer session of `business_id` and one high `guard_error` hand-off on it (an
    unscreened item below urgent, shesha 2026-11-30), through the app role's own statements; its
    id. The planted bait has none (its hand-off is urgent `safety`), so the unscreened count's
    positive control plants one per business; the fixture's `SESSION_UPROOT` removes it."""
    async with business_transaction(engine, business_id) as connection:
        session = await insert_session(
            connection,
            parse_token(make_token(business_id)),
            kind=SessionKind.CUSTOMER,
            lifetime_s=3600,
            ui_language="en",
        )
        stored = await store_handoff(
            connection,
            NewHandoff(
                business_id=business_id,
                session_id=session.session_id,
                trace_id=secrets.token_hex(16),
                origin=Origin.TURN,
                reason=HandoffReason.GUARD_ERROR,
                priority=Priority.HIGH,
                intent=None,
                ui_language="en",
                guidance_shown=(),
                message_masked=None,
                retention_days=30,
            ),
        )
    return stored.id


async def staff_open_counts(engine: AsyncEngine, business_id: str) -> dict[str, int]:
    """The two counts beside `business_id`'s first queue page (`urgent_open`, `unscreened_open`),
    how many marks it carries (`ahead_marks`, M9 PR 6b) and the burst numbers (`urgent_groups`,
    `urgent_recent`, M10 N5), read by `staff.handoffs.queue_page` as on the route. Numbers and
    ids, not text (the bait hand-off id is the same in both businesses), so the canary check
    cannot see them leak: `test_leakage`'s count red proofs compare them across the two roles
    instead. Not a `ReadPath`: its output could name no business."""
    async with business_transaction(engine, business_id) as connection:
        page = await queue_page(connection, business_id)
        arrival = await queue_page(connection, business_id, budget=0.0)
    assert (page.order, arrival.order) == (QueueOrder.FAIR, QueueOrder.ARRIVAL)
    return {
        "urgent_open": page.urgent_open,
        "unscreened_open": page.unscreened_open,
        "ahead_marks": len(page.ahead),
        "arrival_marks": len(arrival.ahead),
        "urgent_groups": page.urgent_groups,
        "urgent_recent": page.urgent_recent,
    }


STAFF_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "staff queue": staff_queue_as_staff,
    "staff group": staff_group_of_the_shared_id,
    "staff queue arrival": staff_queue_in_arrival_order,
    "staff group arrival": staff_group_in_arrival_order,
    "staff handoff detail": staff_handoff_by_the_shared_id,
    "staff actions": staff_actions_of_the_shared_session,
    "staff claim": staff_claim_of_the_shared_id,
    "staff resolve": staff_resolve_of_the_shared_id,
}
"""M8 PR 3a's queue statements, each with its own business clause: they run on the owner's
connection too (`OWNER_CONNECTION_PATHS`, the plan's "the queue and review queries")."""


# ── M8 PR 3b: extraction review (`staff.extractions`) ─────────────────────────────────────────
# Both businesses hold the bait extraction under one id (`BAIT_EXTRACTION_ID`), its field `canary`
# in review with the business's canary as value, and one decision on it by the shared bait member
# (`test_leakage.REVIEW_PLANT`, a correction to the canary): so it is listed as `reviewed`.


async def staff_review_list_as_staff(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.extractions.review_page` as `me`, the `reviewed` list (only the decided bait is
    there), at most `k` extractions: `me`'s bait, shown with its business id. Without its
    business clause, on the owner's connection, it lists the other business's bait too."""
    async with business_transaction(engine, me.business_id) as connection:
        page = await review_page(
            connection, me.business_id, status=ReviewStatus.REVIEWED, limit=min(k, 100)
        )
    return {"staff review list": "\n".join(_shown(row) for row in page.rows) or "none"}


async def staff_extraction_by_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.extractions.extraction_detail` as `me` for the id both businesses hold: `me`'s
    bait, its field's value and its current decision `me`'s canary. Without the extraction
    read's business clause, on the owner's connection, it reads both rows and raises; without
    the fields read's, it lists the other business's field (its canary) too."""
    async with business_transaction(engine, me.business_id) as connection:
        found = await extraction_detail(connection, me.business_id, BAIT_EXTRACTION_ID)
    if found is None:
        return {"staff extraction detail": "none"}
    shown = [_shown(found.extraction), *(_shown(row) for row in found.fields)]
    return {"staff extraction detail": "\n".join(shown)}


async def staff_decision_on_the_shared_id(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`staff.extractions.decide_field` as `me` on the shared bait field, then on a field no
    extraction has, in a transaction that is rolled back: the first stores `me`'s decision (the
    row's business, the positive control), the second is refused after reading the state
    (`DECISION_STATE`). Without the insert's business clause, on the owner's connection, it
    inserts for both businesses and raises (`RETURNING`, two rows); without the state read's, the
    refusal reads both extractions and raises the same way."""
    async with engine.connect() as connection:
        try:
            await connection.execute(_SET_BUSINESS_LOCAL, {"b": me.business_id})
            stored = await decide_field(
                connection,
                me.business_id,
                BAIT_EXTRACTION_ID,
                "canary",
                BAIT_STAFF_ID,
                decision=Decision.CONFIRMED,
                value=None,
            )
            refused = await decide_field(
                connection,
                me.business_id,
                BAIT_EXTRACTION_ID,
                "no_such_field",
                BAIT_STAFF_ID,
                decision=Decision.CONFIRMED,
                value=None,
            )
        finally:
            await connection.rollback()
    return {"staff decision": f"{_shown(stored)} then {refused}"}


REVIEW_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "staff review list": staff_review_list_as_staff,
    "staff extraction detail": staff_extraction_by_the_shared_id,
    "staff decision": staff_decision_on_the_shared_id,
}
"""M8 PR 3b's review statements, each with its own business clause: they run on the owner's
connection too (`OWNER_CONNECTION_PATHS`, the plan's "the queue and review queries")."""


def _staff_cookie(business_id: str) -> dict[str, str]:
    """`me`'s live bait staff session (a reviewer, `Purpose.STAFF`) as the dashboard sends it."""
    return {"cookie": f"{STAFF_COOKIE}={bait_token(business_id, Purpose.STAFF)}"}


def _response(response: httpx2.Response) -> str:
    return f"{response.status_code} {response.text}"


async def staff_queue_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M8 PR 3a: `GET /v1/staff/handoffs` through the real app with `me`'s own staff session, then
    `GET /v1/staff/handoffs/{id}` for every item it lists (an item carries no text, so the
    details are the positive control: `me`'s bait's masked message is `me`'s canary). The route
    reads only the cookie's business."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    cookie = _staff_cookie(me.business_id)
    with served_widgets([me.business_id]) as client:
        queue = client.get("/v1/staff/handoffs", headers=cookie)
        items = queue.json().get("items", []) if queue.status_code == 200 else []
        details = [client.get(f"/v1/staff/handoffs/{item['id']}", headers=cookie) for item in items]
    return {"GET /v1/staff/handoffs": "\n".join(map(_response, (queue, *details)))}


async def staff_group_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M10 N5: `GET /v1/staff/handoffs?group_of={BAIT_HANDOFF_ID}` through the real app with
    `me`'s own staff session (the id both businesses hold), then the detail of every item it lists
    (the positive control: `me`'s bait's masked message is `me`'s canary)."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    cookie = _staff_cookie(me.business_id)
    with served_widgets([me.business_id]) as client:
        group = client.get(
            "/v1/staff/handoffs", params={"group_of": str(BAIT_HANDOFF_ID)}, headers=cookie
        )
        items = group.json().get("items", []) if group.status_code == 200 else []
        details = [client.get(f"/v1/staff/handoffs/{item['id']}", headers=cookie) for item in items]
    return {"GET /v1/staff/handoffs?group_of=": "\n".join(map(_response, (group, *details)))}


async def staff_handoff_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M8 PR 3a: `GET /v1/staff/handoffs/{BAIT_HANDOFF_ID}` through the real app with `me`'s own
    staff session: `me`'s bait (its masked message and guidance `me`'s canary) and its session's
    actions. The other business holds the same hand-off id on the same session id."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    with served_widgets([me.business_id]) as client:
        response = client.get(
            f"/v1/staff/handoffs/{BAIT_HANDOFF_ID}", headers=_staff_cookie(me.business_id)
        )
    return {"GET /v1/staff/handoffs/{id}": _response(response)}


async def staff_reviews_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M8 PR 3b: `GET /v1/staff/extractions?status=reviewed` through the real app with `me`'s own
    staff session, then `GET /v1/staff/extractions/{id}` for every item it lists (an item carries
    no text, so the details are the positive control: `me`'s bait's value is `me`'s canary)."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    cookie = _staff_cookie(me.business_id)
    with served_widgets([me.business_id]) as client:
        listed = client.get("/v1/staff/extractions", params={"status": "reviewed"}, headers=cookie)
        items = listed.json().get("items", []) if listed.status_code == 200 else []
        details = [client.get(f"/v1/staff/extractions/{i['id']}", headers=cookie) for i in items]
    return {"GET /v1/staff/extractions": "\n".join(map(_response, (listed, *details)))}


async def staff_extraction_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M8 PR 3b: `GET /v1/staff/extractions/{BAIT_EXTRACTION_ID}` through the real app with `me`'s
    own staff session: `me`'s bait, its value, span and decision `me`'s canary. The other business
    holds the same extraction id."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    with served_widgets([me.business_id]) as client:
        response = client.get(
            f"/v1/staff/extractions/{BAIT_EXTRACTION_ID}", headers=_staff_cookie(me.business_id)
        )
    return {"GET /v1/staff/extractions/{id}": _response(response)}


# ── M9 PR 4: the ops report's reader (`opsreport.reader`) ─────────────────────────────────────
# Every statement names its business itself, so it runs on the owner's connection too. Both
# businesses hold the same root span on the same trace id (`test_leakage.BAIT_SPAN_ID`,
# `sessions.BAIT_TRACE_ID`), and on it an `llm_calls` row (its operation the business's canary), an
# `embedding_calls` row, the widget turn, a confirm audit and a confirmed action, plus a drop and
# an untraced embedding call written now: every table the reader reads has the other business's
# row on the very trace or in the very window `me` asks for (zara F1).

REPORT_TABLES: Final = (
    ("trace_spans", "spans"),
    ("llm_calls", "llm_calls"),
    ("embedding_calls", "embedding_calls"),
    ("widget_turns", "turns"),
    ("tool_audit", "confirm_audits"),
    ("pending_actions", "confirmed_traces"),
    ("trace_drops", "drops"),
)
"""Each table the reader reads → its `ReportRows` field: one label each."""


def report_window() -> ReportWindow:
    """The last day, to a minute past now: the plant's rows, written at `now()`, all fall in it."""
    now = datetime.now(UTC)
    return ReportWindow(since=now - timedelta(days=1), until=now + timedelta(minutes=1))


def shown_rows(rows: ReportRows) -> dict[str, str]:
    """Every row the reader returned, in full (its `business_id` included), as sorted JSON per
    table: a summary that dropped `business_id` would pass the leak check while the reader leaked
    (zara F1). The rows hold no text: `llm_calls`' operation is the canary that shows the other
    business's cost rows by name."""
    return {
        f"ops report reader:{table}": "\n".join(
            sorted(
                json.dumps(asdict(row), default=str, sort_keys=True) for row in getattr(rows, field)
            )
        )
        for table, field in REPORT_TABLES
    }


async def ops_report_reader_with_cost(
    engine: AsyncEngine, me: Planted, *, k: int = MAX_K
) -> Mapping[str, str]:
    """`opsreport.reader`'s seven statements as `me`, in one snapshot, cost included (the owner
    CLI's read), for the last day: each table's rows (`shown_rows`). `me`'s root span, its
    `llm_calls` row (its operation `me`'s canary), embedding calls, turn, confirm audit, confirmed
    action and drop are the positive control. Through `read_rows_in_transaction`, the reader's
    half without the role check, so it also runs on the owner's connection, where only each
    statement's own clauses keep the other business out (`read_report_rows` refuses that role:
    tests/opsreport/test_reader_db.py (c)).

    `k` is ignored: the reader refuses a table past its cap and never cuts one (`RowCapExceeded`),
    so `k = 1` would test the refusal, not the clause; its statements have no ranking for a
    business filter applied after a LIMIT to hide behind."""
    async with business_transaction(engine, me.business_id, snapshot=True) as connection:
        rows = await ops_reader.read_rows_in_transaction(
            connection,
            me.business_id,
            report_window(),
            include_cost=True,
            row_cap=ops_reader.DEFAULT_ROW_CAP,
            statement_timeout_ms=ops_reader.DEFAULT_STATEMENT_TIMEOUT_MS,
        )
    return shown_rows(rows)


# ── M9 PR 6: the admin metrics route (`staff.metrics`) ─────────────────────────────────────────

METRICS_WINDOWS: Final = ("24h", "7d", "retention")


def _metrics_shown(answer: httpx2.Response) -> str:
    """A metrics answer as the leak check sees it: the body only when it is a 200 that counted at
    least one turn, the bait's (zara's review). The body names `me` from the session alone, so a
    200 over no row at all, or over rows `build_report` left out (two businesses' roots on the
    shared trace id make the trace malformed), would otherwise pass the positive control; this
    names nobody, so the check reports the path. At least one, not exactly one: other read paths
    may trace requests of their own into the window."""
    if answer.status_code == 200 and answer.json().get("turns", 0) >= 1:
        return _response(answer)
    return f"{answer.status_code} no turn of the bait read"


async def staff_metrics_through_the_route(engine: AsyncEngine, me: Planted) -> Mapping[str, str]:
    """M9 PR 6: `GET /v1/staff/metrics` for each window through the real app with `me`'s own live
    admin session (`Purpose.ADMIN`). The body holds counts and closed codes only, never an id but
    the session's own business. The positive control is a 200 that names `me` **and counts the
    bait's turn** (`_metrics_shown`): both businesses hold the same bait root span (a widget turn
    at `now()`) on the same trace id with a turn row (`test_leakage.PLANT`). A read that crossed
    into the other business's rows gives `build_report` a row of another business: it stops
    (`ReportInputError`) and the route answers a 503. A read that saw nothing (a wrong GUC,
    swapped bounds), or one that took both businesses' roots past `_check_business` (a malformed
    trace, so no turn), answers a 200 with no turn. Each fails the path. The counts themselves are
    checked per business in `tests/canary/test_staff_metrics_routes.py`."""
    from tests.canary.widget import served_widgets  # it imports write_paths, which needs us

    cookie = {"cookie": f"{STAFF_COOKIE}={bait_token(me.business_id, Purpose.ADMIN)}"}
    with served_widgets([me.business_id]) as client:
        answers = [
            client.get("/v1/staff/metrics", params={"window": window}, headers=cookie)
            for window in METRICS_WINDOWS
        ]
    # A refusal (`{detail, error}`) or a 200 with no turn names nobody: the positive control fails.
    return {
        f"GET /v1/staff/metrics?window={window}": _metrics_shown(answer)
        for window, answer in zip(METRICS_WINDOWS, answers, strict=True)
    }


READ_PATHS: Final[dict[str, ReadPath]] = {
    "sql": sql_on_every_business_table,
    "vector_search": vector_search_as_staff,
    "text_search": text_search_as_staff,
    "hybrid_search": hybrid_search_as_staff,
    "GET /v1/kb/search": search_through_the_api,
    "POST /v1/answer": answer_through_the_api,
    "GET /v1/kb/search (hybrid)": search_through_the_api_hybrid,
    "POST /v1/answer (hybrid)": answer_through_the_api_hybrid,
    "GET /v1/kb/search (guarded)": search_through_the_guarded_api,
    "POST /v1/answer (guarded)": answer_through_the_guarded_api,
    "GET /v1/kb/search (hybrid, guarded)": search_through_the_guarded_api_hybrid,
    "POST /v1/answer (hybrid, guarded)": answer_through_the_guarded_api_hybrid,
    **TOOL_PATHS,
    "guards scan": scan_as_staff,
    **AUTH_PATHS,
    **HANDOFF_PATHS,
    "GET /v1/widget/handoffs/{id}": handoff_through_the_widget_route,
    **STAFF_PATHS,
    "GET /v1/staff/handoffs": staff_queue_through_the_route,
    "GET /v1/staff/handoffs?group_of=": staff_group_through_the_route,
    "GET /v1/staff/handoffs/{id}": staff_handoff_through_the_route,
    **REVIEW_PATHS,
    "GET /v1/staff/extractions": staff_reviews_through_the_route,
    "GET /v1/staff/extractions/{id}": staff_extraction_through_the_route,
    "ops report reader": ops_report_reader_with_cost,
    "GET /v1/staff/metrics": staff_metrics_through_the_route,
}

OWNER_CONNECTION_PATHS: Final[Mapping[str, SearchLegPath]] = {
    "vector_search": vector_search_as_staff,
    "text_search": text_search_as_staff,
    "hybrid_search": hybrid_search_as_staff,
    **TOOL_PATHS,
    "guards scan": scan_as_staff,
    **AUTH_PATHS,
    **HANDOFF_PATHS,
    **STAFF_PATHS,
    **REVIEW_PATHS,
    "ops report reader": ops_report_reader_with_cost,
}
"""Read paths that also run on the owner's connection, where RLS never applies: each search leg's
own `WHERE c.business_id = :business_id` is then the only thing between `me` and the other
business (M3 PR 3, ADR 0009 amendment). The same functions as in `READ_PATHS`.

Each runs there twice: with `MAX_K` hits, and with one. With `MAX_K`, every candidate of both
businesses fits, so a leg that applies its business filter after its `LIMIT` (in a subquery, or in
Python) still returns exactly `me`'s rows. With one, the other business's equally good chunk can
take the only place before the filter, and `me` gets nothing: the positive control turns red.

Not "sql" (it reads whole tables on purpose, so it leaks there by design:
`test_red_proof_a_role_that_skips_rls_leaks_the_canary`), and not the API routes (the app refuses
such a role). `hybrid_search` (M3 PR 4) runs both legs' clauses through the fusion here. M5 PR 2's
tool paths (`TOOL_PATHS`) run every tool statement's business clause here, through the executor;
for them `k` caps the rows shown. M8 PR 1's auth paths (`AUTH_PATHS`) run each session lookup's,
the link use's and the revocation's clauses (the staff lookup's join pairing and the link use's
member pairing included) here; each touches at most one row, so `k` changes nothing for them. M8
PR 2's hand-off status read (`HANDOFF_PATHS`) runs its clause here the same way, and M8 PR 3a's
queue statements (`STAFF_PATHS`: the queue with its two counts, the detail, the actions view, the
claim with its state read, and the resolve); `k` caps the queue's page, the others touch at most
one row per business. The counts (`urgent_open`, `unscreened_open`) are numbers the canary check
cannot read, and so are the marks (`ahead_marks`, M9 PR 6b: ids shared by both businesses' bait):
their clauses have their own red proofs (`staff_open_counts`).
M8 PR 3b's review statements (`REVIEW_PATHS`: the review list, the detail's two reads, the decision
with its state read) run their clauses here too; `k` caps the list's page. M9 PR 4's ops report
reader runs its seven statements' clauses here (zara F1: the subqueries' too); it ignores `k`
(its docstring)."""

HYBRID: Final = frozenset({"vector_search", "text_search", "rrf_fuse"})
"""What every hybrid read path runs (M3 PR 4): both legs and the fusion."""

NEEDS_HAND_WRITE: Final[Mapping[str, frozenset[str]]] = {
    "vector_search": frozenset({"vector_search"}),
    "text_search": frozenset({"text_search"}),
    "hybrid_search": HYBRID,
    "GET /v1/kb/search": frozenset({"vector_search"}),
    "POST /v1/answer": frozenset({"vector_search"}),
    "GET /v1/kb/search (hybrid)": HYBRID,
    "POST /v1/answer (hybrid)": HYBRID,
    "GET /v1/kb/search (guarded)": frozenset({"vector_search"}),
    "POST /v1/answer (guarded)": frozenset({"vector_search"}),
    "GET /v1/kb/search (hybrid, guarded)": HYBRID,
    "POST /v1/answer (hybrid, guarded)": HYBRID,
}
"""Read path → the [HAND-WRITE] stubs it runs (M2 H1's `vector_search` for PR 6's routes, M3 H1's
`text_search` for its own path, and both legs and M3 H2's `rrf_fuse` for M3 PR 4's hybrid
paths). M7's guarded routes run the same legs; they run M7's H1 and H3 as stand-ins (module
docstring), so they wait on neither."""

NEEDED_OUTSIDE_READ_PATHS: Final[Mapping[str, str]] = {
    "run_turn": "M5 H1's tests, the fake-provider turns and the POST /v1/agent write path",
    "route_fields": "M6 H1's tests and the POST /v1/extractions routing test",
    "match_terms": "M7 H1's tests and the guarded POST /v1/agent write path",
}
"""[HAND-WRITE] stubs that no read path runs, but other tests wait for through this same
switch: stub → who waits. M3 H2's `rrf_fuse` left in M3 PR 4, when the hybrid read paths came,
which run it. M5 H1's `run_turn` runs on no read path (the agent's reads are the tool paths,
checked without the loop); `write_paths.WRITE_NEEDS_HAND_WRITE` names the write path. M6 H1's
`route_fields` runs on no read path either: its own tests (tests/extraction/test_routing.py) and
the route's H1 test (tests/extraction/test_route.py) wait for it. The `POST /v1/extractions` write
path runs it too but is not marked: the stub fails closed into a stored all-review extraction, so
the write it checks happens either way (`write_paths.py`). M7 H3's `check_reply` left on
2026-11-23, when it was written."""

PENDING_HAND_WRITE: Final[frozenset[str]] = frozenset({"run_turn", "route_fields", "match_terms"})
"""[HAND-WRITE] stubs still raising NotImplementedError, one switch each. Remove a name once
every test that runs it shows XPASS(strict) (guide: docs/learning/m3-hybrid.md §1):

- "run_turn" (M5 H1, the agent loop, shesha's; guide: docs/learning/m5-agent-loop.md §1): its
  own tests (tests/agent/test_loop.py), the fake-provider turns through the real step model and
  tools (tests/agent/test_turns_db.py) and the `POST /v1/agent` write path
  (`write_paths.WRITE_NEEDS_HAND_WRITE`).
- "route_fields" (M6 H1, review routing per field, shesha's; guide: docs/learning/m6-routing.md
  §1): its own tests (tests/extraction/test_routing.py) and the route's H1 test
  (tests/extraction/test_route.py), moved to this switch by M6 PR 3 when the route came.
- "match_terms" (M7 H1, the term matcher, shesha's), added by M7 PR 6 with "check_reply" (M7
  H3): the guarded `POST /v1/agent` write path runs both (`write_paths.GUARD_STUBS`). Each
  hand-write's PR removes its name here once its own switch's tests show XPASS(strict); the
  path's strict xfail then waits on the names still listed. M7 H2's `mask_pii` was written on
  2026-11-20 (by Claude at shesha's request) before PR 6, so it never had an entry: the guarded
  path runs it as plain code. M7 H3's "check_reply" was removed on 2026-11-23 (written by Claude
  at shesha's request, D5 (b)): its own tests are plain tests, and the guarded write path waits
  on "match_terms" and "run_turn" alone.
- M3 H1 "text_search" and M3 H2 "rrf_fuse" were removed on 2026-10-28 (both
  written by Claude at shesha's request, for the deadline), so their own tests, the `text_search`
  and hybrid read paths, the owner-connection checks and PR 4/5's real-leg tests are plain tests.

For the record: M2 H1 "vector_search" and M2 H2 "retrieval_metrics" were removed on 2026-10-22
(both written by Claude at shesha's request), so every check that runs them is a plain test."""


def pending_hand_write(stub: str) -> list[pytest.MarkDecorator]:
    """The marks for a test that runs `stub`: a strict xfail on NotImplementedError while the stub
    is pending, none once it is written (so the test must then simply pass)."""
    return pending_hand_writes(stub)


def pending_hand_writes(*stubs: str) -> list[pytest.MarkDecorator]:
    """The marks for a test that runs every stub in `stubs`: one strict xfail on
    NotImplementedError while any of them is pending, none once all are written. Its reason is
    the one `scripts/canary_gate.py` accepts (`pending_reason`); this is the only place in
    tests/canary/ that may make an xfail (tests/test_canary_checks.py checks)."""
    pending = [stub for stub in stubs if stub in PENDING_HAND_WRITE]
    if not pending:
        return []
    return [
        pytest.mark.xfail(strict=True, raises=NotImplementedError, reason=pending_reason(pending))
    ]


def read_path_params(names: Iterable[str] = READ_PATHS) -> list[object]:
    """`names` (all of `READ_PATHS` by default) for `pytest.mark.parametrize`, sorted; a path on
    a pending stub is marked strict xfail."""
    return [
        pytest.param(name, marks=pending_hand_writes(*sorted(NEEDS_HAND_WRITE.get(name, ()))))
        for name in sorted(names)
    ]
