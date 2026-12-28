"""Application settings, read from `VECTAPILOT_*` environment variables or a local `.env`."""

import logging
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, PostgresDsn, RedisDsn, Secret, SecretStr, model_validator
from pydantic_core import PydanticCustomError, ValidationError
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from vectapilot_api.auth.origins import Origin, is_loopback_http
from vectapilot_api.embeddings.catalog import EmbeddingsProvider
from vectapilot_api.gateway.types import OpaqueId, RetryPolicy, Seconds
from vectapilot_api.proxy import proxy_trust_problems, worker_problems
from vectapilot_api.retrieval.fusion import RRF_K
from vectapilot_api.retrieval.types import CANDIDATE_K, MAX_K, RetrievalMode
from vectapilot_api.transport import (
    DEFAULT_CONTEXT_ENV_VARS,
    postgres_key_log_problem,
    postgres_root_cert_problem,
    postgres_root_crl_problem,
    postgres_tls_env_problem,
    postgres_tls_problem,
    redis_local_problem,
    redis_pool_problem,
    redis_tls_env_problem,
    redis_tls_problem,
    variables_set,
)

Environment = Literal["local", "test", "ci", "staging", "production"]
"""Where the process runs. `staging` and `production`, and any environment added later, are
refused by every local-only path (`business.HEADER_ENVIRONMENTS` and the other allowlists; one
named exception, `tools.sandbox.SANDBOX_RESET_ENVIRONMENTS`, D11)."""
Surface = Literal["widget", "staff"]
"""M10 PR 9 (D7 (a)): what one API process serves (`surfaces.include_surface`): the customer
widget's routes and page, or the staff dashboard's routes and pages."""

LOCAL_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""The environments without customers (M10 R6): an unmarked database belongs to one of them
(`db.require_deployment`), and the eval harnesses run only here."""
DEPLOYED_ENVIRONMENTS: Final = frozenset({"staging", "production"})
"""M10 R6: the one set that names the deployed environments. Every rule for a deployed stack reads
it, or one of the named subsets below; no `== "production"` anywhere (a static test)."""
FAKE_PROVIDER_ENVIRONMENTS: Final = frozenset({"test", "ci"})
"""Where both providers must be the fake (ADR 0006, ADR 0008): the tests and CI."""
ZERO_COST_ENVIRONMENTS: Final = frozenset({"staging"})
"""D3 (a): both providers must be the fake and `api_allow_paid_llm` false, so the stack is $0 by
construction (a red proof; lifted only with D4's ADR 0007 amendment)."""
PAID_PROVIDER_ENVIRONMENTS: Final = frozenset({"production"})
"""Where neither provider may be the fake (ADR 0006, ADR 0008)."""
MATCHER_REQUIRED_ENVIRONMENTS: Final = frozenset({"production"})
"""D18 (a): the guard self-test's `matcher_unavailable` stops startup here; staging warns."""
TOOLS_OFF_ENVIRONMENTS: Final = frozenset({"production"})
"""D34 (a): every business's `tools.json` says `enabled_tools: []` (no tool backend exists for a
real business); staging runs the sandbox, labelled synthetic."""
REAL_SPEND_ENVIRONMENTS: Final = frozenset({"production"})
"""M10 PR 10 (zara's S3): where no spend file may say `synthetic: true` (a real business's money
is never capped by a synthetic file's number)."""
PLAIN_TRANSPORT_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""M10 PR 6 (D15 (a')): where a Postgres URL without TLS and a `redis://` URL are allowed (the
local stack, the tests and CI, whose servers have no certificates), as long as the database is on
this machine or the compose stack (zara's N3), and each Redis URL is `redis://` to one of them
(ledger N14, `transport.redis_local_problem`). An allowlist: every other environment, deployed or
added later, needs `ssl=verify-full` on every database URL (S3, shesha 2026-12-11) and D15 (a')'s
`rediss://` (`transport`, `db.require_tls`)."""
UNLIMITED_ROLE_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""M10 PR 6 (D16 (a)): where provisioning leaves the app role without `statement_timeout`,
`idle_in_transaction_session_timeout` and a `CONNECTION LIMIT`. An allowlist: everywhere else
provisioning sets them, and only provisioning (never a migration: M9 D19's reason, the harness's
connections inside M3's window stay untouched)."""
BOTH_SURFACES_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""M10 PR 9 (D7 (a)): where `surface` may be unset, so one process mounts both surfaces on one
`public_origin` (`make up`, the tests, CI: D12 (b)'s single origin, kept as a local seam). An
allowlist: every other environment, deployed or added later, names its one surface
(`require_deployed_settings`), so each surface is its own app on its own origin."""
MODEL_STRICT_ENVIRONMENTS: Final = frozenset({"production"})
"""M10 PR 7 (ananya M4) [proposal]: a chunk embedded by another model than the configured one
fails the deploy preflight here; staging warns (it runs the fake embedder)."""
OWNER_COMMAND_ENVIRONMENTS: Final = frozenset({"local", "test", "ci", "staging", "production"})
"""M10 PR 8 (D11 (a)): where `business register`, `staff add|issue-link|disable` and the app-role
knowledge-base commands run, each from shesha's machine with `VECTAPILOT_ENVIRONMENT=<target>`,
bound to the database by its marker and to verified TLS by `db.require_tls`. An allowlist written
out, so an environment added later is refused until it is listed here on purpose (R6)."""
SCHEDULED_PURGE_ENVIRONMENTS: Final = frozenset({"local", "test", "ci", "staging", "production"})
"""M10 PR 11 (D13 (a)): where the scheduled purge (`python -m vectapilot_api.retention purge`)
runs, always as the narrow `vectapilot_purge` role (migration 0017), never as the owner. An
allowlist written out, so an environment added later is refused until it is listed here on
purpose (R6). The owner's purges stay local, test and ci (`trace.purge.PURGE_ENVIRONMENTS`)."""
SMOKE_ENVIRONMENTS: Final = frozenset({"local", "test", "ci", "staging"})
"""M10 ledger N9 (zara S7 on the runbook draft, 2026-12-17): where the deploy smoke
(`python -m vectapilot_api.smoke run`) may run. Written out, so a new environment is refused until
it is listed here on purpose (R6); production is left out by decision, whether or not a production
template exists, because there the smoke would queue urgent hand-offs for real staff."""
RETENTION_DEFAULT_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""M10 PR 11 (rule 9): where a business may run on D4 (a)'s retention defaults without a file of
its own, and the API without `retention_config_dir`. An allowlist: on every other environment the
API needs the folder, and the scheduled purge a retention file for every configured business
(each states its own values and whether an M11 window is open)."""

MIN_CANDIDATE_K: Final = 10
"""`rag_candidate_k`'s floor (M3 plan PR 4): PR 5's headroom count reads hit@10 on the fused list,
so it must hold at least 10 hits when that many chunks qualify."""

AGENT_ROUTER_TURN_BOUND_SECONDS: Final = 60.0
"""The most `/v1/agent`'s router and turn may take together [proposal, not a measurement;
decided 2026-11-11 that one exists]: `agent_router_timeout_seconds + agent_turn_timeout_seconds`
must not exceed it (checked at startup). Why 60 s: a hand-off is only useful if it arrives, and
60 s is the default idle or read timeout of common reverse proxies and load balancers (nginx's
`proxy_read_timeout`, AWS ALB's idle timeout); M10 picks the real proxy, revisit then.

**Not a bound on the whole request** [router-timeout review, zara]: `/v1/agent` has no outer
timeout. Outside this bound are storing a proposal (one database insert), the `agent_turn` record
and, under `agent_router = on`, a `rag` route's answer, which keeps `/v1/answer`'s own limits:
its search's embedding (`batch_deadline_s`: 3 x 30 s attempts + 2 x 8 s waits = 106 s with the
defaults) and `llm_deadline_seconds` (30 s). So a `rag` route under `on` can take up to about
15 + 106 + 30 = 151 s plus the search's database time with the defaults, and a proxy error is
still possible there. Whether to bound it too is open for shesha. Also: the router's 15 s ends
inside one 30 s embedding attempt, so a single slow embedding request always ends the router
(`router_failed`, fail closed) rather than being retried."""

ANTHROPIC_SDK_ENV_VARS: Final = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_LOG",
    "ANTHROPIC_CUSTOM_HEADERS",
)
"""Variables the Anthropic SDK reads by itself (ADR 0006). With the anthropic provider, none may be
set: the key and the URL reach the client only from `Settings`, `ANTHROPIC_LOG` could turn on
transport logs (ADR 0007), and `ANTHROPIC_CUSTOM_HEADERS` is read even with an explicit key and
sent after it, so it could replace the key or turn on beta features (anthropic 1.12.0
`_client.py:685-692`, `_base_client.py:729-730`)."""

TLS_ENV_VARS: Final = DEFAULT_CONTEXT_ENV_VARS
"""TLS variables the HTTP client reads (decided 2026-10-15, ADR 0007). With the anthropic provider
(and, ADR 0008, the voyage embeddings provider: the same httpx2 client), none may be set:
`SSL_CERT_FILE` and `SSL_CERT_DIR` replace the OS trust store (a proxy that holds a planted
certificate could read the key and the prompts; `httpx2/_config.py:35-38`), and only on that path
`SSLKEYLOGFILE` writes the TLS session keys to a file. Proxies (`HTTP_PROXY`,
`HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, the macOS system proxy) are not refused: they keep
working. The database's TLS (asyncpg) reads `SSLKEYLOGFILE` too, whatever the providers: outside
`PLAIN_TRANSPORT_ENVIRONMENTS` `db.require_tls` refuses it before any connection (ledger N8). So
does Redis' (redis-py, through `ssl.create_default_context()`), all three: outside them
`_transport_errors` refuses them (and `OPENSSL_CONF`) for the API, `cache purge` for itself (N8's
Redis part). One tuple, `transport.DEFAULT_CONTEXT_ENV_VARS`, for both."""

GUARD_OFF_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
"""Where `guard_routes = "off"` is allowed (M7 PR 1, D2 (a)): `business.HEADER_ENVIRONMENTS`, the
environments without customers (a test keeps the two equal; `business` imports this module, so it
cannot be imported here). Anywhere else, and in any environment added later, it is refused."""

TURN_TIMEOUT_RULE: Final = (
    "agent_turn_timeout_seconds must be >= agent_llm_deadline_seconds x agent_max_steps"
    " + 2 x agent_max_steps x guard_redis_timeout_seconds"
)
"""The turn's rule (M5 PR 4, with M7 PR 5's Redis bound, G9): every step's model call fits the
turn, and so do its budget reserve and settle, each bounded by the Redis timeout."""

ROUTER_TIMEOUT_RULE: Final = (
    "agent_router_timeout_seconds must be >= agent_llm_deadline_seconds"
    " + 2 x guard_redis_timeout_seconds (the router's one fallback call, with its budget reserve"
    " and settle)"
)
"""The router's rule (M5 PR 4, with M7 PR 5's Redis bound, G9; diego's PR 5 review [proposal]):
the same arithmetic as `TURN_TIMEOUT_RULE` for the router's one fallback call."""

SPEND_SETTINGS_PAIRED: Final = (
    "spend_config_dir (VECTAPILOT_SPEND_CONFIG_DIR) and provider_monthly_limit_usd"
    " (VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD) are set together or not at all: the per-business"
    " day's budgets are checked against the provider's monthly limit at startup (M10 PR 10)"
)
"""M10 PR 10 (D17 (a)): the spend settings' pairing rule. Fixed text: names settings only."""

GUARD_CONFIG_REFUSED: Final = (
    "guard_config_dir (VECTAPILOT_GUARD_CONFIG_DIR) is required outside local, test and ci when a"
    " guarded route serves businesses (tools_config_dir or extraction_config_dir set with"
    " guard_routes 'on', or guard_answer 'on')"
)
"""`create_app`'s refusal (M7 PR 1, G4): fixed text, settings names only."""

INSECURE_COOKIE_ENVIRONMENTS: Final = frozenset({"local", "test"})
"""Where `cookie_insecure_dev` is allowed (M8 PR 1): local development over plain http and the
tests. Not ci (its tests use an https base URL), never production."""

WIDGET_HTTP_ORIGIN_ENVIRONMENTS: Final = frozenset({"local"})
"""Where a widget file's `allowed_origins` may name `http://localhost` or `http://127.0.0.1` (M8
PR 1, as the plan says: "https except `localhost` and `127.0.0.1` in local"): a local demo page
that frames the widget. https everywhere else, test and ci included; the committed sample files
name https origins only, so they load in every environment."""

CORS_DEV_ENVIRONMENTS: Final = frozenset({"local"})
"""Where `cors_dev_origins` is allowed (M8 PR 1, cut 6): only a developer's machine."""

PUBLIC_ORIGIN_REFUSED: Final = (
    "public_origin (VECTAPILOT_PUBLIC_ORIGIN) is required on a deployed environment (staging or"
    " production): session routes compare the browser's Origin with it (S5)"
)
"""`create_app`'s refusal (M8 PR 1, M10 PR 5): fixed text, the setting's name only."""

DEPLOYED_LIMITS: Final = (
    "guard_limit_business_per_minute",
    "guard_limit_customer_per_minute",
    "guard_budget_usd_per_business_per_day",
    "session_limit_business_per_minute",
    "handoff_poll_limit_session_per_minute",
    "handoff_poll_limit_business_per_minute",
    "session_limit_client_per_minute",
    "staff_login_limit_client_per_minute",
    "staff_idle_timeout_seconds",
)
"""D18 (a): the limits and the budget whose defaults are placeholders (M7 PR 5, M8 PR 1, M8
PR 2's hand-off polls: zara's PR 5 review, S6; M10 PR 9's per-client windows, D19 (b), and the
staff idle timeout, D12 (a), zara's PR 9 review). A deployed `create_app` refuses each one the
platform spec does not set explicitly."""
SURFACE_REQUIRED: Final = (
    "surface (VECTAPILOT_SURFACE) must be 'widget' or 'staff' outside local, test and ci (D7 (a)):"
    " each surface is its own app on its own origin"
)
"""M10 PR 9's startup refusal: fixed text, the setting's name only."""
DEPLOYED_SIZING: Final = ("db_connection_budget", "db_api_instances")
"""M10 PR 6 (D16 (a)): the two numbers only the platform knows, the plan's connection budget and
how many API processes share it. Their defaults describe the local stack, so a deployed
`create_app` refuses each one the platform spec does not set explicitly. The pool settings need
no such rule: the budget check (`CONNECTION_BUDGET_RULE`) binds them."""
SIZING_REFUSED: Final = (
    "{names} must be set explicitly on a deployed environment (D16 (a)): the defaults describe the"
    " local stack, not the plan's connection budget"
)
CONNECTION_BUDGET_RULE: Final = (
    "db_api_instances x (db_pool_size + db_max_overflow + 1) must be <= db_connection_budget"
    " (D16 (a): the 1 is the trace writer's own connection)"
)
REDIS_BACKSTOP_RULE: Final = (
    "redis_socket_timeout_seconds and redis_socket_connect_timeout_seconds must be >="
    " readiness_timeout_seconds (M10 PR 6): they are backstops behind every call's own bound"
)
PROVIDER_KEY_ENV_VARS: Final = ("ANTHROPIC_API_KEY", "VOYAGE_API_KEY")
"""The providers' own SDK variables (zara's PR 5 review, S3): on staging neither may exist."""
STAGING_KEY_SETTING_REFUSED: Final = (
    "anthropic_api_key (VECTAPILOT_ANTHROPIC_API_KEY) and voyage_api_key"
    " (VECTAPILOT_VOYAGE_API_KEY) must be unset when environment is 'staging' (D3: no model key"
    " on a server in M10)"
)
STAGING_KEY_ENV_REFUSED: Final = (
    "ANTHROPIC_API_KEY and VOYAGE_API_KEY must not be in the process environment when"
    " environment is 'staging' (D3: no model key on a server in M10)"
)
PLACEHOLDER_LIMITS_REFUSED: Final = (
    "{names} must be set explicitly on a deployed environment (D18): the defaults are"
    " placeholders, never a decision"
)
TRACE_STORE_REFUSED: Final = (
    "trace_store (VECTAPILOT_TRACE_STORE) must be 'on' on a deployed environment (P1): the"
    " metadata-only trace store is the deployed stack's record"
)
OWNER_URL_IN_API: Final = "VECTAPILOT_MIGRATION_DATABASE_URL"
OWNER_URL_REFUSED: Final = (
    "VECTAPILOT_MIGRATION_DATABASE_URL must not be in the API's environment on a deployed"
    " environment (R5): the owner URL lives only in the release task and in owner commands"
)
PURGE_URL_IN_API: Final = "VECTAPILOT_PURGE_DATABASE_URL"
PURGE_URL_REFUSED: Final = (
    "VECTAPILOT_PURGE_DATABASE_URL must not be in the API's environment on a deployed environment"
    " (M10 PR 11, R5's rule): the purge role's URL lives only in the scheduled purge and the"
    " release task"
)
RESTORED_URL_IN_API: Final = "VECTAPILOT_RESTORED_DATABASE_URL"
RESTORED_URL_REFUSED: Final = (
    "VECTAPILOT_RESTORED_DATABASE_URL must not be in the API's environment on a deployed"
    " environment (R5's rule): it is an owner URL (the row-count command's second node, ledger"
    " N7) and lives only in an owner's terminal"
)
RETENTION_REQUIRED: Final = (
    "retention_config_dir (VECTAPILOT_RETENTION_CONFIG_DIR) is required on a deployed environment"
    " (M10 PR 11, rule 9): each business's retention comes from its own file"
)
RETENTION_NEEDS_CORPUS: Final = (
    "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with retention_config_dir: every retention"
    " file must name a business of the corpus manifests"
)
DOTENV_DEPLOYED_REFUSED: Final = (
    "VECTAPILOT_ENVIRONMENT names a deployed environment in a .env file: deployed environments"
    " ignore .env, so set it in the process environment"
)
"""M10 PR 5: a deployed environment reads no `.env` file, so a file may not name one."""

WIDGET_CLIENT_MARGIN_SECONDS: Final = 5.0
"""P7 (D15 (a)): the widget waits the server's turn bound plus this, so the server's
`turn_timeout` hand-off arrives before the client gives up [proposal, not a measurement]."""
HANDOFF_TIMING_RULE: Final = (
    "session_lookup_timeout_seconds + handoff_store_timeout_seconds must be below the widget's"
    f" client margin ({WIDGET_CLIENT_MARGIN_SECONDS:g} s, P7, S14): while Postgres answers, a slow"
    " lookup and a slow store must never push a message's response past the widget's client"
    " timeout"
)
"""M8 PR 2's timing rule [proposal]: a message's worst case is the lookup, the turn's bound
(`widget_turn_bound_seconds`) and the store, and the client waits the bound plus the margin.
Bounded while Postgres answers: `asyncio.timeout` ends a wait on a responsive server (a lock,
a slow statement), but an unresponsive one holds the request until the connection itself fails
(`db.py`'s known limit; zara's PR 2 review). There the widget's client timeout and S16's cached
guidance are the customer's control."""
UI_DIR_NEEDS_ORIGIN: Final = (
    "public_origin (VECTAPILOT_PUBLIC_ORIGIN) is required with ui_dir: the widget page may connect"
    " only to the API's own widget routes, which its Content-Security-Policy names (D12 (b))"
)
"""M8 PR 2b's startup rule [proposal]: fixed text, settings names only."""
CONFIRM_WRITE_BACKSTOP_SECONDS: Final = 5.0
"""`tools.spec.WRITE_TIMEOUT_S` (a test compares): the confirm route's write backstop, which the
widget's confirm timeout must exceed (P7). Not imported, so this module loads no tool code."""
CONFIRM_AUDIT_BOUND_SECONDS: Final = 2.0
"""`tools.executor.AUDIT_TIMEOUT_S` (a test compares): the audit row a failed confirm writes after
its write transaction, before the `outcome_unknown` 503. Not imported, as above."""
CONFIRM_TIMING_RULE: Final = (
    "widget_confirm_timeout_seconds must be above session_lookup_timeout_seconds +"
    " guard_redis_timeout_seconds + the confirm route's write backstop"
    f" ({CONFIRM_WRITE_BACKSTOP_SECONDS:g} s) + its audit bound"
    f" ({CONFIRM_AUDIT_BOUND_SECONDS:g} s) (P7): the widget never gives up on a confirm the"
    " server may still finish"
)
"""M8 PR 2b's confirm timing rule (leo's and zara's PR 2 review): widget confirm looks the session
up, admits the limits (one Redis call, `guard_redis_timeout_seconds`), runs the write within its
backstop and may write its audit row after it, so a write can still commit, and its answer
arrive, up to their sum after the request. The client's timeout must exceed that sum (defaults: 2
+ 0.25 + 5 + 2 = 9.25 s < 15 s, arithmetic). A client timeout is still shown as "we are
checking", never "nothing was done" (PR 4's card, W9)."""

PROCESS_ENV_ONLY: Final = {
    "anthropic_api_key": "VECTAPILOT_ANTHROPIC_API_KEY",
    "voyage_api_key": "VECTAPILOT_VOYAGE_API_KEY",
}
"""API keys read from the process environment only: in the `.env` file they stop startup (ADR 0007,
ADR 0008). Field name → variable name."""

API_PAID_PROVIDERS: Final = ("llm_provider", "embeddings_provider")
"""Every setting that picks a provider the API server builds (ADR 0006 Exposure, D9 2026-10-23).
Any value but 'fake' counts as paid, so the rule fails closed: a new paid value is refused until
opted in. A later provider setting (a paid reranker) is added here; a test fails while a
`*_provider` setting is missing from this tuple."""

API_PAID_REFUSED: Final = (
    "api_allow_paid_llm (VECTAPILOT_API_ALLOW_PAID_LLM) must be true for the API server to use a"
    " paid {setting} (any but 'fake'): embeddings, /v1/answer and /v1/kb/search have no budget"
)
"""The API server's refusal (decided 2026-10-22, extended by D9 2026-10-23; reworded by M7 PR 5,
G9: the guarded routes' model calls have a budget, the rest does not), filled with a name from
`API_PAID_PROVIDERS`. Fixed text: it names settings and the rule, never a value."""

# With PYDANTIC_SETTINGS_DEBUG set, pydantic-settings logs every raw source value (the API key and
# the DSN passwords included) at DEBUG on this logger, before any validator runs. Pinned at WARNING
# when this module is imported, so no logging setup (ours, pytest's, uvicorn's) turns it on.
logging.getLogger("pydantic_settings").setLevel(logging.WARNING)

ENVIRONMENT_VARIABLE: Final = "VECTAPILOT_ENVIRONMENT"


def explicit_environment(init_settings: PydanticBaseSettingsSource) -> str | None:
    """The environment this process names explicitly: an init value (tests, `Settings(...)`)
    first, else `VECTAPILOT_ENVIRONMENT` in the process environment (in any letter case, as
    pydantic-settings reads it), never a `.env` file. None when neither names one."""
    value = init_settings().get("environment")
    if isinstance(value, str):
        return value
    named = [v for k, v in os.environ.items() if k.upper() == ENVIRONMENT_VARIABLE]
    # Two spellings of the variable: a deployed one wins, so the `.env` file is ignored.
    return next((v for v in named if v in DEPLOYED_ENVIRONMENTS), named[0] if named else None)


def deployed_sources(
    settings_cls: type[BaseSettings],
    init_settings: PydanticBaseSettingsSource,
    env_settings: PydanticBaseSettingsSource,
    dotenv_settings: PydanticBaseSettingsSource,
    file_secret_settings: PydanticBaseSettingsSource,
) -> tuple[PydanticBaseSettingsSource, ...] | None:
    """M10 PR 5: on a deployed environment the `.env` file is not a source (the sources without
    it); elsewhere None (the caller keeps the default sources), after refusing a `.env` file that
    names a deployed environment. Not read at all when deployed: no file in the image either."""
    if explicit_environment(init_settings) in DEPLOYED_ENVIRONMENTS:
        return init_settings, env_settings, file_secret_settings
    if dotenv_settings().get("environment") in DEPLOYED_ENVIRONMENTS:
        raise ValidationError.from_exception_data(
            settings_cls.__name__,
            [
                {
                    "type": PydanticCustomError("deployed_in_env_file", DOTENV_DEPLOYED_REFUSED),
                    "loc": ("environment",),
                    "input": None,
                }
            ],
            hide_input=True,
        )
    return None


class VectaPilotSettings(BaseSettings):
    """The base of every settings class (M10 PR 5, a static test): `VECTAPILOT_*` variables, a
    `.env` file only outside the deployed environments (`deployed_sources`)."""

    model_config = SettingsConfigDict(
        env_prefix="VECTAPILOT_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        deployed = deployed_sources(
            settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
        )
        if deployed is not None:
            return deployed
        return init_settings, env_settings, dotenv_settings, file_secret_settings


class Settings(VectaPilotSettings):
    """Typed configuration.

    Required values have no default, so a missing one stops the app at startup with a clear
    validation error (fail fast) instead of failing later on the first request. The cross-field
    rules for the LLM gateway (ADR 0006, Settings) are checked in `_llm_rules`.

    The model config is `VectaPilotSettings`': `hide_input_in_errors` hides the bad value from
    str()/repr() of a ValidationError (a DSN may hold a password); `.errors()` and `.json()` still
    carry it, so log `errors(include_input=False)` only. It does not hide text a validator writes
    into its own message: validator messages name fields and rules, never values.
    """

    environment: Environment = "local"
    # A DSN can hold a password. Secret[...] still validates the URL but prints as '**********'
    # (repr, str, JSON, log extras); call `.get_secret_value()` only where a client is built.
    database_url: Secret[PostgresDsn]
    redis_url: Secret[RedisDsn]
    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # ── Pools and the connection budget (M10 PR 6; D16 (a)) ──
    # Configuration, not measurements. The pool defaults are the values SQLAlchemy 2.1.4 and
    # redis-py 8.1.0 used implicitly before (plan, facts), so local, test and ci behave as before;
    # a deployed stack sizes them under its plan's budget (the platform spec, PR 14).
    db_pool_size: int = Field(default=5, ge=1, le=100)
    """`VECTAPILOT_DB_POOL_SIZE`: app-role connections the API's engine keeps per process
    (SQLAlchemy's `pool_size`)."""
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    """`VECTAPILOT_DB_MAX_OVERFLOW`: connections the engine may open past the pool under load,
    closed again when returned (SQLAlchemy's `max_overflow`)."""
    db_pool_timeout_seconds: float = Field(default=30.0, gt=0, le=60, allow_inf_nan=False)
    """`VECTAPILOT_DB_POOL_TIMEOUT_SECONDS`: the longest a checkout waits for a free connection
    (SQLAlchemy's `pool_timeout`). A safety bound: a session route's whole lookup is bounded
    sooner by `session_lookup_timeout_seconds`, whose typed 503 answers a full pool (S14)."""
    db_api_instances: int = Field(default=1, ge=1, le=100)
    """`VECTAPILOT_DB_API_INSTANCES`: API processes that share the database, across every app of
    the stack (D7's two apps on one database count as two). Deployed: set explicitly
    (`DEPLOYED_SIZING`)."""
    db_connection_budget: int = Field(default=100, ge=1, le=10_000)
    """`VECTAPILOT_DB_CONNECTION_BUDGET`: the app-role connections all API processes together may
    hold (`CONNECTION_BUDGET_RULE`, checked at startup). Default 100, Postgres's default
    `max_connections` (the local stack). Deployed: set explicitly (`DEPLOYED_SIZING`) from the
    plan's backend connections (22 on a DigitalOcean 1 GiB node, D16 (a), quote) minus what the
    release task and the owner commands need at the same time."""
    redis_max_connections: int = Field(default=100, ge=1, le=10_000)
    """`VECTAPILOT_REDIS_MAX_CONNECTIONS`: the API's Redis pool per process (redis-py 8.1.0's
    effective default, `max_connections or 100`). Past it a call fails, and every Redis user
    fails closed (the limits, budgets and session windows)."""
    redis_socket_timeout_seconds: float = Field(default=10.0, gt=0, le=60, allow_inf_nan=False)
    """`VECTAPILOT_REDIS_SOCKET_TIMEOUT_SECONDS` [a backstop, not a measurement]: one Redis
    socket read's or write's limit (none before M10 PR 6). Every call already has its own, shorter
    bound (`guard_redis_timeout_seconds`, `readiness_timeout_seconds`); this one only ends a hung
    socket that no caller bounds (`REDIS_BACKSTOP_RULE`)."""
    redis_socket_connect_timeout_seconds: float = Field(
        default=10.0, gt=0, le=60, allow_inf_nan=False
    )
    """`VECTAPILOT_REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS` [a backstop]: one connect's limit, TLS
    handshake included (`REDIS_BACKSTOP_RULE`)."""

    # ── LLM gateway (ADR 0006) ──
    # The time limits, retries and backoff below are SAFETY BOUNDS, not latency targets: they stop
    # a hung or failing provider from holding a request (or a budget) forever.
    llm_provider: Literal["fake", "anthropic"] = "fake"
    # Upper limits (decided 2026-10-14) turn a typo such as 3000 into a startup error.
    llm_attempt_timeout_seconds: Seconds = Field(default=15.0, le=120)
    """Each attempt's limit; when it expires, the attempt is a `Transient` failure."""
    llm_deadline_seconds: Seconds = Field(default=30.0, le=300)
    """The whole call's limit: every attempt, backoff wait and repair included."""
    llm_max_retries: int = Field(default=2, ge=0, le=10)
    llm_backoff_base_seconds: Seconds = 0.5
    llm_backoff_cap_seconds: Seconds = Field(default=8.0, le=60)
    llm_max_repairs: int = Field(default=1, ge=0, le=1)
    """Structured-output repairs per call: 0 or 1 (ADR 0006: at most one)."""
    anthropic_api_key: SecretStr | None = None
    """`VECTAPILOT_ANTHROPIC_API_KEY`, from the process environment only (a `.env` one stops
    startup, see `settings_customise_sources`). Prints as '**********'."""
    api_allow_paid_llm: bool = False
    """`VECTAPILOT_API_ALLOW_PAID_LLM`: the API server's opt-in to every paid provider it builds,
    `llm_provider` (decided 2026-10-22, ADR 0006 Exposure) and `embeddings_provider` (D9,
    2026-10-23; the name stays). Until M7 adds budgets, every answer with evidence and every search
    is an uncapped paid call, so `create_app` refuses any provider in `API_PAID_PROVIDERS` but the
    fake while this is false (`require_api_paid_provider_opt_in`). M7's daily budget
    (`guard_budget_usd_per_business_per_day`, G9) covers the model calls of guarded routes, and
    since M10 PR 10 their embeddings too (`guards.budget.BudgetedEmbeddingRunner`, the router's
    included), each behind the business's `paid_calls` switch; `/v1/answer` and `/v1/kb/search`
    while `guard_answer` is off, and every path off the guarded routes (ingestion included),
    stay unbudgeted, so the opt-in stays. The measurement CLI and the eval harness never read it:
    their `--live` runs have their own `--max-usd` reservation cap."""

    # ── Embeddings (ADR 0008) ──
    embeddings_provider: EmbeddingsProvider = "fake"
    embeddings_model: OpaqueId | None = None
    """A model id from `embeddings/models.toml`; None = that provider's `default_model` there."""
    embeddings_dimension: int = Field(default=1024, gt=0)
    """Must be one the model supports and the `chunks.embedding` column's (checked when built)."""
    embeddings_timeout_seconds: Seconds = Field(default=30.0, le=120)
    """Each embedding request's limit (a safety bound, not a latency target)."""
    voyage_api_key: SecretStr | None = None
    """`VECTAPILOT_VOYAGE_API_KEY`, from the process environment only, as the Anthropic key."""

    # ── Cited answers (M2 PR 6, `answer/`) ──
    # PLATFORM DEFAULTS until per-business configuration exists (rule 9: nothing here names a
    # business). PROVISIONAL and UNMEASURED: starting values chosen before any eval data, to be
    # tuned on eval v0's dev split (PR 7/8), never on the held-out test split. Not a result.
    rag_min_score: float = Field(default=0.3, ge=0.0, le=1.0, allow_inf_nan=False)
    """The abstention threshold: a hit is evidence only if its score (cosine similarity, H1) is at
    least this. With no evidence the model is not called and the answer is the weak-evidence
    outcome. 0.3 is an unmeasured starting value, not a calibrated one."""
    rag_context_k: int = Field(default=5, ge=1, le=MAX_K)
    """How many hits one answer retrieves (at most this many reach the prompt)."""
    rag_weak_evidence_outcome: Literal["dont_know", "handoff"] = "dont_know"
    """What weak or unusable evidence becomes. `dont_know` (the default) is an honest "I don't
    know"; `handoff` is business-context §3.5's proposed default, but nothing notifies staff until
    M8, so it is only a label for now."""

    # ── Hybrid retrieval (M3 PR 4, ADR 0014) ──
    # Platform defaults, unmeasured (rule 3). `vector` stays the default until a paired dev
    # comparison against M2's vector baseline meets D15's adoption rule.
    rag_retrieval_mode: RetrievalMode = "vector"
    """`vector`: M2's path, unchanged. `hybrid`: the vector and full-text legs at
    `rag_candidate_k` each, in one REPEATABLE READ READ ONLY transaction, fused by RRF; both
    `GET /v1/kb/search` and `POST /v1/answer` follow it (ADR 0014 decisions 5-7). The eval
    harness refuses `hybrid` until M3 PR 5 adds `--retrieval-mode` (decided 2026-10-25)."""
    rag_candidate_k: int = Field(default=CANDIDATE_K, ge=MIN_CANDIDATE_K, le=MAX_K)
    """Each leg's k and the fused list's length in hybrid mode (D6, provisional). At least
    `rag_context_k` (checked in `_llm_rules`) and 10, at most `MAX_K`. Checked in either mode
    (decided 2026-10-25): in vector mode too, a `rag_context_k` above it stops startup."""
    rag_rrf_k: int = Field(default=RRF_K, ge=1)
    """RRF's k (`rrf_fuse`'s `k`): 60, fixed, not tuned (ADR 0014 decision 4). At least 1, no upper
    bound (decided 2026-10-25)."""

    # ── Tools (M5, ADR 0016 decision 1) ──
    tools_config_dir: Path | None = None
    """`VECTAPILOT_TOOLS_CONFIG_DIR`: the folder of per-business tool configurations and sandbox
    seeds (`data/sandbox/` in the repository; a read-only bind mount under compose, so the image is
    unchanged). When set, `create_app` reads and validates the whole folder before it serves
    anything (`tools.files.load_tools_dir`), and any missing or invalid business file stops
    startup. None: no business has tools, and `/v1/agent` hands off for every business. Required
    when `agent_router` is `on` (M5 PR 4), and needs `corpus_dir` with it."""
    action_lifetime_seconds: int = Field(default=900, gt=0, le=3600)
    """`VECTAPILOT_ACTION_LIFETIME_SECONDS`: how long a proposed write waits for its confirm call
    (W6) [proposal: 15 minutes, a configured value, not a measurement]. The database sets
    `expires_at` to `now()` plus this. Bounded to migration 0006's CHECK (more than zero, at most
    one hour), so a typo stops startup instead of refusing every proposal with SQLSTATE 23514
    (M5 PR 1 review, diego)."""
    corpus_dir: Path | None = None
    """`VECTAPILOT_CORPUS_DIR`: the corpus folder (`data/sample/` in the repository; a read-only
    bind mount under compose). Required with `tools_config_dir` (M5 PR 4): every business with
    tools needs its corpus manifest, whose `business_type` must equal its `tools.json`'s, so a
    typo in either can never switch W11 off for a clinic (`agent/profiles.py`). Only each
    manifest's business type is read, never a document. Required with `extraction_config_dir`
    too (M6 PR 1), for the same check against each extraction business file."""

    # ── Document extraction (M6, ADR 0017 decision 2) ──
    extraction_config_dir: Path | None = None
    """`VECTAPILOT_EXTRACTION_CONFIG_DIR`: the folder of extraction templates per business type
    and one file per business (`data/extraction/` in the repository; a read-only bind mount under
    compose). When set, `create_app` reads, validates and compiles the whole folder before it
    serves anything (`extraction.files.load_extraction_dir`), and any invalid file, a business
    type that differs from the corpus manifest's, a business file that loosens its template (E5),
    a date-format set mixing day-first and month-first, or a kind enabled without
    `synthetic: true` stops startup. Optional in PR 1; PR 3's route needs it. Needs
    `corpus_dir`."""

    # ── The agent (M5 PR 4, ADR 0016 decisions 4, 5, 7) ──
    # SAFETY BOUNDS [proposal], not latency targets: estimates, never measurements. The agent has
    # its own gateway instance with these limits; `/v1/answer`'s gateway keeps the llm_* ones.
    # Under `agent_router = on` the router (its embedding and at most one LLM fallback call) runs
    # BEFORE the turn, inside its own `agent_router_timeout_seconds` [decided 2026-11-11, PR 4
    # review; built in the router-timeout follow-up]. So the router and the turn together take at
    # most `agent_router_timeout_seconds + agent_turn_timeout_seconds`, checked at startup against
    # `AGENT_ROUTER_TURN_BOUND_SECONDS` (with the defaults 15 + 35 = 50 s of 60 s). Not the whole
    # request: a `rag` route's answer under `on` is outside it (that constant's docstring).
    agent_llm_attempt_timeout_seconds: Seconds = Field(default=6.0, le=60)
    """Each attempt's limit for an agent step (the agent's own `LLMGateway`)."""
    agent_llm_deadline_seconds: Seconds = Field(default=8.0, le=120)
    """One step's whole call: attempts, backoff waits and the one repair."""
    agent_max_steps: int = Field(default=4, ge=1, le=10)
    """Model steps per turn (`LoopLimits.max_steps`; at most `agent.types.MAX_STEPS_LIMIT`)."""
    agent_turn_timeout_seconds: Seconds = Field(default=35.0, le=300)
    """The whole turn's limit around the loop (`turn_timeout`). At least
    `agent_llm_deadline_seconds x agent_max_steps` plus each step's two Redis calls
    (`TURN_TIMEOUT_RULE`, M7 PR 5), so a turn of slow but successful steps is never cut off by its
    own budget, and with `agent_router_timeout_seconds` at most
    `AGENT_ROUTER_TURN_BOUND_SECONDS` (both checked in `_agent_problems`), so 300 is a field bound
    only."""
    agent_router: Literal["off", "on"] = "off"
    """`VECTAPILOT_AGENT_ROUTER` (decided D7 (a)): `off` (the default) fails health businesses
    closed on `/v1/agent` with their emergency guidance (W11); `on` puts M4's router first and
    needs `agent_router_model_dir` (a live model, checked at startup) and `tools_config_dir`.
    The eval harness's `router=none` is not a setting (`AgentService.respond_unrouted`)."""
    agent_router_model_dir: Path | None = None
    """`VECTAPILOT_AGENT_ROUTER_MODEL_DIR`: M4's model folder (`evals/reports/intents/<version>/
    <UTC>-local-model`) the router scores with under `agent_router = on`."""
    agent_router_timeout_seconds: Seconds = Field(default=15.0, le=60)
    """`VECTAPILOT_AGENT_ROUTER_TIMEOUT_SECONDS` [proposal: 15 s, not a measurement]: the router's
    whole limit under `agent_router = on` (the message's embedding, with the runner's retries,
    and at most one LLM fallback call). Its expiry hands off as `router_failed`, fail closed:
    before any score, urgent for a health business and high for any other [decided 2026-11-11,
    shesha]; after scoring, urgent when the classifier's top-1 scored as an urgent hand-off, else
    high; with the emergency guidance for a health business or an urgent hand-off
    (`AgentService`). A router exception hands off by the same rule, so the kind of failure
    never decides urgency [decided 2026-11-11, shesha]. At least
    `agent_llm_deadline_seconds` plus the fallback's budget reserve and settle
    (`ROUTER_TIMEOUT_RULE`, M7 PR 5), so a slow but successful fallback call is not always cut off,
    and with `agent_turn_timeout_seconds` within `AGENT_ROUTER_TURN_BOUND_SECONDS`. Both are
    checked whatever `agent_router` says, so switching the router on never meets a new refusal."""
    health_handoff_only_acknowledged: bool = False
    """`VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED` (D18 (a), M10 PR 5): on a deployed environment
    while `agent_router` is `off`, a served health business hands off every message (W11, with
    its guidance), so `create_app` refuses to start until this says, on purpose, that the stack is
    hand-off-only for health businesses (staging's demo says so on its pages, R13). Read nowhere
    else: it changes no behaviour, only whether such a stack may start."""

    # ── Guards (M7, ADR 0018; D2 (a)) ──
    guard_routes: Literal["off", "on"] = "on"
    """`VECTAPILOT_GUARD_ROUTES`: the guards on `/v1/agent`, its confirm route and
    `/v1/extractions`. `off` only in local, test and ci (`GUARD_OFF_ENVIRONMENTS`), for tests of
    the unguarded path. Wired into those routes by PR 6 and PR 7: until then it changes nothing."""
    guard_answer: Literal["off", "on"] = "off"
    """`VECTAPILOT_GUARD_ANSWER`: the guards on `/v1/answer` and `/v1/kb/search`, off during M3's
    measurement window (G11). Wired by PR 8 (`guards.answer`): while off both routes are
    byte-identical to the base commit and M3's `AnswerService` serves; `on` builds a separate one
    over the chunk-screening search and a `BudgetedGateway`. PR 10 turns it on after shesha's last
    M3 live answer run (and then refuses `off` in production)."""
    guard_config_dir: Path | None = None
    """`VECTAPILOT_GUARD_CONFIG_DIR`: the guard folder (`data/safety/` from PR 4; a read-only mount
    under compose). When set, `create_app` reads and validates it and runs the term self-test
    (G4, G14) before serving anything; any problem stops startup. Needs `corpus_dir` (each
    business's type and languages come from its manifest). When it is None but a guarded route
    serves businesses (`guarded_routes_serve_businesses`), `create_app` refuses to start outside
    local, test and ci (`require_guard_config`); there, those routes hand off every message
    (`guards_not_configured`, wired by PR 6-8). Not a Settings rule: the MCP server and every CLI
    build `Settings()` without it."""

    # ── Limits and budgets (M7 PR 5, G9; D4 (a)) ──
    # PLACEHOLDERS [proposal], unmeasured: starting values while every business is synthetic,
    # tuned only on measured traffic (rule 3). Read by `guards.limits.LimitPolicy`; wired into
    # the routes by PR 6 (agent, confirm, extractions) and PR 8 (answer, search).
    guard_limit_business_per_minute: int = Field(default=120, ge=1, le=100_000)
    """`VECTAPILOT_GUARD_LIMIT_BUSINESS_PER_MINUTE`: requests per business per route per minute,
    the real control until M8 authenticates customers."""
    guard_limit_customer_per_minute: int = Field(default=10, ge=1, le=100_000)
    """`VECTAPILOT_GUARD_LIMIT_CUSTOMER_PER_MINUTE`: requests per customer reference per route
    per minute. Advisory: `customer_ref` is client-asserted until M8. At most the business's."""
    guard_budget_usd_per_business_per_day: Decimal = Field(
        default=Decimal("0.50"), gt=0, le=Decimal(100), max_digits=12, decimal_places=6
    )
    """`VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY`: the model spend one business may
    reserve per UTC day on guarded routes, in dollars (kept as integer micro-USD in Redis). $0.50
    while every business is synthetic."""
    guard_redis_timeout_seconds: float = Field(default=0.25, gt=0, le=10, allow_inf_nan=False)
    """`VECTAPILOT_GUARD_REDIS_TIMEOUT_SECONDS` [proposal: 0.25 s, a safety bound, not a
    measurement]: each limiter and budget call's limit; expiry fails closed. At most
    `readiness_timeout_seconds`, and inside the agent's turn (`TURN_TIMEOUT_RULE`)."""
    # M10 PR 10 (ADR 0021 D4 (a), D17 (a)): per-business budgets and the paid_calls switch, built
    # and off (no setting below changes anything until it is set; nothing in M10 makes a paid call).
    spend_config_dir: Path | None = None
    """`VECTAPILOT_SPEND_CONFIG_DIR`: the folder of per-business day's budgets
    (`data/spend/businesses/<business_id>.json`, read-only under compose; `guards.spend`). Without
    it every business gets `guard_budget_usd_per_business_per_day`, as before. With it each
    business gets its own file's value, which may not exceed that setting (now the platform's
    maximum per business, rule 9), every business a guarded route or a widget serves must have a
    file, and any other business reserves nothing. Needs `provider_monthly_limit_usd`."""
    provider_monthly_limit_usd: Decimal | None = Field(
        default=None, gt=0, le=Decimal(100_000), max_digits=12, decimal_places=2
    )
    """`VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD`: the provider workspace's monthly spend limit as
    shesha set it in the provider's console, typed here by shesha (dollars and cents; read as a
    Decimal, never a float). With `spend_config_dir`, `create_app` refuses to start unless the sum
    of every business's day's budget x 31 is at most this (`guards.spend.require_within_limit`), so
    the businesses' own caps reach the workspace's before a month can. Both or neither."""
    paid_calls_cache_seconds: float = Field(default=30.0, ge=0, le=300, allow_inf_nan=False)
    """`VECTAPILOT_PAID_CALLS_CACHE_SECONDS` [proposal: 30 s, a bound on how long an owner's
    `paid-calls disable` takes to act, not a measurement]: how long each API process keeps a
    business's `paid_calls` switch (`guards.paid_calls`). 0 reads it on every request."""

    # ── Sessions and staff access (M8 PR 1, ADR 0019; D1, D3, D4, D12 (b)) ──
    # Lifetimes are configuration (P1), never measurements; each is bounded by migration 0008's
    # CHECK, so a typo stops startup instead of refusing every session with SQLSTATE 23514.
    public_origin: Origin | None = None
    """`VECTAPILOT_PUBLIC_ORIGIN`: the API's own origin as a browser names it
    (`scheme://host[:port]`, strict: `auth.origins`). S5's CSRF check compares every non-GET
    staff request's `Origin` with it, and session creation too. Required in production
    (`require_public_origin`, `create_app` only: the MCP server and the CLIs never serve a
    session), and https there. None elsewhere means no `Origin` matches: those routes answer 403.
    Under D7 (a) (M10 PR 9) each surface is its own app with its own `public_origin`: the
    widget app's is the one its page may connect to, the staff app's the one its CSRF check
    compares; only with `surface` unset (local, test and ci) do both share one (D12 (b)). The
    staff app's value is the origin a one-time login link must open: PR 8's owner CLI reads it as
    `VECTAPILOT_STAFF_PUBLIC_ORIGIN` (the owner's machine, never the API), and the two must be
    the same origin."""
    surface: Surface | None = None
    """`VECTAPILOT_SURFACE` (M10 PR 9, D7 (a)): `widget` mounts the customer side (the widget's
    routes and page, and the header routes, a local, test and ci seam refused elsewhere by
    `business.HEADER_ENVIRONMENTS`); `staff` mounts the dashboard's routes and pages. Each
    surface's routes are a 404 on the other (`surfaces`). Unset mounts both, allowed only in
    `BOTH_SURFACES_ENVIRONMENTS`: a deployed `create_app` refuses it (`require_deployed_settings`).
    The probes and the build's static assets are on both."""
    retention_config_dir: Path | None = None
    """`VECTAPILOT_RETENTION_CONFIG_DIR` (M10 PR 11, rule 9): the folder of per-business retention
    files (`data/retention/businesses/<business_id>.json`, read-only under compose): each
    business's span and call retention in days and whether an M11 window is open
    (`retention.config`). Read whole and validated at startup; every file must name a business of
    the corpus manifests. Optional in local, test and ci (`RETENTION_DEFAULT_ENVIRONMENTS`: D4
    (a)'s defaults for every business without a file); required on a deployed environment, where
    every configured business needs its file (`require_deployed_settings`, `create_app`). Needs
    `corpus_dir`."""
    widget_config_dir: Path | None = None
    """`VECTAPILOT_WIDGET_CONFIG_DIR`: the folder of per-business widget files
    (`data/widget/businesses/<business_id>.json`, read-only under compose). Optional: without it no
    business has a widget, and a business without a file has none either. Read whole and validated
    at startup (`widget.config.load_widget_dir`, `create_app`): any problem stops the app. Needs
    `corpus_dir` (each business's type and languages)."""
    ui_dir: Path | None = None
    """`VECTAPILOT_UI_DIR`: the read-only folder of `apps/web`'s product build (`npm run build:ui`,
    `out-ui/`) that the API serves on its own origin (D2 (a) with (i), PR 2b: `ui.pages`): the
    widget page at `/widget/{business_id}`, the dashboard under `/staff/`, and the build's static
    assets. Optional: without it those routes answer 404. Needs `public_origin` (the widget page's
    `connect-src` names it, D12 (b)); resolved at startup, where a path that is not a folder stops
    the app (`ui.pages.load_ui`)."""
    customer_session_lifetime_seconds: int = Field(default=43_200, gt=0, le=86_400)
    """`VECTAPILOT_CUSTOMER_SESSION_LIFETIME_SECONDS` [P1: 12 hours]: a customer session's
    absolute lifetime, set by the database's clock. At most migration 0008's 24 hours."""
    staff_session_lifetime_seconds: int = Field(default=28_800, gt=0, le=86_400)
    """`VECTAPILOT_STAFF_SESSION_LIFETIME_SECONDS` [P1: 8 hours]: a staff session's absolute
    lifetime. At most migration 0008's 24 hours. Beside it, `staff_idle_timeout_seconds`."""
    staff_idle_timeout_seconds: int = Field(default=1_800, gt=0, le=86_400)
    """`VECTAPILOT_STAFF_IDLE_TIMEOUT_SECONDS` [D12 (a): 30 minutes, a proposal, not a
    measurement] (M10 PR 9): a staff session with no request for this long is refused (the one
    401) for the rest of its life, beside the absolute lifetime. Kept in Redis, not in a column
    (`guards.limits`' activity window: opened at login, renewed by every request a member makes).
    The dashboard's automatic reads carry `X-VP-Poll` and only check the window (shesha
    2026-12-16), so an open dashboard left alone signs out too. At most
    `staff_session_lifetime_seconds`; set explicitly on a deployed environment (D18)."""
    staff_link_lifetime_seconds: int = Field(default=900, gt=0, le=3_600)
    """`VECTAPILOT_STAFF_LINK_LIFETIME_SECONDS` [P1: 15 minutes]: a one-time login link's lifetime
    (the owner CLI writes it). At most migration 0008's hour."""
    session_limit_business_per_minute: int = Field(default=60, ge=1, le=100_000)
    """`VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE` [proposal: 60, a placeholder, unmeasured]:
    new customer sessions per business per minute (S14: the per-business creation window, in
    Redis, failing closed): `POST /v1/widget/sessions` (`RouteSlug.SESSION`). Staff login has no
    window (step B3, zara's review): one keyed by a caller-written token prefix would only be a
    lockout switch; the link's 256 bits and single use are the control. M10 PR 9 (D19 (b)) adds
    the per-client windows below; this one stays the business's ceiling."""
    session_limit_client_per_minute: int = Field(default=10, ge=1, le=100_000)
    """`VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE` [proposal: 10, a placeholder, unmeasured]
    (M10 PR 9, D19 (b)): new customer sessions per client per business per minute, the client
    named by a short-lived hash of its IP address (`guards.clients`), checked in the same Redis
    script as the business's window, so a client over its own window spends none of the
    business's. At most `session_limit_business_per_minute`."""
    staff_login_limit_client_per_minute: int = Field(default=5, ge=1, le=100_000)
    """`VECTAPILOT_STAFF_LOGIN_LIMIT_CLIENT_PER_MINUTE` [proposal: 5, a placeholder, unmeasured]
    (M10 PR 9, D19 (b)): staff logins per client per business (the link's prefix) per minute,
    by the same client hash. The only login window: still no per-business one, which anyone
    could fill to lock a business's staff out (step B3)."""
    session_lookup_timeout_seconds: float = Field(default=2.0, gt=0, le=10, allow_inf_nan=False)
    """`VECTAPILOT_SESSION_LOOKUP_TIMEOUT_SECONDS` [proposal: 2 s, a safety bound, not a
    measurement]: one session lookup's limit, the role check and the transaction included. Past
    it the request gets S14's typed 503, never a hang."""
    cookie_insecure_dev: bool = False
    """`VECTAPILOT_COOKIE_INSECURE_DEV`: the staff cookie without `Secure` (and so named
    `vp_staff`, not `__Host-vp_staff`) for plain `http://localhost` (ADR 0019, Consequences).
    Local and test only (`INSECURE_COOKIE_ENVIRONMENTS`); anywhere else startup stops."""
    cors_dev_origins: tuple[Origin, ...] = ()
    """`VECTAPILOT_CORS_DEV_ORIGINS`: origins a local `next dev` server may call the API from
    (cut 6). Local only (`CORS_DEV_ENVIRONMENTS`); anywhere else a non-empty list stops startup.
    CORS stays off otherwise (D2 (a): same origin). Not wired in PR 1: no CORS middleware is
    installed whatever its value (cut 6; PR 4 decides whether `next dev` needs it)."""
    widget_turn_bound_seconds: float = Field(default=60.0, gt=0, le=120, allow_inf_nan=False)
    """`VECTAPILOT_WIDGET_TURN_BOUND_SECONDS` [D15 (a), P7: router 15 + turn 35 + margin 10 = 60 s,
    arithmetic over the defaults, not a measurement]: the outer bound of `POST
    /v1/widget/messages` (PR 2), past which the customer gets a `turn_timeout` hand-off. At least
    `agent_router_timeout_seconds + agent_turn_timeout_seconds`, so it only catches an overrun.
    The session response (PR 1) gives the widget its client timeout: this plus
    `WIDGET_CLIENT_MARGIN_SECONDS` (P7: 65 s)."""
    widget_confirm_timeout_seconds: float = Field(default=15.0, gt=0, le=60, allow_inf_nan=False)
    """`VECTAPILOT_WIDGET_CONFIRM_TIMEOUT_SECONDS` [P7: 15 s, proposed, not a measurement]: the
    widget's client timeout for a confirm, handed over in the session response. Above the session
    lookup, the limits, the confirm route's write backstop and its audit bound together
    (`CONFIRM_TIMING_RULE`), so the client never gives up on a write the server is still allowed
    to finish."""
    # ── Hand-offs and widget turns (M8 PR 2; D6 (a), S14, S17, P7) ──
    handoff_store_timeout_seconds: float = Field(default=2.0, gt=0, le=10, allow_inf_nan=False)
    """`VECTAPILOT_HANDOFF_STORE_TIMEOUT_SECONDS` [P7: 2 s, proposed, a safety bound, not a
    measurement]: one hand-off statement's limit, its transaction included (S14): storing a
    turn's hand-off and turn row, "talk to a person", a hand-off's status and a turn's rating
    (PR 2b). Past it a message still gets its guarded response (`queued: false`). Bounded while
    Postgres answers: an unresponsive server holds the request until the connection fails
    (`HANDOFF_TIMING_RULE`'s note). With the session lookup's limit it stays below
    `WIDGET_CLIENT_MARGIN_SECONDS`, so a slow store never pushes the response past the widget's
    client timeout (`HANDOFF_TIMING_RULE`)."""
    handoff_poll_limit_session_per_minute: int = Field(default=20, ge=1, le=100_000)
    """`VECTAPILOT_HANDOFF_POLL_LIMIT_SESSION_PER_MINUTE` [proposal: 20, a placeholder,
    unmeasured; P7's 5 s polling is 12 a minute]: status reads per session per minute (S17's
    per-session window, in Redis, failing closed). Polling is never the emergency path."""
    handoff_poll_limit_business_per_minute: int = Field(default=1_200, ge=1, le=100_000)
    """`VECTAPILOT_HANDOFF_POLL_LIMIT_BUSINESS_PER_MINUTE` [proposal: 1,200, a placeholder,
    unmeasured: 100 sessions polling at P7's 5 s]: status reads per business per minute, the
    route's own per-business window. At least the per-session window."""
    # ── Traces (M9 PR 1; ADR 0020, D1 (a), D2 (a), P2, P3) ──
    trace_store: Literal["off", "on"] = "off"
    """`VECTAPILOT_TRACE_STORE` [P2]: whether a request's trace is handed to the store. The root
    middleware (`trace.middleware.TraceRoot`) runs either way; `"off"` gives it the no-op sink, so
    the default path is byte-identical everywhere, and builds no wrapper and installs no record
    sink (O4: PR 2, PR 3). `infra/compose.yaml` sets `"on"` for `make up`; production's value waits
    for M10. `"on"` installs the record sink and hands each trace to the writer (PR 2,
    `trace.writer`), which stores it on its own one-connection engine."""
    trace_buffer_cap: int = Field(default=256, ge=16, le=4_096)
    """`VECTAPILOT_TRACE_BUFFER_CAP` [P3: a proposal, configuration, unmeasured]: spans and records
    one request may buffer (zara Z7). Past it each one is dropped and counted (`buffer_full`)."""
    trace_queue_size: int = Field(default=1_000, ge=1, le=100_000)
    """`VECTAPILOT_TRACE_QUEUE_SIZE` [P3: 1,000 requests, configuration, unmeasured]: finished
    requests waiting for the writer. Past it each one is dropped and counted (`queue_full`)."""
    trace_flush_rows: int = Field(default=100, ge=1, le=10_000)
    """`VECTAPILOT_TRACE_FLUSH_ROWS` [P3: 100, configuration]: a batch is written once it holds
    about this many rows, or `trace_flush_seconds` after its first request, whichever is first."""
    trace_flush_seconds: float = Field(default=1.0, gt=0, le=60, allow_inf_nan=False)
    """`VECTAPILOT_TRACE_FLUSH_SECONDS` [P3: 1 s, configuration]: the longest a batch waits for
    more requests once it has one."""
    trace_write_timeout_seconds: float = Field(default=2.0, gt=0, le=10, allow_inf_nan=False)
    """`VECTAPILOT_TRACE_WRITE_TIMEOUT_SECONDS` [P3: 2 s, the store bound M8 uses, a safety bound,
    not a measurement]: one business's write (its transaction, each statement bounded on the
    server too); past it the batch is dropped and counted (`write_timeout`). Also the whole bound
    of the final flush at shutdown."""

    # ── The response cache (M9 PR 7, ADR 0020 decision 7; D10 (a), D11 (a), O14, P3) ──
    # Built and off: nothing hands the store to a gateway in M9. Which businesses may ever use it
    # is per business (`cache_config_dir`); its startup refusals live in `create_app`
    # (`vectapilot_api.cache.config`), never here: the MCP server and every CLI build Settings.
    cache_config_dir: Path | None = None
    """`VECTAPILOT_CACHE_CONFIG_DIR`: the folder of per-business cache files
    (`businesses/<business_id>.json`, `response_cache: "off" | "on"`, default off). Optional:
    without it, and for a business without a file, the cache is off. Read whole and validated at
    startup (`cache.config.load_cache_dir`); `on` is refused for a health, unknown or unresolved
    business type, and needs `cache_redis_url` naming another server than `redis_url`."""
    cache_redis_url: Secret[RedisDsn] | None = None
    """`VECTAPILOT_CACHE_REDIS_URL`: the cache's own Redis (`redis-cache` under compose's `cache`
    profile: 64 MB, `allkeys-lru`, no persistence), never the limiter's (`redis_url`): an LRU
    eviction there could drop a budget or a rate window. Unused while no business has
    `response_cache = on`."""
    cache_ttl_seconds: int = Field(default=86_400, ge=60, le=7 * 86_400)
    """`VECTAPILOT_CACHE_TTL_SECONDS` [P3: 24 h, configuration, unmeasured]: every entry's
    lifetime."""
    cache_timeout_seconds: float = Field(default=0.1, gt=0, le=2, allow_inf_nan=False)
    """`VECTAPILOT_CACHE_TIMEOUT_SECONDS` [P3: 100 ms, a bound, not a measurement]: each `get` and
    `set`'s limit (and the startup policy check's); past it the call is a miss or a dropped
    write (fails open)."""
    cache_namespace_version: int = Field(default=1, ge=1, le=10_000)
    """`VECTAPILOT_CACHE_NAMESPACE_VERSION`: hashed into every stored key, so raising it makes
    every earlier entry unreachable at once (they expire by their TTL or LRU)."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Keep pydantic-settings' default sources and order; refuse an API key in a `.env` file.

        pydantic-settings builds one source per place a value can come from and calls this hook
        before reading any of them. Calling the `.env` source returns what the file holds, keyed
        by field name (the prefix and the letter case already handled), so the check needs no
        parsing of its own. It refuses the key even when the process environment also has one:
        a file in the repo tree is readable by every tool and agent (ADR 0007).

        Its limit: it sees only the `PROCESS_ENV_ONLY` names in the one `.env` file read here. A
        key under another name (the SDK's `ANTHROPIC_API_KEY`), in another file, or loaded into
        the environment by a tool (`uv run --env-file`) is not detected by this check.

        On a deployed environment (M10 PR 5) the `.env` file is neither read nor a source
        (`deployed_sources`), so there is nothing to check.
        """
        deployed = deployed_sources(
            settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
        )
        if deployed is not None:
            return deployed
        in_file = dotenv_settings()
        if found := [name for name in PROCESS_ENV_ONLY if name in in_file]:
            # A ValidationError like every other settings rule. Built from fixed text: the key
            # is never passed in, so no form of this error can carry it.
            raise ValidationError.from_exception_data(
                cls.__name__,
                [
                    {
                        "type": PydanticCustomError(
                            "key_in_env_file",
                            f"{PROCESS_ENV_ONLY[name]} must come from the process environment"
                            " only, never a .env file: remove it from the file",
                        ),
                        "loc": (name,),
                        "input": None,
                    }
                    for name in found
                ],
                hide_input=True,
            )
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    @model_validator(mode="after")
    def _llm_rules(self) -> Self:
        """ADR 0006's fail-fast rules. Every message names fields and rules, never a value."""
        problems: list[str] = []
        if self.environment in FAKE_PROVIDER_ENVIRONMENTS and self.llm_provider != "fake":
            problems.append("llm_provider must be 'fake' when environment is 'test' or 'ci'")
        if self.environment in PAID_PROVIDER_ENVIRONMENTS and self.llm_provider == "fake":
            problems.append("llm_provider must not be 'fake' when environment is 'production'")
        if self.environment in ZERO_COST_ENVIRONMENTS:
            # D3 (a), M10 PR 5: staging is $0 by construction (a red proof).
            if self.llm_provider != "fake":
                problems.append(
                    "llm_provider must be 'fake' when environment is 'staging' (D3: $0 in M10)"
                )
            if self.api_allow_paid_llm:
                problems.append(
                    "api_allow_paid_llm (VECTAPILOT_API_ALLOW_PAID_LLM) must be false when"
                    " environment is 'staging' (D3: $0 in M10)"
                )
            # zara's PR 5 review, S3: no model key at all, set or merely present (fixed text:
            # the variables are named, never a value).
            if self.anthropic_api_key is not None or self.voyage_api_key is not None:
                problems.append(STAGING_KEY_SETTING_REFUSED)
            if any(name.upper() in PROVIDER_KEY_ENV_VARS for name in os.environ):
                problems.append(STAGING_KEY_ENV_REFUSED)
        if self.environment in DEPLOYED_ENVIRONMENTS and self.log_level == "DEBUG":
            problems.append(
                "log_level may not be 'DEBUG' on a deployed environment (staging or production)"
            )
        if self.llm_provider == "anthropic":
            key = self.anthropic_api_key
            if key is None or not key.get_secret_value().strip():
                problems.append(
                    "anthropic_api_key (VECTAPILOT_ANTHROPIC_API_KEY) is required when"
                    " llm_provider is 'anthropic'"
                )
            if found := [name for name in ANTHROPIC_SDK_ENV_VARS if name in os.environ]:
                problems.append(
                    f"{', '.join(found)} must not be set when llm_provider is 'anthropic'"
                    " (the SDK would read them): unset them"
                )
            if found := variables_set(os.environ, TLS_ENV_VARS):
                problems.append(
                    f"{', '.join(found)} must not be set when llm_provider is 'anthropic'"
                    " (they replace the OS trust store or write TLS session keys): unset them"
                )
        if self.llm_deadline_seconds < self.llm_attempt_timeout_seconds:
            problems.append("llm_deadline_seconds must be >= llm_attempt_timeout_seconds")
        if self.llm_backoff_cap_seconds < self.llm_backoff_base_seconds:
            problems.append("llm_backoff_cap_seconds must be >= llm_backoff_base_seconds")
        if self.rag_candidate_k < self.rag_context_k:
            # M3 PR 4: the answer takes its rag_context_k hits from the top of the fused list.
            problems.append("rag_candidate_k must be >= rag_context_k")
        problems += self._embedding_problems()
        problems += self._agent_problems()
        if self.extraction_config_dir is not None and self.corpus_dir is None:
            problems.append(
                "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with extraction_config_dir: each"
                " business's type is checked in both"
            )
        problems += self._guard_problems()
        problems += self._session_problems()
        problems += self._pool_problems()
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _session_problems(self) -> list[str]:
        """M8 PR 1's fail-fast rules for sessions. Every message names fields, never a value."""
        problems: list[str] = []
        deployed = self.environment in DEPLOYED_ENVIRONMENTS
        if deployed and self.public_origin is not None and is_loopback_http(self.public_origin):
            problems.append(
                "public_origin must be https on a deployed environment (staging or production)"
            )
        if self.cookie_insecure_dev and self.environment not in INSECURE_COOKIE_ENVIRONMENTS:
            problems.append(
                "cookie_insecure_dev may be true only when environment is local or test"
            )
        if self.cors_dev_origins and self.environment not in CORS_DEV_ENVIRONMENTS:
            problems.append("cors_dev_origins may be set only when environment is local")
        if self.widget_config_dir is not None and self.corpus_dir is None:
            problems.append(
                "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with widget_config_dir: each"
                " business's type and languages come from its corpus manifest"
            )
        if self.retention_config_dir is not None and self.corpus_dir is None:
            problems.append(RETENTION_NEEDS_CORPUS)
        if self.ui_dir is not None and self.public_origin is None:
            problems.append(UI_DIR_NEEDS_ORIGIN)
        turn = self.agent_router_timeout_seconds + self.agent_turn_timeout_seconds
        if self.widget_turn_bound_seconds < turn:
            problems.append(
                "widget_turn_bound_seconds must be >= agent_router_timeout_seconds +"
                " agent_turn_timeout_seconds (D15: the bound only catches an overrun)"
            )
        confirm = (
            self.session_lookup_timeout_seconds
            + self.guard_redis_timeout_seconds
            + CONFIRM_WRITE_BACKSTOP_SECONDS
            + CONFIRM_AUDIT_BOUND_SECONDS
        )
        if self.widget_confirm_timeout_seconds <= confirm:
            problems.append(CONFIRM_TIMING_RULE)
        store = self.session_lookup_timeout_seconds + self.handoff_store_timeout_seconds
        if store >= WIDGET_CLIENT_MARGIN_SECONDS:
            problems.append(HANDOFF_TIMING_RULE)
        if self.handoff_poll_limit_session_per_minute > self.handoff_poll_limit_business_per_minute:
            problems.append(
                "handoff_poll_limit_session_per_minute must be <="
                " handoff_poll_limit_business_per_minute"
            )
        if self.session_limit_client_per_minute > self.session_limit_business_per_minute:
            problems.append(
                "session_limit_client_per_minute must be <= session_limit_business_per_minute"
            )
        if self.staff_idle_timeout_seconds > self.staff_session_lifetime_seconds:
            problems.append(
                "staff_idle_timeout_seconds must be <= staff_session_lifetime_seconds (D12: the"
                " idle timeout sits beside the absolute lifetime)"
            )
        return problems

    def _pool_problems(self) -> list[str]:
        """M10 PR 6's rules for pools (D16 (a)), in every environment: the connection budget, the
        Redis backstops, and no Redis URL that overrides the pool settings. Fixed text."""
        problems: list[str] = []
        per_process = self.db_pool_size + self.db_max_overflow + 1  # + the trace writer's one
        if self.db_api_instances * per_process > self.db_connection_budget:
            problems.append(CONNECTION_BUDGET_RULE)
        backstops = (self.redis_socket_timeout_seconds, self.redis_socket_connect_timeout_seconds)
        if min(backstops) < self.readiness_timeout_seconds:
            problems.append(REDIS_BACKSTOP_RULE)
        for setting, url in self._redis_urls():
            if problem := redis_pool_problem(url, setting):
                problems.append(problem)
        return problems

    def _redis_urls(self) -> list[tuple[str, str]]:
        """Each Redis URL that is set, with its setting's name: the limiter's, then the cache's.
        Unwrapped for the transport rules only, never printed."""
        return [
            (setting, str(secret.get_secret_value()))
            for setting, secret in (
                ("redis_url", self.redis_url),
                ("cache_redis_url", self.cache_redis_url),
            )
            if secret is not None
        ]

    def _guard_problems(self) -> list[str]:
        """M7 PR 1's fail-fast rules for the guards. Every message names fields, never a value."""
        problems: list[str] = []
        if self.guard_routes == "off" and self.environment not in GUARD_OFF_ENVIRONMENTS:
            problems.append("guard_routes may be 'off' only when environment is local, test or ci")
        if self.guard_config_dir is not None and self.corpus_dir is None:
            problems.append(
                "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with guard_config_dir: each"
                " business's type and languages come from its corpus manifest"
            )
        if self.guard_limit_customer_per_minute > self.guard_limit_business_per_minute:
            problems.append(
                "guard_limit_customer_per_minute must be <= guard_limit_business_per_minute"
            )
        if self.guard_redis_timeout_seconds > self.readiness_timeout_seconds:
            problems.append("guard_redis_timeout_seconds must be <= readiness_timeout_seconds")
        if (self.spend_config_dir is None) != (self.provider_monthly_limit_usd is None):
            problems.append(SPEND_SETTINGS_PAIRED)
        return problems

    def _embedding_problems(self) -> list[str]:
        """ADR 0008's fail-fast rules, as ADR 0006's for the LLM provider. Never a value."""
        problems: list[str] = []
        if self.environment in FAKE_PROVIDER_ENVIRONMENTS and self.embeddings_provider != "fake":
            problems.append("embeddings_provider must be 'fake' when environment is 'test' or 'ci'")
        if self.environment in PAID_PROVIDER_ENVIRONMENTS and self.embeddings_provider == "fake":
            problems.append(
                "embeddings_provider must not be 'fake' when environment is 'production'"
            )
        if self.environment in ZERO_COST_ENVIRONMENTS and self.embeddings_provider != "fake":
            problems.append(
                "embeddings_provider must be 'fake' when environment is 'staging' (D3: $0 in M10)"
            )
        if self.embeddings_provider == "voyage":
            key = self.voyage_api_key
            if key is None or not key.get_secret_value().strip():
                problems.append(
                    "voyage_api_key (VECTAPILOT_VOYAGE_API_KEY) is required when"
                    " embeddings_provider is 'voyage'"
                )
            if found := variables_set(os.environ, TLS_ENV_VARS):
                problems.append(
                    f"{', '.join(found)} must not be set when embeddings_provider is 'voyage'"
                    " (they replace the OS trust store or write TLS session keys): unset them"
                )
        return problems

    def _agent_problems(self) -> list[str]:
        """M5 PR 4's fail-fast rules for the agent. Every message names fields, never a value."""
        problems: list[str] = []
        if self.agent_llm_deadline_seconds < self.agent_llm_attempt_timeout_seconds:
            problems.append(
                "agent_llm_deadline_seconds must be >= agent_llm_attempt_timeout_seconds"
            )
        # M7 PR 5 (G9): each step may also reserve and settle its budget, each call bounded by
        # the Redis timeout. With the defaults: 8 x 4 + 2 x 4 x 0.25 = 34 <= 35 (arithmetic).
        steps = self.agent_max_steps
        turn = self.agent_llm_deadline_seconds * steps
        turn += 2 * steps * self.guard_redis_timeout_seconds
        if turn > self.agent_turn_timeout_seconds:
            problems.append(TURN_TIMEOUT_RULE)
        router_call = self.agent_llm_deadline_seconds + 2 * self.guard_redis_timeout_seconds
        if self.agent_router_timeout_seconds < router_call:
            problems.append(ROUTER_TIMEOUT_RULE)
        if (
            self.agent_router_timeout_seconds + self.agent_turn_timeout_seconds
            > AGENT_ROUTER_TURN_BOUND_SECONDS
        ):
            problems.append(
                "agent_router_timeout_seconds + agent_turn_timeout_seconds must be <="
                f" {AGENT_ROUTER_TURN_BOUND_SECONDS:g} (AGENT_ROUTER_TURN_BOUND_SECONDS)"
            )
        if self.agent_router == "on":
            if self.agent_router_model_dir is None:
                problems.append("agent_router_model_dir is required when agent_router is 'on'")
            if self.tools_config_dir is None:
                problems.append("tools_config_dir is required when agent_router is 'on'")
        if self.tools_config_dir is not None and self.corpus_dir is None:
            problems.append(
                "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with tools_config_dir: W11 checks"
                " each business's type in both"
            )
        return problems

    def require_api_paid_provider_opt_in(self) -> None:
        """The API server's startup rule (2026-10-22, D9 2026-10-23): a paid provider, any setting
        in `API_PAID_PROVIDERS`, needs `api_allow_paid_llm`.

        Not one of `_llm_rules`: the measurement CLI and the eval harness build the same Settings,
        and their `--live` runs must keep working under their own cap, so only `create_app` calls
        this. Every value but the fake counts as paid, so a provider added later is refused until
        opted in. Raised as a ValidationError like every other settings rule, one error per paid
        setting, from fixed text: only setting names from the tuple are passed in, never a value.
        """
        paid = [name for name in API_PAID_PROVIDERS if getattr(self, name) != "fake"]
        if not paid or self.api_allow_paid_llm:
            return
        raise ValidationError.from_exception_data(
            type(self).__name__,
            [
                {
                    "type": PydanticCustomError(
                        "paid_provider_not_opted_in", API_PAID_REFUSED, {"setting": name}
                    ),
                    "loc": ("api_allow_paid_llm",),
                    "input": None,
                }
                for name in paid
            ],
            hide_input=True,
        )

    def guarded_routes_serve_businesses(self) -> bool:
        """Whether a guarded route serves any business: `/v1/agent` (its confirm route included)
        with a tool folder or `/v1/extractions` with an extraction folder while `guard_routes` is
        on, or `/v1/answer` and `/v1/kb/search` while `guard_answer` is on."""
        configured = self.tools_config_dir is not None or self.extraction_config_dir is not None
        return (self.guard_routes == "on" and configured) or self.guard_answer == "on"

    def guards_not_configured(self) -> bool:
        """Whether guarded routes serve businesses without a guard folder: allowed only in local,
        test and ci, where those routes hand off every message (`guards_not_configured`)."""
        return self.guarded_routes_serve_businesses() and self.guard_config_dir is None

    def require_guard_config(self) -> None:
        """The API server's startup rule (M7 PR 1, G4): outside local, test and ci, guarded routes
        that serve businesses need the guard folder. Like `require_api_paid_provider_opt_in`, only
        `create_app` calls it (the MCP server and the CLIs build Settings without the folder).
        Raised as a ValidationError from fixed text."""
        if not self.guards_not_configured() or self.environment in GUARD_OFF_ENVIRONMENTS:
            return
        raise ValidationError.from_exception_data(
            type(self).__name__,
            [
                {
                    "type": PydanticCustomError("guards_not_configured", GUARD_CONFIG_REFUSED),
                    "loc": ("guard_config_dir",),
                    "input": None,
                }
            ],
            hide_input=True,
        )

    def require_public_origin(self) -> None:
        """The API server's startup rule (M8 PR 1, M10 PR 5): a deployed environment needs
        `public_origin`. Like `require_guard_config`, only `create_app` calls it (the MCP server
        and the CLIs build Settings without it). Raised as a ValidationError from fixed text."""
        if self.environment not in DEPLOYED_ENVIRONMENTS or self.public_origin is not None:
            return
        raise ValidationError.from_exception_data(
            type(self).__name__,
            [
                {
                    "type": PydanticCustomError("public_origin_required", PUBLIC_ORIGIN_REFUSED),
                    "loc": ("public_origin",),
                    "input": None,
                }
            ],
            hide_input=True,
        )

    def require_deployed_settings(self) -> None:
        """The API server's startup rules for a deployed environment that Settings alone can
        decide (M10 PR 5; D18 (a), P1, R5). Only `create_app` calls it: an owner command run on
        a deployed stack serves nothing, so none of these applies to it. One error per rule, fixed
        text naming settings only (R7); nothing outside `DEPLOYED_ENVIRONMENTS`, but for the
        transport, surface and retention rules, which have their own allowlists (below).

        - D18: each of `DEPLOYED_LIMITS` set explicitly (any source but a default: in
          `model_fields_set`), even to its default's value: the platform spec decides it.
        - P1: `trace_store` is "on".
        - R5: `VECTAPILOT_MIGRATION_DATABASE_URL` is not in the process environment at all (in
          any letter case, as pydantic-settings would read it): platforms often inject a database
          URL into every service, and only the release task and owner commands may hold it. The
          same for `VECTAPILOT_PURGE_DATABASE_URL` (M10 PR 11): only the scheduled purge and the
          release task hold the purge role's URL.
        - M10 PR 11 (rule 9), outside `RETENTION_DEFAULT_ENVIRONMENTS` (its own allowlist):
          `retention_config_dir` is set (`create_app` then requires a file for every configured
          business, `retention.config`).
        - D16 (a), M10 PR 6: each of `DEPLOYED_SIZING` set explicitly, as D18's limits.
        - D15 (a'), M10 PR 6, outside `PLAIN_TRANSPORT_ENVIRONMENTS` (its own allowlist, so an
          environment added later needs TLS too): the database URL says `ssl=verify-full` and
          nothing else (S1; S3, decided by shesha 2026-12-11: the API's own URL too, PR 14
          mounts the CA file, which ledger N11 requires and pins by
          `VECTAPILOT_DATABASE_CA_SHA256`), and the Redis URLs are `rediss://` with a password
          and no query key but `db` (S2), so redis-py's certificate checks stay on
          (`transport`). Inside it (ledger N14) each Redis URL is `redis://` to a host of this
          machine or the compose stack.
        - D7 (a), M10 PR 9, outside `BOTH_SURFACES_ENVIRONMENTS` (its own allowlist): `surface`
          names one surface (`SURFACE_REQUIRED`).
        - D19 (b), M10 PR 9 (zara's review): uvicorn's proxy trust is a decision, read from the
          process environment as uvicorn reads it (`proxy.proxy_trust_problems`): set, never
          `*` or every address, not loopback only, narrow (Q1 (a), M10 PR 14b: no IPv4 network
          wider than /16, no IPv6 wider than /48, together less than a /8 or a /32), no Unix
          socket, proxy headers on.
        - M10 PR 14b (zara's N6, [proposal]): one uvicorn process per container
          (`proxy.worker_problems`): `UVICORN_WORKERS` and `WEB_CONCURRENCY` unset or 1, so D16
          (a)'s connection budget, which counts one engine per instance, holds.
        """
        errors = self._transport_errors()
        if self.surface is None and self.environment not in BOTH_SURFACES_ENVIRONMENTS:
            errors.append((PydanticCustomError("surface_required", SURFACE_REQUIRED), "surface"))
        if (
            self.retention_config_dir is None
            and self.environment not in RETENTION_DEFAULT_ENVIRONMENTS
        ):
            refused = PydanticCustomError("retention_required", RETENTION_REQUIRED)
            errors.append((refused, "retention_config_dir"))
        if self.environment in DEPLOYED_ENVIRONMENTS:
            errors += self._deployed_errors()
        if not errors:
            return
        raise ValidationError.from_exception_data(
            type(self).__name__,
            [{"type": error, "loc": (loc,), "input": None} for error, loc in errors],
            hide_input=True,
        )

    def _deployed_errors(self) -> list[tuple[PydanticCustomError, str]]:
        """`require_deployed_settings`' rules for `DEPLOYED_ENVIRONMENTS` (its docstring)."""
        errors: list[tuple[PydanticCustomError, str]] = []
        if missing := [name for name in DEPLOYED_LIMITS if name not in self.model_fields_set]:
            names = {"names": ", ".join(missing)}
            refused = PydanticCustomError("placeholder_limits", PLACEHOLDER_LIMITS_REFUSED, names)
            errors.append((refused, missing[0]))
        if missing := [name for name in DEPLOYED_SIZING if name not in self.model_fields_set]:
            names = {"names": ", ".join(missing)}
            errors.append((PydanticCustomError("sizing_unset", SIZING_REFUSED, names), missing[0]))
        if self.trace_store != "on":
            errors.append(
                (PydanticCustomError("trace_store_off", TRACE_STORE_REFUSED), "trace_store")
            )
        if any(name.upper() == OWNER_URL_IN_API for name in os.environ):
            errors.append(
                (PydanticCustomError("owner_url_in_api", OWNER_URL_REFUSED), "environment")
            )
        if any(name.upper() == PURGE_URL_IN_API for name in os.environ):
            errors.append(
                (PydanticCustomError("purge_url_in_api", PURGE_URL_REFUSED), "environment")
            )
        if any(name.upper() == RESTORED_URL_IN_API for name in os.environ):
            errors.append(
                (PydanticCustomError("restored_url_in_api", RESTORED_URL_REFUSED), "environment")
            )
        for problem in proxy_trust_problems(os.environ):  # M10 PR 9 (D19 (b)): `proxy`
            errors.append((PydanticCustomError("proxy_trust", problem), "environment"))
        for problem in worker_problems(os.environ):  # M10 PR 14b (zara's N6): `proxy`
            errors.append((PydanticCustomError("uvicorn_workers", problem), "environment"))
        return errors

    def _transport_errors(self) -> list[tuple[PydanticCustomError, str]]:
        """D15 (a') (`transport`): in `PLAIN_TRANSPORT_ENVIRONMENTS` only the local-host rule for
        each Redis URL set (ledger N14, `transport.redis_local_problem`: a shell whose environment
        is unset says `local`, and none of the rules below binds there); elsewhere the
        database URL uses TLS and each Redis URL set is D15 (a')'s, and (ledger N8's Redis part)
        the process's environment holds none of the variables redis-py's TLS context reads
        (`transport.redis_tls_env_problem`): `redis_url` is required, so every API has a Redis
        client, and the limiter, the session idle window, `/readyz` and the cache store all use
        clients built from these URLs in `create_app` (`tests/test_environments.py` pins where
        Redis clients are built). The database's environment rules (`db.require_tls`'s, which
        the engines apply again in the lifespan) are reported here too, so a deployed API names
        every problem at once (zara's review nit), `~/.postgresql/root.crl` included (N13), and
        `PGSSLROOTCERT` required and pinned by `VECTAPILOT_DATABASE_CA_SHA256` (N11; both read
        from the process environment, as `require_tls` reads them, never a Settings field).
        Fixed text, never a URL, a value or a path."""
        if self.environment in PLAIN_TRANSPORT_ENVIRONMENTS:
            return [
                (PydanticCustomError("redis_local", problem), setting)
                for setting, url in self._redis_urls()
                if (problem := redis_local_problem(url, setting))
            ]
        errors: list[tuple[PydanticCustomError, str]] = []
        database = str(self.database_url.get_secret_value())
        if problem := postgres_tls_problem(database):
            errors.append((PydanticCustomError("database_tls", problem), "database_url"))
        for problem in filter(
            None,
            (
                postgres_key_log_problem(os.environ),
                postgres_tls_env_problem(os.environ),
                postgres_root_crl_problem(os.environ),
                postgres_root_cert_problem(os.environ),
            ),
        ):
            errors.append((PydanticCustomError("database_tls_env", problem), "database_url"))
        for setting, url in self._redis_urls():
            if problem := redis_tls_problem(url, setting):
                errors.append((PydanticCustomError("redis_tls", problem), setting))
        if problem := redis_tls_env_problem(os.environ):
            errors.append((PydanticCustomError("redis_tls_env", problem), "environment"))
        return errors

    def llm_retry_policy(self) -> RetryPolicy:
        """The retry settings as H2's `RetryPolicy` (valid by construction: see `_llm_rules`)."""
        return RetryPolicy(
            max_retries=self.llm_max_retries,
            base_delay_s=self.llm_backoff_base_seconds,
            max_delay_s=self.llm_backoff_cap_seconds,
        )


class MigrationSettings(VectaPilotSettings):
    """What Alembic and `vectapilot-db-provision` read; the API never does (ADR 0009).

    The owner's URL is a separate variable from the API's, so the API process can be started
    without it: the API logs in as `vectapilot_app`, never as the owner.
    """

    environment: Environment = "local"
    """`VECTAPILOT_ENVIRONMENT`, as in `Settings`: provisioning marks a deployed database with it
    and refuses a database marked for another environment (`db_provision`, M10 PR 5)."""
    migration_database_url: Secret[PostgresDsn]
    """`VECTAPILOT_MIGRATION_DATABASE_URL`: the role that owns the schema and runs migrations."""
    database_url: Secret[PostgresDsn] | None = None
    """The API's URL (`vectapilot_app` and its password). Only `vectapilot-db-provision` needs it:
    it sets that password on the role, so the password has one source."""

    # ── The app role's server-side limits (M10 PR 6; D16 (a)) ──
    # Set by provisioning outside `UNLIMITED_ROLE_ENVIRONMENTS` only, on the role in the current
    # database (`ALTER ROLE ... IN DATABASE ... SET`), never by a migration.
    app_statement_timeout_ms: int = Field(default=10_000, ge=1, le=600_000)
    """`VECTAPILOT_APP_STATEMENT_TIMEOUT_MS` [D16 (a): 10 s, a proposal, unmeasured]: the app
    role's `statement_timeout` on a deployed database. Routes that `SET LOCAL` one keep theirs
    (the trace writer, the tool executor, the ops report, the staff metrics)."""
    app_idle_in_transaction_timeout_ms: int = Field(default=30_000, ge=1, le=3_600_000)
    """`VECTAPILOT_APP_IDLE_IN_TRANSACTION_TIMEOUT_MS` [D16 (a): 30 s, a proposal, unmeasured]:
    the app role's `idle_in_transaction_session_timeout` on a deployed database."""
    app_connection_limit: int | None = Field(default=None, ge=1, le=10_000)
    """`VECTAPILOT_APP_CONNECTION_LIMIT`: the app role's `CONNECTION LIMIT` on a deployed
    database, where provisioning refuses to run without it (no default: only the platform spec
    knows it). At least the API's `db_connection_budget` plus the app-role commands that may run
    at the same time (the guards scan and the ops report, one connection each) [proposal]. A
    cluster-wide role attribute, unlike the two timeouts."""

    def app_role_limits(self) -> "AppRoleLimits | None":
        """The three limits, or None while `app_connection_limit` is unset (provisioning then
        refuses a deployed environment, and needs none elsewhere)."""
        if self.app_connection_limit is None:
            return None
        return AppRoleLimits(
            statement_timeout_ms=self.app_statement_timeout_ms,
            idle_in_transaction_timeout_ms=self.app_idle_in_transaction_timeout_ms,
            connection_limit=self.app_connection_limit,
        )

    # ── The purge role (M10 PR 11; D13 (a), migration 0017) ──
    purge_database_url: Secret[PostgresDsn] | None = None
    """`VECTAPILOT_PURGE_DATABASE_URL`: the scheduled purge's URL (`vectapilot_purge` and its
    password). `vectapilot-db-provision` sets that password on the role (its one source, as the
    API's URL is the app role's) and turns its login on; the scheduled purge connects with it
    (`retention.cli`). Required to provision a deployed environment (the purges run there under
    this role, D13 (a)); optional in local, test and ci, where the role then stays NOLOGIN."""
    purge_statement_timeout_ms: int = Field(default=60_000, ge=1, le=600_000)
    """`VECTAPILOT_PURGE_STATEMENT_TIMEOUT_MS` [proposal, unmeasured: 60 s, a purge deletes in
    bulk]: the purge role's `statement_timeout` on a deployed database."""
    purge_idle_in_transaction_timeout_ms: int = Field(default=30_000, ge=1, le=3_600_000)
    """`VECTAPILOT_PURGE_IDLE_IN_TRANSACTION_TIMEOUT_MS` [proposal, unmeasured: 30 s, the app
    role's]: the purge role's `idle_in_transaction_session_timeout` on a deployed database."""
    purge_connection_limit: int = Field(default=2, ge=1, le=10)
    """`VECTAPILOT_PURGE_CONNECTION_LIMIT` [proposal: 2]: the purge role's `CONNECTION LIMIT`. The
    scheduled purge holds one connection at a time (one business per transaction, no pool); the
    second is headroom for a dry run while a scheduled run is still going."""

    def purge_role_limits(self) -> "AppRoleLimits":
        """The purge role's three limits (each has a default: a fixed, small workload)."""
        return AppRoleLimits(
            statement_timeout_ms=self.purge_statement_timeout_ms,
            idle_in_transaction_timeout_ms=self.purge_idle_in_transaction_timeout_ms,
            connection_limit=self.purge_connection_limit,
        )


@dataclass(frozen=True)
class AppRoleLimits:
    """What provisioning sets on the app role outside `UNLIMITED_ROLE_ENVIRONMENTS` (D16 (a)), and
    on the purge role (M10 PR 11): one shape for both."""

    statement_timeout_ms: int
    idle_in_transaction_timeout_ms: int
    connection_limit: int
