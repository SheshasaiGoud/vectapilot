"""M10 PR 5 (`m10/environments`; D3, D18, D34, P1, P2, R5-R7; ADR 0021 decision 3): what a
deployed environment, `staging` or `production`, refuses at startup, and what it serves.

Files only, no database: `create_app` decides every rule here before any connection. Every
expected answer is written out (`tests/deployed.py`), never read from the constant under test,
and every refusal is checked for the values it must not name (R7).
"""

import shutil
from pathlib import Path
from typing import Any, Final, NoReturn

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.auth.fakes import ScriptedConnection, ScriptedDatabase, customer_row
from tests.auth.test_route_inventory import HEADER_ROUTES, calls, concrete, keys, served_routes
from tests.conftest import TEST_SETTINGS_FIELDS, make_settings
from tests.deployed import DEPLOYED, create_deployed_app, deployed_settings, tools_off
from tests.guards.helpers import SAFETY_DIR, SAMPLE_CORPUS_DIR, SANDBOX_DIR, use_answer_key_selftest
from tests.guards.test_settings import restored_logging, warnings, with_restored_logging
from tests.widget.guarded import BEARER, BENIGN, MESSAGES, stored_row
from tests.widget.helpers import WIDGET_DIR, guidance_of
from vectapilot_api import main
from vectapilot_api.business import REFUSED_ENVIRONMENT, get_business_id
from vectapilot_api.config import Settings
from vectapilot_api.deployed import DeploymentRefused
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.guards.selftest import SelftestStatus, run_selftest
from vectapilot_api.guards.types import Folded, TermSet
from vectapilot_api.main import GUARD_SELFTEST, create_app

CANARY: Final = "zq7deployedcanary"
"""Written into values a refusal must never echo (R7)."""
LIMITS: Final = (
    "guard_limit_business_per_minute",
    "guard_limit_customer_per_minute",
    "guard_budget_usd_per_business_per_day",
    "session_limit_business_per_minute",
    "handoff_poll_limit_session_per_minute",  # zara's PR 5 review, S6
    "handoff_poll_limit_business_per_minute",
    "session_limit_client_per_minute",  # M10 PR 9, D19 (b)
    "staff_login_limit_client_per_minute",
    "staff_idle_timeout_seconds",  # M10 PR 9, D12 (a), zara's review
)
"""D18's placeholders, written out (`config.DEPLOYED_LIMITS` is the one under test)."""
SERVED: Final[dict[str, Any]] = {
    "tools_config_dir": SANDBOX_DIR,
    "corpus_dir": SAMPLE_CORPUS_DIR,
    "guard_config_dir": SAFETY_DIR,
    "widget_config_dir": WIDGET_DIR,
}
"""The two sample businesses (both health: veterinary, human_healthcare) on every surface."""


def refusal(settings: Settings) -> str:
    """The text `create_app` refuses `settings` with, whatever the exception's type."""
    with pytest.raises((ValidationError, DeploymentRefused)) as refused:
        create_app(settings)
    error = refused.value
    if isinstance(error, ValidationError):
        return "; ".join(str(e["msg"]) for e in error.errors(include_input=False))
    return str(error)


def stub_matcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """The self-test on a matcher that raises `NotImplementedError`, as H1's stub does: the result
    is `matcher_unavailable` whether or not H1 is written by then."""

    def stub(text: Folded, terms: TermSet) -> NoReturn:
        raise NotImplementedError

    monkeypatch.setattr(main, "run_selftest", lambda config: run_selftest(config, stub))


assert restored_logging  # the fixture `with_restored_logging` names, imported to be found


# ── Both deployed environments start, and serve no API docs (P2) ─────────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_app_starts_and_serves_no_docs_or_schema(
    environment: str, deployed_process: pytest.MonkeyPatch
) -> None:
    with TestClient(create_app(deployed_settings(environment))) as client:
        assert client.get("/healthz").status_code == 200
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
            assert client.get(path).status_code == 404, path


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_keep_the_docs(environment: str) -> None:
    with TestClient(create_app(make_settings(environment=environment))) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 200, path


# ── D3: staging is $0 by construction (Settings: every process) ──────────────────────────────


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"llm_provider": "anthropic", "anthropic_api_key": CANARY},
            "llm_provider must be 'fake' when environment is 'staging' (D3: $0 in M10)",
        ),
        (
            {"embeddings_provider": "voyage", "voyage_api_key": CANARY},
            "embeddings_provider must be 'fake' when environment is 'staging' (D3: $0 in M10)",
        ),
        (
            {"api_allow_paid_llm": True},
            "api_allow_paid_llm (VECTAPILOT_API_ALLOW_PAID_LLM) must be false when environment"
            " is 'staging' (D3: $0 in M10)",
        ),
    ],
    ids=["paid-llm", "paid-embeddings", "paid-opt-in"],
)
def test_staging_refuses_a_paid_provider_or_the_paid_opt_in(
    overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        deployed_settings("staging", **overrides)
    text = str(refused.value)
    assert message in text
    assert CANARY not in text


def test_staging_with_the_fakes_and_no_opt_in_is_valid() -> None:
    settings = deployed_settings("staging")
    assert (settings.llm_provider, settings.embeddings_provider) == ("fake", "fake")
    assert settings.api_allow_paid_llm is False


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_debug_logs_are_refused_on_a_deployed_environment(environment: str) -> None:
    with pytest.raises(ValidationError) as refused:
        deployed_settings(environment, log_level="DEBUG")
    assert "log_level may not be 'DEBUG' on a deployed environment (staging or production)" in str(
        refused.value
    )


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_debug_logs_stay_allowed_without_customers(environment: str) -> None:
    assert make_settings(environment=environment, log_level="DEBUG").log_level == "DEBUG"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_needs_an_https_public_origin(
    environment: str, deployed_process: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError) as refused:
        deployed_settings(environment, public_origin="http://localhost:8000")
    message = str(refused.value)
    assert "public_origin must be https on a deployed environment (staging or production)" in (
        message
    )
    assert "localhost" not in message

    assert refusal(deployed_settings(environment, public_origin=None)) == (
        "public_origin (VECTAPILOT_PUBLIC_ORIGIN) is required on a deployed environment (staging"
        " or production): session routes compare the browser's Origin with it (S5)"
    )


# ── D18, P1, R5: what create_app alone refuses ───────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("missing", LIMITS)
def test_each_placeholder_limit_must_be_set_explicitly(
    environment: str, missing: str, deployed_process: pytest.MonkeyPatch
) -> None:
    fields = {k: v for k, v in TEST_SETTINGS_FIELDS.items() if k != missing}
    if missing == "guard_limit_business_per_minute":  # its default (120) must stay >= customer's
        fields["guard_limit_customer_per_minute"] = 10
    if missing == "handoff_poll_limit_business_per_minute":  # its default (1,200), the same
        fields["handoff_poll_limit_session_per_minute"] = 20
    if missing == "session_limit_business_per_minute":  # its default (60), the same (M10 PR 9)
        fields["session_limit_client_per_minute"] = 10
    settings = Settings(_env_file=None, **(fields | DEPLOYED[environment]))

    assert refusal(settings) == (
        f"{missing} must be set explicitly on a deployed environment (D18): the defaults are"
        " placeholders, never a decision"
    )


def test_every_missing_limit_is_named_and_none_other(deployed_process: pytest.MonkeyPatch) -> None:
    fields = {k: v for k, v in TEST_SETTINGS_FIELDS.items() if k not in LIMITS}
    message = refusal(Settings(_env_file=None, **(fields | DEPLOYED["staging"])))

    assert message.startswith(", ".join(LIMITS) + " must be set explicitly")


def test_a_limit_set_to_its_default_value_counts_as_set(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    defaults: dict[str, Any] = {
        "guard_limit_business_per_minute": 120,
        "guard_limit_customer_per_minute": 10,
        "guard_budget_usd_per_business_per_day": "0.50",
        "session_limit_business_per_minute": 60,
        "handoff_poll_limit_session_per_minute": 20,
        "handoff_poll_limit_business_per_minute": 1_200,
        "session_limit_client_per_minute": 10,
        "staff_login_limit_client_per_minute": 5,
        "staff_idle_timeout_seconds": 1_800,
    }

    create_app(deployed_settings("staging", **defaults))  # explicit: the spec decided it


def test_placeholders_stay_allowed_without_customers() -> None:
    fields = {k: v for k, v in TEST_SETTINGS_FIELDS.items() if k not in LIMITS}
    create_app(Settings(_env_file=None, **fields))


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_trace_store_must_be_on(environment: str, deployed_process: pytest.MonkeyPatch) -> None:
    assert refusal(deployed_settings(environment, trace_store="off")) == (
        "trace_store (VECTAPILOT_TRACE_STORE) must be 'on' on a deployed environment (P1): the"
        " metadata-only trace store is the deployed stack's record"
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    "name", ["VECTAPILOT_MIGRATION_DATABASE_URL", "vectapilot_migration_database_url"]
)
def test_the_owner_url_in_a_deployed_apis_environment_is_refused(
    environment: str, name: str, deployed_process: pytest.MonkeyPatch
) -> None:
    owner = f"postgresql+asyncpg://vectapilot:{CANARY}@db.example:5432/vectapilot"
    deployed_process.setenv(name, owner)

    message = refusal(deployed_settings(environment))

    assert message == (
        "VECTAPILOT_MIGRATION_DATABASE_URL must not be in the API's environment on a deployed"
        " environment (R5): the owner URL lives only in the release task and in owner commands"
    )
    assert CANARY not in message and "db.example" not in message


def test_the_owner_url_stays_allowed_without_customers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", "postgresql://o:p@127.0.0.1:1/d")
    create_app(make_settings(environment="ci"))  # CI's `api` job keeps its job-level owner URL


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_stubbed_log_masking_probe_refuses_a_deployed_start(
    environment: str, deployed_process: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    deployed_process.setattr("vectapilot_api.guards.redact.log_masker", lambda: None)

    assert refusal(deployed_settings(environment)) == (
        "log masking is unavailable (the log-masking probe found a stub, M7 H2): a deployed"
        " environment refuses to start (D18)"
    )


def test_a_stubbed_log_masking_probe_only_warns_without_customers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("vectapilot_api.guards.redact.log_masker", lambda: None)
    create_app(make_settings())


# ── D18: the stub matcher; D34: tools; D18: health businesses ────────────────────────────────


def test_production_refuses_the_stub_matcher(
    deployed_process: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stub_matcher(deployed_process)
    settings = deployed_settings(
        "production", **(SERVED | {"tools_config_dir": tools_off(tmp_path / "tools")})
    )

    assert refusal(settings) == (
        "the guard self-test reports the term matcher unavailable (M7 H1): production refuses to"
        " start (D18); staging starts and warns"
    )


@with_restored_logging
def test_staging_starts_on_the_stub_matcher_and_warns(
    deployed_process: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_matcher(deployed_process)
    settings = deployed_settings("staging", **SERVED, health_handoff_only_acknowledged=True)

    app = create_app(settings)

    assert app.state.guard_selftest.status is SelftestStatus.MATCHER_UNAVAILABLE
    [warning] = warnings(capsys)
    assert (warning["message"], warning["status"]) == (GUARD_SELFTEST, "matcher_unavailable")


def test_production_starts_once_the_matcher_passes_and_every_tool_is_off(
    deployed_process: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_answer_key_selftest(deployed_process)  # the self-test's plumbing, not H1
    settings = deployed_settings(
        "production",
        **(SERVED | {"tools_config_dir": tools_off(tmp_path / "tools")}),
        health_handoff_only_acknowledged=True,
    )

    app = create_app(settings)

    assert app.state.guard_selftest.status is SelftestStatus.PASSED
    assert all(not t.config.enabled_tools for t in app.state.tools.values())


def test_production_refuses_an_enabled_tool(deployed_process: pytest.MonkeyPatch) -> None:
    use_answer_key_selftest(deployed_process)
    settings = deployed_settings("production", **SERVED, health_handoff_only_acknowledged=True)

    message = refusal(settings)

    assert message == (
        "production requires enabled_tools: [] in every business's tools.json (D34: no tool"
        " backend exists for a real business); 2 business(es) enable a tool"
    )
    assert "paws-and-co" not in message and "sunrise-clinic" not in message


def test_production_tools_off_means_an_empty_list_never_a_missing_file(
    deployed_process: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_answer_key_selftest(deployed_process)
    settings = deployed_settings(
        "production",
        **(SERVED | {"tools_config_dir": tools_off(tmp_path / "tools", drop="sunrise-clinic")}),
        health_handoff_only_acknowledged=True,
    )

    assert refusal(settings) == (
        "a deployed environment requires a tools.json for every business with an enabled widget"
        " (D34): without one the business hands off as not_configured, before W11's guidance;"
        " 1 business(es) have none (VECTAPILOT_TOOLS_CONFIG_DIR)"
    )


def test_staging_also_needs_a_tools_file_for_every_widget_business(
    deployed_process: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # zara's PR 5 review, S4: the missing-file half applies to staging; its tools stay enabled.
    sandbox = Path(shutil.copytree(SANDBOX_DIR, tmp_path / "tools"))
    shutil.rmtree(sandbox / "sunrise-clinic")
    settings = deployed_settings(
        "staging",
        **(SERVED | {"tools_config_dir": sandbox}),
        health_handoff_only_acknowledged=True,
    )

    assert refusal(settings) == (
        "a deployed environment requires a tools.json for every business with an enabled widget"
        " (D34): without one the business hands off as not_configured, before W11's guidance;"
        " 1 business(es) have none (VECTAPILOT_TOOLS_CONFIG_DIR)"
    )


def test_staging_runs_the_sandbox_with_its_tools(deployed_process: pytest.MonkeyPatch) -> None:
    app = create_app(deployed_settings("staging", **SERVED, health_handoff_only_acknowledged=True))

    assert all(t.config.enabled_tools for t in app.state.tools.values())
    assert all(t.config.synthetic for t in app.state.tools.values())  # labelled synthetic


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_health_business_with_the_router_off_needs_the_acknowledgement(
    environment: str, deployed_process: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_answer_key_selftest(deployed_process)
    settings = deployed_settings(
        environment, **(SERVED | {"tools_config_dir": tools_off(tmp_path / "tools")})
    )

    assert refusal(settings) == (
        "health_handoff_only_acknowledged (VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED) must be"
        " true on a deployed environment while agent_router is 'off' and a health business is"
        " served: every health message hands off (D18)"
    )


def test_a_widget_alone_is_enough_to_need_the_acknowledgement(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    # A deployed widget business now needs its tools.json (S4), so a widget can no longer start
    # without one: the rule is checked on the loaded registry, with no business served.
    from vectapilot_api.deployed import require_health_acknowledged

    started = create_app(
        deployed_settings("staging", **SERVED, health_handoff_only_acknowledged=True)
    )
    widgets = started.state.widgets
    assert widgets.businesses  # the positive control: both sample widgets are loaded

    with pytest.raises(DeploymentRefused, match="health_handoff_only_acknowledged"):
        require_health_acknowledged(deployed_settings("staging"), {}, widgets)
    acknowledged = deployed_settings("staging", health_handoff_only_acknowledged=True)
    require_health_acknowledged(acknowledged, {}, widgets)


def test_a_widget_without_its_tools_file_is_refused_on_staging(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    widget_only = {k: v for k, v in SERVED.items() if k != "tools_config_dir"}
    settings = deployed_settings("staging", **widget_only, health_handoff_only_acknowledged=True)

    assert refusal(settings).endswith("2 business(es) have none (VECTAPILOT_TOOLS_CONFIG_DIR)")


def test_no_health_business_needs_no_acknowledgement(deployed_process: pytest.MonkeyPatch) -> None:
    create_app(deployed_settings("staging"))  # nothing served


def test_the_acknowledgement_is_not_needed_without_customers() -> None:
    create_app(make_settings(**SERVED))


def test_a_health_business_on_staging_still_gets_its_guard_folders_guidance(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    # No matcher seam on a deployed stack: the screens run H1 itself. While H1 is a stub every
    # message hands off (fail closed, G3); once it is written a benign message reaches W11
    # (`safety_floor_off`). Either way a health business's customer gets the guard file's lines.
    settings = deployed_settings(
        "staging",
        **SERVED,
        health_handoff_only_acknowledged=True,
        session_lookup_timeout_seconds=0.05,
    )
    app = create_app(settings, limiter=FakeLimiter())
    with TestClient(app, base_url="https://testserver") as client:
        app.state.database = ScriptedDatabase(
            ScriptedConnection([[customer_row()], [stored_row("normal")], []])
        )
        response = client.post(MESSAGES, json={"message": BENIGN}, headers=BEARER)

    assert response.status_code == 200, response.text
    turn = response.json()["turn"]
    assert turn["kind"] == "handoff"
    assert turn["guidance"] == guidance_of("paws-and-co")
    assert turn["guidance"]  # the positive control: the guard file has lines


def test_the_matcher_seam_is_refused_on_staging(deployed_process: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="matcher seam is for tests only"):
        create_app(deployed_settings("staging"), matcher=lambda text, terms: ())


# ── Header routes: staging reaches none (S2's inventory, reused) ─────────────────────────────


@pytest.fixture(scope="module")
def staging_app() -> FastAPI:
    return create_deployed_app(deployed_settings("staging"))


def test_staging_serves_exactly_the_inventorys_header_routes(staging_app: FastAPI) -> None:
    depending = {
        key
        for route in served_routes(staging_app)
        for key in keys(route)
        if get_business_id in calls(route.dependant)
    }
    assert depending == HEADER_ROUTES  # the positive control: the routes exist on staging


@pytest.mark.parametrize("key", sorted(HEADER_ROUTES), ids=" ".join)
def test_staging_refuses_each_header_route_before_any_business_work(
    staging_app: FastAPI, key: tuple[str, str]
) -> None:
    method, path = key
    with TestClient(staging_app, base_url="https://testserver") as client:
        staging_app.state.database = ScriptedDatabase()  # no lookup may run: any statement fails
        response = client.request(
            method, concrete(path), headers={"X-Business-Id": "sunrise-clinic"}
        )

    assert (response.status_code, response.json()) == (400, {"detail": REFUSED_ENVIRONMENT})
    assert staging_app.state.database.opened == []


# ── zara's PR 5 review, S3: no model key on staging at all ───────────────────────────────────

KEY_CANARY: Final = "sk-zq7stagingkeycanary"


@pytest.mark.parametrize("field", ["anthropic_api_key", "voyage_api_key"])
def test_staging_refuses_a_model_key_in_its_settings_and_never_echoes_it(
    field: str, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(ValidationError) as refused:
        deployed_settings("staging", **{field: KEY_CANARY})  # the fakes stay the providers

    messages = [str(e["msg"]) for e in refused.value.errors(include_input=False)]
    assert messages == [
        "Value error, anthropic_api_key (VECTAPILOT_ANTHROPIC_API_KEY) and voyage_api_key"
        " (VECTAPILOT_VOYAGE_API_KEY) must be unset when environment is 'staging' (D3: no model"
        " key on a server in M10)"
    ]
    captured = capsys.readouterr()
    for text in (str(refused.value), repr(refused.value), captured.out, captured.err, caplog.text):
        assert KEY_CANARY not in text


@pytest.mark.parametrize("variable", ["ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "voyage_api_key"])
def test_staging_refuses_a_provider_key_in_its_process_environment(
    variable: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(variable, KEY_CANARY)

    with pytest.raises(ValidationError) as refused:
        deployed_settings("staging")

    messages = [str(e["msg"]) for e in refused.value.errors(include_input=False)]
    assert messages == [
        "Value error, ANTHROPIC_API_KEY and VOYAGE_API_KEY must not be in the process environment"
        " when environment is 'staging' (D3: no model key on a server in M10)"
    ]
    captured = capsys.readouterr()
    for text in (str(refused.value), repr(refused.value), captured.out, captured.err):
        assert KEY_CANARY not in text


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_a_provider_key_variable_is_unchanged_without_customers(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VOYAGE_API_KEY", KEY_CANARY)
    assert make_settings(environment=environment).environment == environment


# ── zara's PR 5 review, S2: the API's own engine reads the marker for its environment ────────


def test_a_staging_apps_engine_checks_the_marker_for_staging(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    from vectapilot_api import db as db_module

    checked: list[tuple[object, str]] = []
    deployed_process.setattr(
        db_module,
        "check_deployment_on_connect",
        lambda engine, environment: checked.append((engine, environment)),
    )
    app = create_app(deployed_settings("staging"))

    with TestClient(app):
        engine = app.state.db_engine
        assert checked == [(engine, "staging")]  # its own engine, its own environment
