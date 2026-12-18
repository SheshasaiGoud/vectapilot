"""G10's global log canary (M7 PR 1): a synthetic PII canary goes through every route, in its
success, refusal and forced-exception paths, and no log line the API writes may hold any part of
it. Unit: every route runs on the stand-ins its own route tests use (no database, no Redis).

**What is checked is the formatted line**, never `caplog`'s raw record: each record is formatted
by the app's own formatter (the one `configure_logging(..., redact=True)` installed on the root
logger: PR 3's `RedactingJsonFormatter`), `exc_info` included, and the canary is searched in the
line as written and URL-decoded.

**The server is part of the log.** In production uvicorn writes two lines of its own per request:
the access line (`uvicorn.access`, which `DropQueryString` cuts at the `?`) and, when an exception
escapes the app, "Exception in ASGI application" with `exc_info` (`uvicorn.error`,
`protocols/http/h11_impl.py`, `run_asgi`). `TestClient` writes neither, so `Server` below writes
both as uvicorn does.

**The two server lines PR 1 pinned as known gaps are hard assertions since PR 3:**
- **G10-S1** (33 cases, one per route in `ESCAPES`: M7's 11, M8 PR 1's 6 session routes, PR 2a's
  hand-off status, PR 2b's widget confirm and feedback and its 5 page routes, PR 3a's 4 queue
  routes, PR 3b's 4 review and upload routes): a forced exception
  that escapes a route was
  written by the server's error line with its message, canary included. Decided 2026-11-16
  (shesha, D-error-line): the `uvicorn.error` record's `exception` is the exception's class name
  and stack frames, never its message (`guards.redact.frames_only`), and masked once H2 exists.
  No canary part at all is left.
- **G10-S2** (2 cases, diego's PR 1 review): customer text in the URL *path* (a malformed
  `{action_id}` on the confirm route, an unknown route's 404) reached the access line, because
  `DropQueryString` cuts only the query. [proposal] The access line names the matched route's
  template, `[unmatched]` for a 404 (`guards.redact.AccessLine`), so no canary part at all is
  left, not only the PII ones.

**Ledger N5 (zara S5):** the widget routes also run once from a real IP peer, with a hasher
that keeps every network key it makes: no line holds the peer's address or a key.

**M8 PR 1's session routes** (the widget's and the staff's) run here too, on `ScriptedDatabase`
(`tests/auth/fakes.py`) and the fake limiter, with the canary in the query, the user agent and,
where there is one, the body; **PR 2's widget routes** too, the message route with the canary as
the customer's message (stored masked, never logged) and a store that fails with it, and PR 2b's
widget confirm, feedback and product pages (a TEST-ONLY build, `tests/ui/helpers.py`). Their own
credentials (tokens, hashes, cookies, `Authorization`) are `tests/auth/test_route_log_canary.py`'s
check.

The canary is synthetic: the phone number is not dialable (+91 numbers never start with 0, as
the repository's other fixtures) and the e-mail is under `example.com` (RFC 2606).
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Final, Literal, NoReturn
from urllib.parse import quote, unquote_plus
from uuid import uuid4

import httpx2
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tests.actions.fakes import ScriptedSource
from tests.actions.test_confirm_route import EXECUTED, StandIn
from tests.actions.test_confirm_route import PATH as CONFIRM_PATH
from tests.agent.fakes import PAWS, canned_loop
from tests.agent.providers import BlockCheckingProvider, reply_json
from tests.agent.test_service import ALL, RETAIL, CannedAnswers, RecordingStore
from tests.answer.apps import answer_service, gateway_for
from tests.answer.providers import CitingProvider
from tests.auth.fakes import (
    OTHER_TOKEN,
    TOKEN,
    ScriptedConnection,
    ScriptedDatabase,
    customer_row,
    staff_row,
)
from tests.conftest import make_settings
from tests.extraction.fakes import SUNRISE_ID, referral
from tests.extraction.helpers import EXTRACTION_DIR
from tests.extraction.served import RecordingStore as ExtractionStore
from tests.extraction.served import gateway_on
from tests.extraction.standins import (
    REFERRAL_ANSWER,
    REFERRAL_LINES,
    accept_everything,
    pdf,
    reply,
    with_changes,
)
from tests.guards.agent_helpers import LookupMatcher
from tests.guards.helpers import sample_guard_dir, use_answer_key_selftest
from tests.kb.test_routes import PARAMS as KB_PARAMS
from tests.kb.test_routes import build_kb
from tests.retrieval.standins import build_search, hit
from tests.staff.rows import EXTRACTION_ID as STAFF_EXTRACTION_ID
from tests.staff.rows import HANDOFF_ID as STAFF_HANDOFF_ID
from tests.staff.rows import action_row as staff_action_row
from tests.staff.rows import (
    burst_row,
    cancelled_at_budget,
    page_item_row,
    unscreened_row,
    urgent_row,
)
from tests.staff.rows import decision_row as staff_decision_row
from tests.staff.rows import detail_row as staff_detail_row
from tests.staff.rows import extraction_row as staff_extraction_row
from tests.staff.rows import field_row as staff_field_row
from tests.staff.rows import item_row as staff_item_row
from tests.staff.rows import review_row as staff_review_row
from tests.tools.helpers import CORPUS_DIR, SANDBOX_DIR
from tests.ui.helpers import SCRIPT_PATH, write_ui
from tests.widget.guarded import HANDOFF_ID, stored_row
from tests.widget.helpers import ORIGIN, WIDGET_DIR
from tests.widget.served import LOCAL_SETTINGS, inserted
from vectapilot_api import health, main
from vectapilot_api.actions.confirm import ConfirmService
from vectapilot_api.agent.profiles import build_profile
from vectapilot_api.agent.router import get_agent_service
from vectapilot_api.agent.service import AgentService
from vectapilot_api.agent.types import (
    LoopLimits,
    StepModel,
    ToolRunner,
    Transcript,
    TurnLoop,
    TurnOutcome,
    TurnReply,
)
from vectapilot_api.answer.router import get_answer_service
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.tokens import token_sha256
from vectapilot_api.business import BUSINESS_HEADER
from vectapilot_api.config import Settings
from vectapilot_api.db import Database
from vectapilot_api.extraction.extractor import FieldExtractor
from vectapilot_api.extraction.service import ExtractionService
from vectapilot_api.gateway.providers.fake import FakeProvider
from vectapilot_api.guards.clients import ClientGroup, ClientHasher
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.guards.redact import METADATA_RECORDS, UNMATCHED, RedactingJsonFormatter
from vectapilot_api.guards.selftest import SelftestStatus
from vectapilot_api.health import CheckResult
from vectapilot_api.intents.policy import BusinessType
from vectapilot_api.log import JsonFormatter
from vectapilot_api.main import create_app
from vectapilot_api.retrieval.router import get_search_service
from vectapilot_api.staff.queue import FAIR_FALLBACK
from vectapilot_api.surfaces import surface_routers
from vectapilot_api.tools.config import ToolName
from vectapilot_api.ui.pages import UiFiles
from vectapilot_api.widget.messages import STORE_FAILED
from vectapilot_api.widget.models import WidgetConfigResponse

MARK: Final = "zq7canary4e1b"
"""Free text with no PII shape: found anywhere, it means customer text reached a log."""
PHONE: Final = "+91 00000 20777"
EMAIL: Final = "m7.canary@example.com"
CANARY: Final = f"note {MARK}: call {PHONE} or write to {EMAIL}"
PII_PARTS: Final = ("00000 20777", "0000020777", EMAIL)
"""The phone (spaced, and as bare digits) and the e-mail: what PR 3's masking must remove."""
FORCED: Final = f"forced failure: {CANARY}"
"""Every forced exception's message."""

ASGI_ERROR: Final = "Exception in ASGI application"
CLIENT_LOGGERS: Final = ("httpx2",)
"""The test client's own loggers: they log the request URL on the *client* side, not the API."""
BUSINESS: Final = "clinic-a"
Kind = Literal["success", "refusal", "forced"]
KINDS: Final[tuple[Kind, ...]] = ("success", "refusal", "forced")


def parts_in(line: str) -> list[str]:
    """Every canary part in `line`, as written or URL-decoded (an access line or a URL)."""
    seen = (line, unquote_plus(line))
    return sorted({part for part in (MARK, *PII_PARTS) if any(part in text for text in seen)})


# ── The server's own lines, as uvicorn writes them ───────────────────────────────────────────


class Server:
    """What uvicorn does around the app, for logging only: one access line per request (with the
    query string, which `DropQueryString` cuts) and, when an exception escapes, its error line
    with `exc_info` (`h11_impl.run_asgi`). The exception is re-raised for `TestClient`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500

        async def sending(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, sending)
        except BaseException as exc:
            logging.getLogger("uvicorn.error").error(f"{ASGI_ERROR}\n", exc_info=exc)
            raise
        finally:
            path = quote(scope["path"])
            if scope["query_string"]:
                path += "?" + scope["query_string"].decode("ascii")
            client = scope.get("client")
            logging.getLogger("uvicorn.access").info(
                '%s - "%s %s HTTP/%s" %d',
                # As uvicorn passes it (`get_client_addr`): the peer, which `AccessLine` replaces
                # with `-` (N5: the IP-peer run below gives it a real address).
                "-" if client is None else f"{client[0]}:{client[1]}",
                scope["method"],
                path,
                scope["http_version"],
                status,
            )


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@dataclass
class Exchange:
    """One request on one app: `started` runs after startup (state set by the lifespan is
    replaced there, as the route tests do), `send` makes the request."""

    app: FastAPI
    send: Callable[[TestClient], httpx2.Response]
    status: int
    started: Callable[[FastAPI], None] = field(default=lambda app: None)


@dataclass
class Logged:
    response: httpx2.Response
    lines: list[str]
    """Every line but the server's escaped-exception line, formatted by the app's formatter."""
    server_errors: list[str]
    access: list[str]
    """The server's access lines (also in `lines`)."""
    records: list[logging.LogRecord]
    """The raw records behind every line (for the detector's own positive control only)."""


TESTCLIENT_PEER: Final = ("testclient", 50000)
"""The TestClient's own peer: no IP address, so no network key (ledger N5)."""


def run(
    exchange: Exchange,
    *,
    peer: tuple[str, int] = TESTCLIENT_PEER,
    hasher: ClientHasher | None = None,
) -> Logged:
    """`exchange` on its app, its records captured. `peer` is the ASGI scope's client; `hasher`
    replaces the app's (after the exchange's own state) so a test knows every key it made."""
    root = logging.getLogger()
    [handler] = root.handlers  # `configure_logging`'s, installed by `create_app`
    formatter = handler.formatter
    assert isinstance(formatter, RedactingJsonFormatter)  # the app's own (PR 3)
    capture = Capture()
    root.addHandler(capture)
    try:
        with TestClient(
            Server(exchange.app),
            raise_server_exceptions=False,
            headers={"User-Agent": CANARY},
            client=peer,
        ) as client:
            exchange.started(exchange.app)
            if hasher is not None:
                exchange.app.state.client_hasher = hasher
            response = exchange.send(client)
    finally:
        root.removeHandler(capture)
    records = [r for r in capture.records if not r.name.startswith(CLIENT_LOGGERS)]
    escaped = [r for r in records if r.name == "uvicorn.error" and ASGI_ERROR in r.getMessage()]
    return Logged(
        response,
        [formatter.format(r) for r in records if r not in escaped],
        [formatter.format(r) for r in escaped],
        [formatter.format(r) for r in records if r.name == "uvicorn.access"],
        records,
    )


def raising(*args: Any, **kwargs: Any) -> NoReturn:
    raise RuntimeError(FORCED)


# ── The app, as production configures it (every folder set), on stand-ins ────────────────────


@pytest.fixture(scope="module")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    return make_settings(
        tools_config_dir=SANDBOX_DIR,
        extraction_config_dir=EXTRACTION_DIR,
        corpus_dir=CORPUS_DIR,
        guard_config_dir=sample_guard_dir(tmp_path_factory.mktemp("canary") / "guard"),
        widget_config_dir=WIDGET_DIR,  # M8 PR 1
        public_origin=ORIGIN,
        ui_dir=write_ui(tmp_path_factory.mktemp("ui") / "ui"),  # M8 PR 2b
        log_level="INFO",
    )


@pytest.fixture(autouse=True)
def registered(monkeypatch: pytest.MonkeyPatch) -> None:
    async def business_exists(self: Database, business_id: str) -> bool:
        return True

    monkeypatch.setattr(Database, "business_exists", business_exists)
    # The startup self-test on the answer-key stand-in, never H1: a half-written H1 must not turn
    # this hard gate red for a reason that is not a leak (diego's PR 1 review).
    use_answer_key_selftest(monkeypatch)


Builder = Callable[[Kind, Settings, pytest.MonkeyPatch], Exchange]


def get(path: str) -> Callable[[TestClient], httpx2.Response]:
    return lambda client: client.get(path, params={"note": CANARY})


def post_text(path: str) -> Callable[[TestClient], httpx2.Response]:
    return lambda client: client.post(path, content=CANARY.encode())


async def failing_endpoint() -> dict[str, str]:
    raise RuntimeError(FORCED)


def healthz(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    if kind == "forced":
        # The endpoint itself fails (it reads no input, so there is nothing deeper to break).
        # FastAPI builds an included route's handler from the route's endpoint per app, so the
        # endpoint is replaced before the app is built.
        [route] = [
            r for r in health.router.routes if isinstance(r, APIRoute) and r.path == "/healthz"
        ]
        monkeypatch.setattr(route, "endpoint", failing_endpoint)
    app = create_app(settings)
    if kind == "refusal":
        return Exchange(app, post_text("/healthz"), 405)
    return Exchange(app, get("/healthz"), 500 if kind == "forced" else 200)


def readyz(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    app = create_app(settings)
    if kind == "refusal":  # the real checks: Postgres and Redis are unreachable (port 1)
        return Exchange(app, get("/readyz"), 503)

    async def ok() -> CheckResult:
        return CheckResult("ok", ok=True)

    async def broken() -> CheckResult:
        raise RuntimeError(FORCED)

    check = broken if kind == "forced" else ok
    app.dependency_overrides[health.get_readiness_checks] = lambda: {"postgres": check}
    return Exchange(app, get("/readyz"), 503 if kind == "forced" else 200)


def docs_page(path: str, function: str) -> Builder:
    def build(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
        app = create_app(settings)
        if kind == "refusal":
            return Exchange(app, post_text(path), 405)
        if kind == "forced":
            if function == "openapi":
                monkeypatch.setattr(app, "openapi", raising)
            else:
                monkeypatch.setattr(f"fastapi.applications.{function}", raising)
            return Exchange(app, get(path), 500)
        return Exchange(app, get(path), 200)

    return build


KB_DOCUMENT: Final = f"# Opening hours\n\nWe are open 9 to 5. {CANARY}\n".encode()


def kb_documents(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    app, store, _, _ = build_kb(settings, monkeypatch)
    content_type = "application/json" if kind == "refusal" else "text/markdown"
    if kind == "forced":
        store.fail = RuntimeError(FORCED)

    def send(client: TestClient) -> httpx2.Response:
        headers = {BUSINESS_HEADER: BUSINESS, "Content-Type": content_type}
        return client.post(
            "/v1/kb/documents", content=KB_DOCUMENT, params=KB_PARAMS, headers=headers
        )

    return Exchange(app, send, {"success": 201, "refusal": 415, "forced": 500}[kind])


def kb_reindex(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    app, store, _, _ = build_kb(settings, monkeypatch)
    if kind == "forced":
        store.fail = RuntimeError(FORCED)
    business = f"Not-A-Business {MARK}" if kind == "refusal" else BUSINESS

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/kb/reindex", params={"note": CANARY}, headers={BUSINESS_HEADER: business}
        )

    return Exchange(app, send, {"success": 200, "refusal": 400, "forced": 500}[kind])


def search_app(settings: Settings, kind: Kind, provider: CitingProvider | None = None) -> FastAPI:
    hits = {BUSINESS: [hit(f"We are open 9 to 5. {CANARY}", 0.9)]}
    search = build_search(hits, raises=RuntimeError(FORCED) if kind == "forced" else None)
    app = create_app(settings)
    app.dependency_overrides[get_search_service] = lambda: search.service
    answer = answer_service(search, provider or CitingProvider(answer=f"Open 9 to 5. {CANARY}"))
    app.dependency_overrides[get_answer_service] = lambda: answer
    return app


def kb_search(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    params = {"q": CANARY, "k": "0" if kind == "refusal" else "5"}

    def send(client: TestClient) -> httpx2.Response:
        return client.get("/v1/kb/search", params=params, headers={BUSINESS_HEADER: BUSINESS})

    status = {"success": 200, "refusal": 422, "forced": 500}[kind]
    return Exchange(search_app(settings, kind), send, status)


def answer(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    question = CANARY * 60 if kind == "refusal" else CANARY  # over 2,000 characters: a 422

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/answer",
            json={"question": question},
            params={"note": CANARY},
            headers={BUSINESS_HEADER: BUSINESS},
        )

    status = {"success": 200, "refusal": 422, "forced": 500}[kind]
    return Exchange(search_app(settings, kind), send, status)


def step_and_tool_loop(result: TurnOutcome) -> TurnLoop:
    """A stand-in for `run_turn` (not a loop) for the success path: it asks the step model once,
    then runs one read tool with the canary as its argument, so the agent gateway's `llm_call`
    record and the executor's `tool_call` record are written with customer text in play."""

    async def loop(
        message: str, *, step_model: StepModel, tools: ToolRunner, limits: LoopLimits
    ) -> TurnOutcome:
        await step_model.next_step(Transcript(message))
        await tools.run(ToolName.ORDER_STATUS, {"order_id": CANARY})  # invalid_arguments
        return result

    return loop


def agent(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The service's own records on M5's route (guards off, as every pre-M7 route test runs); the
    # guarded route's `guard` record is metadata only by construction (`GuardRecord`), and
    # tests/guards/test_agent_route.py checks its lines hold no message text.
    unguarded = settings.model_copy(update={"guard_routes": "off"})
    app = create_app(unguarded, agent_provider=FakeProvider())
    reply = TurnReply(f"Noted: {CANARY}")
    loop = {
        "success": step_and_tool_loop(reply),
        "refusal": canned_loop(reply),  # refused before the loop
        "forced": canned_loop(RuntimeError(FORCED)),
    }[kind]
    # The shop's executor over a scripted connection (one result: the audit row's insert), so the
    # tool call is refused, audited and returns, and the turn replies.
    shop = build_profile(ScriptedSource([[]]), RETAIL, BusinessType.RETAIL)
    service = AgentService(
        {**ALL, shop.business_id: shop},
        gateway=gateway_for(BlockCheckingProvider([reply_json(f"Noted: {CANARY}")])),
        store=RecordingStore(),
        answers=CannedAnswers(),
        limits=LoopLimits(max_steps=4),
        turn_timeout_s=35.0,
        loop=loop,
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    customer = f"Not A Ref {MARK}" if kind == "refusal" else "cust-001"

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/agent",
            json={"message": CANARY, "customer_ref": customer},
            params={"note": CANARY},
            headers={BUSINESS_HEADER: "corner-shop"},
        )

    # The forced exception is the service's own `agent_error` hand-off, a 200 (never a 5xx).
    return Exchange(app, send, 422 if kind == "refusal" else 200)


def confirm(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # Guarded (M7 PR 6, G15): the limiter pre-check runs first, on the fake (a dead Redis here),
    # and writes its `guard` record before the service.
    app = create_app(settings, limiter=FakeLimiter())
    # The success path on the route's stand-in; the refusal (an unknown business: no tools) and
    # the bug on the real service over a scripted connection, so its own `tool_call` record runs.
    service: object = {
        "success": StandIn(EXECUTED),
        "refusal": ConfirmService(ScriptedSource(), {}),
        "forced": ConfirmService(ScriptedSource([RuntimeError(FORCED)]), {"paws-and-co": PAWS}),
    }[kind]

    def started(app: FastAPI) -> None:
        app.state.confirm_service = service

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            CONFIRM_PATH,
            json={"customer_ref": "cust-001", "confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
            params={"note": CANARY},
            headers={BUSINESS_HEADER: "paws-and-co"},
        )

    return Exchange(app, send, {"success": 200, "refusal": 404, "forced": 500}[kind], started)


EXTRACTION_PDF: Final = pdf(
    [line.replace("Asha Rao", f"Asha {MARK}") for line in REFERRAL_LINES] + [f"Note: {CANARY}"]
)


def extractions(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    answer = with_changes(
        REFERRAL_ANSWER, patient_name=(f"Asha {MARK}", f"Patient name: Asha {MARK}")
    )
    provider = FakeProvider([reply(referral(), answer)])
    store = ExtractionStore(error=RuntimeError(FORCED) if kind == "forced" else None)
    # M7 PR 6-7: its limits on the fake, then the document screen on a no-hit stand-in matcher
    # (not H1), so the success path reaches the store and the screen's `guard` record is logged.
    app = create_app(settings, limiter=FakeLimiter(), matcher=LookupMatcher())

    def started(app: FastAPI) -> None:
        app.state.extraction_service = ExtractionService(
            FieldExtractor(gateway_on(provider)), route=accept_everything
        )
        app.state.extraction_store = store

    def send(client: TestClient) -> httpx2.Response:
        content_type = "text/plain" if kind == "refusal" else "application/pdf"
        return client.post(
            "/v1/extractions",
            content=EXTRACTION_PDF,
            params={"kind": "referral_letter"},
            headers={BUSINESS_HEADER: SUNRISE_ID, "Content-Type": content_type},
        )

    status = {"success": 201, "refusal": 415, "forced": 500}[kind]
    return Exchange(app, send, status, started)


# ── M8 PR 1: the session routes, on `ScriptedDatabase` and the fake limiter ─────────────────

WIDGET_BUSINESS: Final = "paws-and-co"
SAME_ORIGIN: Final = {"origin": ORIGIN}


def session_app(
    settings: Settings, script: list[list[Any] | BaseException]
) -> tuple[FastAPI, Callable[[FastAPI], None]]:
    """The app on the fake limiter, and the `started` hook that gives it a database answering
    `script` (each statement takes the next item; the queue's local settings take none)."""

    def started(app: FastAPI) -> None:
        connection = ScriptedConnection(list(script), fixed=LOCAL_SETTINGS)
        app.state.database = ScriptedDatabase(connection)

    return create_app(settings, limiter=FakeLimiter()), started


def widget_config(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    if kind == "forced":
        monkeypatch.setattr(WidgetConfigResponse, "of", raising)
    app, started = session_app(settings, [])
    business = f"no-{MARK}" if kind == "refusal" else WIDGET_BUSINESS
    status = {"success": 200, "refusal": 404, "forced": 500}[kind]
    return Exchange(app, get(f"/v1/widget/{business}/config"), status, started)


def widget_sessions(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    script: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[inserted()]]
    )
    app, started = session_app(settings, script)
    body: dict[str, str] = {"business_id": WIDGET_BUSINESS, "ui_language": "en"}
    if kind == "refusal":
        body["note"] = CANARY  # a closed body: the 422 echoes nothing

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/widget/sessions", json=body, params={"note": CANARY}, headers=SAME_ORIGIN
        )

    return Exchange(app, send, {"success": 201, "refusal": 422, "forced": 500}[kind], started)


def widget_session(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    script: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[customer_row()], [object()]]
    )
    app, started = session_app(settings, script)
    token = f"{MARK}.{CANARY}" if kind == "refusal" else TOKEN

    def send(client: TestClient) -> httpx2.Response:
        return client.delete(
            "/v1/widget/session",
            params={"note": CANARY},
            headers={"authorization": f"Bearer {token}"},
        )

    return Exchange(app, send, {"success": 204, "refusal": 401, "forced": 500}[kind], started)


def staff_login(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    used = SimpleNamespace(
        business_id=WIDGET_BUSINESS,
        staff_id=uuid4(),
        token_sha256=token_sha256(TOKEN),
        enabled=True,
    )
    script: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[used], [inserted()]]
    )
    app, started = session_app(settings, script)
    token = CANARY if kind == "refusal" else TOKEN

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/staff/login", json={"token": token}, params={"note": CANARY}, headers=SAME_ORIGIN
        )

    return Exchange(app, send, {"success": 204, "refusal": 401, "forced": 500}[kind], started)


def staff_logout(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    script: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[staff_row()], [object()]]
    )
    app, started = session_app(settings, script)
    origin = {} if kind == "refusal" else SAME_ORIGIN  # no Origin: S5's 403

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/staff/logout",
            params={"note": CANARY},
            headers={**origin, "cookie": f"{STAFF_COOKIE}={TOKEN}"},
        )

    return Exchange(app, send, {"success": 204, "refusal": 403, "forced": 500}[kind], started)


def staff_me(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    script: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[staff_row()]]
    )
    app, started = session_app(settings, script)
    cookie = {} if kind == "refusal" else {"cookie": f"{STAFF_COOKIE}={TOKEN}"}

    def send(client: TestClient) -> httpx2.Response:
        return client.get("/v1/staff/me", params={"note": CANARY}, headers=cookie)

    return Exchange(app, send, {"success": 200, "refusal": 401, "forced": 500}[kind], started)


STAFF_ID_PATH: Final = f"/v1/staff/handoffs/{STAFF_HANDOFF_ID}"
STAFF_COOKIE_HEADER: Final = {"cookie": f"{STAFF_COOKIE}={TOKEN}"}


def staff_route(
    kind: Kind,
    settings: Settings,
    found: list[Any],
    send: Callable[[TestClient], httpx2.Response],
    statuses: tuple[int, int],
    then: tuple[list[Any], ...] = (),
) -> Exchange:
    """M8 PR 3a's queue routes: the staff lookup, then the route's statement (`found`, and on
    success the statements `then` answers), or a forced exception from it that escapes (a store
    error that is not a database or timeout error, as on every session route)."""
    script: list[list[Any] | BaseException] = [[staff_row()]]
    if kind == "forced":
        script.append(RuntimeError(FORCED))
    else:
        script += [found, *(then if kind == "success" else ())]
    app, started = session_app(settings, script)
    success, refusal = statuses
    status = {"success": success, "refusal": refusal, "forced": 500}[kind]
    return Exchange(app, send, status, started)


def staff_queue(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The refusal: a cursor that is not one (the 422 echoes nothing; the access line has no query).
    params = {"note": CANARY, **({"cursor": CANARY} if kind == "refusal" else {})}

    def send(client: TestClient) -> httpx2.Response:
        return client.get("/v1/staff/handoffs", params=params, headers=STAFF_COOKIE_HEADER)

    # The page and its marks (none) are one statement since N5's cost redesign; the burst last.
    counts: tuple[list[Any], ...] = ([urgent_row()], [unscreened_row()], [burst_row()])
    return staff_route(kind, settings, [page_item_row()], send, (200, 422), counts)


def staff_detail(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The canary is the stored masked message and guidance (sent to staff, never logged), and the
    # session's action is read after the hand-off; the refusal is an unknown id (the one 404).
    stored = staff_detail_row(message_masked=CANARY, guidance_shown=[CANARY])
    found = [] if kind == "refusal" else [stored]

    def send(client: TestClient) -> httpx2.Response:
        return client.get(STAFF_ID_PATH, params={"note": CANARY}, headers=STAFF_COOKIE_HEADER)

    return staff_route(kind, settings, found, send, (200, 404), ([staff_action_row()],))


def staff_claim(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    origin = {} if kind == "refusal" else SAME_ORIGIN  # no Origin: S5's 403

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            f"{STAFF_ID_PATH}/claim",
            params={"note": CANARY},
            headers={**origin, **STAFF_COOKIE_HEADER},
        )

    return staff_route(kind, settings, [staff_item_row(status="claimed")], send, (200, 403))


def staff_resolve(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The canary is the staff reply (stored, never logged); the refusal a closed body naming one
    # more field (the 422 echoes nothing).
    body = {
        "seen_count": 1,
        "label": "needed",
        "reply": CANARY,
        **({"note": CANARY} if kind == "refusal" else {}),
    }

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            f"{STAFF_ID_PATH}/resolve",
            json=body,
            params={"note": CANARY},
            headers={**SAME_ORIGIN, **STAFF_COOKIE_HEADER},
        )

    return staff_route(kind, settings, [staff_item_row(status="resolved")], send, (200, 422))


# ── M8 PR 3b: extraction review and the admin upload ─────────────────────────────────────────

REVIEW_PATH: Final = f"/v1/staff/extractions/{STAFF_EXTRACTION_ID}"


def staff_reviews(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The refusal: a cursor that is not one (the 422 echoes nothing; the access line has no query).
    params = {"note": CANARY, **({"cursor": CANARY} if kind == "refusal" else {})}

    def send(client: TestClient) -> httpx2.Response:
        return client.get("/v1/staff/extractions", params=params, headers=STAFF_COOKIE_HEADER)

    return staff_route(kind, settings, [staff_review_row()], send, (200, 422))


def staff_extraction(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The canary is a stored value and span (document text, sent to staff, never logged); the
    # refusal an unknown id (the one 404).
    found = [] if kind == "refusal" else [staff_extraction_row()]
    fields = [staff_field_row(value=CANARY, span=CANARY[:40])]

    def send(client: TestClient) -> httpx2.Response:
        return client.get(REVIEW_PATH, params={"note": CANARY}, headers=STAFF_COOKIE_HEADER)

    return staff_route(kind, settings, found, send, (200, 404), (fields,))


def staff_decision(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # The canary is the corrected value (stored, never logged); the refusal a closed body naming
    # one more field (the 422 echoes nothing).
    value = CANARY[:200]
    body = {"decision": "corrected", "value": value}
    if kind == "refusal":
        body["note"] = CANARY

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            f"{REVIEW_PATH}/fields/pet_name/decisions",
            json=body,
            params={"note": CANARY},
            headers={**SAME_ORIGIN, **STAFF_COOKIE_HEADER},
        )

    stored = [staff_decision_row(value=value)]
    return staff_route(kind, settings, stored, send, (201, 422))


def staff_upload(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # As `extractions` (the same PDF, model reply and stand-ins), through an admin's session of
    # the business with the kind; the refusal is a body that is not a PDF (S5's 415, first).
    answer = with_changes(
        REFERRAL_ANSWER, patient_name=(f"Asha {MARK}", f"Patient name: Asha {MARK}")
    )
    provider = FakeProvider([reply(referral(), answer)])
    store = ExtractionStore(error=RuntimeError(FORCED) if kind == "forced" else None)
    app = create_app(settings, limiter=FakeLimiter(), matcher=LookupMatcher())
    admin = staff_row(business_id=SUNRISE_ID, token_sha256=token_sha256(OTHER_TOKEN), role="admin")

    def started(app: FastAPI) -> None:
        app.state.database = ScriptedDatabase(ScriptedConnection([[admin]]))
        app.state.extraction_service = ExtractionService(
            FieldExtractor(gateway_on(provider)), route=accept_everything
        )
        app.state.extraction_store = store

    def send(client: TestClient) -> httpx2.Response:
        content_type = "text/plain" if kind == "refusal" else "application/pdf"
        return client.post(
            "/v1/staff/extractions",
            content=EXTRACTION_PDF,
            params={"kind": "referral_letter"},
            headers={
                **SAME_ORIGIN,
                "cookie": f"{STAFF_COOKIE}={OTHER_TOKEN}",
                "Content-Type": content_type,
            },
        )

    status = {"success": 201, "refusal": 415, "forced": 500}[kind]
    return Exchange(app, send, status, started)


# ── M9 PR 6: the admin metrics ────────────────────────────────────────────────────────────────


def staff_metrics(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # An admin's session, then PR 4's reader on the scripted connection (its timeout, then five
    # empty reads: the body holds counts only). The refusal is a window the route does not offer
    # (the closed 422 echoes nothing); the forced exception is the reader's first statement
    # failing with an error that is neither a database nor a timeout error, so it escapes.
    script: list[list[Any] | BaseException] = [[staff_row(role="admin")]]
    if kind == "forced":
        script.append(RuntimeError(FORCED))
    elif kind == "success":
        script += [[], [], [], [], [], []]
    app, started = session_app(settings, script)
    params = {"note": CANARY, **({"window": CANARY} if kind == "refusal" else {})}

    def send(client: TestClient) -> httpx2.Response:
        return client.get("/v1/staff/metrics", params=params, headers=STAFF_COOKIE_HEADER)

    return Exchange(app, send, {"success": 200, "refusal": 422, "forced": 500}[kind], started)


BEARER: Final = {"authorization": f"Bearer {TOKEN}"}


def widget_messages(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # M8 PR 2: the canary is the message itself. The guarded pipeline runs on the registered seams
    # (a stub H1 fails closed into an urgent `guard_error` hand-off for this health business), and
    # the hand-off store writes the masked text: the store's parameters never reach a log line. The
    # refusal is a closed body naming one more field (the 422 echoes nothing). The forced exception
    # is the store's, after the turn: never a 5xx (S8), logged as `widget_store_failed` with the
    # class name only.
    store: list[Any] | BaseException = (
        RuntimeError(FORCED) if kind == "forced" else [stored_row(count=1)]
    )
    app, started = session_app(settings, [[customer_row()], store, []])
    body = {"message": CANARY, **({"note": CANARY} if kind == "refusal" else {})}

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/widget/messages", json=body, params={"note": CANARY}, headers=BEARER
        )

    return Exchange(app, send, 422 if kind == "refusal" else 200, started)


def widget_handoffs(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # "Talk to a person": no body. The refusal is a token holding the canary (the one 401, before
    # any lookup); the forced exception is the store's, `{id: null, queued: false}`, never a 5xx.
    press: list[Any] | BaseException = (
        RuntimeError(FORCED) if kind == "forced" else [stored_row("normal")]
    )
    app, started = session_app(settings, [[customer_row()], press])
    token = f"{MARK}.{CANARY}" if kind == "refusal" else TOKEN

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/widget/handoffs",
            params={"note": CANARY},
            headers={"authorization": f"Bearer {token}"},
        )

    return Exchange(app, send, 401 if kind == "refusal" else 200, started)


def widget_handoff_status(
    kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Exchange:
    # The refusal is another session's (or an unknown) hand-off, the one 404. A forced exception
    # that is neither a database nor a timeout error escapes, as on every session route.
    state = SimpleNamespace(
        id=HANDOFF_ID,
        status="open",
        reply=None,
        replied_at=None,
        priority="normal",
        reason="customer_asked",
    )
    reads: dict[Kind, list[Any] | BaseException] = {
        "success": [state],
        "refusal": [],
        "forced": RuntimeError(FORCED),
    }
    read = reads[kind]
    app, started = session_app(settings, [[customer_row()], read])

    def send(client: TestClient) -> httpx2.Response:
        return client.get(
            f"/v1/widget/handoffs/{HANDOFF_ID}", params={"note": CANARY}, headers=BEARER
        )

    return Exchange(app, send, {"success": 200, "refusal": 404, "forced": 500}[kind], started)


WIDGET_CONFIRM_PATH: Final = f"/v1/widget/actions/{HANDOFF_ID}/confirm"


def widget_confirm(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # PR 2b: guarded, the confirm route's limiter pre-check on the fake first. The success path on
    # the confirm route's stand-in; the refusal a closed body naming one more field (the 422
    # echoes nothing); the bug on the real service over a scripted connection (its own
    # `tool_call` record runs), escaping as on the confirm route.
    service: object = {
        "success": StandIn(EXECUTED),
        "refusal": StandIn(EXECUTED),
        "forced": ConfirmService(ScriptedSource([RuntimeError(FORCED)]), {WIDGET_BUSINESS: PAWS}),
    }[kind]
    app, session_started = session_app(settings, [[customer_row()]])

    def started(app: FastAPI) -> None:
        session_started(app)
        app.state.confirm_service = service

    body = {"confirm_token": "Q7zx9TOKENtokenTOKEN_-"}
    if kind == "refusal":
        body["note"] = CANARY

    def send(client: TestClient) -> httpx2.Response:
        return client.post(WIDGET_CONFIRM_PATH, json=body, params={"note": CANARY}, headers=BEARER)

    return Exchange(app, send, {"success": 200, "refusal": 422, "forced": 500}[kind], started)


def widget_feedback(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
    # PR 2b: the refusal is a closed body naming one more field; the forced exception is the
    # turn read's, neither a database nor a timeout error, so it escapes as on every session route.
    row = SimpleNamespace(id=uuid4())
    rated: list[list[Any] | BaseException] = (
        [RuntimeError(FORCED)] if kind == "forced" else [[row], [row]]
    )
    app, started = session_app(settings, [[customer_row()], *rated])
    body = {"trace_id": "7ace" * 8, "rating": "down"}
    if kind == "refusal":
        body["note"] = CANARY

    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            "/v1/widget/feedback", json=body, params={"note": CANARY}, headers=BEARER
        )

    return Exchange(app, send, {"success": 201, "refusal": 422, "forced": 500}[kind], started)


def page(path: str, refused: str, refused_status: int = 404) -> Builder:
    """PR 2b's product page and asset routes, on the TEST-ONLY build (`settings`' `ui_dir`). The
    refusal is a path the build lacks (with the canary in the path: the access line names the
    route's template, G10-S2) or a POST (405); the forced exception is the file lookup's."""

    def build(kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Exchange:
        if kind == "forced":
            monkeypatch.setattr(UiFiles, "file", raising)
        app = create_app(settings)
        if kind == "refusal" and refused_status == 405:
            return Exchange(app, post_text(refused), 405)
        if kind == "refusal":
            return Exchange(app, get(refused), refused_status)
        return Exchange(app, get(path), 500 if kind == "forced" else 200)

    return build


ROUTES: Final[dict[tuple[str, str], Builder]] = {
    ("GET", "/healthz"): healthz,
    ("GET", "/readyz"): readyz,
    ("GET", "/openapi.json"): docs_page("/openapi.json", "openapi"),
    ("GET", "/docs"): docs_page("/docs", "get_swagger_ui_html"),
    ("GET", "/docs/oauth2-redirect"): docs_page(
        "/docs/oauth2-redirect", "get_swagger_ui_oauth2_redirect_html"
    ),
    ("GET", "/redoc"): docs_page("/redoc", "get_redoc_html"),
    ("POST", "/v1/kb/documents"): kb_documents,
    ("POST", "/v1/kb/reindex"): kb_reindex,
    ("GET", "/v1/kb/search"): kb_search,
    ("POST", "/v1/answer"): answer,
    ("POST", "/v1/agent"): agent,
    ("POST", "/v1/agent/actions/{action_id}/confirm"): confirm,
    ("POST", "/v1/extractions"): extractions,
    ("GET", "/v1/widget/{business_id}/config"): widget_config,
    ("POST", "/v1/widget/sessions"): widget_sessions,
    ("DELETE", "/v1/widget/session"): widget_session,
    ("POST", "/v1/widget/messages"): widget_messages,
    ("POST", "/v1/widget/handoffs"): widget_handoffs,
    ("GET", "/v1/widget/handoffs/{handoff_id}"): widget_handoff_status,
    ("POST", "/v1/widget/actions/{action_id}/confirm"): widget_confirm,
    ("POST", "/v1/widget/feedback"): widget_feedback,
    ("POST", "/v1/staff/login"): staff_login,
    ("POST", "/v1/staff/logout"): staff_logout,
    ("GET", "/v1/staff/me"): staff_me,
    ("GET", "/v1/staff/handoffs"): staff_queue,
    ("GET", "/v1/staff/handoffs/{handoff_id}"): staff_detail,
    ("POST", "/v1/staff/handoffs/{handoff_id}/claim"): staff_claim,
    ("POST", "/v1/staff/handoffs/{handoff_id}/resolve"): staff_resolve,
    ("GET", "/v1/staff/extractions"): staff_reviews,
    ("GET", "/v1/staff/extractions/{extraction_id}"): staff_extraction,
    ("POST", "/v1/staff/extractions/{extraction_id}/fields/{field}/decisions"): staff_decision,
    ("POST", "/v1/staff/extractions"): staff_upload,
    ("GET", "/v1/staff/metrics"): staff_metrics,
    ("GET", "/widget/{business_id}"): page(f"/widget/{WIDGET_BUSINESS}", f"/widget/no-{MARK}"),
    ("GET", "/staff/"): page("/staff/", "/staff/", 405),
    ("GET", "/staff/{page}"): page("/staff/login", f"/staff/{MARK}"),
    ("GET", "/_next/static/{asset:path}"): page(SCRIPT_PATH, f"/_next/static/chunks/{MARK}.js"),
    ("GET", "/icon.svg"): page("/icon.svg", "/icon.svg", 405),
}
ESCAPES: Final = frozenset(
    {
        ("GET", "/healthz"),
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/redoc"),
        ("POST", "/v1/kb/documents"),
        ("POST", "/v1/kb/reindex"),
        ("GET", "/v1/kb/search"),
        ("POST", "/v1/answer"),
        ("POST", "/v1/agent/actions/{action_id}/confirm"),
        ("POST", "/v1/extractions"),
        ("GET", "/v1/widget/{business_id}/config"),
        ("POST", "/v1/widget/sessions"),
        ("DELETE", "/v1/widget/session"),
        ("GET", "/v1/widget/handoffs/{handoff_id}"),
        ("POST", "/v1/widget/actions/{action_id}/confirm"),
        ("POST", "/v1/widget/feedback"),
        ("POST", "/v1/staff/login"),
        ("POST", "/v1/staff/logout"),
        ("GET", "/v1/staff/me"),
        ("GET", "/v1/staff/handoffs"),
        ("GET", "/v1/staff/handoffs/{handoff_id}"),
        ("POST", "/v1/staff/handoffs/{handoff_id}/claim"),
        ("POST", "/v1/staff/handoffs/{handoff_id}/resolve"),
        ("GET", "/v1/staff/extractions"),
        ("GET", "/v1/staff/extractions/{extraction_id}"),
        ("POST", "/v1/staff/extractions/{extraction_id}/fields/{field}/decisions"),
        ("POST", "/v1/staff/extractions"),
        ("GET", "/v1/staff/metrics"),
        ("GET", "/widget/{business_id}"),
        ("GET", "/staff/"),
        ("GET", "/staff/{page}"),
        ("GET", "/_next/static/{asset:path}"),
        ("GET", "/icon.svg"),
    }
)
"""The routes whose forced exception escapes the app (a 500, written by the server's error line):
34 of them (M7's 11, M8 PR 1's 6, PR 2a's hand-off status, PR 2b's widget confirm, feedback and 5
page routes, PR 3a's 4 queue routes, PR 3b's 4 review and upload routes, M9 PR 6's metrics), so
G10-S1 has 34 cases. `/readyz`
turns it into a failed check and `/v1/agent` into its `agent_error` hand-off. A session route
turns only a database or timeout error into its typed 503; anything else escapes, as here. PR 2's
message route and "talk to a person" turn a failed store into `queued: false` (S8, S14), so their
forced exception is a 200 with a `widget_store_failed` warning, never an escape."""

PATH_CASES: Final[dict[str, tuple[str, int]]] = {
    "confirm action id": (f"/v1/agent/actions/{CANARY}/confirm", 422),
    "unknown route": (f"/v1/{CANARY}", 404),
}
"""G10-S2: customer text in the URL path, and the status each request gets: a malformed
`{action_id}` is a 422 (`uuid_parsing`, naming the location only), an unknown route a 404."""


def cases() -> list[Any]:
    return [
        pytest.param(route, kind, id=f"{route[0]} {route[1]} {kind}")
        for route in ROUTES
        for kind in KINDS
    ]


# ── The tests ────────────────────────────────────────────────────────────────────────────────


def test_every_route_of_the_app_has_its_canary_paths(settings: Settings) -> None:
    app = create_app(settings)
    schema = app.openapi()["paths"]
    routes = {(method.upper(), path) for path, item in schema.items() for method in item}
    routes |= {("GET", r.path) for r in app.routes if isinstance(r, Route)}  # docs, openapi
    # The routers `create_app` includes, read directly: a route with `include_in_schema=False`
    # is missing from the schema, and FastAPI wraps included routers so `app.routes` hides it.
    # M10 PR 9: `surfaces` holds them; unset (as here) mounts every one.
    routers = list(surface_routers(None))
    # health, kb, search, answer, actions, agent, extraction, widget, widget messages (PR 2a),
    # widget confirm and widget feedback (PR 2b), staff, the staff hand-off queue (PR 3a),
    # extraction review (PR 3b), the admin metrics (M9 PR 6), and the product pages (PR 2b), split
    # by M10 PR 9 into the widget's, the dashboard's and the assets
    assert len(routers) == len(set(map(id, routers))) == 18
    assert not [r for r in vars(main).values() if isinstance(r, APIRouter)]  # none left in main
    routes |= {
        (method, route.path)
        for router in routers
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }

    assert routes == ROUTES.keys()
    assert ROUTES.keys() >= ESCAPES and len(ESCAPES) == 34
    # The startup self-test ran on the answer-key stand-in (the autouse fixture), not on H1.
    assert app.state.guard_selftest.status is SelftestStatus.PASSED


@pytest.mark.parametrize(("route", "kind"), cases())
def test_no_log_line_holds_the_canary(
    route: tuple[str, str], kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange = ROUTES[route](kind, settings, monkeypatch)

    logged = run(exchange)

    assert logged.response.status_code == exchange.status, logged.response.text
    assert logged.lines, "no line at all: the capture is broken"  # the access line, at least
    assert [(line, parts_in(line)) for line in logged.lines if parts_in(line)] == []
    assert bool(logged.server_errors) == (kind == "forced" and route in ESCAPES)


@pytest.mark.parametrize("route", sorted(ESCAPES), ids=" ".join)
def test_the_servers_error_line_holds_no_canary(
    route: tuple[str, str], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged = run(ROUTES[route]("forced", settings, monkeypatch))

    [line] = logged.server_errors
    exception = json.loads(line)["exception"]
    # The positive control: the forced exception's line, with its class name and its frames.
    assert ASGI_ERROR in json.loads(line)["message"]
    assert exception.startswith("Traceback (most recent call last):\n  File ")
    assert exception.endswith("\nRuntimeError")
    assert parts_in(line) == []
    assert "forced failure" not in line  # nothing of the message, canary or not


IP_PEER: Final = ("198.51.100.23", 51000)
"""Ledger N5 (zara S5): a real IP peer (RFC 5737's TEST-NET-2), so the widget routes make a
network key as on a deployed host."""
WIDGET_API_ROUTES: Final = sorted(route for route in ROUTES if route[1].startswith("/v1/widget/"))


class KeptKeys(ClientHasher):
    """A fixed-key hasher that keeps every network key it gave: what the lines are searched for."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: 0.0, salt=lambda size: b"k" * size)
        self.given: list[str] = []

    def network_key(self, business_id: str, host: str | None) -> ClientGroup | None:
        key = super().network_key(business_id, host)
        if key is not None:
            self.given.append(str(key))
        return key


@pytest.mark.parametrize(("route", "kind"), [(r, k) for r in WIDGET_API_ROUTES for k in KINDS])
def test_a_widget_route_from_an_ip_peer_logs_neither_its_network_key_nor_the_address(
    route: tuple[str, str], kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N5 (zara S5): every widget route once from a real IP peer, its keys kept; no line, the
    # server's included, holds the canary, the peer's address or any key made on the request.
    hasher = KeptKeys()
    exchange = ROUTES[route](kind, settings, monkeypatch)

    logged = run(exchange, peer=IP_PEER, hasher=hasher)

    assert logged.response.status_code == exchange.status, logged.response.text
    assert logged.lines, "no line at all: the capture is broken"
    written = [*logged.lines, *logged.server_errors]
    assert [(line, parts_in(line)) for line in written if parts_in(line)] == []
    assert [line for line in written if IP_PEER[0] in line] == []
    assert [line for line in written if any(key in line for key in hasher.given)] == []


def test_the_ip_peer_run_makes_a_key_and_the_access_line_writes_no_client(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The positive control for the cases above: a press made a key on that run, and the server's
    # access record (given the peer as uvicorn gives it) names no client (`AccessLine`).
    hasher = KeptKeys()
    logged = run(
        ROUTES[("POST", "/v1/widget/handoffs")]("success", settings, monkeypatch),
        peer=IP_PEER,
        hasher=hasher,
    )

    assert len(hasher.given) == 1 and len(hasher.given[0]) == 16
    [access] = [record for record in logged.records if record.name == "uvicorn.access"]
    assert isinstance(access.args, tuple) and access.args[0] == "-"  # replaced before capture
    assert logged.access and IP_PEER[0] not in logged.access[0]


@pytest.mark.parametrize(
    "route", [("POST", "/v1/widget/messages"), ("POST", "/v1/widget/handoffs")], ids=" ".join
)
def test_a_widget_store_failing_with_the_canary_logs_its_class_name_only(
    route: tuple[str, str], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # M8 PR 2, the positive control for these two routes' forced cases: the store's failure was
    # reached (and swallowed into `queued: false`, S8, S14), and its one warning names the class.
    logged = run(ROUTES[route]("forced", settings, monkeypatch))

    [record] = [r for r in logged.records if r.getMessage() == STORE_FAILED]
    assert getattr(record, "reason") == "RuntimeError"  # noqa: B009
    assert record.exc_info is None
    body = logged.response.json()
    assert body.get("handoff", body) == {"id": None, "queued": False, "follow_up": False}
    assert logged.server_errors == []


def test_a_queue_page_that_falls_back_logs_its_event_and_no_canary(settings: Settings) -> None:
    # zara's re-review N3: the fallback's one warning (runbook §7.5's trigger) holds no field and
    # no canary: the request's query carries one, and the arrival page's row is the queue's own.
    def send(client: TestClient) -> httpx2.Response:
        return client.get(
            "/v1/staff/handoffs", params={"note": CANARY}, headers=STAFF_COOKIE_HEADER
        )

    script: list[list[Any] | BaseException] = [
        [staff_row()],
        cancelled_at_budget(),
        [page_item_row()],
        [],
        [urgent_row()],
        [unscreened_row()],
        [burst_row()],
    ]
    app, started = session_app(settings, script)

    logged = run(Exchange(app, send, 200, started))

    assert logged.response.status_code == 200, logged.response.text
    assert logged.response.json()["order"] == "arrival"
    [record] = [r for r in logged.records if r.getMessage() == FAIR_FALLBACK]
    assert record.exc_info is None
    assert [(line, parts_in(line)) for line in logged.lines if parts_in(line)] == []
    assert logged.server_errors == []


def masked_everything(text: str) -> str:
    """A stand-in masker, NOT H2: any text that reaches it becomes `[MASKED]`."""
    return "[MASKED]"


@pytest.mark.parametrize(("route", "kind"), cases())
def test_every_line_but_the_servers_own_is_todays_line(
    route: tuple[str, str], kind: Kind, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With H2 written (2026-11-20) the app's formatter masks free text. A line whose free text
    # holds a G6 shape is no longer today's line (the positive control below); the lines these
    # routes write of their own hold none, so each is still today's, byte for byte, and only the
    # server's two lines change. Whatever a masker would do, a metadata record never reaches it
    # (M3's window: `llm_call` and the other records stay byte-identical).
    logged = run(ROUTES[route](kind, settings, monkeypatch))
    [handler] = logging.getLogger().handlers
    app_formatter = handler.formatter
    assert isinstance(app_formatter, RedactingJsonFormatter) and app_formatter.masker is not None
    assert app_formatter.text(f"call {PHONE}") == "call [PHONE]"
    hostile = RedactingJsonFormatter(masked_everything)

    ours = [r for r in logged.records if not r.name.startswith("uvicorn.")]

    assert ours  # startup and shutdown, at least
    for record in ours:
        assert app_formatter.format(record) == JsonFormatter().format(record)
        if record.getMessage() in METADATA_RECORDS:
            assert hostile.format(record) == JsonFormatter().format(record)


def path_exchange(path: str, status: int, settings: Settings) -> Exchange:
    def send(client: TestClient) -> httpx2.Response:
        return client.post(
            path,
            json={"customer_ref": "cust-001", "confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
            params={"note": CANARY},
            headers={BUSINESS_HEADER: "paws-and-co"},
        )

    return Exchange(create_app(settings), send, status)


PATH_TEMPLATES: Final = {
    "confirm action id": "/v1/agent/actions/{action_id}/confirm",
    "unknown route": UNMATCHED,
}


@pytest.mark.parametrize(
    ("path", "status", "template"),
    [(*PATH_CASES[name], PATH_TEMPLATES[name]) for name in PATH_CASES],
    ids=PATH_CASES.keys(),
)
def test_with_the_canary_in_the_path_no_line_holds_it(
    path: str, status: int, template: str, settings: Settings
) -> None:
    logged = run(path_exchange(path, status, settings))

    assert logged.response.status_code == status, logged.response.text
    [access] = logged.access
    # M10 PR 9 (zara's review): the client address is never written, only `-`.
    assert json.loads(access)["message"] == f'- - "POST {template} HTTP/1.1" {status}'
    assert "127.0.0.1" not in access
    assert [(line, parts_in(line)) for line in logged.lines if parts_in(line)] == []
    assert logged.server_errors == []


def test_the_agent_success_path_writes_its_model_and_tool_records(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What the success case above covers: the step model's `llm_call` and the read tool's
    # `tool_call` (its canary argument refused as `invalid_arguments`), and a reply.
    logged = run(agent("success", settings, monkeypatch))

    assert logged.response.json()["kind"] == "reply"
    messages = [json.loads(line)["message"] for line in logged.lines]
    assert {"llm_call", "tool_call", "agent_turn"} <= set(messages)
    [tool_call] = [json.loads(line)["tool_call"] for line in logged.lines if '"tool_call"' in line]
    assert (tool_call["outcome"], tool_call["audited"]) == ("invalid_arguments", True)


def test_the_detector_finds_a_planted_line_and_the_access_line_has_no_query(
    settings: Settings,
) -> None:
    # Positive control: a record carrying the canary in its message, in an extra and in its
    # exception, written inside a request, is found in every part.
    app = create_app(settings)

    async def planted() -> CheckResult:
        try:
            raise RuntimeError(FORCED)
        except RuntimeError:
            logging.getLogger("vectapilot_api").warning(
                "planted %s", CANARY, extra={"note": CANARY}, exc_info=True
            )
        return CheckResult("planted", ok=True)

    app.dependency_overrides[health.get_readiness_checks] = lambda: {"planted": planted}

    logged = run(Exchange(app, get("/readyz"), 200))

    # The detector, on the record as plain JSON (`JsonFormatter`, no redaction): every part.
    [record] = [r for r in logged.records if r.getMessage().startswith("planted ")]
    plain = JsonFormatter().format(record)
    assert {MARK, PHONE.removeprefix("+91 "), EMAIL} <= set(parts_in(plain))
    assert plain.count(MARK) == 3  # message, extra and exception
    # The app's line keeps the free text that has no PII shape (masking is not a free-text
    # filter): the mark stays in the message and the extra, with H2 or without it. The exception
    # is class names and frames only, for every logger (decided 2026-11-18, shesha).
    [found] = [line for line in logged.lines if '"planted ' in line]
    assert found.count(MARK) == 2
    exception = json.loads(found)["exception"]
    assert MARK not in exception and exception.endswith("RuntimeError")
    [access] = [line for line in logged.lines if "/readyz" in line]
    assert "?" not in access and "note" not in access  # the access line has no query
