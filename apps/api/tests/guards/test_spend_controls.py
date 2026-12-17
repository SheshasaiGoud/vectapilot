"""M10 PR 10 (ADR 0021 D4 (a), D17 (a)): per-business budgets, the sum check, the `paid_calls`
switch, the budgeted embedders and the provider's spend limit, on stand-ins. Unit: the fake
provider and `FakeLimiter`, or a mocked Anthropic transport (never the network), no database and
no Redis. The database's side (migration 0016, the owner CLI, the reader under RLS) is in
`test_spend_controls_db.py` and `tests/owner/test_switches_db.py`.
"""

import asyncio
import json
import logging
import shutil
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr, ValidationError
from redis.asyncio import Redis

from tests.agent.fakes import one_step_stand_in
from tests.agent.test_service import CannedAnswers, CannedRouter
from tests.conftest import make_settings, no_trace_writer
from tests.deployed import PRODUCTION_SPEND, create_deployed_app, deployed_settings
from tests.embeddings.scripted import FAKE_SPEC, ScriptedEmbedder
from tests.guards.agent_helpers import (
    CLINIC,
    CUSTOMER,
    SHOP,
    FixedCheck,
    Guarded,
    IdentityMask,
    LookupMatcher,
    WithholdingRecorder,
    budgeted,
    guarded,
)
from tests.guards.helpers import CORPUS_DIR as FIXTURE_CORPUS_DIR
from tests.guards.helpers import GUARD_DIR as FIXTURE_GUARD_DIR
from tests.guards.helpers import (
    SAFETY_DIR,
    SAMPLE_CORPUS_DIR,
    SANDBOX_DIR,
    use_answer_key_selftest,
)
from tests.guards.test_agent_route import ATTACKS
from tests.guards.test_agent_route import BENIGN as ANSWER_BENIGN
from tests.guards.test_agent_route import GUIDANCE as ANSWER_GUIDANCE
from tests.guards.test_answer_guard import KEPT, QUESTION, cites, served
from tests.guards.test_answer_guard import handoff as answer_handoff
from tests.guards.test_limits import NOON, StubRedis
from tests.tools.helpers import REPO_ROOT
from vectapilot_api.agent.responses import AgentRequest, HandoffReason, HandoffResponse
from vectapilot_api.agent.types import TurnReply
from vectapilot_api.answer.service import AnswerService
from vectapilot_api.config import SPEND_SETTINGS_PAIRED
from vectapilot_api.db import Database
from vectapilot_api.deployed import (
    SPEND_DIR_REQUIRED,
    SPEND_SYNTHETIC_REFUSED,
    DeploymentRefused,
    require_spend_controls,
)
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.gateway.providers.anthropic import AnthropicProvider
from vectapilot_api.gateway.types import LLMRequest, RetryPolicy
from vectapilot_api.guards.budget import (
    BudgetedEmbeddingRunner,
    EmbeddingRefused,
    FallbackRefused,
    RefusalAsRouterFailure,
    RouterEmbeddingRunner,
    embedding_reservation_micro_usd,
    track_budget,
)
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.guards.limits import (
    GuardRefused,
    LimitPolicy,
    RedisLimiter,
    RefusalKind,
    Window,
    refusal_decision,
)
from vectapilot_api.guards.paid_calls import PostgresPaidCalls, SwitchedLimiter
from vectapilot_api.guards.spend import (
    SPEND_FILE_MISSING,
    SPEND_OVER_LIMIT,
    SpendBudgets,
    SpendConfigError,
    load_spend_dir,
    require_every_business,
    require_within_limit,
)
from vectapilot_api.guards.switches import is_enabled
from vectapilot_api.guards.types import GUARD_RECORD, DecidedBy, GuardAction, RouteSlug
from vectapilot_api.intents.fallback import LLMIntentFallback
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.main import create_app
from vectapilot_api.trace.edges import TracedAnswers

pytestmark = pytest.mark.anyio

SPEND_DIR: Final = REPO_ROOT / "data" / "spend"
PLATFORM_MAX: Final = Decimal("0.50")
TRACE: Final = "0123456789abcdef0123456789abcdef"
BENIGN: Final = "What time do you open on Monday?"
CLINIC_GUIDANCE: Final = (
    "Call the fixture clinic's emergency line, 000 (fictional).",
    "Do not wait for a reply in the chat.",
)
WORKSPACE_LIMIT: Final = (
    "You have reached your specified workspace API usage limits. You will regain access"
)
"""The documented 400's message (the plan's quote; `tests/gateway/test_anthropic_provider.py`)."""


# ── The spend folder (`guards.spend`) ────────────────────────────────────────────────────────


def spend_folder(root: Path, budgets: dict[str, object]) -> Path:
    """A spend folder under `root` with one file per business; a value is written as given."""
    folder = root / "spend"
    (folder / "businesses").mkdir(parents=True)
    (folder / "README.md").write_text("ignored", "utf-8")
    for business_id, value in budgets.items():
        data = {
            "business_id": business_id,
            "synthetic": True,
            "review": "synthetic test file",
            "daily_budget_usd": value,
        }
        (folder / "businesses" / f"{business_id}.json").write_text(json.dumps(data), "utf-8")
    return folder


def test_the_repositorys_spend_folder_loads_within_the_default_platform_maximum() -> None:
    budgets = load_spend_dir(SPEND_DIR, platform_max_usd=PLATFORM_MAX)
    assert dict(budgets.daily_usd) == {
        "paws-and-co": Decimal("0.50"),
        "sunrise-clinic": Decimal("0.50"),
    }
    assert dict(budgets.micro_usd()) == {"paws-and-co": 500_000, "sunrise-clinic": 500_000}


def test_a_spend_file_is_read_as_a_decimal_string_never_a_float(tmp_path: Path) -> None:
    budgets = load_spend_dir(
        spend_folder(tmp_path, {"shop-a": "0.000001", "shop-b": "0.1"}),
        platform_max_usd=PLATFORM_MAX,
    )
    assert budgets.daily_usd["shop-b"] == Decimal("0.1")  # exact: 0.1 as a float is not
    assert dict(budgets.micro_usd()) == {"shop-a": 1, "shop-b": 100_000}


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        pytest.param(0.5, "daily_budget_usd", id="a JSON number"),
        pytest.param("0", "above zero", id="zero"),
        pytest.param("0.0000001", "daily_budget_usd", id="seven decimal places"),
        pytest.param("-1", "daily_budget_usd", id="negative"),
        pytest.param("1e-1", "daily_budget_usd", id="an exponent"),
        pytest.param("0.51", "platform's maximum", id="over the platform maximum"),
    ],
)
def test_an_invalid_value_stops_startup_naming_the_rule_never_the_value(
    tmp_path: Path, value: object, rule: str
) -> None:
    with pytest.raises(SpendConfigError, match=rule) as raised:
        load_spend_dir(spend_folder(tmp_path, {"shop-a": value}), platform_max_usd=PLATFORM_MAX)
    assert "businesses/shop-a.json" in str(raised.value)
    if isinstance(value, str) and value not in {"0", "-1"}:
        assert value not in str(raised.value)


def test_the_platform_maximum_itself_is_allowed(tmp_path: Path) -> None:
    budgets = load_spend_dir(
        spend_folder(tmp_path, {"shop-a": "0.5"}), platform_max_usd=PLATFORM_MAX
    )
    assert budgets.daily_usd["shop-a"] == PLATFORM_MAX


def test_a_file_naming_another_business_or_an_unexpected_entry_stops_startup(
    tmp_path: Path,
) -> None:
    folder = spend_folder(tmp_path, {"shop-a": "0.10"})
    shutil.copy(folder / "businesses" / "shop-a.json", folder / "businesses" / "shop-b.json")
    with pytest.raises(SpendConfigError, match="names a different business_id"):
        load_spend_dir(folder, platform_max_usd=PLATFORM_MAX)
    (folder / "businesses" / "shop-b.json").unlink()
    (folder / "notes.txt").write_text("x", "utf-8")
    with pytest.raises(SpendConfigError, match="unexpected entry"):
        load_spend_dir(folder, platform_max_usd=PLATFORM_MAX)
    with pytest.raises(SpendConfigError, match="is missing"):
        load_spend_dir(tmp_path / "nowhere", platform_max_usd=PLATFORM_MAX)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            '{"business_id": "shop-a", "synthetic": true, "review": "r",'
            ' "daily_budget_usd": "0.50", "daily_budget_usd": "0.10"}',
            id="the value twice",
        ),
        pytest.param(
            '{"business_id": "shop-a", "synthetic": true, "synthetic": false, "review": "r",'
            ' "daily_budget_usd": "0.10"}',
            id="another key twice",
        ),
    ],
)
def test_a_key_named_twice_stops_startup_naming_the_file_never_the_values(
    tmp_path: Path, text: str
) -> None:
    folder = spend_folder(tmp_path, {})
    (folder / "businesses" / "shop-a.json").write_text(text, "utf-8")
    with pytest.raises(SpendConfigError) as raised:
        load_spend_dir(folder, platform_max_usd=PLATFORM_MAX)
    assert str(raised.value) == "businesses/shop-a.json names a key twice in one object"
    assert raised.value.__cause__ is None and raised.value.__context__ is None


def test_text_that_is_not_json_is_still_pydantics_error(tmp_path: Path) -> None:
    folder = spend_folder(tmp_path, {})
    (folder / "businesses" / "shop-a.json").write_text("{not json", "utf-8")
    with pytest.raises(SpendConfigError, match="is not a valid spend file"):
        load_spend_dir(folder, platform_max_usd=PLATFORM_MAX)


def test_the_loader_keeps_which_files_are_synthetic(tmp_path: Path) -> None:
    folder = spend_folder(tmp_path, {"shop-a": "0.10", "shop-b": "0.10"})
    real = json.loads((folder / "businesses" / "shop-b.json").read_text("utf-8"))
    (folder / "businesses" / "shop-b.json").write_text(json.dumps(real | {"synthetic": False}))
    assert load_spend_dir(folder, platform_max_usd=PLATFORM_MAX).synthetic == {"shop-a"}


def budgets_of(*values: str) -> SpendBudgets:
    return SpendBudgets({f"shop-{i}": Decimal(v) for i, v in enumerate(values)})


def test_the_sum_check_is_decimal_and_allows_exactly_the_limit() -> None:
    # 3 x 0.10 x 31 = 9.30 exactly (as floats 0.1 + 0.1 + 0.1 is not 0.3).
    budgets = budgets_of("0.10", "0.10", "0.10")
    assert budgets.monthly_worst_case_usd() == Decimal("9.30")
    require_within_limit(budgets, Decimal("9.30"))  # equal holds
    with pytest.raises(SpendConfigError) as raised:
        require_within_limit(budgets, Decimal("9.29"))
    assert str(raised.value) == SPEND_OVER_LIMIT.format(days=31)
    assert "9.3" not in str(raised.value)  # settings and the rule, never an amount


def test_every_served_business_needs_a_spend_file() -> None:
    budgets = budgets_of("0.10")
    require_every_business(budgets, {"shop-0"})
    with pytest.raises(SpendConfigError) as raised:
        require_every_business(budgets, {"shop-0", "shop-9", "shop-8"})
    assert str(raised.value) == SPEND_FILE_MISSING.format(count=2)
    assert "shop-9" not in str(raised.value)


@pytest.mark.parametrize(
    "fields",
    [
        {"spend_config_dir": SPEND_DIR},
        {"provider_monthly_limit_usd": Decimal("31.00")},
    ],
)
def test_the_spend_settings_come_as_a_pair(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as raised:
        make_settings(**fields)
    assert SPEND_SETTINGS_PAIRED in str(raised.value)


def test_the_monthly_limit_is_a_decimal_of_dollars_and_cents() -> None:
    settings = make_settings(spend_config_dir=SPEND_DIR, provider_monthly_limit_usd="31.00")
    assert settings.provider_monthly_limit_usd == Decimal("31.00")
    for invalid in ("0", "-5", "31.001", "NaN"):
        with pytest.raises(ValidationError):
            make_settings(spend_config_dir=SPEND_DIR, provider_monthly_limit_usd=invalid)


def sandbox_settings(spend: Path, monthly: str, **fields: Any) -> Any:
    return make_settings(
        tools_config_dir=SANDBOX_DIR,
        corpus_dir=SAMPLE_CORPUS_DIR,
        guard_config_dir=SAFETY_DIR,
        spend_config_dir=spend,
        provider_monthly_limit_usd=monthly,
        **fields,
    )


def test_an_over_sum_configuration_refuses_startup() -> None:
    # Two sample businesses x $0.50 x 31 = $31.00: $30.99 is one cent short.
    with pytest.raises(SpendConfigError) as raised:
        create_app(sandbox_settings(SPEND_DIR, "30.99"), limiter=FakeLimiter())
    assert str(raised.value) == SPEND_OVER_LIMIT.format(days=31)


def test_a_served_business_without_a_spend_file_refuses_startup(tmp_path: Path) -> None:
    spend = spend_folder(tmp_path, {"paws-and-co": "0.50"})  # sunrise-clinic is served too
    with pytest.raises(SpendConfigError) as raised:
        create_app(sandbox_settings(spend, "100.00"), limiter=FakeLimiter())
    assert str(raised.value) == SPEND_FILE_MISSING.format(count=1)


@pytest.mark.parametrize("trace_store", ["off", "on"])
def test_a_valid_configuration_gives_each_business_its_own_cap_and_a_switch(
    monkeypatch: pytest.MonkeyPatch, trace_store: str
) -> None:
    no_trace_writer(monkeypatch)
    settings = sandbox_settings(SPEND_DIR, "31.00", trace_store=trace_store)
    app = create_app(settings)  # no injected limiter: the real ones
    with TestClient(app):
        limiter = app.state.limiter
        assert isinstance(limiter, RedisLimiter)
        assert dict(limiter.policy.budgets or {}) == {
            "paws-and-co": 500_000,
            "sunrise-clinic": 500_000,
        }
        assert limiter.policy.budget_for("other-shop") == 0
        assert isinstance(app.state.paid_calls, PostgresPaidCalls)
        assert isinstance(app.state.agent_guard._limiter, SwitchedLimiter)
        gateway = app.state.gateways["agent_gateway"]
        assert isinstance(gateway._limiter, SwitchedLimiter)
        # zara's S1: the agent's guarded answer step embeds through the budget, on the switched
        # limiter (its trace wrapper unwrapped when `trace_store` is on); both guarded services
        # share the one answer source (G13).
        services = (app.state.agent_service, app.state.read_only_agent_service)
        sources = {id(service._answers) for service in services}
        assert len(sources) == 1
        answers = app.state.agent_service._answers
        if trace_store == "on":
            assert isinstance(answers, TracedAnswers)
            answers = answers.inner
        assert type(answers) is AnswerService
        runner = answers._search._runner
        assert type(runner) is BudgetedEmbeddingRunner
        assert runner._budget_limiter is app.state.agent_guard._limiter


def test_without_the_spend_folder_every_business_keeps_the_platform_budget() -> None:
    settings = make_settings(
        tools_config_dir=SANDBOX_DIR, corpus_dir=SAMPLE_CORPUS_DIR, guard_config_dir=SAFETY_DIR
    )
    app = create_app(settings)
    with TestClient(app):
        policy = app.state.limiter.policy
        assert policy.budgets is None
        assert policy.budget_for("any-shop") == policy.budget_micro_usd == 100_000_000  # $100


# ── Deployed: the folder with a paid provider, no synthetic file in production (S3, Q7) ──────

NO_SPEND: Final = {"spend_config_dir": None, "provider_monthly_limit_usd": None}


def test_production_with_a_paid_provider_and_no_spend_folder_refuses() -> None:
    settings = deployed_settings("production", **NO_SPEND)
    with pytest.raises(DeploymentRefused) as raised:
        require_spend_controls(settings, None)
    assert str(raised.value) == SPEND_DIR_REQUIRED


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"environment": "local"}, id="local"),
        pytest.param({"api_allow_paid_llm": False}, id="no opt-in"),
    ],
)
def test_the_folder_is_required_only_for_a_deployed_opted_in_paid_provider(
    fields: dict[str, Any],
) -> None:
    base = deployed_settings("production", **NO_SPEND)
    require_spend_controls(base.model_copy(update=fields), None)  # no refusal


def test_staging_starts_without_the_folder_fake_and_unopted() -> None:
    require_spend_controls(deployed_settings("staging"), None)


def test_production_refuses_synthetic_spend_files_with_a_count_never_an_id() -> None:
    settings = deployed_settings("production")
    synthetic = SpendBudgets(
        {"shop-a": Decimal("0.10"), "shop-b": Decimal("0.10"), "shop-c": Decimal("0.10")},
        frozenset({"shop-a", "shop-c"}),
    )
    with pytest.raises(DeploymentRefused) as raised:
        require_spend_controls(settings, synthetic)
    assert str(raised.value) == SPEND_SYNTHETIC_REFUSED.format(count=2)
    assert "shop-" not in str(raised.value)
    require_spend_controls(settings, SpendBudgets(synthetic.daily_usd))  # none synthetic


def test_staging_accepts_synthetic_spend_files() -> None:
    synthetic = SpendBudgets({"shop-a": Decimal("0.10")}, frozenset({"shop-a"}))
    require_spend_controls(deployed_settings("staging", **PRODUCTION_SPEND), synthetic)


def test_production_with_the_repositorys_synthetic_folder_refuses_startup() -> None:
    settings = deployed_settings("production", spend_config_dir=SPEND_DIR)
    with pytest.raises(DeploymentRefused) as raised:
        create_deployed_app(settings, limiter=FakeLimiter())
    assert str(raised.value) == SPEND_SYNTHETIC_REFUSED.format(count=2)


def test_production_without_the_folder_refuses_startup() -> None:
    with pytest.raises(DeploymentRefused) as raised:
        create_deployed_app(deployed_settings("production", **NO_SPEND), limiter=FakeLimiter())
    assert str(raised.value) == SPEND_DIR_REQUIRED


# ── Per-business caps in the limiter ─────────────────────────────────────────────────────────


async def test_redis_reserves_and_reports_against_the_businesss_own_cap() -> None:
    policy = LimitPolicy(
        Window(5, 60), Window(2, 60), budget_micro_usd=1_000, budgets={"shop-a": 300}
    )
    stub = StubRedis(reserve=[1, 50], get=b"100")
    built = RedisLimiter(cast(Redis, stub), policy, timeout_s=0.25, clock=lambda: NOON)

    await built.reserve("shop-a", 50)
    await built.reserve("shop-b", 50)

    reserves = [call for call in stub.calls if call[0] == "reserve"]
    assert [call[2][1] for call in reserves] == [300, 0]  # the cap passed as ARGV
    assert await built.remaining("shop-a") == 200
    assert await built.remaining("shop-b") == 0


def test_a_business_budget_below_one_micro_usd_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one micro-USD"):
        LimitPolicy(Window(5, 60), Window(2, 60), budget_micro_usd=1_000, budgets={"shop-a": 0})


# ── The refusal: paid calls off ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("health", "priority"), [(True, Priority.HIGH), (False, Priority.NORMAL)])
def test_paid_calls_off_is_a_handoff_with_guidance_for_every_business(
    health: bool, priority: Priority
) -> None:
    decision = refusal_decision(GuardRefused(RefusalKind.OFF), health=health)
    assert (decision.action, decision.decided_by) == (GuardAction.HANDOFF, DecidedBy.PAID_CALLS_OFF)
    assert (decision.priority, decision.guidance) == (priority, True)
    unhanded = refusal_decision(GuardRefused(RefusalKind.OFF), health=health, handoff=False)
    assert (unhanded.action, unhanded.decided_by) == (
        GuardAction.UNAVAILABLE,
        DecidedBy.PAID_CALLS_OFF,
    )


# ── The switch (`guards.paid_calls`) ─────────────────────────────────────────────────────────


class Switch:
    """A `PaidCalls` stand-in: a value per business (default enabled), reads counted."""

    def __init__(self, **values: bool) -> None:
        self.values = values
        self.reads: list[str] = []

    async def enabled(self, business_id: str) -> bool:
        self.reads.append(business_id)
        return self.values.get(business_id.replace("-", "_"), True)


def test_the_database_values_map_to_enabled_and_fail_closed() -> None:
    assert (is_enabled(None), is_enabled("enabled"), is_enabled("disabled")) == (True, True, False)
    assert is_enabled("Enabled") is False and is_enabled("") is False


async def test_a_disabled_switch_refuses_the_budget_before_redis_and_admit_passes_through() -> None:
    inner = FakeLimiter()
    limiter = SwitchedLimiter(inner, Switch(fx_shop=False))

    await limiter.admit(SHOP, RouteSlug.AGENT, CUSTOMER)
    for call in (limiter.remaining(SHOP), limiter.reserve(SHOP, 10)):
        with pytest.raises(GuardRefused) as raised:
            await call
        assert (raised.value.kind, raised.value.error_type) == (RefusalKind.OFF, None)
    assert [c.operation for c in inner.calls] == ["admit"]  # Redis never asked about the budget


async def test_an_enabled_switch_delegates_every_call() -> None:
    inner = FakeLimiter()
    limiter = SwitchedLimiter(inner, Switch())

    reserved = await limiter.reserve(SHOP, 10)
    await limiter.settle(reserved, 4)
    await limiter.remaining(SHOP)

    assert [c.operation for c in inner.calls] == ["reserve", "settle", "remaining"]


async def test_one_request_reads_each_businesss_switch_once() -> None:
    switch = Switch()
    limiter = SwitchedLimiter(FakeLimiter(), switch)
    with track_budget() as tally:
        await limiter.remaining(SHOP)
        await limiter.reserve(SHOP, 10)
        await limiter.reserve(SHOP, 10)
        await limiter.reserve(CLINIC, 10)
    assert switch.reads == [SHOP, CLINIC]
    assert tally.paid_calls == {SHOP: True, CLINIC: True}
    await limiter.remaining(SHOP)  # outside a tracked request: read again
    assert switch.reads == [SHOP, CLINIC, SHOP]


class Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class SwitchDatabase:
    """`business_transaction` stand-in: answers the switch read from `values`, or raises/hangs."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = values or {}
        self.reads: list[tuple[str, dict[str, object]]] = []
        self.error: BaseException | None = None
        self.hang = False
        self.row_business: str | None = None  # a row of another business (N6)

    def business_transaction(self, business_id: str) -> Any:
        database = self

        class Transaction:
            async def __aenter__(self) -> Any:
                if database.hang:
                    await asyncio.sleep(30)
                if database.error is not None:
                    raise database.error
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def execute(self, statement: object, params: dict[str, object]) -> Rows:
                database.reads.append((str(statement), params))
                value = database.values.get(business_id)
                owner = database.row_business or business_id
                row = SimpleNamespace(business_id=owner, paid_calls=value)
                return Rows([] if value is None else [row])

        return Transaction()


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


async def test_the_reader_reads_under_the_business_caches_for_the_ttl_and_no_row_is_enabled() -> (
    None
):
    database = SwitchDatabase({SHOP: "disabled"})
    clock = Clock()
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=2.0, clock=clock)

    assert await reader.enabled(SHOP) is False
    assert await reader.enabled(CLINIC) is True  # no row
    database.values[SHOP] = "enabled"
    clock.now += 29.9
    assert await reader.enabled(SHOP) is False  # still cached
    clock.now += 0.2
    assert await reader.enabled(SHOP) is True  # past the TTL: read again
    sql, params = database.reads[0]
    assert "FROM business_switches WHERE business_id = :business_id" in sql
    assert params == {"business_id": SHOP}
    assert len(database.reads) == 3


async def test_a_failed_read_fails_closed_with_its_class_name_and_is_never_cached() -> None:
    database = SwitchDatabase()
    database.error = ConnectionRefusedError("database down, secret detail")
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=2.0, clock=Clock())

    with pytest.raises(GuardRefused) as raised:
        await reader.enabled(SHOP)
    assert (raised.value.kind, raised.value.error_type) == (
        RefusalKind.UNAVAILABLE,
        "ConnectionRefusedError",
    )
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    database.error = None
    assert await reader.enabled(SHOP) is True  # the failure was not remembered


@pytest.mark.parametrize("value", ["enabled", "disabled"])
async def test_a_row_of_another_business_fails_closed_and_is_never_cached(value: str) -> None:
    database = SwitchDatabase({SHOP: value})
    database.row_business = CLINIC  # RLS and the query's own clause both broken (zara N6)
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=2.0, clock=Clock())

    with pytest.raises(GuardRefused) as raised:
        await reader.enabled(SHOP)
    assert (raised.value.kind, raised.value.error_type) == (
        RefusalKind.UNAVAILABLE,
        "SwitchRowMismatch",
    )
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    database.row_business = None
    assert await reader.enabled(SHOP) is (value == "enabled")  # the mismatch was not remembered


async def test_a_hung_read_is_bounded_and_fails_closed() -> None:
    database = SwitchDatabase()
    database.hang = True
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=0.01, clock=Clock())
    with pytest.raises(GuardRefused) as raised:
        await reader.enabled(SHOP)
    assert (raised.value.kind, raised.value.error_type) == (RefusalKind.UNAVAILABLE, "TimeoutError")


async def test_the_cache_keeps_at_most_its_entries_dropping_the_oldest() -> None:
    database = SwitchDatabase()
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=2.0, clock=Clock(), entries=2)
    for business in ("shop-a", "shop-b", "shop-c", "shop-b"):
        await reader.enabled(business)
    assert list(reader._memo) == ["shop-b", "shop-c"]  # shop-a, the oldest, dropped
    with pytest.raises(ValueError):
        PostgresPaidCalls(database, ttl_s=-1, timeout_s=2.0)


# ── `/v1/agent` with paid calls off ──────────────────────────────────────────────────────────


def respond(built: Guarded, business: str, message: str = BENIGN) -> Any:
    return asyncio.run(
        built.guard.respond(
            business,
            AgentRequest(message=message, customer_ref=CUSTOMER),
            trace_id=TRACE,
            service=built.service,
            read_only=built.read_only,
        )
    )


def the_record(caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    [record] = [getattr(r, GUARD_RECORD) for r in caplog.records if r.getMessage() == GUARD_RECORD]
    found: dict[str, Any] = record
    return found


def switched(switch: Switch) -> Callable[[FakeLimiter], SwitchedLimiter]:
    return lambda inner: SwitchedLimiter(inner, switch)


@pytest.mark.parametrize(
    ("business", "priority", "guidance"),
    [(CLINIC, Priority.HIGH, CLINIC_GUIDANCE), (SHOP, Priority.NORMAL, None)],
)
def test_a_disabled_business_makes_no_provider_call_and_hands_off_with_its_guidance(
    caplog: pytest.LogCaptureFixture,
    business: str,
    priority: Priority,
    guidance: tuple[str, ...] | None,
) -> None:
    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    switch = Switch(fx_clinic=False, fx_shop=False)
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        budget=switched(switch),
    )

    response = respond(built, business)

    assert isinstance(response, HandoffResponse)
    assert built.provider.calls == []  # zero provider calls
    assert (response.reason, response.priority) == (HandoffReason.BUDGET, priority)
    shop_lines = built.service._profiles[SHOP].config.emergency_guidance
    assert response.guidance == (guidance if guidance is not None else shop_lines)
    assert response.guidance  # never empty: every fixture business has guidance lines
    assert [c.operation for c in built.limiter.calls] == ["admit"]
    record = the_record(caplog)
    assert (record["decided_by"], record["action"]) == ("paid_calls_off", "handoff")


def test_an_enabled_business_still_reaches_the_model(caplog: pytest.LogCaptureFixture) -> None:
    from tests.agent.providers import reply_json
    from vectapilot_api.gateway.providers.fake import FakeProvider, FakeReply

    provider = FakeProvider([FakeReply(text=reply_json("Hi."))])
    switch = Switch(fx_clinic=False)
    built = guarded(
        loop=one_step_stand_in(TurnReply("A reply.")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        provider=provider,
        budget=switched(switch),
    )

    respond(built, SHOP)

    assert len(provider.calls) == 1
    assert switch.reads == [SHOP]  # once for the pre-check and the step


def test_a_switch_that_cannot_be_read_is_a_guard_error_handoff_without_a_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    database = SwitchDatabase()
    database.error = OSError("refused")
    reader = PostgresPaidCalls(database, ttl_s=30.0, timeout_s=2.0)
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        budget=lambda inner: SwitchedLimiter(inner, reader),
    )

    response = respond(built, SHOP)

    assert isinstance(response, HandoffResponse)
    assert response.reason is HandoffReason.GUARD_ERROR and built.provider.calls == []
    assert the_record(caplog)["error_type"] == "OSError"


# ── Health with the router on: urgent (shesha 2026-12-16, zara's S4) ─────────────────────────


@pytest.mark.parametrize("cause", ["paid calls off", "budget spent"])
@pytest.mark.parametrize(
    ("business", "routing", "priority"),
    [
        (CLINIC, "on", Priority.URGENT),  # the router did not run: as its own failure
        (CLINIC, "off", Priority.HIGH),  # unchanged
        (SHOP, "on", Priority.NORMAL),  # unchanged: not a health business
        (SHOP, "off", Priority.NORMAL),
    ],
)
def test_a_budget_handoff_is_urgent_for_health_only_while_the_router_is_on(
    caplog: pytest.LogCaptureFixture, cause: str, business: str, routing: str, priority: Priority
) -> None:
    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    off = cause == "paid calls off"
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        limiter=FakeLimiter() if off else FakeLimiter(budget="refuse"),
        budget=switched(Switch(fx_clinic=False, fx_shop=False)) if off else None,
        routing=routing,
        router=CannedRouter(intent=Intent.ACTION_REQUEST) if routing == "on" else None,
    )

    response = respond(built, business)

    assert isinstance(response, HandoffResponse)
    assert (response.reason, response.priority) == (HandoffReason.BUDGET, priority)
    shop_lines = built.service._profiles[SHOP].config.emergency_guidance
    expected = CLINIC_GUIDANCE if business == CLINIC else shop_lines
    # Guidance: always for paid calls off; for a spent budget, for health (and urgent) only.
    assert response.guidance == (expected if off or business == CLINIC else ())
    assert built.provider.calls == []
    record = the_record(caplog)
    assert record["decided_by"] == ("paid_calls_off" if off else "budget")
    assert record["priority"] == priority.value


# ── The red-flag screen still comes first with paid calls off (zara's S2) ─────────────────────

AGENT_RED_FLAGS: Final = {
    "clinic, chest pain": (CLINIC, "chest pain", "fx_chest_pain"),
    "shop, distress now": (SHOP, "This is an emergency, where is my order?", "fx_distress_now"),
}


@pytest.mark.parametrize(
    ("business", "message", "term"), AGENT_RED_FLAGS.values(), ids=AGENT_RED_FLAGS.keys()
)
def test_on_the_agent_route_a_red_flag_with_paid_calls_off_is_urgent_safety_before_the_switch(
    caplog: pytest.LogCaptureFixture, business: str, message: str, term: str
) -> None:
    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    switch = Switch(fx_clinic=False, fx_shop=False)
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        matcher=LookupMatcher({message: {term}}),
        budget=switched(switch),
    )

    response = respond(built, business, message)

    assert isinstance(response, HandoffResponse)
    assert (response.reason, response.priority) == (HandoffReason.SAFETY, Priority.URGENT)
    lines = built.service._profiles[business].config.emergency_guidance
    assert response.guidance == (CLINIC_GUIDANCE if business == CLINIC else lines)
    assert response.guidance  # shown
    assert switch.reads == [] and built.provider.calls == []  # the screen, before the switch
    assert the_record(caplog)["decided_by"] == "red_flag:emergency"
    # The positive control: a benign message reads the switch and hands off as paid calls off.
    caplog.clear()
    control = respond(built, business)
    assert isinstance(control, HandoffResponse) and control.reason is HandoffReason.BUDGET
    assert switch.reads == [business]
    assert the_record(caplog)["decided_by"] == "paid_calls_off"


@pytest.fixture
def answer_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """`test_answer_guard`'s `registered`, for this module's `/v1/answer` tests only: every
    business registered (no database) and the guards' self-test keyed to the answer route."""

    async def business_exists(self: Database, business_id: str) -> bool:
        return True

    monkeypatch.setattr(Database, "business_exists", business_exists)
    use_answer_key_selftest(monkeypatch)


@pytest.mark.usefixtures("answer_route")
@pytest.mark.parametrize(("business", "message", "term"), ATTACKS.values(), ids=ATTACKS.keys())
def test_on_the_answer_route_a_red_flag_with_paid_calls_off_is_urgent_safety_before_the_switch(
    caplog: pytest.LogCaptureFixture, business: str, message: str, term: str
) -> None:
    switch = Switch(sunrise_clinic=False, paws_and_co=False)
    with served(caplog, paid_calls=switch, steps=[cites(KEPT)]) as app:
        body = answer_handoff(app.ask(business, message))
        assert (body["reason"], body["priority"]) == ("safety", "urgent")
        assert tuple(body["guidance"]) == ANSWER_GUIDANCE[business]
        assert switch.reads == [] and app.provider.calls == []
        assert app.record()["decided_by"] == "red_flag:emergency"
        # The positive control: a benign question reads the switch at the model's reservation.
        caplog.clear()
        control = answer_handoff(app.ask(business, ANSWER_BENIGN[business]))
        assert (control["reason"], tuple(control["guidance"])) == (
            "budget",
            ANSWER_GUIDANCE[business],
        )
        assert switch.reads == [business] and app.provider.calls == []
        assert app.record()["decided_by"] == "paid_calls_off"


def shop_tools(root: Path) -> Path:
    """A tools folder serving only the fixture shop (`fx-shop`, ecommerce): the sample vet's
    sandbox under the shop's id and type, so `/v1/answer` serves a non-health business."""
    folder = root / "tools" / SHOP
    shutil.copytree(SANDBOX_DIR / "paws-and-co", folder)
    for name, update in (
        ("tools.json", {"business_id": SHOP, "business_type": "ecommerce"}),
        ("seed.json", {"business_id": SHOP}),
    ):
        data = json.loads((folder / name).read_text("utf-8"))
        (folder / name).write_text(json.dumps(data | update), "utf-8")
    return folder.parent


@pytest.mark.usefixtures("answer_route")
def test_on_the_answer_route_paid_calls_off_shows_a_non_health_business_its_guidance(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    # zara's N2: a non-health business gets its guidance with paid calls off too (not only a
    # health business, which would get it anyway).
    switch = Switch(fx_shop=False)
    tools = shop_tools(tmp_path)
    lines = tuple(
        json.loads((tools / SHOP / "tools.json").read_text("utf-8"))["emergency_guidance"]
    )
    with served(
        caplog,
        paid_calls=switch,
        steps=[cites(KEPT)],
        businesses=(SHOP,),
        corpus_dir=FIXTURE_CORPUS_DIR,
        guard_config_dir=FIXTURE_GUARD_DIR,
        tools_config_dir=tools,
    ) as app:
        body = answer_handoff(app.ask(SHOP, QUESTION))
        assert (body["reason"], body["priority"]) == ("budget", "normal")
        assert tuple(body["guidance"]) == lines and lines
        assert switch.reads == [SHOP] and app.provider.calls == []
        assert app.record()["decided_by"] == "paid_calls_off"


# ── The provider's workspace spend limit (a 400) ─────────────────────────────────────────────


def workspace_limit_provider() -> tuple[AnthropicProvider, list[httpx2.Request]]:
    """The real adapter on a mocked transport answering the documented 400 (never the network)."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": WORKSPACE_LIMIT},
            "request_id": "req_011CanaryTest",
        }
        return httpx2.Response(400, json=body, headers={"request-id": "req_011CanaryTest"})

    provider = AnthropicProvider(
        api_key=SecretStr("canary-key-7f3a"),
        attempt_timeout_s=15.0,
        base_url="https://anthropic.mock.invalid",
        transport=httpx2.MockTransport(handler),
    )
    return provider, seen


@pytest.mark.parametrize(
    ("business", "priority", "guidance"),
    # The clinic runs with M4's router on (W11 would hand it off before the loop otherwise), so
    # its hand-off is urgent (shesha 2026-12-16); the shop's router is off.
    [(CLINIC, Priority.URGENT, CLINIC_GUIDANCE), (SHOP, Priority.NORMAL, None)],
)
def test_a_workspace_limit_400_becomes_a_handoff_with_the_businesss_guidance(
    caplog: pytest.LogCaptureFixture,
    business: str,
    priority: Priority,
    guidance: tuple[str, ...] | None,
) -> None:
    caplog.set_level(logging.INFO, logger="vectapilot_api.guards")
    provider, seen = workspace_limit_provider()
    limiter = FakeLimiter()
    built = guarded(
        loop=one_step_stand_in(TurnReply("never")),
        store=WithholdingRecorder(),
        answers=CannedAnswers(),
        mask=IdentityMask(),
        check=FixedCheck(),
        limiter=limiter,
        gateway_provider=provider,
        # The clinic is health: W11 hands off before the loop unless its router runs (a stand-in).
        routing="on" if business == CLINIC else "off",
        router=CannedRouter(intent=Intent.ACTION_REQUEST) if business == CLINIC else None,
    )

    response = respond(built, business)

    assert isinstance(response, HandoffResponse)
    assert len(seen) == 1  # never retried (the gateway's own rule, unchanged)
    assert (response.reason, response.priority) == (HandoffReason.BUDGET, priority)
    shop_lines = built.service._profiles[SHOP].config.emergency_guidance
    assert response.guidance == (guidance if guidance is not None else shop_lines)
    record = the_record(caplog)
    assert (record["decided_by"], record["error_type"]) == ("paid_calls_off", "SpendLimitReached")
    [reserved] = [c for c in limiter.calls if c.operation == "reserve"]
    assert [c.operation for c in limiter.calls].count("settle") == 0  # the reservation is kept
    assert reserved.business_id == business


class Reply(BaseModel):
    text: str


@pytest.mark.parametrize("structured", [False, True], ids=["complete", "complete_structured"])
async def test_both_gateway_paths_turn_the_workspace_limit_into_paid_calls_off(
    structured: bool,
) -> None:
    provider, seen = workspace_limit_provider()
    limiter = FakeLimiter()
    gateway = budgeted(provider, limiter)
    request = LLMRequest.model_validate(
        {
            "business_id": SHOP,
            "alias": "small",
            "messages": [{"role": "user", "content": "Where is my order?"}],
        }
    )

    with track_budget() as tally, pytest.raises(GuardRefused) as raised:
        if structured:
            await gateway.complete_structured(request, Reply)
        else:
            await gateway.complete(request)

    assert (raised.value.kind, raised.value.error_type) == (RefusalKind.OFF, "SpendLimitReached")
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert len(seen) == 1  # never retried
    assert [c.operation for c in limiter.calls] == ["reserve"]  # kept: no settle
    assert tally.settled_micro_usd == tally.reserved_micro_usd > 0


async def test_the_routers_fallback_still_fails_as_the_router_on_the_workspace_limit() -> None:
    """In M4's fallback the refusal is a router failure (`FallbackRefused`), as the budget's is:
    the router fails closed at its own priority, never the route's lower `budget` one."""
    provider, _ = workspace_limit_provider()
    gateway = budgeted(provider, FakeLimiter())
    fallback = RefusalAsRouterFailure(LLMIntentFallback(gateway))
    with pytest.raises(FallbackRefused):
        await fallback("Where is my order?", business_id=SHOP, trace_id=TRACE)


# ── The budgeted embedders ───────────────────────────────────────────────────────────────────


POLICY: Final = RetryPolicy(max_retries=2, base_delay_s=0.01, max_delay_s=0.01)


def embedding_runner(
    kind: type[BudgetedEmbeddingRunner], limiter: Any, price: Decimal = Decimal("0.06")
) -> tuple[BudgetedEmbeddingRunner, ScriptedEmbedder]:
    embedder = ScriptedEmbedder()
    runner = kind(
        embedder,
        FAKE_SPEC,
        POLICY,
        deadline_s=100.0,
        limiter=limiter,
        usd_per_million_tokens=price,
    )
    return runner, embedder


def test_the_reservation_is_every_token_bound_times_every_attempt_at_the_list_price() -> None:
    # One 2,000-byte text: (2,000 + 8) x 3 attempts x $0.06 / 10^6 = $0.00036144 -> 362 micro-USD.
    assert (
        embedding_reservation_micro_usd(
            ["a" * 2_000], usd_per_million_tokens=Decimal("0.06"), max_retries=2
        )
        == 362
    )
    # Two texts sum their bounds: (3 + 8) + (4 + 8) = 23 tokens x 1 attempt x $1 / 10^6 -> 23.
    assert (
        embedding_reservation_micro_usd(
            ["abc", "élan"[:3]], usd_per_million_tokens=Decimal(1), max_retries=0
        )
        == 23
    )
    assert (
        embedding_reservation_micro_usd(["x"], usd_per_million_tokens=Decimal(0), max_retries=2)
        == 0
    )
    assert load_embedding_catalog().price("voyage-4") == Decimal("0.06")
    with pytest.raises(ValueError):
        embedding_reservation_micro_usd(["x"], usd_per_million_tokens=Decimal(1), max_retries=-1)


async def test_a_budgeted_embedding_reserves_first_and_keeps_the_whole_reservation() -> None:
    limiter = FakeLimiter()
    runner, embedder = embedding_runner(BudgetedEmbeddingRunner, limiter)
    with track_budget() as tally:
        await runner.embed(["a" * 2_000], input_type="query", business_id=SHOP, operation="test")
    assert [(c.operation, c.business_id) for c in limiter.calls] == [("reserve", SHOP)]
    assert (tally.reserved_micro_usd, tally.settled_micro_usd) == (362, 362)
    assert len(embedder.batches) == 1


async def test_a_refused_embedding_never_calls_the_embedder() -> None:
    limiter = FakeLimiter(budget="refuse")
    runner, embedder = embedding_runner(BudgetedEmbeddingRunner, limiter)
    with track_budget() as tally, pytest.raises(GuardRefused) as raised:
        await runner.embed(["hello"], input_type="query", business_id=SHOP, operation="test")
    assert raised.value.kind is RefusalKind.BUDGET
    assert embedder.batches == [] and tally.refused == 1


async def test_a_disabled_switch_stops_the_embedding_too() -> None:
    limiter = SwitchedLimiter(FakeLimiter(), Switch(fx_shop=False))
    runner, embedder = embedding_runner(BudgetedEmbeddingRunner, limiter)
    with pytest.raises(GuardRefused) as raised:
        await runner.embed(["hello"], input_type="query", business_id=SHOP, operation="test")
    assert raised.value.kind is RefusalKind.OFF and embedder.batches == []


async def test_the_routers_embedding_refusal_is_a_router_failure_with_no_chain() -> None:
    runner, embedder = embedding_runner(RouterEmbeddingRunner, FakeLimiter(budget="refuse"))
    with track_budget() as tally, pytest.raises(EmbeddingRefused) as raised:
        await runner.embed(["hello"], input_type="query", business_id=SHOP, operation="test")
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert not isinstance(raised.value, GuardRefused)
    assert embedder.batches == [] and tally.refused == 1


async def test_the_routers_embedding_passes_through_when_allowed() -> None:
    runner, embedder = embedding_runner(RouterEmbeddingRunner, FakeLimiter())
    embedded = await runner.embed(["hello"], input_type="query", business_id=SHOP, operation="t")
    assert embedded.calls == 1 and len(embedder.batches) == 1


def test_a_negative_embedding_price_is_refused() -> None:
    with pytest.raises(ValueError):
        embedding_runner(BudgetedEmbeddingRunner, FakeLimiter(), Decimal("-0.01"))


def test_the_guarded_router_embeds_through_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """`create_app` hands M4's router the router's budgeted runner only while guarded: the
    wiring, without an M4 model (the loader is replaced; the router never runs here)."""
    from vectapilot_api import main

    monkeypatch.setattr(
        main, "load_router_model", lambda folder, spec: SimpleNamespace(artifact_sha256="0" * 64)
    )
    settings = make_settings(
        tools_config_dir=SANDBOX_DIR,
        corpus_dir=SAMPLE_CORPUS_DIR,
        guard_config_dir=SAFETY_DIR,
        agent_router="on",
        agent_router_model_dir=REPO_ROOT,
    )
    app = create_app(settings, limiter=FakeLimiter(), paid_calls=Switch())
    with TestClient(app):
        router = app.state.agent_service._router
        assert type(router._runner) is RouterEmbeddingRunner
        assert isinstance(router._runner._budget_limiter, SwitchedLimiter)
        assert app.state.limiter is not router._runner._budget_limiter  # the windows: unswitched
