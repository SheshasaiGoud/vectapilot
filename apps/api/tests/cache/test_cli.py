"""`python -m vectapilot_api.cache purge` (M9 PR 7, O14): refusals, counts, never a key.

Unit: the CLI's settings and its Redis client are injected (`main`'s seams); the fake Redis holds
the entries. The same purge against real Redis: `test_store_redis.py`.
"""

import io
import re
from typing import Any, Final

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.cache.helpers import DIGEST, SHOP_A, SHOP_B, FakeRedis, as_redis, gateway_key
from vectapilot_api.cache.cli import LIMITER_CHECK_SKIPPED, CacheCliSettings, main
from vectapilot_api.cache.store import store_key

CACHE_URL: Final = "redis://redis-cache:6379/0"
LIMITER_URL: Final = "redis://redis:6379/0"


def settings(**fields: Any) -> CacheCliSettings:
    """The CLI's settings from `fields` alone. `_env_file=None` keeps `.env` out, and both URLs
    default to unset here, because an init value beats an environment variable: CI's `api` job
    exports `VECTAPILOT_REDIS_URL` for every step, which a test of "no limiter URL" must not see
    (#100's first CI run)."""
    fields.setdefault("cache_redis_url", None)
    fields.setdefault("redis_url", None)
    return CacheCliSettings(_env_file=None, **fields)


def test_the_settings_helper_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # The positive control for the helper: both URLs exported, as in CI, and still unset.
    monkeypatch.setenv("VECTAPILOT_REDIS_URL", LIMITER_URL)
    monkeypatch.setenv("VECTAPILOT_CACHE_REDIS_URL", CACHE_URL)

    assert (settings().redis_url, settings().cache_redis_url) == (None, None)


def planted() -> FakeRedis:
    fake = FakeRedis()
    for business, digest in ((SHOP_A, DIGEST), (SHOP_A, "cd" * 32), (SHOP_B, DIGEST)):
        target = store_key(gateway_key(business, digest), 1)
        assert target is not None
        fake.data[target[1].encode()] = b"x"
    return fake


def run(
    argv: list[str], cli: CacheCliSettings, fake: FakeRedis | None = None
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    seen = fake or FakeRedis()
    code = main(
        argv,
        settings=lambda: cli,
        connect=lambda url, timeout: as_redis(seen),
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def test_a_dry_run_counts_and_removes_nothing() -> None:
    fake = planted()
    code, out, err = run(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings(cache_redis_url=CACHE_URL, redis_url=LIMITER_URL),
        fake,
    )

    assert (code, out, err) == (0, f"cache purge {SHOP_A}: would remove 2 entries\n", "")
    assert len(fake.stored_keys()) == 3
    assert fake.closed


def test_without_the_limiters_url_the_skipped_check_is_said_on_stderr() -> None:
    # zara, PR 7 review 5: the purge goes on (it only removes the cache's own grammar).
    fake = planted()
    code, out, err = run(["purge", "--business", SHOP_A], settings(cache_redis_url=CACHE_URL), fake)

    assert (code, out) == (0, f"cache purge {SHOP_A}: removed 2 entries\n")
    assert err == LIMITER_CHECK_SKIPPED + "\n"
    assert "redis-cache" not in err


def test_a_purge_removes_one_business_and_prints_no_key() -> None:
    fake = planted()
    code, out, _ = run(
        ["purge", "--business", SHOP_A],
        settings(cache_redis_url=CACHE_URL, redis_url=LIMITER_URL),
        fake,
    )

    assert (code, out) == (0, f"cache purge {SHOP_A}: removed 2 entries\n")
    assert [key.split(":")[1] for key in fake.stored_keys()] == [SHOP_B]
    assert re.search(r"[0-9a-f]{64}", out) is None


@pytest.mark.parametrize(
    ("argv", "cli", "message"),
    [
        (["purge", "--business", SHOP_A], {}, "set VECTAPILOT_CACHE_REDIS_URL"),
        (["purge", "--business", "*"], {"cache_redis_url": CACHE_URL}, "not a valid business id"),
        (
            ["purge", "--business", SHOP_A],
            {"cache_redis_url": "redis://redis:6379/4", "redis_url": LIMITER_URL},
            "names the limiter's Redis server",
        ),
    ],
)
def test_refusals_happen_before_any_connection(
    argv: list[str], cli: dict[str, Any], message: str
) -> None:
    fake = FakeRedis()
    code, out, err = run(argv, settings(**cli), fake)

    assert code == 1 and out == ""
    assert err == f"cache purge refused: {message}\n" or message in err
    assert fake.calls == []


def test_invalid_settings_are_refused_without_their_value() -> None:
    def broken() -> CacheCliSettings:
        raise ValidationError.from_exception_data("CacheCliSettings", [])

    err = io.StringIO()
    code = main(["purge", "--business", SHOP_A], settings=broken, err=err)

    assert code == 1
    assert "is not a valid URL" in err.getvalue()


def test_a_redis_error_prints_its_class_name_only() -> None:
    fake = planted()
    fake.fail = RedisConnectionError("Error 111 connecting to redis-cache:6379")
    code, out, err = run(
        ["purge", "--business", SHOP_A],
        settings(cache_redis_url=CACHE_URL, redis_url=LIMITER_URL),
        fake,
    )

    assert (code, out, err) == (1, "", "cache purge failed: ConnectionError\n")
    assert fake.closed


def test_invalid_arguments_exit_2() -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["purge"], settings=lambda: settings(), err=io.StringIO())
    assert stopped.value.code == 2


# M10 PR 6 (zara's N5): outside local, test and ci the cache URL is D15 (a')'s transport.
TLS_CACHE_URL: Final = "rediss://:not-a-real-secret@cache.internal:25061/0"
TLS_LIMITER_URL: Final = "rediss://:not-a-real-secret@limiter.internal:25061/0"


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    ("cache_url", "refusal"),
    [
        (CACHE_URL, "cache_redis_url must be a rediss:// URL on this environment"),
        ("rediss://cache.internal:25061/0", "cache_redis_url must carry the server's password"),
        (TLS_CACHE_URL + "?ssl_cert_reqs=none", "cache_redis_url's query may name db alone"),
    ],
)
def test_a_deployed_purge_refuses_a_cache_url_without_tls_before_connecting(
    environment: str, cache_url: str, refusal: str
) -> None:
    def no_connection(url: str, timeout: float) -> object:
        raise AssertionError("connected")

    err = io.StringIO()
    cli = settings(environment=environment, cache_redis_url=cache_url, redis_url=TLS_LIMITER_URL)
    code = main(
        ["purge", "--business", SHOP_A],
        settings=lambda: cli,
        connect=no_connection,  # type: ignore[arg-type]
        err=err,
    )

    assert code == 1
    assert err.getvalue().startswith(f"cache purge refused: {refusal}")
    assert "not-a-real-secret" not in err.getvalue()
    assert "cache.internal" not in err.getvalue()


def test_a_deployed_purge_with_tls_runs() -> None:
    fake = planted()
    code, out, err = run(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings(environment="staging", cache_redis_url=TLS_CACHE_URL, redis_url=TLS_LIMITER_URL),
        fake,
    )

    assert (code, out, err) == (0, f"cache purge {SHOP_A}: would remove 2 entries\n", "")


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_keep_a_plain_cache_url(environment: str) -> None:
    code, _, err = run(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings(environment=environment, cache_redis_url=CACHE_URL, redis_url=LIMITER_URL),
        planted(),
    )

    assert (code, err) == (0, "")
