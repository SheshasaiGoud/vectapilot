"""M10 PR 6 (D16 (a)): explicit pools and the connection budget.

- The defaults are the values SQLAlchemy 2.1.4 and redis-py 8.1.0 used implicitly before, so the
  local stack, the tests and CI behave as before (written out here).
- `db_api_instances x (db_pool_size + db_max_overflow + 1) <= db_connection_budget` at startup,
  in every environment (the 1: the trace writer's own connection).
- A deployed API needs the budget and the instance count set explicitly (`DEPLOYED_SIZING`).
- `create_app` hands the values to the engine's pool and to the Redis client.

Configuration, not measurements: nothing here claims a number is right for a plan.
"""

from collections.abc import Iterator
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.conftest import TEST_SETTINGS_FIELDS, make_settings, trusted_proxy, without_owner_url
from tests.deployed import DEPLOYED, deployed_settings
from vectapilot_api.config import (
    CONNECTION_BUDGET_RULE,
    REDIS_BACKSTOP_RULE,
    SIZING_REFUSED,
    Settings,
)
from vectapilot_api.main import create_app


@pytest.fixture(autouse=True)
def no_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI's `api` job sets the owner URL for the whole job; a deployed API refuses it (R5). A
    deployed API also needs uvicorn's proxy trust named (M10 PR 9, `proxy`)."""
    without_owner_url(monkeypatch)
    trusted_proxy(monkeypatch)


DEFAULTS: Final = {
    "db_pool_size": 5,  # SQLAlchemy 2.1.4 `QueuePool(pool_size=5)`
    "db_max_overflow": 10,  # `max_overflow=10`
    "db_pool_timeout_seconds": 30.0,  # `timeout=30.0`
    "db_api_instances": 1,
    "db_connection_budget": 100,  # Postgres's default max_connections
    "redis_max_connections": 100,  # redis-py 8.1.0 `max_connections or 100`
    "redis_socket_timeout_seconds": 10.0,  # a backstop (none before)
    "redis_socket_connect_timeout_seconds": 10.0,
}


def test_the_defaults_are_the_former_implicit_values() -> None:
    settings = Settings(
        _env_file=None,
        database_url=TEST_SETTINGS_FIELDS["database_url"],
        redis_url=TEST_SETTINGS_FIELDS["redis_url"],
    )

    assert {name: getattr(settings, name) for name in DEFAULTS} == DEFAULTS
    assert {name: TEST_SETTINGS_FIELDS[name] for name in DEFAULTS} == DEFAULTS


# ── The budget ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("instances", "pool", "overflow", "budget", "fits"),
    [
        (1, 5, 10, 16, True),  # exactly the budget: 1 x (5 + 10 + 1)
        (1, 5, 10, 15, False),  # one short
        (2, 5, 10, 32, True),  # two apps with today's defaults (the plan's arithmetic)
        (2, 5, 10, 22, False),  # ... do not fit a DigitalOcean 1 GiB node's 22 (quote)
        (2, 4, 2, 14, True),  # 2 x (4 + 2 + 1) = 14
        (2, 4, 2, 13, False),
        (3, 1, 0, 6, True),  # 3 x (1 + 0 + 1): the writer's connection is counted
        (3, 1, 0, 5, False),
    ],
)
def test_the_budget_check(
    instances: int, pool: int, overflow: int, budget: int, fits: bool
) -> None:
    fields = {
        "db_api_instances": instances,
        "db_pool_size": pool,
        "db_max_overflow": overflow,
        "db_connection_budget": budget,
    }
    if fits:
        make_settings(**fields)
        return
    with pytest.raises(ValidationError) as refused:
        make_settings(**fields)
    assert CONNECTION_BUDGET_RULE in str(refused.value)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_budget_binds_deployed_settings_too(environment: str) -> None:
    with pytest.raises(ValidationError, match="db_connection_budget"):
        deployed_settings(environment, db_api_instances=2, db_connection_budget=22)


@pytest.mark.parametrize(
    ("socket", "connect", "readiness", "fits"),
    [
        (10.0, 10.0, 0.5, True),
        (2.0, 2.0, 2.0, True),  # equal is a backstop still
        (1.9, 10.0, 2.0, False),
        (10.0, 1.9, 2.0, False),
    ],
)
def test_the_redis_timeouts_are_backstops(
    socket: float, connect: float, readiness: float, fits: bool
) -> None:
    fields = {
        "redis_socket_timeout_seconds": socket,
        "redis_socket_connect_timeout_seconds": connect,
        "readiness_timeout_seconds": readiness,
    }
    if fits:
        make_settings(**fields)
        return
    with pytest.raises(ValidationError) as refused:
        make_settings(**fields)
    assert REDIS_BACKSTOP_RULE in str(refused.value)


# ── Deployed: the budget and the instances set explicitly ───────────────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    "missing",
    [
        ("db_connection_budget",),
        ("db_api_instances",),
        ("db_connection_budget", "db_api_instances"),
    ],
)
def test_a_deployed_api_needs_the_sizing_set_explicitly(
    environment: str, missing: tuple[str, ...]
) -> None:
    fields = TEST_SETTINGS_FIELDS | DEPLOYED[environment]
    settings = Settings(_env_file=None, **{k: v for k, v in fields.items() if k not in missing})

    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    errors = refused.value.errors(include_input=False)
    assert [(e["loc"][0], e["msg"]) for e in errors] == [
        (missing[0], SIZING_REFUSED.format(names=", ".join(missing)))
    ]


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_explicit_sizing_passes_even_at_the_defaults_value(environment: str) -> None:
    deployed_settings(environment).require_deployed_settings()


# ── create_app hands the values on ──────────────────────────────────────────────────────────


@pytest.fixture
def started() -> Iterator[TestClient]:
    settings = make_settings(
        db_pool_size=3,
        db_max_overflow=1,
        db_pool_timeout_seconds=7.5,
        redis_max_connections=42,
        redis_socket_timeout_seconds=6.0,
        redis_socket_connect_timeout_seconds=4.0,
    )
    with TestClient(create_app(settings)) as client:
        yield client


def test_the_engine_pool_uses_the_settings(started: TestClient) -> None:
    pool: Any = started.app.state.db_engine.sync_engine.pool  # type: ignore[attr-defined]

    assert (pool.size(), pool._max_overflow, pool._timeout) == (3, 1, 7.5)


def test_the_redis_client_uses_the_settings(started: TestClient) -> None:
    connections: Any = started.app.state.redis.connection_pool  # type: ignore[attr-defined]

    assert connections.max_connections == 42
    assert connections.connection_kwargs["socket_timeout"] == 6.0
    assert connections.connection_kwargs["socket_connect_timeout"] == 4.0
