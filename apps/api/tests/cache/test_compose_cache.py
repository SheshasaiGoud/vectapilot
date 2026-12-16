"""`redis-cache` in `infra/compose.yaml`, pinned (M9 PR 7; D11 (a), sofia 7 and 8).

Read as text with PR 7a's parser (`tests/test_compose_logging.py`): no YAML parser is a
dependency of the API. `docker compose -f infra/compose.yaml [--profile cache] config` checks the
rendered file. The service must keep: the `redis:8-alpine` image (pinned by digest since M10
PR 6), 64 MB with `allkeys-lru`, no RDB snapshots and no AOF, a read-only filesystem (a client's
`BGSAVE` fails
instead of writing cached text into the container's layer: sofia 1, zara 2 of PR 7's review), no
volume, no published port, the `cache` profile (so `make up` never starts it), the shared log
anchor; and `api` must not depend on it. Its service keys are exactly `KEYS` (sofia 3): a
`network_mode: host`, `tmpfs:`, `ports:` or `volumes:` is a new key, so it fails here.
"""

import re
from typing import Final

import pytest

from tests.test_compose_images import REDIS_IMAGE
from tests.test_compose_logging import USE, compose_text, service_blocks

FLAGS: Final = (
    "    command:\n"
    "      - redis-server\n"
    "      - --maxmemory\n"
    "      - 64mb\n"
    "      - --maxmemory-policy\n"
    "      - allkeys-lru\n"
    "      - --save\n"
    '      - ""\n'
    "      - --appendonly\n"
    '      - "no"\n'
)


KEYS: Final = ("image", "profiles", "read_only", "command", "logging", "healthcheck")
SERVICE_LINE: Final = re.compile(r"^ {4}(?! )(?P<line>.*)$", re.MULTILINE)
"""A line of the service's own mapping (four spaces, then not a fifth)."""
KEY: Final = re.compile(r"^(?P<key>[A-Za-z0-9_.-]+):(?: |$)")


def cache_block() -> str:
    return service_blocks(compose_text())["redis-cache"]


def service_keys(block: str) -> list[str]:
    """The service's own keys in order; any other line at its level (a quoted or flow key, a
    list item) is returned as itself, so it can never match `KEYS`."""
    found: list[str] = []
    for match in SERVICE_LINE.finditer(block):
        line = match["line"]
        if line.startswith("#"):
            continue
        key = KEY.match(line)
        found.append(key["key"] if key else line)
    return found


def test_redis_cache_has_exactly_the_decided_keys() -> None:
    assert service_keys(cache_block()) == list(KEYS)


@pytest.mark.parametrize(
    "extra",
    [
        "    network_mode: host\n",
        '    tmpfs: ["/data"]\n',
        '    ports: ["6380:6379"]\n',
        "    volumes:\n      - cache:/data\n",
        '    "tmpfs": /data\n',
        "    read_only: false\n",
    ],
)
def test_red_proof_the_key_pin_sees_another_key(extra: str) -> None:
    assert service_keys(cache_block() + extra) != list(KEYS)


def test_red_proof_the_key_pin_sees_a_missing_key() -> None:
    assert service_keys(cache_block().replace("    read_only: true\n", "")) != list(KEYS)


def test_redis_cache_runs_read_only() -> None:
    assert cache_block().count("    read_only: true\n") == 1


def test_redis_cache_runs_the_existing_image_with_the_decided_flags() -> None:
    block = cache_block()

    # M10 PR 6 (A15): the limiter's image, pinned by the same digest (test_compose_images.py).
    assert f"    image: {REDIS_IMAGE}\n" in block
    assert block.count(FLAGS) == 1
    assert block.count("maxmemory") == 2  # nothing overrides the limit or the policy
    assert block.count("--save") == 1 and block.count("--appendonly") == 1


def test_redis_cache_is_under_the_cache_profile_with_no_volume_and_no_port() -> None:
    block = cache_block()

    assert '    profiles: ["cache"]\n' in block
    assert "volumes:" not in block
    assert "ports:" not in block
    assert block.count(USE) == 1


def test_the_api_does_not_depend_on_redis_cache_and_names_its_own_url() -> None:
    compose = compose_text()
    api = service_blocks(compose)["api"]

    assert "redis-cache" not in api  # no depends_on: the cache fails open
    assert compose.count("VECTAPILOT_CACHE_REDIS_URL: redis://redis-cache:6379/0\n") == 1
    assert compose.count("VECTAPILOT_REDIS_URL: redis://redis:6379/0\n") == 1
    assert "VECTAPILOT_CACHE_CONFIG_DIR" not in compose  # no business can switch it on in M9
