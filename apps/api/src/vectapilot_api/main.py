"""App factory.

Run locally:  uv run vectapilot-api
Or directly:  uv run uvicorn --factory vectapilot_api.main:create_app
"""

import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from types import MappingProxyType
from typing import Final

from fastapi import FastAPI
from fastapi.telemetry import TelemetryConfig
from redis.asyncio import Redis

from vectapilot_api import __version__
from vectapilot_api.actions.confirm import ConfirmService
from vectapilot_api.actions.pending import PendingActionStore
from vectapilot_api.agent.llm import build_agent_gateway
from vectapilot_api.agent.loop import run_turn
from vectapilot_api.agent.profiles import AgentProfile, build_profiles, business_types
from vectapilot_api.agent.routing import ClassifierRouter, IntentRouter, load_router_model
from vectapilot_api.agent.service import AgentService, AnswerSource, ProposalStore
from vectapilot_api.agent.types import LoopLimits
from vectapilot_api.answer.service import ANSWER_ALIAS, AnswerService, RagConfig
from vectapilot_api.business import HEADER_ENVIRONMENTS
from vectapilot_api.cache.config import (
    load_cache_dir,
    open_store,
    require_cache_url,
    require_uncached,
)
from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    GUARD_OFF_ENVIRONMENTS,
    UNLIMITED_ROLE_ENVIRONMENTS,
    WIDGET_HTTP_ORIGIN_ENVIRONMENTS,
    Settings,
)
from vectapilot_api.db import Database, create_api_engine
from vectapilot_api.deploy.schema import require_schema_head
from vectapilot_api.deployed import (
    require_health_acknowledged,
    require_log_masking,
    require_matcher,
    require_spend_controls,
    require_tools_off,
)
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.factory import build_embedder
from vectapilot_api.embeddings.runner import EmbeddingRunner, batch_deadline_s
from vectapilot_api.extraction.extractor import FieldExtractor, build_extraction_gateway
from vectapilot_api.extraction.files import load_extraction_dir
from vectapilot_api.extraction.service import ExtractionService, page_reader
from vectapilot_api.extraction.store import PostgresExtractionStore
from vectapilot_api.gateway.catalog import load_catalog
from vectapilot_api.gateway.gateway import LLMGateway, build_gateway
from vectapilot_api.gateway.providers.base import Provider
from vectapilot_api.gateway.providers.fake import FakeProvider
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.agent import AgentGuard, read_only_tools
from vectapilot_api.guards.answer import AnswerGuard
from vectapilot_api.guards.budget import (
    BudgetedEmbeddingRunner,
    BudgetedGateway,
    RefusalAsRouterFailure,
    RouterEmbeddingRunner,
    build_budgeted_agent_gateway,
    build_budgeted_gateway,
)
from vectapilot_api.guards.clients import ClientHasher
from vectapilot_api.guards.config import load_guard_dir
from vectapilot_api.guards.document import ExtractionGuard
from vectapilot_api.guards.executor import screening_profiles
from vectapilot_api.guards.limits import GuardRefused, Limiter, LimitPolicy, RedisLimiter
from vectapilot_api.guards.match import match_terms
from vectapilot_api.guards.output import Matcher
from vectapilot_api.guards.paid_calls import PaidCalls, PostgresPaidCalls, SwitchedLimiter
from vectapilot_api.guards.redact import RequestScope
from vectapilot_api.guards.routes import RouteLimits
from vectapilot_api.guards.screens import GUARD_PROPAGATE
from vectapilot_api.guards.search import ScreeningSearchService
from vectapilot_api.guards.selftest import SelftestStatus, run_selftest
from vectapilot_api.guards.spend import (
    SpendBudgets,
    load_spend_dir,
    require_every_business,
    require_within_limit,
)
from vectapilot_api.guards.store import ScreeningProposalStore
from vectapilot_api.guards.types import RouteSlug
from vectapilot_api.health import ReadinessCache
from vectapilot_api.intents.fallback import IntentFallback, LLMIntentFallback
from vectapilot_api.intents.policy import HEALTH_TYPES, BusinessType
from vectapilot_api.kb.errors import install_error_handlers
from vectapilot_api.kb.service import KbService
from vectapilot_api.kb.store import PostgresKbStore
from vectapilot_api.log import configure_logging
from vectapilot_api.retention.config import load_retention
from vectapilot_api.retrieval.search import RetrievalConfig, SearchService
from vectapilot_api.staff.metrics import METRICS_CONCURRENCY, MetricsGate
from vectapilot_api.surfaces import include_surface
from vectapilot_api.tools.config import ToolsConfig
from vectapilot_api.tools.executor import TransactionSource
from vectapilot_api.tools.files import load_tools_dir
from vectapilot_api.trace.context import TraceCounts
from vectapilot_api.trace.edges import Collaborators, traced
from vectapilot_api.trace.middleware import TraceRoot
from vectapilot_api.trace.rows import RetentionFor, catalog_prices
from vectapilot_api.trace.sink import install_record_sink, uninstall_record_sink
from vectapilot_api.trace.types import TraceSink, discard
from vectapilot_api.trace.writer import TraceStore, TraceWriter, open_trace_store
from vectapilot_api.ui.pages import load_ui
from vectapilot_api.widget.config import (
    WEAK_EVIDENCE_HANDOFF_REFUSED,
    WidgetConfigError,
    WidgetRegistry,
    load_widget_dir,
)

logger = logging.getLogger("vectapilot_api")
GUARDS_NOT_CONFIGURED: Final = "guards_not_configured"
"""M7 PR 1's startup warning: guarded routes serve businesses without a guard folder (local, test
and ci only), so they will hand off every message (PR 6-8)."""
GUARD_SELFTEST: Final = "guard_selftest"
"""M7 PR 1's startup warning: the term matcher is unavailable (H1 is a stub), so every guarded
route will hand off (G3, G14)."""

TELEMETRY_OFF: Final[TelemetryConfig] = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}
"""FastAPI's built-in OpenTelemetry, every part off (M3 PR 1, ADR 0007 amendment).

FastAPI 0.143.0 turns tracing, metrics and logs on by default (`applications.py:1033-1045`) and
uses the process-wide providers. Once any provider exists (an SDK, `opentelemetry-instrument`), it
would record `url.query` (our `?q=` question), keep the body of a failed validation and log stack
traces with their messages, and read a client's `traceparent` as the parent span
(`telemetry/_asgi.py`), while ADR 0011 decision 9 keeps the trace id server-made. With the three
signals off, `FastAPI.__call__` never enters its telemetry layer (`NativeTelemetry.enabled()`).
`operation_spans` and `auto_configure` add nothing while every signal is off; they are pinned so
that turning one signal back on later is a deliberate change. The span comes with M9 (D12).
`tests/test_fastapi_telemetry.py` proves it, and proves the defaults would record."""


def build_action_services(
    database: TransactionSource, configs: Mapping[str, ToolsConfig], *, lifetime_s: int
) -> tuple[ProposalStore, ConfirmService]:
    """The pending-action store and the confirm service for the businesses in `configs` (M5 PR 3).

    Built here because this module is the only one that imports the store (`actions.pending`, the
    only code that creates a confirm token: W2's fence, tests/actions/test_write_boundary.py). The
    app's lifespan and the tool-call eval harness (`tooleval`, M5 PR 6) both take them from here,
    so the harness stores and confirms exactly as the API does."""
    return (
        PendingActionStore(database, configs, lifetime_s=lifetime_s),
        ConfirmService(database, configs),
    )


MATCHER_SEAM_REFUSED: Final = "create_app's matcher seam is for tests only (local, test and ci)"


def trace_sink(settings: Settings, counts: TraceCounts, retention: RetentionFor) -> TraceSink:
    """The sink `TraceRoot` hands each finished trace to while `trace_store` is "on" (M9 PR 1, P2):
    the writer (PR 2, D2 (a)), whose bounded queue the app's lifespan drains on its own engine
    (`trace_store_for`). Embedding cost is priced from the embeddings catalog at write time (O10).
    Each row's retention is its business's, from `retention` (M10 PR 11): the app's one
    `RetentionFor`, the one the metrics route reads too (`app.state.retention`).

    Tests replace this function to read the traces from memory (the never-record canary and the
    trace-on replays of M3's answer path), as `test_fastapi_telemetry` replaces the process-wide
    providers: `create_app` grows no test-only argument. A sink that is not a `TraceWriter` gets no
    lifespan task."""
    return TraceWriter(
        counts=counts,
        retention=retention,
        prices=catalog_prices(load_embedding_catalog()),
        queue_size=settings.trace_queue_size,
        flush_rows=settings.trace_flush_rows,
        flush_seconds=settings.trace_flush_seconds,
        write_timeout_s=settings.trace_write_timeout_seconds,
        business_level=settings.environment in HEADER_ENVIRONMENTS,
    )


def trace_store_for(settings: Settings) -> TraceStore:
    """The writer's store, on its own one-connection engine of the app role (M9 PR 2, zara Z1):
    never the app's shared engine. The DSN is unwrapped only here, straight into the engine.
    Tests replace this function with a store in memory (a hung or failing one included)."""
    return open_trace_store(
        str(settings.database_url.get_secret_value()),
        statement_timeout_s=settings.trace_write_timeout_seconds,
        environment=settings.environment,
    )


def _agent_gateway(
    settings: Settings, provider: Provider | None, limiter: Limiter, *, guarded: bool
) -> AbstractAsyncContextManager[LLMGateway]:
    """The agent's step gateway: a `BudgetedGateway` on the limiter while `guard_routes` is on
    (G9; the router's fallback uses it too), else exactly M5's (`build_agent_gateway`)."""
    if guarded:
        return build_budgeted_agent_gateway(settings, provider=provider, limiter=limiter)
    return build_agent_gateway(settings, provider=provider)


def _agent_answer_gateway(
    settings: Settings, provider: Provider | None, limiter: Limiter, *, guarded: bool
) -> AbstractAsyncContextManager[BudgetedGateway | None]:
    """The gateway of the agent's own `AnswerService` (`large`, G9), only while `guard_routes`
    is on; M3's `AnswerService` keeps its own gateway either way (G11)."""
    if guarded:
        return build_budgeted_gateway(settings, provider=provider, limiter=limiter)
    return nullcontext(None)


def _answer_route_gateway(
    settings: Settings, provider: Provider | None, limiter: Limiter, *, guarded: bool
) -> AbstractAsyncContextManager[BudgetedGateway | None]:
    """The gateway of `/v1/answer`'s guarded `AnswerService` (`large`, G9), only while
    `guard_answer` is on (M7 PR 8); M3's `AnswerService` keeps its own gateway either way (G11)."""
    if guarded:
        return build_budgeted_gateway(settings, provider=provider, limiter=limiter)
    return nullcontext(None)


def _router_fallback(gateway: LLMGateway, *, guarded: bool) -> IntentFallback:
    """M4's LLM fallback on the agent's gateway. While `guard_routes` is on, that gateway is
    budgeted, and a refusal is raised as a failure of the router, so it fails closed at its top-1
    priority instead of the route lowering it (`guards.budget.RefusalAsRouterFailure`, G2)."""
    fallback = LLMIntentFallback(gateway)
    return RefusalAsRouterFailure(fallback) if guarded else fallback


def create_app(
    settings: Settings | None = None,
    *,
    llm_provider: Provider | None = None,
    agent_provider: Provider | None = None,
    extraction_provider: FakeProvider | None = None,
    limiter: Limiter | None = None,
    matcher: Matcher | None = None,
    paid_calls: PaidCalls | None = None,
) -> FastAPI:
    """Build the app. A factory (not a module-level `app`) so tests can pass their own settings.

    `llm_provider`, if given, replaces the provider Settings name (`build_gateway`'s `provider`):
    tests pass a scripted fake. Without it, `llm_provider = "fake"` gives the fake with an empty
    script, so an answer that reaches the model step fails (500) until a test scripts it.
    `agent_provider` does the same for the agent's own gateway (M5 PR 4, `agent/llm.py`); an
    unscripted agent step is a hand-off (`agent_error`), never a 500.

    `extraction_provider` scripts `POST /v1/extractions`' model (M6 PR 3). It is always a
    `FakeProvider`, whatever Settings say (E11, decided D3 (a)): in M6 the route never reaches a
    paid model, and anything else is a TypeError. Without it the fake has an empty script, so the
    model step fails and the extraction is stored all-review (fail closed, E3).

    `limiter` replaces the Redis limiter and budget (M7 PR 5, G9), as `llm_provider` replaces the
    provider: unit tests pass `guards.fake_limiter.FakeLimiter`, since they run with a dead Redis.
    Without it, `RedisLimiter` is built on the app's lazy Redis client in the lifespan (no
    connection at startup). `/v1/agent` reads it while `guard_routes` is on (M7 PR 6).

    `matcher` replaces H1's `match_terms` in the routes' screens (M7 PR 6, G13): a test-only
    stand-in, refused outside local, test and ci, so guarded behaviour is tested before H1 is
    written. The startup self-test (G14) always runs H1 itself, never the stand-in.

    **`/v1/agent` with `guard_routes = "on"`** (M7 PR 6, G13): the route calls `AgentGuard` in G1's
    order; the agent's gateway is a `BudgetedGateway`, and M4's router fallback on it raises a
    refusal as a failure of the router, so it fails closed at its top-1 priority
    (`_router_fallback`, G2); its `answers` source is a second
    `AnswerService` over the chunk-screening search and its own `BudgetedGateway` (reachable only
    under `agent_router = on`; M3's instance is untouched); its store screens a ticket's text
    and stores a withheld one already expired; each profile's executor screens its tool results'
    free text (`guards.executor`); and a read-only `AgentService`, equal in every constructor
    argument but its profiles, serves messages with an injection signal. The confirm route and
    `/v1/extractions` check their limits first (`guards.routes.RouteLimits`, G15), and
    `/v1/extractions` screens every page's text after the extraction, before the store
    (`guards.document.ExtractionGuard`, M7 PR 7). With `"off"` every one of these is exactly as
    before M7.

    **`/v1/answer` and `/v1/kb/search` with `guard_answer = "on"`** (M7 PR 8, G11, G13): both
    routes call `AnswerGuard`, and the answer runs on a separate `AnswerService` over the
    chunk-screening search and its own `BudgetedGateway`. With `"off"` (the default) neither is
    built, and M3's `app.state.answer_service` and `app.state.search_service` serve, untouched.

    **Tracing with `trace_store = "on"`** (M9 PR 1-3, ADR 0020): the root middleware and the
    writer as before, and the agent's router, answers, loop and store each in its delegating trace
    wrapper (`trace.edges`, O4), built once per branch and shared by both guarded services. With
    "off" (the default) no wrapper is built: every service holds exactly the objects above.

    Every paid provider in Settings (`llm_provider`, `embeddings_provider`) needs
    `api_allow_paid_llm` (ADR 0006 Exposure, 2026-10-22 and D9 2026-10-23), injected provider or
    not: the rule reads Settings only.

    **A deployed environment** (`staging`, `production`; M10 PR 5, ADR 0021 decision 3) also
    refuses to start without masked log lines, with a placeholder limit or budget, with
    `trace_store` off or the owner URL in its environment (`require_deployed_settings`), with a
    health business and `agent_router = off` but no hand-off-only acknowledgement, and
    (production) on the self-test's `matcher_unavailable` or with a tool enabled
    (`vectapilot_api.deployed`); it serves no `/docs`, `/redoc` or `/openapi.json` (P2), and its
    engines refuse a database marked for another environment (`db.check_deployment_on_connect`).
    It also names its one surface (M10 PR 9, D7 (a)): `settings.surface` mounts the widget's or
    the staff's routes only (`surfaces`); unset mounts both, in local, test and ci only.

    **Spend controls** (M10 PR 10, ADR 0021 D4 (a), D17 (a); built and off): with
    `spend_config_dir` each business's day's budget is its own file's (`guards.spend`), every
    served business needs one, and the sum x 31 must fit `provider_monthly_limit_usd`, or the app
    stops here. Every budget question of the guarded routes (their gateways, their searches'
    embeddings, the router's embedding) first asks the business's `paid_calls` switch
    (`guards.paid_calls.SwitchedLimiter`): `paid_calls`, if given, replaces the database reader;
    a test that injects `limiter` without it gets no switch (the injected limiter decides alone).
    `app.state.limiter` stays the unswitched one (the windows make no paid call).
    """
    settings = settings or Settings()  # values come from the environment
    if matcher is not None and settings.environment not in GUARD_OFF_ENVIRONMENTS:
        raise ValueError(MATCHER_SEAM_REFUSED)
    guarded = settings.guard_routes == "on"
    answer_guarded = settings.guard_answer == "on"
    tracing = settings.trace_store == "on"
    screen_matcher: Matcher = match_terms if matcher is None else matcher
    # E11 (M6 PR 3): the extraction route's model is the fake provider, never one Settings name.
    if extraction_provider is not None and not isinstance(extraction_provider, FakeProvider):
        raise TypeError("the extraction route's provider is a FakeProvider in M6 (E11)")
    extraction_fake = FakeProvider() if extraction_provider is None else extraction_provider
    # M7 PR 3 (G10): the app's lines are redacted; the M1 CLI and the MCP server keep plain JSON.
    masked = configure_logging(settings.log_level, redact=True)
    # Fail fast (D18 (a), M10 PR 5): a deployed stack never logs unmasked free text.
    require_log_masking(settings, masked=masked)
    # Fail fast (ADR 0006, amended 2026-10-22 and 2026-10-23): M7's budgets cover only the guarded
    # routes' model calls (G9), so embeddings, and every answer and search while `guard_answer` is
    # off, stay uncapped paid calls: a paid provider without the opt-in stops the server here.
    settings.require_api_paid_provider_opt_in()
    # Fail fast (M7 PR 1, G4): outside local, test and ci, a guarded route that serves businesses
    # needs the guard folder. In local, test and ci the app starts, and those routes will hand off
    # every message (`guards_not_configured`, wired by PR 6-8).
    settings.require_guard_config()
    # Fail fast (M8 PR 1, S5): in production the session routes need the API's own origin.
    settings.require_public_origin()
    # Fail fast (M10 PR 5; D18 (a), P1, R5): explicit limits and budget, the trace store on, and
    # no owner URL in a deployed API's environment.
    settings.require_deployed_settings()
    # Fail fast (M10 PR 11, rule 9): each business's retention from its own file, every file naming
    # a configured business, and outside local, test and ci a file for every configured business
    # (RetentionConfigError). One function for the trace writer and the metrics route.
    retention = load_retention(settings)
    # Fail fast (ADR 0006): an invalid catalog, or an alias whose model has no price, stops the
    # app here, before it serves anything. The answer's alias must exist too (M2 PR 6).
    catalog = load_catalog()
    if ANSWER_ALIAS not in catalog.aliases:
        raise ValueError(f"the model catalog has no {ANSWER_ALIAS!r} alias for answers")
    # The same for the embedding model (ADR 0008): a model or dimension the catalog does not allow
    # stops the app here.
    embedding_spec = load_embedding_catalog().resolve(
        settings.embeddings_provider, settings.embeddings_model, settings.embeddings_dimension
    )
    # Fail fast (ADR 0016 decision 1, M5 PR 1): with a tool configuration folder, every business's
    # tools.json and seed.json must be there and valid, or the app stops here (ToolsConfigError).
    tools = None if settings.tools_config_dir is None else load_tools_dir(settings.tools_config_dir)
    # Fail fast (W11, M5 PR 4): each business's tools.json and corpus manifest must name the same
    # business type, so a typo in either can never switch the safety step off (AgentConfigError).
    # Settings requires corpus_dir whenever tools_config_dir is set.
    corpus_types = None
    if tools is not None:
        if settings.corpus_dir is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("corpus_dir is required with tools_config_dir")
        corpus_types = business_types(tools, settings.corpus_dir)
    # Fail fast (ADR 0017 decision 2, M6 PR 1): with an extraction folder, every template must
    # compile and every business file must match its corpus manifest's type and only tighten its
    # template (E5), or the app stops here (ExtractionConfigError). Settings requires corpus_dir.
    extraction = None
    if settings.extraction_config_dir is not None:
        if settings.corpus_dir is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("corpus_dir is required with extraction_config_dir")
        extraction = load_extraction_dir(settings.extraction_config_dir, settings.corpus_dir)
    # Fail fast (M7 PR 1, G4, G14): with a guard folder, every file must be valid, every business
    # resolved against its corpus manifest (and the type its guarded route reads), and every term
    # must pass the self-test, or the app stops here (GuardConfigError). While H1 is a stub the
    # self-test reports the matcher unavailable and the app starts (the routes hand off, G3).
    # The businesses a guarded route serves, with the type that route reads (tools.json, the
    # extraction business file): a served health business needs a guard file. Both already match
    # the corpus manifest (`business_types`, `load_extraction_dir` refuse a mismatch above); the
    # guard loader still takes the union, as defence in depth, and so do the confirm and
    # extraction routes' limits (M7 PR 6: a health business's 429 carries its guidance).
    served: dict[str, BusinessType] = {
        business_id: loaded.config.business_type for business_id, loaded in (tools or {}).items()
    }
    for business_id, extracted in (extraction.businesses if extraction else {}).items():
        if extracted.file.business_type in HEALTH_TYPES or business_id not in served:
            served[business_id] = extracted.file.business_type
    tool_guidance = {
        business_id: loaded.config.emergency_guidance
        for business_id, loaded in (tools or {}).items()
    }
    # Fail fast (M9 PR 7, O14, D10 (a)): with a cache folder, every file must be valid, and a
    # business with `response_cache = on` must resolve to a non-health type and have a cache URL
    # that names another server than the limiter's, or the app stops here (CacheConfigError).
    # Nothing hands the store to a gateway in M9 (the lifespan asserts it).
    cache_allow = load_cache_dir(
        settings.cache_config_dir,
        settings.corpus_dir,
        {business_id: (business_type,) for business_id, business_type in served.items()},
    )
    require_cache_url(settings, cache_allow)
    guards = None
    guard_selftest = None
    if settings.guard_config_dir is not None:
        if settings.corpus_dir is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("corpus_dir is required with guard_config_dir")
        guards = load_guard_dir(settings.guard_config_dir, settings.corpus_dir, served=served)
        guard_selftest = run_selftest(guards)
        if guard_selftest.status is SelftestStatus.MATCHER_UNAVAILABLE:
            logger.warning(GUARD_SELFTEST, extra={"status": guard_selftest.status.value})
    # Fail fast (D18 (a), M10 PR 5): production refuses the stub matcher; staging only warns.
    require_matcher(settings, guard_selftest)
    # Production refused this above; local, test and ci say why every guarded message will be
    # handed off [proposal]. Fixed codes only, never a term.
    if settings.guards_not_configured():
        logger.warning(GUARDS_NOT_CONFIGURED, extra={"environment": settings.environment})
    # Fail fast (M8 PR 1, rule 9, S8): with a widget folder, every file must be valid, every
    # origin strict, every UI language one its manifest supports, and an enabled health widget
    # needs its guard guidance, or the app stops here (WidgetConfigError). Files only: the config
    # route reads this, never the database or Redis (S14).
    widgets = WidgetRegistry.empty()
    if settings.widget_config_dir is not None:
        if settings.corpus_dir is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("corpus_dir is required with widget_config_dir")
        widgets = load_widget_dir(
            settings.widget_config_dir,
            settings.corpus_dir,
            guards,
            allow_http_loopback=settings.environment in WIDGET_HTTP_ORIGIN_ENVIRONMENTS,
        )
    # Fail fast (M8 PR 2, noah's review): a weak-evidence answer labelled `handoff` stores no
    # hand-off, so it may not be the outcome while a customer can see it through a widget.
    if settings.rag_weak_evidence_outcome == "handoff" and widgets.any_enabled():
        raise WidgetConfigError(WEAK_EVIDENCE_HANDOFF_REFUSED)
    # Fail fast (D34 (a), D18 (a), M10 PR 5): production's tools are `enabled_tools: []` for every
    # business, and a deployed health business with the router off needs the acknowledgement.
    require_tools_off(settings, tools, widgets)
    require_health_acknowledged(settings, served, widgets)
    # Fail fast (M10 PR 10, D17 (a)): with a spend folder, every file valid and within the
    # platform's maximum, every business a guarded route or a widget serves with a file, and the
    # sum x 31 within the provider's monthly limit, or the app stops here (SpendConfigError).
    spend: SpendBudgets | None = None
    if settings.spend_config_dir is not None:
        if settings.provider_monthly_limit_usd is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("provider_monthly_limit_usd is required with spend_config_dir")
        spend = load_spend_dir(
            settings.spend_config_dir,
            platform_max_usd=settings.guard_budget_usd_per_business_per_day,
        )
        require_every_business(spend, {*served, *widgets.businesses})
        require_within_limit(spend, settings.provider_monthly_limit_usd)
    # Fail fast (zara's S3, Q7): a deployed paid stack needs the folder; production no synthetic.
    require_spend_controls(settings, spend)
    # Fail fast (M8 PR 2b, D2 (a)): `ui_dir`, when set, must be a folder (UiDirError); Settings
    # requires `public_origin` with it. Its pages need not exist yet: a missing one is a 404.
    ui = None
    if settings.ui_dir is not None:
        if settings.public_origin is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("public_origin is required with ui_dir")
        ui = load_ui(settings.ui_dir, settings.public_origin)
    # Fail fast (D7 (a)): `agent_router = on` needs a live M4 model for the API's embedding model
    # (RouterModelError); Settings requires the folder's setting when it is on.
    router_model = None
    if settings.agent_router == "on":
        if settings.agent_router_model_dir is None:  # pragma: no cover (Settings refuses it)
            raise ValueError("agent_router_model_dir is required when agent_router is 'on'")
        router_model = load_router_model(settings.agent_router_model_dir, embedding_spec)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Clients connect lazily, so the API starts even when a dependency is down:
        # /healthz stays green and /readyz reports the problem.
        # The secret DSNs are unwrapped only here, straight into the clients — never into a log.
        # `create_api_engine`: bound values never in an error's text, and the pool-return reset
        # of `app.business_id` (M3 PR 1, ADR 0009 amendment).
        # M10 PR 5: every new connection reads the database's marker first and refuses one of
        # another environment (DeploymentMismatch, an UnsafeDatabaseRole: startup stops below).
        # M10 PR 6 (D16 (a)): the pool's sizes and checkout bound from Settings, which checked
        # them against the connection budget; outside local, test and ci the URL must use TLS.
        engine = create_api_engine(
            str(settings.database_url.get_secret_value()),
            environment=settings.environment,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout_seconds,
        )
        # M10 PR 6 (S4): where provisioning sets the role's bounds, the role check requires them.
        # M10 PR 7 (D9 (a), R4): after the role check, the app role reads `alembic_version`; a
        # database behind this image's head stops startup (SchemaBehind, an UnsafeDatabaseRole),
        # one ahead of it (a rollback) serves and logs `schema_ahead_of_image`.
        database = Database(
            engine,
            require_role_timeouts=settings.environment not in UNLIMITED_ROLE_ENVIRONMENTS,
            schema_check=require_schema_head,
        )
        # ADR 0009: a role that could skip or switch off RLS (superuser, BYPASSRLS, owner of a
        # relation, or a member of such a role) stops startup here (UnsafeDatabaseRole).
        try:
            await database.verify_role_at_startup(settings.readiness_timeout_seconds)
            embedder = build_embedder(settings)
        except BaseException:
            await engine.dispose()
            raise
        app.state.db_engine = engine
        app.state.database = database
        # M10 PR 6: an explicit pool and socket backstops (Settings refuses a URL that would
        # override them, and outside local, test and ci one that is not D15 (a')'s rediss://;
        # inside them one that is not redis:// to this machine or the compose stack, N14).
        app.state.redis = Redis.from_url(
            str(settings.redis_url.get_secret_value()),
            max_connections=settings.redis_max_connections,
            socket_timeout=settings.redis_socket_timeout_seconds,
            socket_connect_timeout=settings.redis_socket_connect_timeout_seconds,
        )
        # M7 PR 5 (G9): limits and budgets on the same lazy client; every call is bounded by
        # `guard_redis_timeout_seconds` and fails closed. Read by the routes from PR 6.
        app.state.limiter = (
            limiter
            if limiter is not None
            else RedisLimiter(
                app.state.redis,
                LimitPolicy.from_settings(
                    settings, budgets=None if spend is None else spend.micro_usd()
                ),
                timeout_s=settings.guard_redis_timeout_seconds,
            )
        )
        # M10 PR 10 (D17 (a)): the budget's questions ask the `paid_calls` switch first.
        switch: PaidCalls | None = paid_calls
        if switch is None and limiter is None:
            switch = PostgresPaidCalls(
                database,
                ttl_s=settings.paid_calls_cache_seconds,
                timeout_s=settings.session_lookup_timeout_seconds,
            )
        app.state.paid_calls = switch
        budget_limiter: Limiter = (
            app.state.limiter if switch is None else SwitchedLimiter(app.state.limiter, switch)
        )
        # Embedding batches retry with the gateway's policy (ADR 0006's bounds: one retry policy
        # for every provider call); each request keeps its own timeout.
        policy = settings.llm_retry_policy()
        runner = EmbeddingRunner(
            embedder,
            embedding_spec,
            policy,
            deadline_s=batch_deadline_s(policy, settings.embeddings_timeout_seconds),
        )
        # M10 PR 10 (D17 (a)): the guarded routes' searches and the router embed through the
        # same budget, by wrapping the runner (never an edit of `embeddings/` or `retrieval/`).

        def budgeted_runner(kind: type[BudgetedEmbeddingRunner]) -> BudgetedEmbeddingRunner:
            return kind.around(runner, limiter=budget_limiter)

        app.state.embedder = embedder
        app.state.kb_service = KbService(PostgresKbStore(database), runner)
        # M2 PR 6: search (H1's `vector_search` in one business transaction) and cited answers
        # through the gateway, which closes its provider when this block ends. M3 PR 4: both
        # follow `rag_retrieval_mode` (vector by default; hybrid fuses both legs in one snapshot).
        search = SearchService(database, runner, retrieval=RetrievalConfig.from_settings(settings))
        app.state.search_service = search
        # M5 PR 3: pending actions and their confirm route (ADR 0016 decisions 2-3). Without a
        # tool configuration no business has tools, so nothing can be stored or confirmed.
        tool_configs = {business: t.config for business, t in (tools or {}).items()}
        app.state.pending_actions, app.state.confirm_service = build_action_services(
            database, tool_configs, lifetime_s=settings.action_lifetime_seconds
        )
        limiter_in_use: Limiter = app.state.limiter
        async with (
            build_gateway(settings, provider=llm_provider) as gateway,
            _agent_gateway(
                settings, agent_provider, budget_limiter, guarded=guarded
            ) as agent_gateway,
            _agent_answer_gateway(
                settings, llm_provider, budget_limiter, guarded=guarded
            ) as agent_answer_gateway,
            _answer_route_gateway(
                settings, llm_provider, budget_limiter, guarded=answer_guarded
            ) as answer_route_gateway,
            build_extraction_gateway(settings, provider=extraction_fake) as extraction_gateway,
            page_reader() as extraction_reader,
        ):
            app.state.answer_service = AnswerService(
                search, gateway, RagConfig.from_settings(settings)
            )
            # M7 PR 8 (G11, G13): `/v1/answer`'s and `/v1/kb/search`'s guards, only when on; M3's
            # `answer_service` above is the one that serves while off.
            app.state.answer_guard = None
            app.state.guarded_answer_service = None
            if answer_guarded:
                if answer_route_gateway is None:  # pragma: no cover
                    raise RuntimeError("the guarded answer route needs a budgeted gateway")
                app.state.guarded_answer_service = AnswerService(
                    ScreeningSearchService(
                        database,
                        budgeted_runner(BudgetedEmbeddingRunner),
                        matcher=screen_matcher,
                        retrieval=RetrievalConfig.from_settings(settings),
                    ),
                    answer_route_gateway,
                    RagConfig.from_settings(settings),
                )
                app.state.answer_guard = AnswerGuard(
                    config=guards,
                    # The switched limiter, though this guard only admits (its windows pass
                    # straight through, no pre-check): the `paid_calls` switch is read at the
                    # first paid step, the budgeted search embedding or the gateway's reserve
                    # (zara's PR 10 review, N3).
                    limiter=budget_limiter,
                    matcher=screen_matcher,
                    types=served,
                    guidance=tool_guidance,
                )
            # M5 PR 4: `/v1/agent` (ADR 0016 decisions 4, 5, 7), on its own gateway instance. The
            # router (when on) embeds with the API's runner and falls back on the agent's gateway.
            router: IntentRouter | None = None
            if router_model is not None:
                fallback = _router_fallback(agent_gateway, guarded=guarded)
                router_runner = budgeted_runner(RouterEmbeddingRunner) if guarded else runner
                router = ClassifierRouter(router_runner, router_model, fallback)
            router_artifact = None if router_model is None else router_model.artifact_sha256
            profiles = build_profiles(database, tools or {}, corpus_types or {})
            loop_limits = LoopLimits(max_steps=settings.agent_max_steps)

            def collaborators(
                store: ProposalStore,
                answers: AnswerSource,
                propagate: tuple[type[Exception], ...],
            ) -> Collaborators:
                # M9 PR 3 (O4, leo 1, ananya A3): the router, answers, loop and store as given,
                # or, only with `trace_store = "on"`, each in its trace wrapper (`trace.edges`),
                # built once per branch and shared by both guarded services. The references are
                # wrapped: `app.state.pending_actions` and `app.state.answer_service` stay as
                # they are (their types and identities are tested).
                # `router_artifact` is both what the services record and the loaded model's own
                # sha256 (one source, `load_router_model`'s hash of the file): the wrapper's
                # comparison only guards a later miswiring of `artifact=` (leo 2, zara 3).
                plain = Collaborators(store=store, answers=answers, loop=run_turn, router=router)
                if not tracing:
                    return plain
                return traced(
                    plain, refused=propagate, artifact=router_artifact, loaded=router_artifact
                )

            def agent_service(
                served: Mapping[BusinessId, AgentProfile],
                parts: Collaborators,
                *,
                propagate: tuple[type[Exception], ...] = (),
            ) -> AgentService:
                # One construction for both guarded services: every argument but `profiles` is
                # the same object (G13).
                return AgentService(
                    served,
                    gateway=agent_gateway,
                    store=parts.store,
                    answers=parts.answers,
                    limits=loop_limits,
                    turn_timeout_s=settings.agent_turn_timeout_seconds,
                    routing=settings.agent_router,
                    router=parts.router,
                    router_timeout_s=settings.agent_router_timeout_seconds,
                    router_artifact=router_artifact,
                    loop=parts.loop,
                    propagate=propagate,
                )

            app.state.agent_guard = None
            app.state.read_only_agent_service = None
            app.state.confirm_limits = None
            app.state.extraction_guard = None
            if not guarded:
                app.state.agent_service = agent_service(
                    profiles,
                    collaborators(app.state.pending_actions, app.state.answer_service, ()),
                )
            else:
                # M7 PR 6 (G1, G7, G9, G13): the seams around the same services (docstring).
                if not isinstance(agent_gateway, BudgetedGateway) or agent_answer_gateway is None:
                    raise RuntimeError("guarded routes need budgeted gateways")  # pragma: no cover
                screening = ScreeningSearchService(
                    database,
                    budgeted_runner(BudgetedEmbeddingRunner),
                    matcher=screen_matcher,
                    retrieval=RetrievalConfig.from_settings(settings),
                )
                pending: object = app.state.pending_actions
                if not isinstance(pending, PendingActionStore):  # pragma: no cover
                    raise RuntimeError("the guarded store wraps the pending-action store")
                guarded_store = ScreeningProposalStore(pending, matcher=screen_matcher)
                guarded_answers = AnswerService(
                    screening, agent_answer_gateway, RagConfig.from_settings(settings)
                )
                propagate: tuple[type[Exception], ...] = (GuardRefused, *GUARD_PROPAGATE)
                parts = collaborators(guarded_store, guarded_answers, propagate)
                full_profiles = screening_profiles(profiles, database, matcher=screen_matcher)
                app.state.agent_service = agent_service(full_profiles, parts, propagate=propagate)
                read_only_profiles = screening_profiles(
                    build_profiles(database, read_only_tools(tools or {}), corpus_types or {}),
                    database,
                    matcher=screen_matcher,
                )
                app.state.read_only_agent_service = agent_service(
                    read_only_profiles, parts, propagate=propagate
                )
                app.state.agent_guard = AgentGuard(
                    router_on=settings.agent_router == "on",
                    config=guards,
                    limiter=budget_limiter,
                    matcher=screen_matcher,
                    profiles=full_profiles,
                    gateway=agent_gateway,
                    max_steps=settings.agent_max_steps,
                )

                def route_limits(route: RouteSlug, max_retry_after_s: int | None) -> RouteLimits:
                    return RouteLimits(
                        route=route,
                        config=guards,
                        limiter=limiter_in_use,
                        types=served,
                        guidance=tool_guidance,
                        max_retry_after_s=max_retry_after_s,
                    )

                # G15: a 429's Retry-After stays below the action's lifetime.
                lifetime_cap = max(1, settings.action_lifetime_seconds - 1)
                app.state.confirm_limits = route_limits(RouteSlug.CONFIRM, lifetime_cap)
                app.state.extraction_guard = ExtractionGuard(  # M7 PR 6-7: limits, then the scan
                    limits=route_limits(RouteSlug.EXTRACTION, None),
                    config=guards,
                    matcher=screen_matcher,
                )
            # M6 PR 3: `POST /v1/extractions` (ADR 0017 decisions 3-6) on the extraction's own
            # gateway (the fake provider, E11), with H1's `route_fields` (fail closed until it is
            # written) and the store under RLS. PDFs are read in the app's own reading thread, so
            # a slow one never blocks the event loop.
            app.state.extraction_service = ExtractionService(
                FieldExtractor(extraction_gateway), reader=extraction_reader
            )
            app.state.extraction_store = PostgresExtractionStore(database)
            app.state.extraction_reader = extraction_reader  # M7 PR 7: the scan reads here too
            # M9 PR 7 (O14, D10 (a)): the five gateways by name. The store (only when a business
            # is allowed and its server's policy and identity were checked) is given to no gateway
            # in M9: the startup assertion runs after it is built and covers all five
            # (`cacheable` empty; leo and noah, PR 7 review).
            app.state.gateways = MappingProxyType(
                {
                    "gateway": gateway,
                    "agent_gateway": agent_gateway,
                    "agent_answer_gateway": agent_answer_gateway,
                    "answer_route_gateway": answer_route_gateway,
                    "extraction_gateway": extraction_gateway,
                }
            )
            app.state.response_cache = await open_store(
                settings, cache_allow, limiter=app.state.redis
            )
            try:
                require_uncached(app.state.gateways, cacheable=frozenset())
                # M9 PR 2 (D2 (a), D3 (a), O3): the record sink, and the writer on its own engine,
                # last, so a startup that failed above leaves neither behind.
                writer: TraceWriter | None = app.state.trace_writer
                store = None if writer is None else trace_store_for(settings)
                if writer is not None and store is not None:
                    await writer.start(store)
                if tracing:
                    install_record_sink()
                logger.info(
                    "startup", extra={"environment": settings.environment, "version": __version__}
                )
                try:
                    yield
                finally:
                    # zara 5 (review of PR 2): even when the app's shutdown is cut short, the sink
                    # is detached, the writer stopped and its engine disposed.
                    if tracing:
                        uninstall_record_sink()
                    if writer is not None and store is not None:
                        try:
                            await writer.stop()
                        finally:
                            await store.aclose()
            finally:
                if app.state.response_cache is not None:
                    await app.state.response_cache.aclose()
        await app.state.embedder.aclose()
        await app.state.redis.aclose()
        await app.state.db_engine.dispose()
        logger.info("shutdown")

    # P2 (M10 PR 5): a deployed stack serves no API docs or schema; local, test and ci keep them.
    docs = settings.environment not in DEPLOYED_ENVIRONMENTS
    app = FastAPI(
        title="VectaPilot API",
        version=__version__,
        lifespan=lifespan,
        telemetry=TELEMETRY_OFF,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.catalog = catalog
    app.state.tools = tools
    app.state.extraction = extraction
    app.state.guards = guards
    app.state.guard_selftest = guard_selftest
    app.state.widgets = widgets
    app.state.ui = ui
    # M9 PR 6 (zara's review): one gate per app, as one pool per app.
    app.state.metrics_gate = MetricsGate(METRICS_CONCURRENCY)
    # M10 PR 9 (D19 (b)): the per-client windows' key, in this process's memory only.
    app.state.client_hasher = ClientHasher()
    # M10 PR 15 (zara N1): `/readyz`'s short-lived result cache, one per app, built here once.
    app.state.readiness_cache = ReadinessCache()
    # M10 PR 9 (D7 (a)): only `settings.surface`'s routes and pages (both when unset: local, test
    # and ci only), in the order M8 and M9 added them (`surfaces`).
    include_surface(app, settings.surface)
    install_error_handlers(app)
    # M9 PR 1 (ADR 0020, O3, O7, O8, P7): the root span of every request but the probes, inside
    # `RequestScope` (added first, so it runs after it). It never changes a message, and with
    # `trace_store = "off"` it hands every trace to the no-op sink (P2).
    # M9 PR 2: with "on", the record sink and the writer (`trace_sink`), started by the lifespan.
    app.state.trace_counts = TraceCounts()
    # M10 PR 11 (M9 close-out item 4): one per-business `RetentionFor`, read by the writer and by
    # the metrics route (`staff.metrics.get_retention`).
    app.state.retention = retention
    sink = trace_sink(settings, app.state.trace_counts, retention) if tracing else discard
    app.state.trace_writer = sink if isinstance(sink, TraceWriter) else None
    app.add_middleware(
        TraceRoot,
        sink=sink,
        counts=app.state.trace_counts,
        cap=settings.trace_buffer_cap,
    )
    # G10-S2: the access line names the matched route's template, read from the request's scope
    # (`guards.redact.AccessLine`). For the log only: it screens and changes nothing.
    app.add_middleware(RequestScope)
    return app


def run() -> None:
    """Local development server (`uv run vectapilot-api`). Containers call uvicorn directly."""
    import uvicorn

    uvicorn.run("vectapilot_api.main:create_app", factory=True, host="127.0.0.1", port=8000)
