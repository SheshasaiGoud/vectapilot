import os

# Before any app import (ADR 0006): tests run as `test` with the fake provider, and no key or SDK
# variable from the developer's shell reaches them. `Settings` refuses anything but the fake
# provider in `test`, so a test can never make a paid call. (Ruff allows `os.environ` changes
# above imports.)
os.environ["VECTAPILOT_ENVIRONMENT"] = "test"
os.environ["VECTAPILOT_LLM_PROVIDER"] = "fake"
os.environ["VECTAPILOT_EMBEDDINGS_PROVIDER"] = "fake"  # ADR 0008: tests never embed for real
os.environ.pop("VECTAPILOT_ANTHROPIC_API_KEY", None)
os.environ.pop("VECTAPILOT_VOYAGE_API_KEY", None)
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
os.environ.pop("ANTHROPIC_BASE_URL", None)
os.environ.pop("ANTHROPIC_LOG", None)
os.environ.pop("ANTHROPIC_CUSTOM_HEADERS", None)
# Settings refuses these with the anthropic provider (config.TLS_ENV_VARS), and outside local, test
# and ci for Redis and the database (ledger N8); a developer's shell may set them, which would break
# the tests that build anthropic or deployed settings.
os.environ.pop("SSL_CERT_FILE", None)
os.environ.pop("SSL_CERT_DIR", None)
os.environ.pop("SSLKEYLOGFILE", None)
os.environ.pop("PGSSLCRL", None)
os.environ.pop("PGSSLMINPROTOCOLVERSION", None)
os.environ.pop("PGSSLMAXPROTOCOLVERSION", None)
os.environ.pop("OPENSSL_CONF", None)
# Ledger N11: the database's trust anchor and its pin come from `pinned_database_ca` below, never
# from a developer's shell.
os.environ.pop("PGSSLROOTCERT", None)
os.environ.pop("VECTAPILOT_DATABASE_CA_SHA256", None)

from collections.abc import Iterator, Mapping
from typing import Any, Final

import pytest
from _pytest.junitxml import xml_key as junit_report_key
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.sharding import (
    JUNIT_PROPERTY,
    SHARD_ENV,
    Shard,
    ShardError,
    file_weights,
    parse_shard,
    split,
)
from tests.tls_certs import PROVIDER_CA, PROVIDER_CA_SHA256
from vectapilot_api.config import Settings
from vectapilot_api.main import create_app

TEST_SETTINGS_FIELDS: Final[dict[str, Any]] = {
    "environment": "test",
    # Port 1 is unreachable on purpose: unit tests must never depend on a running database.
    "database_url": "postgresql+asyncpg://vectapilot:not-a-real-secret@127.0.0.1:1/vectapilot",
    "redis_url": "redis://:not-a-real-secret@127.0.0.1:1/0",
    "readiness_timeout_seconds": 0.5,
    "log_level": "INFO",
    # M10 PR 6 (D16 (a)): the defaults, written out (`test_pools.py` pins them).
    "db_pool_size": 5,
    "db_max_overflow": 10,
    "db_pool_timeout_seconds": 30.0,
    "db_api_instances": 1,
    "db_connection_budget": 100,
    "redis_max_connections": 100,
    "redis_socket_timeout_seconds": 10.0,
    "redis_socket_connect_timeout_seconds": 10.0,
    "llm_provider": "fake",
    "llm_attempt_timeout_seconds": 15.0,
    "llm_deadline_seconds": 30.0,
    "llm_max_retries": 2,
    "llm_backoff_base_seconds": 0.5,
    "llm_backoff_cap_seconds": 8.0,
    "llm_max_repairs": 1,
    "anthropic_api_key": None,
    "api_allow_paid_llm": False,
    "embeddings_provider": "fake",
    "embeddings_model": None,
    "embeddings_dimension": 1024,
    "embeddings_timeout_seconds": 30.0,
    "voyage_api_key": None,
    "rag_min_score": 0.3,
    "rag_context_k": 5,
    "rag_weak_evidence_outcome": "dont_know",
    "rag_retrieval_mode": "vector",
    "rag_candidate_k": 20,
    "rag_rrf_k": 60,
    "tools_config_dir": None,
    "action_lifetime_seconds": 900,
    "corpus_dir": None,
    "extraction_config_dir": None,
    "agent_llm_attempt_timeout_seconds": 6.0,
    "agent_llm_deadline_seconds": 8.0,
    "agent_max_steps": 4,
    "agent_turn_timeout_seconds": 35.0,
    "agent_router": "off",
    "agent_router_model_dir": None,
    "agent_router_timeout_seconds": 15.0,
    # M10 PR 5 (D18): read only by a deployed create_app; tests of that rule set it.
    "health_handoff_only_acknowledged": False,
    "guard_routes": "on",
    "guard_answer": "off",
    "guard_config_dir": None,
    # Far above test volume (M7 PR 5's plan; diego's review): the canary posts one BAIT_CUSTOMER
    # throughout, and CI's integration job shares one Redis database across tests. The plan's
    # placeholders stay the Settings defaults (`test_limit_settings.py` pins them); a test that
    # needs a small limit passes it.
    "guard_limit_business_per_minute": 100_000,
    "guard_limit_customer_per_minute": 100_000,
    "guard_budget_usd_per_business_per_day": "100",
    "guard_redis_timeout_seconds": 0.25,
    # M10 PR 10 (D17 (a)): no spend folder (every business the platform's budget, as before) and
    # the reader's proposed cache time; a test that checks the spend controls sets its own.
    "spend_config_dir": None,
    "provider_monthly_limit_usd": None,
    "paid_calls_cache_seconds": 30.0,
    # M8 PR 1 (ADR 0019). No origin: every Origin-checked route refuses unless a test sets one
    # (TestClient's own is `http://testserver`, which `auth.origins` refuses; tests use https).
    "public_origin": None,
    # M10 PR 9 (D7 (a)): both surfaces, as `make up`; a deployed app names one.
    "surface": None,
    "retention_config_dir": None,  # M10 PR 11: D4 (a)'s defaults for every business
    "widget_config_dir": None,
    "ui_dir": None,
    "customer_session_lifetime_seconds": 43_200,
    "staff_session_lifetime_seconds": 28_800,
    "staff_idle_timeout_seconds": 1_800,
    "staff_link_lifetime_seconds": 900,
    # Far above test volume, as the guard limits above; `test_session_settings.py` pins the
    # defaults.
    "session_limit_business_per_minute": 100_000,
    # M10 PR 9 (D19 (b)): far above test volume too. Every TestClient request comes from one
    # client (`testclient`), so each test file's businesses share one client window.
    "session_limit_client_per_minute": 100_000,
    "staff_login_limit_client_per_minute": 100_000,
    "session_lookup_timeout_seconds": 2.0,
    "cookie_insecure_dev": False,
    "cors_dev_origins": (),
    "widget_turn_bound_seconds": 60.0,
    "widget_confirm_timeout_seconds": 15.0,
    # M8 PR 2. Far above test volume, as the limits above; `test_session_settings.py` pins the
    # defaults.
    "handoff_store_timeout_seconds": 2.0,
    "handoff_poll_limit_session_per_minute": 100_000,
    "handoff_poll_limit_business_per_minute": 100_000,
    # M9 PR 1 (P2, P3): the defaults. Tests that trace turn it on and read the traces from memory
    # (`tests/trace/sinks.py`).
    "trace_store": "off",
    "trace_buffer_cap": 256,
    # M9 PR 7 (D10 (a)): the response cache is off; no business file, no cache Redis.
    "cache_config_dir": None,
    "cache_redis_url": None,
    "cache_ttl_seconds": 86_400,
    "cache_timeout_seconds": 0.1,
    "cache_namespace_version": 1,
    # M9 PR 2 (P3): the defaults; writer tests pass their own.
    "trace_queue_size": 1_000,
    "trace_flush_rows": 100,
    "trace_flush_seconds": 1.0,
    "trace_write_timeout_seconds": 2.0,
}
"""Every Settings field, explicitly (a test checks none is missing): none comes from the shell."""


def make_settings(**overrides: Any) -> Settings:
    """Settings from `TEST_SETTINGS_FIELDS` plus `overrides`, never from a `.env` file."""
    return Settings(_env_file=None, **(TEST_SETTINGS_FIELDS | overrides))


UNREACHABLE_SETTINGS = make_settings()


def runs_integration(environ: Mapping[str, str]) -> bool:
    return environ.get("RUN_INTEGRATION") == "1"


# Integration tests talk to real Postgres/Redis: CI provides them; locally run `make up` first.
integration = pytest.mark.skipif(
    not runs_integration(os.environ),
    reason="needs real Postgres + Redis; set RUN_INTEGRATION=1",
)

CI_WITHOUT_INTEGRATION: Final = (
    "GITHUB_ACTIONS=true but RUN_INTEGRATION is not 1: CI would pass with every database test"
    " skipped. Set RUN_INTEGRATION=1 in the workflow."
)


def integration_skipped_in_ci(environ: Mapping[str, str]) -> bool:
    """On GitHub Actions the integration tests must run: a skip there would look like a pass."""
    return environ.get("GITHUB_ACTIONS") == "true" and not runs_integration(environ)


SHARD_KEY: Final = pytest.StashKey[Shard | None]()
"""The shard this session runs (`tests/sharding.py`), or None: every test."""
WEIGHTS_KEY: Final = pytest.StashKey[dict[str, int]]()
"""Collected tests per file, before any shard or filter (read by tests/test_sharding.py)."""


def pytest_sessionstart(session: pytest.Session) -> None:
    """Stop the whole run, before collection, when CI would skip the integration tests or the
    shard (`VECTAPILOT_TEST_SHARD`) is malformed."""
    if integration_skipped_in_ci(os.environ):
        pytest.exit(CI_WITHOUT_INTEGRATION, returncode=pytest.ExitCode.USAGE_ERROR)
    try:
        shard = parse_shard(os.environ.get(SHARD_ENV))
    except ShardError as error:
        pytest.exit(str(error), returncode=pytest.ExitCode.USAGE_ERROR)
    session.config.stash[SHARD_KEY] = shard
    # The report names its shard, so scripts/shard_gate.py can tell the N files apart and check N.
    # `record_testsuite_property` is a fixture and would not run in a shard whose tests all skip;
    # this is the object it calls (pytest's own, present only with --junit-xml).
    report = session.config.stash.get(junit_report_key, None)
    if shard is not None and report is not None:
        report.add_global_property(JUNIT_PROPERTY, str(shard))


def pytest_report_header(config: pytest.Config) -> str | None:
    shard = config.stash.get(SHARD_KEY, None)
    return None if shard is None else f"test shard: {shard} ({SHARD_ENV})"


@pytest.hookimpl(tryfirst=True)  # before -k, -m and --deselect: the split never depends on them
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep this shard's files (`tests/sharding.py`); report the rest as deselected."""
    nodeids = [item.nodeid for item in items]
    config.stash[WEIGHTS_KEY] = file_weights(nodeids)
    shard = config.stash.get(SHARD_KEY, None)
    if shard is None:
        return
    keep, drop = split(nodeids, shard)
    deselected = [items[position] for position in drop]
    items[:] = [items[position] for position in keep]
    if deselected:
        config.hook.pytest_deselected(items=deselected)


@pytest.fixture(scope="session", autouse=True)
def pinned_database_ca(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Ledger N11: outside local, test and ci every database connection needs `PGSSLROOTCERT`
    naming a CA file whose certificates match `VECTAPILOT_DATABASE_CA_SHA256`. Every test starts
    in such a process: the public test provider CA written into this run's temporary folder (the
    repository ignores `*.pem`) and its pin, so a test that builds deployed settings changes only
    the rule it checks. N11's own tests unset or replace them (`tests/test_root_cert.py`)."""
    path = tmp_path_factory.mktemp("n11-tls") / "provider-ca.pem"
    path.write_text(PROVIDER_CA)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PGSSLROOTCERT", str(path))
        patch.setenv("VECTAPILOT_DATABASE_CA_SHA256", PROVIDER_CA_SHA256)
        yield


@pytest.fixture
def settings() -> Settings:
    return UNREACHABLE_SETTINGS.model_copy()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # `with` runs the app's lifespan (startup and shutdown), like a real server.
    with TestClient(app) as test_client:
        yield test_client


OWNER_URL_VARIABLE: Final = "VECTAPILOT_MIGRATION_DATABASE_URL"


def without_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployed API refuses the owner URL in its environment (M10 PR 5, R5); CI's `api` job sets
    one for the whole job, so a test that starts a deployed app removes it (every letter case)."""
    for name in list(os.environ):
        if name.upper() == OWNER_URL_VARIABLE:
            monkeypatch.delenv(name)


def no_trace_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    """`trace_store = on` (required when deployed, P1) without the writer's lifespan task: the
    no-op sink, so a started app opens no store on the unreachable test database."""
    from vectapilot_api import main
    from vectapilot_api.trace.types import discard

    monkeypatch.setattr(main, "trace_sink", lambda settings, counts, retention: discard)


TEST_PROXY_TRUST: Final = "10.1.0.0/16"
"""The proxies a deployed test process trusts (M10 PR 9, D19 (b)): a test value, never the
platform's (which PR 14 reads on the day [to verify]); a /16, the widest one network may be (Q1
(a), M10 PR 14b)."""


def trusted_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployed API refuses to start unless uvicorn's proxy trust is a decision (M10 PR 9,
    `proxy`): the test process names `TEST_PROXY_TRUST` and nothing else of uvicorn's."""
    from vectapilot_api.proxy import (
        FORWARDED_ALLOW_VARIABLES,
        PROXY_HEADERS_VARIABLE,
        SOCKET_VARIABLES,
        WORKER_VARIABLES,
    )

    names = (*FORWARDED_ALLOW_VARIABLES, *SOCKET_VARIABLES, PROXY_HEADERS_VARIABLE)
    for name in (*names, *WORKER_VARIABLES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", TEST_PROXY_TRUST)


@pytest.fixture
def deployed_process(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The process a deployed app starts in, for tests: no owner URL, no trace writer task, and
    a trusted proxy named (M10 PR 9)."""
    without_owner_url(monkeypatch)
    no_trace_writer(monkeypatch)
    trusted_proxy(monkeypatch)
    return monkeypatch


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
