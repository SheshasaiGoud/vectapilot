"""The cache's per-business files, the allow-set they resolve to, and the startup refusals
(M9 PR 7; O14, D10 (a), D11 (a)). Unit: files in `tmp_path`, a fake Redis, no network."""

import asyncio
import logging
from pathlib import Path
from typing import Any, Final

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

from tests.cache.helpers import (
    SHOP_A,
    SHOP_B,
    VET,
    FakeRedis,
    as_redis,
    cache_folder,
    corpus_folder,
)
from tests.conftest import make_settings
from vectapilot_api.cache.config import (
    CACHE_SERVER_IS_LIMITER,
    CACHE_URL_IS_LIMITER,
    CACHE_URL_MISSING,
    CacheBusinessFile,
    gateway_cache,
    load_cache_dir,
    open_store,
    redis_server,
    require_cache_url,
    require_uncached,
)
from vectapilot_api.cache.store import CACHE_STORE, AllowSet, CacheConfigError
from vectapilot_api.gateway.catalog import load_catalog
from vectapilot_api.gateway.gateway import LLMGateway
from vectapilot_api.gateway.providers.fake import FakeProvider
from vectapilot_api.gateway.types import RetryPolicy
from vectapilot_api.intents.policy import BusinessType

pytestmark = pytest.mark.anyio

ON: Final = "on"
CACHE_URL: Final = "redis://redis-cache:6379/0"
URL_CANARY: Final = "url-canary-7f3a"


def on(business_id: str) -> dict[str, Any]:
    return {"business_id": business_id, "response_cache": "on"}


def off(business_id: str) -> dict[str, Any]:
    return {"business_id": business_id, "response_cache": "off"}


# ── Files ────────────────────────────────────────────────────────────────────────────────────


def test_no_folder_means_an_empty_allow_set() -> None:
    assert not load_cache_dir(None, None, {})


def test_off_is_the_default_and_needs_no_type(tmp_path: Path) -> None:
    folder = cache_folder(tmp_path, {SHOP_A: {"business_id": SHOP_A}, VET: off(VET)})

    assert not load_cache_dir(folder, None, {})  # no corpus: off needs none
    assert CacheBusinessFile(business_id=SHOP_A).response_cache == "off"


def test_on_resolves_through_the_corpus_and_the_other_configuration(tmp_path: Path) -> None:
    corpus = corpus_folder(tmp_path, {SHOP_A: "ecommerce", SHOP_B: "retail"})
    folder = cache_folder(tmp_path, {SHOP_A: on(SHOP_A), SHOP_B: off(SHOP_B)})

    allow = load_cache_dir(folder, corpus, {SHOP_A: (BusinessType.ECOMMERCE,)})

    assert dict(allow.types) == {SHOP_A: frozenset({BusinessType.ECOMMERCE})}
    assert not allow.allows(SHOP_B)


@pytest.mark.parametrize("health", ["human_healthcare", "veterinary"])
def test_on_is_refused_for_a_health_corpus_type(tmp_path: Path, health: str) -> None:
    corpus = corpus_folder(tmp_path, {VET: health})
    folder = cache_folder(tmp_path, {VET: on(VET)})

    with pytest.raises(CacheConfigError, match=f"{VET}: a health business is never cached"):
        load_cache_dir(folder, corpus, {})


def test_on_is_refused_when_other_configuration_names_a_health_type(tmp_path: Path) -> None:
    # A typo in one source must never let a clinic in: either source being health is enough.
    corpus = corpus_folder(tmp_path, {SHOP_A: "retail"})
    folder = cache_folder(tmp_path, {SHOP_A: on(SHOP_A)})

    with pytest.raises(CacheConfigError, match="health business"):
        load_cache_dir(folder, corpus, {SHOP_A: (BusinessType.HUMAN_HEALTHCARE,)})


@pytest.mark.parametrize(
    ("types", "match"),
    [
        ({}, "no corpus manifest"),  # unresolved: no manifest
        ({SHOP_A: "pharmacy"}, "not a known type"),  # unknown type
    ],
)
def test_on_is_refused_for_an_unresolved_or_unknown_type(
    tmp_path: Path, types: dict[str, str], match: str
) -> None:
    corpus = corpus_folder(tmp_path, types)
    corpus.mkdir(exist_ok=True)
    folder = cache_folder(tmp_path, {SHOP_A: on(SHOP_A)})

    with pytest.raises(CacheConfigError, match=match):
        load_cache_dir(folder, corpus, {})


def test_on_without_a_corpus_folder_is_refused(tmp_path: Path) -> None:
    folder = cache_folder(tmp_path, {SHOP_A: on(SHOP_A)})

    with pytest.raises(CacheConfigError, match="needs corpus_dir"):
        load_cache_dir(folder, None, {})


@pytest.mark.parametrize(
    ("arrange", "match"),
    [
        (lambda f: (f / "businesses" / "x.json").write_text("{}"), "not named after a business"),
        (lambda f: (f / "businesses" / "shop-c.json").write_text("{"), "not a valid cache file"),
        (
            lambda f: (f / "businesses" / "shop-c.json").write_text(
                '{"business_id": "shop-c", "response_cache": "yes"}'
            ),
            "not a valid cache file",
        ),
        (
            lambda f: (f / "businesses" / "shop-c.json").write_text(
                '{"business_id": "shop-c", "ttl": 5}'
            ),
            "not a valid cache file",
        ),
        (
            lambda f: (f / "businesses" / "shop-c.json").write_text('{"business_id": "shop-d"}'),
            "names a different business_id",
        ),
        (lambda f: (f / "businesses" / "shop-c.txt").write_text(""), "unexpected entry"),
        (lambda f: (f / "businesses" / "shop-c.json").mkdir(), "unexpected entry"),
        (lambda f: (f / "stray.json").write_text("{}"), "unexpected entry"),
        (
            lambda f: (f / "businesses" / "shop-c.json").write_bytes(b"\xff"),
            "is not UTF-8",
        ),
        (
            lambda f: (f / "businesses" / "shop-c.json").write_text(" " * 20_000),
            "larger than",
        ),
    ],
)
def test_a_bad_folder_stops_startup(tmp_path: Path, arrange: Any, match: str) -> None:
    folder = cache_folder(tmp_path, {})
    arrange(folder)

    with pytest.raises(CacheConfigError, match=match):
        load_cache_dir(folder, None, {})


def test_a_readme_and_dot_files_are_skipped(tmp_path: Path) -> None:
    folder = cache_folder(tmp_path, {SHOP_A: off(SHOP_A)})
    (folder / "README.md").write_text("notes")
    (folder / ".DS_Store").write_text("")
    (folder / "businesses" / ".hidden").write_text("")

    assert not load_cache_dir(folder, None, {})


def test_a_missing_folder_or_businesses_folder_stops_startup(tmp_path: Path) -> None:
    with pytest.raises(CacheConfigError, match=r"folder .* is missing"):
        load_cache_dir(tmp_path / "nowhere", None, {})
    (tmp_path / "empty").mkdir()
    with pytest.raises(CacheConfigError, match="has no businesses folder"):
        load_cache_dir(tmp_path / "empty", None, {})


def test_an_unreadable_file_stops_startup(tmp_path: Path) -> None:
    folder = cache_folder(tmp_path, {})
    unreadable = folder / "businesses" / "shop-c.json"
    unreadable.write_text('{"business_id": "shop-c"}')
    unreadable.chmod(0o000)
    try:
        with pytest.raises(CacheConfigError, match="cannot be read"):
            load_cache_dir(folder, None, {})
    finally:
        unreadable.chmod(0o600)


# ── Never the limiter's Redis ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "server"),
    [
        ("redis://redis-cache:6379/0", ("tcp", "redis-cache", "6379")),
        ("redis://Redis-Cache/3", ("tcp", "redis-cache", "6379")),
        ("rediss://:pw@cache.internal:6380/0?db=4", ("tcp", "cache.internal", "6380")),
        ("redis://localhost:6379", ("tcp", "loopback", "6379")),
        ("redis://127.0.0.1:6379/2", ("tcp", "loopback", "6379")),
        ("redis://[::1]:6379/0", ("tcp", "loopback", "6379")),
        ("redis://", ("tcp", "loopback", "6379")),
        ("unix:///run/redis.sock?db=2", ("unix", "/run/redis.sock")),
        # zara, PR 7 review 1 (a): one spelling per host.
        ("redis://redis.:6379/1", ("tcp", "redis", "6379")),
        ("redis://localhost.:6379", ("tcp", "loopback", "6379")),
        ("redis://LOCALHOST:6379", ("tcp", "loopback", "6379")),
        ("redis://127.0.0.2:6379", ("tcp", "loopback", "6379")),
        ("redis://127.1:6379", ("tcp", "loopback", "6379")),
        ("redis://2130706433:6379", ("tcp", "loopback", "6379")),
        ("redis://0.0.0.0:6379", ("tcp", "loopback", "6379")),
        ("redis://[::]:6379", ("tcp", "loopback", "6379")),
        ("redis://[::ffff:127.0.0.1]:6379", ("tcp", "loopback", "6379")),
        ("redis://[0:0:0:0:0:0:0:1]:6379", ("tcp", "loopback", "6379")),
        ("redis://[::ffff:10.0.0.5]:6379", ("tcp", "10.0.0.5", "6379")),
        ("redis://10.0.0.5:6379", ("tcp", "10.0.0.5", "6379")),
        ("redis://[2001:DB8::0001]:6379", ("tcp", "2001:db8::1", "6379")),
        ("redis://10.0.0.5.:6379", ("tcp", "10.0.0.5", "6379")),
        # `urlsplit(...).hostname` keeps the case after a `%`, and redis-py connects to
        # `unquote(hostname)`: `Localhost` and `REDIS` must still fold (PR 7 review probe).
        ("redis://%4Cocalhost:6379", ("tcp", "loopback", "6379")),
        ("redis://%52EDIS:6379/1", ("tcp", "redis", "6379")),
    ],
)
def test_redis_server_reads_the_server_never_the_database(
    url: str, server: tuple[str, ...]
) -> None:
    assert redis_server(url) == server


def test_redis_server_refuses_another_scheme() -> None:
    with pytest.raises(ValueError, match="not a Redis URL"):
        redis_server("http://redis:6379")


@pytest.mark.parametrize(
    "cache_url",
    [
        "redis://:other@127.0.0.1:1/5",  # the limiter's server, another database
        "redis://localhost:1/0",  # another spelling of loopback
        "redis://127.0.0.1:1/0?db=9",
        "redis://localhost.:1/0",  # zara, PR 7 review 1 (a): the aliases she checked
        "redis://127.0.0.2:1",
        "redis://0.0.0.0:1",
        "redis://[::ffff:127.0.0.1]:1",
        "rediss://[::1]:1/2",
    ],
)
def test_the_limiters_server_as_the_cache_url_is_refused(cache_url: str) -> None:
    # conftest's limiter URL is redis://:...@127.0.0.1:1/0
    settings = make_settings(cache_redis_url=cache_url)

    with pytest.raises(CacheConfigError) as refused:
        require_cache_url(settings, AllowSet.of({SHOP_A: {BusinessType.RETAIL}}))
    assert str(refused.value) == CACHE_URL_IS_LIMITER
    assert "other" not in str(refused.value)


def test_a_missing_cache_url_is_refused_only_when_a_business_is_allowed() -> None:
    allow = AllowSet.of({SHOP_A: {BusinessType.RETAIL}})
    require_cache_url(make_settings(), AllowSet())  # nothing allowed: nothing to check
    require_cache_url(make_settings(cache_redis_url="redis://127.0.0.1:1/0"), AllowSet())

    with pytest.raises(CacheConfigError, match="is required"):
        require_cache_url(make_settings(), allow)
    assert str(CACHE_URL_MISSING).startswith("cache_redis_url")
    require_cache_url(make_settings(cache_redis_url=CACHE_URL), allow)  # its own server


def test_an_unreadable_url_is_refused_without_printing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(cache_redis_url=CACHE_URL)

    def broken(url: str) -> tuple[str, ...]:
        raise ValueError(f"bad {URL_CANARY}")

    monkeypatch.setattr("vectapilot_api.cache.config.redis_server", broken)
    with pytest.raises(CacheConfigError) as refused:
        require_cache_url(settings, AllowSet.of({SHOP_A: {BusinessType.RETAIL}}))
    assert URL_CANARY not in str(refused.value)
    assert refused.value.__cause__ is None


# ── No gateway holds a cache ─────────────────────────────────────────────────────────────────


def gateway(cache: object | None = None) -> LLMGateway:
    return LLMGateway(
        FakeProvider(),
        load_catalog(),
        attempt_timeout_s=1.0,
        deadline_s=2.0,
        retry_policy=RetryPolicy(max_retries=0, base_delay_s=0.5, max_delay_s=1.0),
        max_repairs=0,
        cache=cache,  # type: ignore[arg-type]
    )


def five(**cached: object) -> dict[str, LLMGateway | None]:
    """The five gateways `create_app` names, each uncached unless given a cache here."""
    names = ("gateway", "agent_gateway", "extraction_gateway", "answer_route_gateway")
    built: dict[str, LLMGateway | None] = {name: gateway(cached.get(name)) for name in names}
    built["agent_answer_gateway"] = None  # not built while guard_routes is off
    return built


def test_require_uncached_passes_while_no_gateway_holds_one() -> None:
    require_uncached(five())
    require_uncached(five(), cacheable=frozenset())


@pytest.mark.parametrize(
    "name",
    ["gateway", "agent_gateway", "extraction_gateway", "answer_route_gateway"],
)
def test_require_uncached_refuses_any_gateway_with_a_cache_in_m9(name: str) -> None:
    # leo and noah, PR 7 review: all five, the two cacheable ones included, while `cacheable` is
    # empty (D10 (a)).
    with pytest.raises(RuntimeError, match=f"the {name} gateway holds a response cache"):
        require_uncached(five(**{name: object()}))


def test_require_uncached_lets_a_named_cacheable_gateway_hold_one() -> None:
    # A later PR (8b) names it on purpose; the never-cached ones stay refused even then.
    cacheable = frozenset({"answer_route_gateway"})
    require_uncached(five(answer_route_gateway=object()), cacheable=cacheable)

    with pytest.raises(RuntimeError, match="the agent_gateway gateway holds"):
        require_uncached(five(agent_gateway=object()), cacheable=cacheable)


@pytest.mark.parametrize("name", ["gateway", "agent_gateway", "extraction_gateway", "other"])
def test_require_uncached_refuses_to_call_a_never_cached_gateway_cacheable(name: str) -> None:
    with pytest.raises(RuntimeError, match=f"the {name} gateway may never be given"):
        require_uncached(five(), cacheable=frozenset({name}))


def test_require_uncached_refuses_a_gateway_it_does_not_know() -> None:
    with pytest.raises(RuntimeError, match="not one create_app builds"):
        require_uncached({"new_gateway": gateway()})


def test_gateway_cache_fails_loudly_if_the_attribute_moves() -> None:
    built = gateway()
    assert gateway_cache(built) is None
    del built._cache

    with pytest.raises(RuntimeError, match="no longer keeps its cache"):
        gateway_cache(built)


# ── The store at startup ─────────────────────────────────────────────────────────────────────


ALLOWED: Final = AllowSet.of({SHOP_A: {BusinessType.RETAIL}})


def limiter() -> Redis:
    """The limiter's client: another server (its own random run_id)."""
    return as_redis(FakeRedis())


async def test_open_store_builds_nothing_while_nothing_is_allowed() -> None:
    def connect(url: str, timeout_s: float) -> Any:
        raise AssertionError("never connects")

    assert await open_store(make_settings(), AllowSet(), limiter=limiter(), connect=connect) is None


async def test_open_store_checks_the_server_and_builds_the_store() -> None:
    fake = FakeRedis()
    seen: list[tuple[str, float]] = []

    def connect(url: str, timeout_s: float) -> Any:
        seen.append((url, timeout_s))
        return as_redis(fake)

    settings = make_settings(cache_redis_url=CACHE_URL)
    other = FakeRedis()
    store = await open_store(settings, ALLOWED, limiter=as_redis(other), connect=connect)

    assert store is not None and store.allow is ALLOWED
    assert seen == [(CACHE_URL, 0.1)]
    assert fake.calls == [
        ("config_get", "maxmemory"),
        ("config_get", "maxmemory-policy"),
        ("info", "server"),
    ]
    assert other.calls == [("info", "server")] and not other.closed  # never closes the limiter
    await store.aclose()


async def test_open_store_refuses_the_limiters_server_under_any_name() -> None:
    # zara, PR 7 review 1 (b): a DNS alias, the container's address or a proxy pass the URL
    # check; the same run_id does not.
    fake = FakeRedis(run_id="a" * 40)
    settings = make_settings(cache_redis_url=CACHE_URL)

    with pytest.raises(CacheConfigError) as refused:
        await open_store(
            settings,
            ALLOWED,
            limiter=as_redis(FakeRedis(run_id="a" * 40)),
            connect=lambda url, timeout: as_redis(fake),
        )
    assert str(refused.value) == CACHE_SERVER_IS_LIMITER
    assert fake.closed


@pytest.mark.parametrize(
    ("cache_run_id", "limiter_run_id"), [(None, "b" * 40), ("a" * 40, None), ("", "a" * 40)]
)
async def test_open_store_builds_no_store_when_a_server_has_no_run_id(
    caplog: pytest.LogCaptureFixture, cache_run_id: str | None, limiter_run_id: str | None
) -> None:
    caplog.set_level(logging.WARNING, logger="vectapilot_api.cache")
    fake = FakeRedis(run_id=cache_run_id)
    if cache_run_id == "":
        fake.run_id = ""  # an empty run_id is no run_id
    settings = make_settings(cache_redis_url=CACHE_URL)

    store = await open_store(
        settings,
        ALLOWED,
        limiter=as_redis(FakeRedis(run_id=limiter_run_id)),
        connect=lambda url, timeout: as_redis(fake),
    )

    assert store is None and fake.closed
    [warning] = [r for r in caplog.records if r.getMessage() == CACHE_STORE]
    assert warning.error == "ServerUnidentified"  # type: ignore[attr-defined]


async def test_open_store_builds_no_store_when_the_limiter_cannot_be_asked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="vectapilot_api.cache")
    fake = FakeRedis()
    dead = FakeRedis(fail=RedisConnectionError("Error 111 connecting to redis:6379"))

    store = await open_store(
        make_settings(cache_redis_url=CACHE_URL),
        ALLOWED,
        limiter=as_redis(dead),
        connect=lambda url, timeout: as_redis(fake),
    )

    assert store is None and fake.closed and not dead.closed
    [warning] = [r for r in caplog.records if r.getMessage() == CACHE_STORE]
    assert (warning.op, warning.error) == ("verify", "ConnectionError")  # type: ignore[attr-defined]
    assert "redis:6379" not in str(vars(warning))


async def test_open_store_bounds_the_identity_check() -> None:
    fake = FakeRedis()
    hung = FakeRedis(hang=True)

    store = await asyncio.wait_for(
        open_store(
            make_settings(cache_redis_url=CACHE_URL),
            ALLOWED,
            limiter=as_redis(hung),
            connect=lambda url, timeout: as_redis(fake),
        ),
        timeout=5,
    )

    assert store is None and fake.closed


async def test_an_all_digit_run_id_is_read_as_its_text() -> None:
    # redis-py's INFO parser turns an all-digit value into an int.
    digits = int("7" * 40)
    cache = FakeRedis()
    limiter_fake = FakeRedis()

    async def as_int(section: str) -> dict[str, object]:
        return {"run_id": digits}

    cache.info = as_int  # type: ignore[method-assign]
    limiter_fake.info = as_int  # type: ignore[method-assign]
    with pytest.raises(CacheConfigError, match="the same run_id"):
        await open_store(
            make_settings(cache_redis_url=CACHE_URL),
            ALLOWED,
            limiter=as_redis(limiter_fake),
            connect=lambda url, timeout: as_redis(cache),
        )


@pytest.mark.parametrize(
    "config",
    [
        {"maxmemory": "0", "maxmemory-policy": "allkeys-lru"},
        {"maxmemory": "1", "maxmemory-policy": "noeviction"},
    ],
)
async def test_open_store_refuses_an_unbounded_or_non_evicting_server(
    config: dict[str, str],
) -> None:
    fake = FakeRedis(config=config)
    settings = make_settings(cache_redis_url=CACHE_URL)

    with pytest.raises(CacheConfigError, match="maxmemory"):
        await open_store(
            settings, ALLOWED, limiter=limiter(), connect=lambda url, timeout: as_redis(fake)
        )
    assert fake.closed


async def test_open_store_fails_open_without_a_store_when_the_server_cannot_be_asked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="vectapilot_api.cache")
    fake = FakeRedis(fail=ResponseError("unknown command 'CONFIG' on redis-cache:6379"))
    settings = make_settings(cache_redis_url=CACHE_URL)

    store = await open_store(
        settings, ALLOWED, limiter=limiter(), connect=lambda url, timeout: as_redis(fake)
    )
    assert store is None
    assert fake.closed
    [warning] = [r for r in caplog.records if r.getMessage() == CACHE_STORE]
    assert (warning.op, warning.business_id, warning.error) == ("verify", None, "ResponseError")  # type: ignore[attr-defined]
    assert "redis-cache:6379" not in str(vars(warning))


async def test_open_store_refuses_a_missing_url_even_if_create_app_was_skipped() -> None:
    with pytest.raises(CacheConfigError, match="is required"):
        await open_store(make_settings(), ALLOWED, limiter=limiter())
