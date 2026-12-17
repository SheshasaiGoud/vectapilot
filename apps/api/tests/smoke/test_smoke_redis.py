"""M10 PR 15, integration (`RUN_INTEGRATION=1`): the deploy smoke's client window against the real
Redis limiter (`create_app`'s own `RedisLimiter`, its Lua script) behind uvicorn's own proxy
middleware, on `test` with loopback origins. Postgres stays the in-memory stand-in
(`tests.smoke.stack.SessionsDatabase`): this proves the windows, not the session store.

Redis is the isolated logical database 15 of the server the settings name, never the app's own
(`tests/redis_isolation.py`): checked before it is flushed, flushed before and after.
"""

from pathlib import Path

import pytest

from tests.conftest import integration
from tests.redis_isolation import isolated_redis
from tests.smoke.stack import CLIENT_LIMIT, LOCAL_STAFF, LOCAL_WIDGET, argv, no_provider_keys, stack
from vectapilot_api.config import Settings
from vectapilot_api.redteam.limiter import isolated_redis_url
from vectapilot_api.smoke.cli import main

pytestmark = [integration, pytest.mark.anyio]


async def test_on_the_real_redis_limiter_the_429_comes_at_n_plus_1_and_trust_all_misses_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = isolated_redis_url(str(Settings().redis_url.get_secret_value()))
    args = argv("test", LOCAL_WIDGET, LOCAL_STAFF)
    async with isolated_redis():
        with stack(tmp_path / "a", environment="test", redis_url=url) as served:
            good = main(args, transport=served.transport, environ=no_provider_keys())
        good_lines = capsys.readouterr().out.splitlines()
    async with isolated_redis():
        with stack(tmp_path / "b", environment="test", redis_url=url, trust_all=True) as served:
            bad = main(args, transport=served.transport, environ=no_provider_keys())
        bad_lines = capsys.readouterr().out.splitlines()

    window = "check client window (paws-and-co): "
    assert good == 0, [line for line in good_lines if "FAILED" in line]
    assert f"{window}passed: {CLIENT_LIMIT} admitted, creation {CLIENT_LIMIT + 1} refused" in (
        " ".join(good_lines)
    )
    assert bad == 1
    assert any(
        line.startswith(f"{window}FAILED: creation {CLIENT_LIMIT + 1} of {CLIENT_LIMIT + 1} was")
        for line in bad_lines
    )
