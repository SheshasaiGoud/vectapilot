"""M10 PR 5 (R6, D3, D11; ADR 0021 decision 3): the environments, named in one place.

- `staging` and `production` are absent from every local-only set, with two named exceptions
  (`SANDBOX_RESET_ENVIRONMENTS`, D11; `config.SMOKE_ENVIRONMENTS`, ledger N9), table-driven; a
  new `*_ENVIRONMENTS` set fails here until it is classified.
- No `"production"` literal outside `config.py`, no comparison with a deployed environment's
  name anywhere (static: the sets are the only place a deployed environment is named).
- Every settings class reads `.env` only outside the deployed environments.
- Every engine our code creates reads the database's deployment marker, except the fenced
  `evalrun/` (M3's window), which checks it at its entry.
- The eval harnesses, the convoeval driver, `vectapilot-llm` and the owner CLIs refuse staging.

Every expected set is written out here, never read from the module that defines it.
"""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final, get_args

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings, without_owner_url
from vectapilot_api import config
from vectapilot_api.config import (
    DOTENV_DEPLOYED_REFUSED,
    Environment,
    MigrationSettings,
    Settings,
    VectaPilotSettings,
)

API: Final = Path(__file__).resolve().parents[1]
SRC: Final = API / "src" / "vectapilot_api"
MCP_SRC: Final = API.parents[1] / "packages" / "mcp_server" / "src"
LOCAL: Final = frozenset({"local", "test", "ci"})

LOCAL_ONLY: Final[dict[str, frozenset[str]]] = {
    "config.LOCAL_ENVIRONMENTS": LOCAL,
    "config.GUARD_OFF_ENVIRONMENTS": LOCAL,
    "config.FAKE_PROVIDER_ENVIRONMENTS": frozenset({"test", "ci"}),
    "config.INSECURE_COOKIE_ENVIRONMENTS": frozenset({"local", "test"}),
    "config.WIDGET_HTTP_ORIGIN_ENVIRONMENTS": frozenset({"local"}),
    "config.CORS_DEV_ENVIRONMENTS": frozenset({"local"}),
    "config.PLAIN_TRANSPORT_ENVIRONMENTS": LOCAL,  # M10 PR 6: no TLS only here
    "config.UNLIMITED_ROLE_ENVIRONMENTS": LOCAL,  # M10 PR 6: no role timeouts only here
    "config.BOTH_SURFACES_ENVIRONMENTS": LOCAL,  # M10 PR 9: both surfaces in one app only here
    "config.RETENTION_DEFAULT_ENVIRONMENTS": LOCAL,  # M10 PR 11: retention without a file only here
    "business.HEADER_ENVIRONMENTS": LOCAL,
    "trace.purge.PURGE_ENVIRONMENTS": LOCAL,
    "extraction.purge.PURGE_ENVIRONMENTS": LOCAL,
    "staff.cli.STAFF_DATA_ENVIRONMENTS": LOCAL,  # M10 PR 8: export and purge only (R11, D13)
    "convoeval.driver.DRIVER_ENVIRONMENTS": LOCAL,
    "extracteval.harness.HARNESS_ENVIRONMENTS": LOCAL,
    "tooleval.harness.TOOLEVAL_ENVIRONMENTS": LOCAL,
    "llm_cli.LLM_CLI_ENVIRONMENTS": LOCAL,
}
"""Every local-only allowlist, with the value it must hold (none names a deployed environment)."""
EXCEPTION: Final[dict[str, frozenset[str]]] = {
    "tools.sandbox.SANDBOX_RESET_ENVIRONMENTS": frozenset({"local", "test", "ci", "staging"}),
    "config.SMOKE_ENVIRONMENTS": frozenset({"local", "test", "ci", "staging"}),
}
"""The named exceptions, each on staging and never in production: the sandbox reset (D11 (a),
D34 (a)) and the deploy smoke (ledger N9, 2026-12-17)."""
DEPLOYED_RULES: Final[dict[str, frozenset[str]]] = {
    "config.DEPLOYED_ENVIRONMENTS": frozenset({"staging", "production"}),
    "config.ZERO_COST_ENVIRONMENTS": frozenset({"staging"}),
    "config.PAID_PROVIDER_ENVIRONMENTS": frozenset({"production"}),
    "config.MATCHER_REQUIRED_ENVIRONMENTS": frozenset({"production"}),
    "config.TOOLS_OFF_ENVIRONMENTS": frozenset({"production"}),
    "config.MODEL_STRICT_ENVIRONMENTS": frozenset({"production"}),
    "config.REAL_SPEND_ENVIRONMENTS": frozenset({"production"}),  # M10 PR 10 (zara's S3)
}
"""The sets that name deployed environments on purpose: rules for them, never permissions."""
EVERY_ENVIRONMENT: Final[dict[str, frozenset[str]]] = {
    "config.OWNER_COMMAND_ENVIRONMENTS": frozenset(
        {"local", "test", "ci", "staging", "production"}
    ),
    "config.SCHEDULED_PURGE_ENVIRONMENTS": frozenset(
        {"local", "test", "ci", "staging", "production"}
    ),
}
"""M10 PR 8 (D11 (a)): the owner commands that run on every environment, and M10 PR 11 (D13 (a)):
the scheduled purge under the narrow purge role, each written out as an allowlist, so an
environment added later is refused until it is listed on purpose."""


def python_files(*roots: Path) -> Iterator[Path]:
    for root in roots:
        yield from sorted(root.rglob("*.py"))


def module_name(path: Path) -> str:
    return ".".join(path.relative_to(SRC).with_suffix("").parts)


def environment_sets() -> dict[str, frozenset[str]]:
    """Every module-level `NAME_ENVIRONMENTS = frozenset({...})` in `src`, by `module.NAME`."""
    found: dict[str, frozenset[str]] = {}
    for path in python_files(SRC):
        for node in ast.parse(path.read_text("utf-8")).body:
            target = getattr(node, "target", None) or next(iter(getattr(node, "targets", [])), None)
            if not isinstance(target, ast.Name) or not target.id.endswith("_ENVIRONMENTS"):
                continue
            value = ast.literal_eval(node.value.args[0])  # type: ignore[attr-defined]
            found[f"{module_name(path)}.{target.id}"] = frozenset(value)
    return found


def test_the_environments_are_the_local_three_and_the_deployed_two() -> None:
    assert {"local", "test", "ci", "staging", "production"} == frozenset(get_args(Environment))
    assert config.LOCAL_ENVIRONMENTS == LOCAL
    assert {"staging", "production"} == config.DEPLOYED_ENVIRONMENTS
    assert not config.LOCAL_ENVIRONMENTS & config.DEPLOYED_ENVIRONMENTS


def test_every_environment_set_is_classified_with_its_written_out_value() -> None:
    assert environment_sets() == LOCAL_ONLY | EXCEPTION | DEPLOYED_RULES | EVERY_ENVIRONMENT


@pytest.mark.parametrize("name", sorted(EVERY_ENVIRONMENT))
def test_each_every_environment_set_is_every_environment_written_out(name: str) -> None:
    assert environment_sets()[name] == EVERY_ENVIRONMENT[name] == frozenset(get_args(Environment))


def test_only_the_owner_commands_and_the_scheduled_purge_run_everywhere() -> None:
    assert sorted(EVERY_ENVIRONMENT) == [
        "config.OWNER_COMMAND_ENVIRONMENTS",
        "config.SCHEDULED_PURGE_ENVIRONMENTS",
    ]


@pytest.mark.parametrize("name", sorted(LOCAL_ONLY))
def test_no_local_only_set_names_a_deployed_environment(name: str) -> None:
    assert not environment_sets()[name] & {"staging", "production"}


def test_the_exceptions_are_the_sandbox_reset_and_the_smoke() -> None:
    assert sorted(EXCEPTION) == [
        "config.SMOKE_ENVIRONMENTS",
        "tools.sandbox.SANDBOX_RESET_ENVIRONMENTS",
    ]


@pytest.mark.parametrize("name", sorted(EXCEPTION))
def test_each_exception_admits_staging_and_never_production(name: str) -> None:
    assert environment_sets()[name] == EXCEPTION[name]
    assert "staging" in EXCEPTION[name]
    assert "production" not in EXCEPTION[name]


# ── R6: no deployed environment's name outside config.py ─────────────────────────────────────


def literals(path: Path) -> Iterator[tuple[int, str]]:
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Constant) and node.value in ("production", "staging"):
            yield node.lineno, node.value


def comparisons(path: Path) -> Iterator[int]:
    """Lines comparing anything with a deployed environment's name (`==`, `!=`, `is`)."""
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.Eq | ast.NotEq | ast.Is):
            for side in (node.left, *node.comparators):
                if isinstance(side, ast.Constant) and side.value in ("production", "staging"):
                    yield node.lineno


ALLOWED_LITERALS: Final = {
    SRC / "config.py",  # the sets and the Environment literal (R6)
    SRC / "tools" / "sandbox.py",  # SANDBOX_RESET_ENVIRONMENTS' "staging" (D11), checked above
}


def test_no_deployed_environment_is_named_outside_its_sets() -> None:
    found = [
        f"{path.relative_to(API.parents[1])}:{line}: {value}"
        for path in python_files(SRC, MCP_SRC)
        if path not in ALLOWED_LITERALS
        for line, value in literals(path)
    ]
    assert found == []


def test_tools_sandbox_names_staging_only_in_its_reset_set() -> None:
    assert [value for _, value in literals(SRC / "tools" / "sandbox.py")] == ["staging"]


def test_nothing_compares_with_a_deployed_environments_name() -> None:
    found = [
        f"{path.relative_to(API.parents[1])}:{line}"
        for path in python_files(SRC, MCP_SRC)
        for line in comparisons(path)
    ]
    assert found == []


# ── Settings: one base, `.env` ignored when deployed ─────────────────────────────────────────


def settings_classes() -> Iterator[tuple[Path, str, list[str]]]:
    for path in python_files(SRC, MCP_SRC):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(base) for base in node.bases]
                if any(b.endswith("Settings") for b in bases):
                    yield path, node.name, bases


def test_every_settings_class_derives_from_the_one_base() -> None:
    # By the last dotted part, so `pydantic_settings.BaseSettings` counts too (zara's N1).
    direct = [
        f"{path.name}:{name}"
        for path, name, bases in settings_classes()
        if any(base.split(".")[-1] == "BaseSettings" for base in bases)
        and name != "VectaPilotSettings"
    ]
    assert direct == []
    assert len(list(settings_classes())) >= 10  # the scan finds them (positive control)


def test_every_custom_source_order_starts_with_the_deployed_rule() -> None:
    """A class that overrides `settings_customise_sources` would otherwise read `.env` on a
    deployed environment again (zara's N1): each override calls `deployed_sources`."""
    overrides: list[tuple[str, bool]] = []
    for path in python_files(SRC, MCP_SRC):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.FunctionDef) and node.name == "settings_customise_sources":
                called = {
                    getattr(c.func, "id", None) for c in ast.walk(node) if isinstance(c, ast.Call)
                }
                overrides.append((f"{path.name}:{node.lineno}", "deployed_sources" in called))
    assert len(overrides) >= 2  # VectaPilotSettings and Settings (positive control)
    assert [where for where, calls_it in overrides if not calls_it] == []


@pytest.fixture
def env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `.env` in an empty working directory, with nothing from the shell but what a test sets."""
    monkeypatch.chdir(tmp_path)
    for name in ("VECTAPILOT_ENVIRONMENT", "VECTAPILOT_LOG_LEVEL", "VECTAPILOT_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    without_owner_url(monkeypatch)  # CI's `api` job sets one for the whole job
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", "postgresql://u:p@h/d")
    monkeypatch.setenv("VECTAPILOT_REDIS_URL", "redis://h:6379/0")
    path = tmp_path / ".env"
    path.write_text("VECTAPILOT_LOG_LEVEL=WARNING\n", "utf-8")
    return path


def test_local_reads_the_env_file(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "local")
    assert Settings().log_level == "WARNING"


@pytest.mark.parametrize("variable", ["VECTAPILOT_ENVIRONMENT", "vectapilot_environment"])
@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_ignores_the_env_file(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, environment: str, variable: str
) -> None:
    monkeypatch.setenv(variable, environment)
    env_file.write_text(
        "VECTAPILOT_LOG_LEVEL=WARNING\nVECTAPILOT_ANTHROPIC_API_KEY=zq7envcanary\n"
        "VECTAPILOT_MIGRATION_DATABASE_URL=postgresql://o:p@h/d\n",
        "utf-8",
    )
    overrides: dict[str, Any] = {}
    if environment == "production":
        overrides = {"llm_provider": "anthropic", "embeddings_provider": "voyage"}
        overrides |= {"anthropic_api_key": "k", "voyage_api_key": "k"}

    settings = Settings(**overrides)

    assert settings.environment == environment
    assert settings.log_level == "INFO"  # the default: the file was not a source
    with pytest.raises(ValidationError):  # the owner URL in the file is not read either
        MigrationSettings()


def test_an_init_value_names_the_environment_too(env_file: Path) -> None:
    settings = Settings(environment="staging", public_origin="https://a.example")
    assert settings.log_level == "INFO"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_an_env_file_may_not_name_a_deployed_environment(env_file: Path, environment: str) -> None:
    env_file.write_text(f"VECTAPILOT_ENVIRONMENT={environment}\n", "utf-8")

    for settings_class in (Settings, MigrationSettings):
        with pytest.raises(ValidationError) as refused:
            settings_class()
        [error] = refused.value.errors(include_input=False)
        assert (error["loc"], error["msg"]) == (("environment",), DOTENV_DEPLOYED_REFUSED)


def test_the_refusal_text_names_no_environment() -> None:
    assert DOTENV_DEPLOYED_REFUSED == (
        "VECTAPILOT_ENVIRONMENT names a deployed environment in a .env file: deployed"
        " environments ignore .env, so set it in the process environment"
    )


def test_the_base_class_is_what_every_cli_settings_class_uses() -> None:
    from vectapilot_api.cache.cli import CacheCliSettings
    from vectapilot_api.convoeval.runs import DriverSettings
    from vectapilot_api.deploy.cli import PreflightSettings
    from vectapilot_api.extraction.cli import ExtractionCliSettings
    from vectapilot_api.guards.cli import ScanSettings
    from vectapilot_api.kb.cli import KbCliSettings
    from vectapilot_api.opsreport.cli import OpsReportSettings
    from vectapilot_api.owner.audit import OwnerActorSettings
    from vectapilot_api.owner.cli import OwnerCliSettings
    from vectapilot_api.retention.cli import PurgeJobSettings
    from vectapilot_api.rowcount.cli import RowCountSettings
    from vectapilot_api.staff.cli import StaffCliSettings
    from vectapilot_api.tools.cli import ToolsCliSettings
    from vectapilot_api.trace.cli import TraceCliSettings

    classes: tuple[type, ...] = (Settings, MigrationSettings, CacheCliSettings, DriverSettings)
    classes += (ExtractionCliSettings, ScanSettings, OpsReportSettings, StaffCliSettings)
    classes += (ToolsCliSettings, TraceCliSettings, PreflightSettings)
    classes += (KbCliSettings, OwnerActorSettings, OwnerCliSettings)  # M10 PR 8
    classes += (PurgeJobSettings,)  # M10 PR 11
    classes += (RowCountSettings,)  # ledger N7
    assert all(issubclass(c, VectaPilotSettings) for c in classes)


# ── Engines: each reads the marker, but evalrun's (fenced) ───────────────────────────────────


def calls(path: Path, name: str) -> Iterator[ast.Call]:
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if called == name:
                yield node


FENCED: Final = SRC / "evalrun"
"""M3's window (R10, M9 O6): its engines stay as they are; `evalrun/cli.py`'s entry check reads
the marker of both its databases first (`db.require_markers`)."""


def test_raw_engines_exist_only_in_db_provisioning_and_the_fenced_harness() -> None:
    found = sorted(
        str(path.relative_to(SRC))
        for path in python_files(SRC, MCP_SRC)
        for _ in calls(path, "create_async_engine")
    )
    # deploy/preflight.py (M10 PR 7): read-only engines that read the marker themselves, as one
    # check, since a first deploy's database is unmarked until provisioning (its docstring).
    assert found == [
        "db.py",
        "db.py",
        "db_provision.py",
        "deploy/preflight.py",
        "evalrun/harness.py",
        "evalrun/harness.py",
    ]


REDIS_CONSTRUCTORS: Final = ("from_url", "Redis", "StrictRedis", "ConnectionPool", "RedisCluster")
"""Ways to build a Redis client or pool (redis-py 8.1.0), by the called name."""


def test_redis_clients_are_built_only_where_the_transport_rules_reach() -> None:
    """Ledger N8 (zara's review S3, 2026-12-18): the Redis TLS rules hold only where every client
    comes from a checked URL. `main.py` and `cache/config.py` build from Settings' URLs after
    `require_deployed_settings` (`_transport_errors`; `connect_cache` also serves `cache purge`,
    which checks first); the red-team limiter's two take their URL from an app `create_app` built.
    A new call site is a decision: route it through one of those checks, then list it here."""
    found = sorted(
        str(path.relative_to(SRC)) if path.is_relative_to(SRC) else str(path)
        for path in python_files(SRC, MCP_SRC)
        for name in REDIS_CONSTRUCTORS
        for _ in calls(path, name)
    )
    assert found == ["cache/config.py", "main.py", "redteam/agent.py", "redteam/limiter.py"]


def test_every_api_engine_outside_the_fence_names_its_environment() -> None:
    def named_by_a_value(call: ast.Call) -> bool:
        # zara's S2: `environment=None` or `environment="staging"` would pass a presence check;
        # the argument must be an expression (the settings' or the caller's), never a constant.
        given = [k.value for k in call.keywords if k.arg == "environment"]
        return bool(given) and not isinstance(given[0], ast.Constant)

    unnamed = [
        f"{path}:{call.lineno}"
        for path in python_files(SRC, MCP_SRC)
        if not path.is_relative_to(FENCED) and path != SRC / "db.py"
        for name in ("create_api_engine", "create_command_engine")
        for call in calls(path, name)
        if not named_by_a_value(call)
    ]
    named = [
        path
        for path in python_files(SRC, MCP_SRC)
        for call in calls(path, "create_api_engine")
        if "environment" in {k.arg for k in call.keywords}
    ]
    assert unnamed == []
    assert len(named) >= 5  # main, the trace store, opsreport, tooleval, the MCP server


@pytest.mark.parametrize("value", ["None", '"staging"'])
def test_the_static_check_refuses_a_constant_environment(value: str) -> None:
    call = ast.parse(f"create_api_engine(url, environment={value})").body[0].value  # type: ignore[attr-defined]
    [keyword] = call.keywords
    assert isinstance(keyword.value, ast.Constant)  # what the check above rejects


CONNECTION_OPTIONS: Final = ("connect_args", "server_settings")
"""Ways to set session settings at connect time (zara's Q7): only db.py and db_provision.py may
build connections that way. Kept as hygiene: since 2026-12-11 the marker is the database comment,
which no session setting can mask."""


def test_no_connection_options_outside_the_database_modules() -> None:
    found = []
    for path in python_files(SRC, MCP_SRC):
        if path in (SRC / "db.py", SRC / "db_provision.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.keyword) and node.arg:
                names.append(node.arg)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.append(node.value)
            if isinstance(node, ast.Name):
                names.append(node.id)
            if isinstance(node, ast.Attribute):
                names.append(node.attr)
            found += [
                f"{path.name}:{getattr(node, 'lineno', 0)}"
                for n in names
                if n in CONNECTION_OPTIONS
            ]
    assert found == []


# ── Each local-only command refuses staging (the deny-lists are allowlists now) ──────────────


def test_the_tool_call_harness_refuses_staging() -> None:
    from vectapilot_api.tooleval.harness import Refused, check_settings

    with pytest.raises(Refused, match="runs only in local, test or ci"):
        check_settings(make_settings(environment="staging"), live=False)


def test_the_intent_harness_refuses_staging() -> None:
    from vectapilot_api.intenteval.harness import Refused, check_settings

    with pytest.raises(Refused) as refused:
        check_settings(make_settings(environment="staging"), live=False, needs="llm")
    assert str(refused.value) == "the intent harness runs only in local, test and ci"


def test_the_eval_harness_refuses_staging() -> None:
    from vectapilot_api.evalrun.cli import Refused, _check_settings

    with pytest.raises(Refused) as refused:
        _check_settings(make_settings(environment="staging"), live=False)
    assert str(refused.value) == "the eval harness runs only in local, test and ci"


def test_the_extraction_harness_refuses_staging() -> None:
    from vectapilot_api.extracteval.harness import HARNESS_ENVIRONMENTS

    assert "staging" not in HARNESS_ENVIRONMENTS
