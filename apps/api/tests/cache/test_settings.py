"""The cache's settings (M9 PR 7; P3, D10 (a), leo 12): off by default, the plan's bounds, and no
startup rule inside `Settings` (the MCP server and every CLI build it too)."""

from typing import Any, Final

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings
from vectapilot_api.config import Settings

DEFAULTS: Final[dict[str, Any]] = {
    "cache_config_dir": None,  # D10 (a): no business can switch it on
    "cache_redis_url": None,
    "cache_ttl_seconds": 24 * 60 * 60,  # P3
    "cache_timeout_seconds": 0.1,  # P3: 100 ms per get and set
    "cache_namespace_version": 1,
}


def test_the_defaults_are_the_plans(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in DEFAULTS:
        monkeypatch.delenv(f"VECTAPILOT_{name.upper()}", raising=False)
    settings = Settings(
        _env_file=None, database_url="postgresql://u:p@h/d", redis_url="redis://h:6379/0"
    )

    assert {name: getattr(settings, name) for name in DEFAULTS} == DEFAULTS


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("cache_ttl_seconds", 59),
        ("cache_ttl_seconds", 7 * 86_400 + 1),
        ("cache_timeout_seconds", 0),
        ("cache_timeout_seconds", 2.5),
        ("cache_timeout_seconds", float("inf")),
        ("cache_namespace_version", 0),
        ("cache_redis_url", "http://redis-cache:6379"),
    ],
)
def test_out_of_bounds_values_are_refused(name: str, value: Any) -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(**{name: value})
    assert name in str(refused.value)


def test_the_cache_url_is_secret_and_never_checked_against_the_limiter_here() -> None:
    # The limiter's own URL as the cache URL: Settings accepts it (leo 12); create_app refuses it
    # only when a business is allowed (tests/cache/test_wiring.py).
    settings = make_settings(cache_redis_url="redis://:pw-canary@127.0.0.1:1/0")

    assert "pw-canary" not in repr(settings)
    assert "pw-canary" not in settings.model_dump_json()
