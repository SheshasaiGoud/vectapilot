"""The cache is wired to nothing (M9 PR 7; O14, D10 (a), O6). Unit: reads files, starts the app
on a dead database and a dead limiter Redis, a fake cache Redis.

- **No gateway holds a cache**: `app.state.gateways` names the five gateways `create_app` builds,
  each with `_cache is None`, under every guard setting; the startup assertion
  (`require_uncached`, after the store is built) stops the app when any of the five holds one,
  the two cacheable ones included while none is named cacheable (D10 (a)), and when one is handed
  the store while it is being built (red proofs).
- **No code passes one** (`cache_handovers`): under `src/` and the MCP server, outside `gateway/`
  and `cache/`, there is no `cache=` keyword but the literal `None`, no `**{"cache": ...}`, no
  store to a `_cache` attribute or item, and no `setattr`/`__setattr__` of `"_cache"`, so no
  eval, measurement or route gateway (`CappedGateway`, `BudgetedGateway`, the agent's,
  extraction's) is ever given a cache; every builder yields one with `_cache is None`.
- **Only `main` reaches the store** (leo, PR 7 review 2): only `main.py` and `cache/` import
  `vectapilot_api.cache`, only `gateway/` and `cache/` import `ResponseCache`, and only `main.py`
  and `cache/` name `response_cache`, `open_store` or `RedisResponseCache` (noah 1: also through
  `main`), so a wrapper keeping the store under another attribute name still has to reach it here
  first.
- **The write path and extraction never meet the cache**: `actions/`, `tools/execute.py`,
  `agent/loop.py`, `agent/step_model.py` and `extraction/` never import `vectapilot_api.cache`,
  directly or through any module they import (the static import graph, every spelling
  `test_write_boundary.py` resolves).
- **Startup refusals in `create_app`**: `on` for a health business, without a cache URL, with
  the limiter's server (by URL, or by `run_id`); with an allowed business the store is built
  after the server checks, kept at `app.state.response_cache`, handed to no gateway, and closed at
  shutdown.
"""

import ast
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient

from tests.actions.test_write_boundary import (
    MAIN,
    MCP_SERVER,
    SRC,
    imported_modules,
    importers,
    module_of,
    python_files,
)
from tests.cache.helpers import SHOP_A, VET, FakeRedis, as_redis, cache_folder, corpus_folder
from tests.conftest import make_settings
from tests.tools.helpers import CORPUS_DIR, SANDBOX_DIR
from vectapilot_api.agent.llm import build_agent_gateway
from vectapilot_api.cache.config import CACHEABLE_GATEWAYS, NEVER_CACHED, gateway_cache
from vectapilot_api.cache.store import CacheConfigError, RedisResponseCache
from vectapilot_api.extraction.extractor import build_extraction_gateway
from vectapilot_api.gateway.catalog import load_catalog
from vectapilot_api.gateway.gateway import LLMGateway, build_gateway
from vectapilot_api.gateway.providers.fake import FakeProvider
from vectapilot_api.gateway.types import RetryPolicy
from vectapilot_api.guards.budget import build_budgeted_agent_gateway, build_budgeted_gateway
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.main import create_app

pytestmark = pytest.mark.anyio

CACHE: Final = "vectapilot_api.cache"
RESPONSE_CACHE_HOOK: Final = "vectapilot_api.gateway.cache.ResponseCache"
WRITE_PATH: Final = (
    SRC / "actions",
    SRC / "tools" / "execute.py",
    SRC / "agent" / "loop.py",
    SRC / "agent" / "step_model.py",
)
NEVER_CACHED_ROOTS: Final = (*WRITE_PATH, SRC / "extraction")
"""The write path, and extraction (never cached under O14; leo, PR 7 review 3)."""
FENCED: Final = (SRC / "gateway", SRC / "cache")
"""Where a cache may be named, passed or imported: the gateway's hook and the store itself."""
CACHE_URL: Final = "redis://redis-cache:6379/0"


# ── No gateway holds a cache ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("guard_routes", ["on", "off"])
@pytest.mark.parametrize("guard_answer", ["on", "off"])
def test_every_gateway_create_app_builds_holds_no_cache(
    guard_routes: str, guard_answer: str
) -> None:
    settings = make_settings(guard_routes=guard_routes, guard_answer=guard_answer)

    with TestClient(create_app(settings, limiter=FakeLimiter())) as client:
        gateways = client.app.state.gateways  # type: ignore[attr-defined]
        assert set(gateways) == NEVER_CACHED | CACHEABLE_GATEWAYS
        built = {name: gateway for name, gateway in gateways.items() if gateway is not None}
        assert {"gateway", "agent_gateway", "extraction_gateway"} <= set(built)
        assert all(gateway_cache(gateway) is None for gateway in built.values())
        # Built only when their guards are on (G9, G11); then they hold none either (D10 (a)).
        assert ("answer_route_gateway" in built) is (guard_answer == "on")
        assert ("agent_answer_gateway" in built) is (guard_routes == "on")
        assert client.app.state.response_cache is None  # type: ignore[attr-defined]


def cached_gateway() -> LLMGateway:
    return LLMGateway(
        FakeProvider(),
        load_catalog(),
        attempt_timeout_s=1.0,
        deadline_s=2.0,
        retry_policy=RetryPolicy(max_retries=0, base_delay_s=0.5, max_delay_s=1.0),
        max_repairs=0,
        cache=object(),  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("builder", "name", "guards"),
    [
        ("build_gateway", "gateway", {"guard_routes": "off"}),
        ("build_agent_gateway", "agent_gateway", {"guard_routes": "off"}),
        ("build_extraction_gateway", "extraction_gateway", {"guard_routes": "off"}),
        # The two cacheable ones too, while none is named cacheable (D10 (a); leo 1, noah 3).
        ("_answer_route_gateway", "answer_route_gateway", {"guard_answer": "on"}),
        ("_agent_answer_gateway", "agent_answer_gateway", {"guard_routes": "on"}),
    ],
)
def test_red_proof_startup_stops_when_any_gateway_holds_a_cache(
    monkeypatch: pytest.MonkeyPatch, builder: str, name: str, guards: dict[str, str]
) -> None:
    @asynccontextmanager
    async def with_cache(*args: Any, **kwargs: Any) -> AsyncIterator[LLMGateway]:
        yield cached_gateway()

    monkeypatch.setattr(f"vectapilot_api.main.{builder}", with_cache)
    app = create_app(make_settings(**guards), limiter=FakeLimiter())

    with (
        pytest.raises(RuntimeError, match=f"the {name} gateway holds a response cache"),
        TestClient(app),
    ):
        pass


def test_red_proof_a_store_handed_over_while_it_is_built_stops_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # leo, PR 7 review 1: the assertion runs after `open_store`, so a handover made then (here
    # inside a stand-in `open_store`) is seen; before the fix it passed production startup.
    built: dict[str, LLMGateway] = {}
    real = build_agent_gateway  # the builder `main` imports (patched there below)

    @asynccontextmanager
    async def recording(*args: Any, **kwargs: Any) -> AsyncIterator[LLMGateway]:
        async with real(*args, **kwargs) as gateway:
            built["agent_gateway"] = gateway
            yield gateway

    async def handing_over(*args: Any, **kwargs: Any) -> None:
        built["agent_gateway"]._cache = object()  # type: ignore[assignment]

    monkeypatch.setattr("vectapilot_api.main.build_agent_gateway", recording)
    monkeypatch.setattr("vectapilot_api.main.open_store", handing_over)
    app = create_app(make_settings(guard_routes="off"), limiter=FakeLimiter())

    with (
        pytest.raises(RuntimeError, match="the agent_gateway gateway holds a response cache"),
        TestClient(app),
    ):
        pass


async def test_every_gateway_builder_yields_a_gateway_without_a_cache() -> None:
    settings = make_settings()
    limiter = FakeLimiter()
    builders = [
        build_gateway(settings, provider=FakeProvider()),
        build_agent_gateway(settings, provider=FakeProvider()),
        build_extraction_gateway(settings, provider=FakeProvider()),
        build_budgeted_gateway(settings, provider=FakeProvider(), limiter=limiter),
        build_budgeted_agent_gateway(settings, provider=FakeProvider(), limiter=limiter),
    ]
    for builder in builders:
        async with builder as gateway:
            assert gateway_cache(gateway) is None


def _is_cache_key(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value in {"cache", "_cache"}


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def cache_handovers(source: str) -> list[str]:
    """Every way `source` could give a gateway a cache, as source text (module docstring): a
    `cache=` keyword whose value is not the literal None, a `**{"cache": ...}` literal, a store
    to a `_cache` attribute or a `["_cache"]` item, and a `setattr` or `__setattr__` call naming
    `"_cache"`. Reading `_cache` is not a handover."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "cache" and not _is_none(keyword.value):
                    found.append(ast.unparse(keyword))
                elif keyword.arg is None and isinstance(keyword.value, ast.Dict):
                    found.extend(
                        ast.unparse(keyword)
                        for key, value in zip(keyword.value.keys, keyword.value.values, strict=True)
                        if _is_cache_key(key) and not _is_none(value)
                    )
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else None
            )
            if name in {"setattr", "__setattr__"} and any(_is_cache_key(a) for a in node.args):
                found.append(ast.unparse(node))
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store | ast.Del):
            if node.attr == "_cache":
                found.append(ast.unparse(node))
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store | ast.Del):
            if _is_cache_key(node.slice):
                found.append(ast.unparse(node))
    return found


def unfenced_files() -> Iterator[Path]:
    """Every module of ours outside `FENCED`: `src/` and the MCP server's project."""
    for path in python_files(SRC, MCP_SERVER):
        if not any(path.is_relative_to(root) for root in FENCED):
            yield path


def test_no_code_outside_the_gateway_and_the_cache_passes_a_cache() -> None:
    scanned = list(unfenced_files())
    assert SRC / "evalrun" / "budget.py" in scanned  # the scan is real (CappedGateway)
    assert MCP_SERVER / "src" / "vectapilot_mcp" / "server.py" in scanned
    offenders = {
        str(path): found for path in scanned if (found := cache_handovers(path.read_text("utf-8")))
    }
    assert offenders == {}


@pytest.mark.parametrize(
    "source",
    [
        "LLMGateway(p, c, cache=store)",
        "CappedGateway(p, c, cap=1, cache=app.state.response_cache)",
        "super().__init__(p, c, cache=object())",
        "BudgetedGateway(**kw, cache=x if y else None)",
        "LLMGateway(p, c, **dict(cache=store))",
        # leo 2, noah 1, zara 4 (PR 7 review): the spellings the keyword check missed.
        'LLMGateway(p, c, **{"cache": store})',
        'CappedGateway(p, c, **{"cap": 1, "cache": app.state.response_cache})',
        "gw._cache = store",
        "self.gateway._cache = app.state.response_cache",
        "gw._cache: object = store",
        "a = gw._cache = store",
        "gw._cache += store",
        "del gw._cache",
        'setattr(gw, "_cache", store)',
        'object.__setattr__(gw, "_cache", store)',
        'gw.__setattr__("_cache", store)',
        'vars(gw)["_cache"] = store',
        'gw.__dict__["_cache"] = store',
        'setattr(gw, "cache", store)',
    ],
)
def test_red_proof_the_handover_check_sees_a_cache(source: str) -> None:
    assert cache_handovers(source) != []


def test_the_handover_check_lets_reads_and_none_pass() -> None:
    allowed = "\n".join(
        [
            "LLMGateway(p, c, cache=None)",
            'LLMGateway(p, c, **{"cache": None, "cap": 1})',
            "f(other_cache=x)",
            "seen = gw._cache",
            'seen = vars(gw)["_cache"]',
            "self._cache_dir = folder",
            'setattr(gw, "_limiter", x)',
            'getattr(gw, "_cache")',
        ]
    )
    assert cache_handovers(allowed) == []


# ── Only main reaches the store (leo, PR 7 review 2) ─────────────────────────────────────────


def in_fenced(path: Path, *roots: Path) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def test_only_main_and_the_cache_package_import_the_cache() -> None:
    found = importers(CACHE, SRC, MCP_SERVER)
    assert MAIN in found and SRC / "cache" / "config.py" in found  # the scan is real
    assert [path for path in found if path != MAIN and not in_fenced(path, SRC / "cache")] == []


def test_only_the_gateway_and_the_cache_package_import_the_cache_hook() -> None:
    found = importers(RESPONSE_CACHE_HOOK, SRC, MCP_SERVER)
    assert SRC / "gateway" / "gateway.py" in found  # the scan is real
    assert [path for path in found if not in_fenced(path, *FENCED)] == []


STORE_NAMES: Final = frozenset({"response_cache", "open_store", "RedisResponseCache"})
"""The store's attribute on `app.state`, its builder and its class (noah, PR 7 review 1): a module
that names one can reach the store, even through `main` (`from vectapilot_api.main import
open_store` imports no `vectapilot_api.cache`, so the importer check above cannot see it)."""


def names_the_store(source: str) -> bool:
    """Whether `source` names one of `STORE_NAMES` as code (a name, an attribute, a keyword, an
    imported name or a `getattr`/`setattr` string), never in a docstring or comment."""
    for node in ast.walk(ast.parse(source)):
        if (
            (isinstance(node, ast.Name) and node.id in STORE_NAMES)
            or (isinstance(node, ast.Attribute) and node.attr in STORE_NAMES)
            or (isinstance(node, ast.keyword) and node.arg in STORE_NAMES)
            or (
                isinstance(node, ast.alias)
                and (node.name.rpartition(".")[2] in STORE_NAMES or node.asname in STORE_NAMES)
            )
        ):
            return True
        if isinstance(node, ast.Call) and any(
            isinstance(arg, ast.Constant) and arg.value in STORE_NAMES for arg in node.args
        ):
            return True
    return False


def test_only_main_and_the_cache_package_name_the_store() -> None:
    found = [
        path for path in python_files(SRC, MCP_SERVER) if names_the_store(path.read_text("utf-8"))
    ]
    assert MAIN in found  # the scan is real
    assert [path for path in found if path != MAIN and not in_fenced(path, SRC / "cache")] == []


@pytest.mark.parametrize(
    "source",
    [
        "store = app.state.response_cache",
        "response_cache = build()",
        "Service(response_cache=store)",
        'getattr(app.state, "response_cache")',
        # noah, PR 7 review 1: the builder and the class, through `main` or under another name.
        "from vectapilot_api.main import open_store",
        "from vectapilot_api.main import open_store as build",
        "store = await main.open_store(settings, allow, limiter=redis)",
        "import vectapilot_api.cache.store.RedisResponseCache",
        "from somewhere import thing as RedisResponseCache",
    ],
)
def test_red_proof_the_name_check_sees_every_spelling(source: str) -> None:
    assert names_the_store(source)


def test_the_name_check_skips_docstrings_and_other_names() -> None:
    assert not names_the_store(
        '"""The `response_cache` setting and `open_store`."""\n'
        "x = cache_response\n"
        "from vectapilot_api.main import create_app\n"
    )


# ── The write path never imports the cache ───────────────────────────────────────────────────


def module_graph() -> dict[str, set[str]]:
    """Each module under `src/` and the modules of ours it imports (a package's `__init__` is
    named by the package), including the packages Python runs on the way to a module."""
    modules = {module_of(path).removesuffix(".__init__"): path for path in python_files(SRC)}

    def ours(name: str) -> set[str]:
        parts = name.split(".")
        found = {".".join(parts[:i]) for i in range(1, len(parts) + 1)}
        return found & set(modules)

    graph: dict[str, set[str]] = {}
    for module, path in modules.items():
        found, dynamic = imported_modules(path.read_text("utf-8"), module_of(path))
        graph[module] = set().union(*(ours(name) for name in found | dynamic)) - {module}
        graph[module] |= ours(module.rpartition(".")[0]) if "." in module else set()
    return graph


def reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    seen: set[str] = set()
    todo = [start]
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo.extend(graph.get(module, ()))
    return seen


def never_cached_modules() -> Iterator[str]:
    for root in NEVER_CACHED_ROOTS:
        for path in python_files(root) if root.is_dir() else [root]:
            yield module_of(path).removesuffix(".__init__")


def test_the_write_path_and_extraction_never_import_the_cache_directly_or_through_anything() -> (
    None
):
    graph = module_graph()
    modules = list(never_cached_modules())
    assert "vectapilot_api.actions.confirm" in modules  # the scan is real
    assert "vectapilot_api.extraction.service" in modules and len(modules) >= 12

    leaks = {
        module: sorted(
            m for m in reachable(graph, module) if m == CACHE or m.startswith(CACHE + ".")
        )
        for module in modules
    }
    assert {module: found for module, found in leaks.items() if found} == {}


def test_red_proof_the_graph_sees_the_cache_through_an_intermediate_module() -> None:
    graph = module_graph()
    # main imports the cache (directly): anything that imported main would reach it.
    assert "vectapilot_api.cache.config" in reachable(graph, "vectapilot_api.main")
    graph["vectapilot_api.agent.loop"] = graph["vectapilot_api.agent.loop"] | {
        "vectapilot_api.main"
    }
    assert "vectapilot_api.cache.config" in reachable(graph, "vectapilot_api.agent.loop")


# ── Startup refusals and the built store ─────────────────────────────────────────────────────


def test_on_for_a_health_business_stops_create_app(tmp_path: Path) -> None:
    folder = cache_folder(
        tmp_path, {"paws-and-co": {"business_id": "paws-and-co", "response_cache": "on"}}
    )

    with pytest.raises(CacheConfigError, match="paws-and-co: a health business is never cached"):
        create_app(
            make_settings(cache_config_dir=folder, corpus_dir=CORPUS_DIR, cache_redis_url=CACHE_URL)
        )


def test_on_where_tools_json_names_a_health_type_stops_create_app(tmp_path: Path) -> None:
    # Both sample businesses are health types: through the tool folder's `served` types too.
    folder = cache_folder(
        tmp_path, {"sunrise-clinic": {"business_id": "sunrise-clinic", "response_cache": "on"}}
    )
    settings = make_settings(
        cache_config_dir=folder,
        corpus_dir=CORPUS_DIR,
        tools_config_dir=SANDBOX_DIR,
        cache_redis_url=CACHE_URL,
    )

    with pytest.raises(CacheConfigError, match="health business"):
        create_app(settings)


@pytest.mark.parametrize(
    ("cache_url", "match"),
    [(None, "is required"), ("redis://127.0.0.1:1/3", "names the limiter's Redis server")],
)
def test_on_without_its_own_redis_stops_create_app(
    tmp_path: Path, cache_url: str | None, match: str
) -> None:
    corpus = corpus_folder(tmp_path, {SHOP_A: "ecommerce"})
    folder = cache_folder(tmp_path, {SHOP_A: {"business_id": SHOP_A, "response_cache": "on"}})

    with pytest.raises(CacheConfigError, match=match):
        create_app(
            make_settings(cache_config_dir=folder, corpus_dir=corpus, cache_redis_url=cache_url)
        )


def test_an_allowed_business_gets_a_store_that_no_gateway_receives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = corpus_folder(tmp_path, {SHOP_A: "ecommerce", VET: "veterinary"})
    folder = cache_folder(
        tmp_path,
        {
            SHOP_A: {"business_id": SHOP_A, "response_cache": "on"},
            VET: {"business_id": VET, "response_cache": "off"},
        },
    )
    fake = FakeRedis()
    limiter_redis = use_limiter_redis(monkeypatch, FakeRedis())
    monkeypatch.setattr("vectapilot_api.cache.config.connect_cache", lambda url, t: as_redis(fake))
    settings = make_settings(
        cache_config_dir=folder, corpus_dir=corpus, cache_redis_url=CACHE_URL, guard_answer="on"
    )

    with TestClient(create_app(settings, limiter=FakeLimiter())) as client:
        store = client.app.state.response_cache  # type: ignore[attr-defined]
        assert isinstance(store, RedisResponseCache)
        assert store.allow.allows(SHOP_A) and not store.allow.allows(VET)
        gateways = client.app.state.gateways  # type: ignore[attr-defined]
        assert all(gateway_cache(g) is None for g in gateways.values() if g is not None)
        assert fake.calls == [
            ("config_get", "maxmemory"),
            ("config_get", "maxmemory-policy"),
            ("info", "server"),
        ]
        assert limiter_redis.calls == [("info", "server")]  # the limiter's own client
    assert fake.closed  # closed at shutdown


def use_limiter_redis(monkeypatch: pytest.MonkeyPatch, fake: FakeRedis) -> FakeRedis:
    """`create_app`'s limiter client (`app.state.redis`) is `fake`: unit tests' limiter URL is
    dead, and the `run_id` check asks it (the limits themselves stay on `FakeLimiter`)."""
    monkeypatch.setattr(
        # M10 PR 6: the pool settings arrive as keyword arguments (test_pools.py checks them).
        "vectapilot_api.main.Redis",
        SimpleNamespace(from_url=lambda url, **pool: as_redis(fake)),
    )
    return fake


def test_the_limiters_server_under_another_name_stops_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # zara, PR 7 review 1 (b): the URLs differ (passes `require_cache_url`), the run_id does not.
    corpus = corpus_folder(tmp_path, {SHOP_A: "ecommerce"})
    folder = cache_folder(tmp_path, {SHOP_A: {"business_id": SHOP_A, "response_cache": "on"}})
    shared = FakeRedis()
    use_limiter_redis(monkeypatch, shared)
    monkeypatch.setattr(
        "vectapilot_api.cache.config.connect_cache", lambda url, t: as_redis(shared)
    )
    app = create_app(
        make_settings(cache_config_dir=folder, corpus_dir=corpus, cache_redis_url=CACHE_URL),
        limiter=FakeLimiter(),
    )

    with pytest.raises(CacheConfigError, match="the same run_id"), TestClient(app):
        pass


def test_without_the_limiters_run_id_there_is_no_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The unit tests' own dead limiter URL: the identity check cannot run, so no store.
    corpus = corpus_folder(tmp_path, {SHOP_A: "ecommerce"})
    folder = cache_folder(tmp_path, {SHOP_A: {"business_id": SHOP_A, "response_cache": "on"}})
    fake = FakeRedis()
    monkeypatch.setattr("vectapilot_api.cache.config.connect_cache", lambda url, t: as_redis(fake))
    settings = make_settings(cache_config_dir=folder, corpus_dir=corpus, cache_redis_url=CACHE_URL)

    with TestClient(create_app(settings, limiter=FakeLimiter())) as client:
        assert client.app.state.response_cache is None  # type: ignore[attr-defined]
    assert fake.closed


def test_an_unbounded_cache_server_stops_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = corpus_folder(tmp_path, {SHOP_A: "retail"})
    folder = cache_folder(tmp_path, {SHOP_A: {"business_id": SHOP_A, "response_cache": "on"}})
    fake = FakeRedis(config={"maxmemory": "0", "maxmemory-policy": "allkeys-lru"})
    monkeypatch.setattr("vectapilot_api.cache.config.connect_cache", lambda url, t: as_redis(fake))
    app = create_app(
        make_settings(cache_config_dir=folder, corpus_dir=corpus, cache_redis_url=CACHE_URL)
    )

    with pytest.raises(CacheConfigError, match="maxmemory 0"), TestClient(app):
        pass
