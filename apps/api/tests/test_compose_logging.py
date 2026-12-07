"""M9 PR 7a (P5): every compose service rotates its logs through one `x-logging` anchor.

Read as text, like the other compose tests: no YAML parser is a direct dependency of the API.
`docker compose -f infra/compose.yaml config` checks the rendered file; these tests keep a new
service from starting without the anchor (PR 7 added `redis-cache` to `SERVICES`).
"""

import re
from pathlib import Path
from typing import Final

import pytest

REPO_DIR: Final = Path(__file__).resolve().parents[3]
COMPOSE: Final = REPO_DIR / "infra" / "compose.yaml"

ANCHOR: Final = (
    'x-logging: &logging\n  driver: local\n  options:\n    max-size: "10m"\n    max-file: "3"\n'
)
"""P5: the `local` driver, 10m per file, 3 files per container. The options are quoted as house
style: Docker takes log options as strings (a rule of `daemon.json`; Compose converts numbers)."""

USE: Final = "    logging: *logging\n"

SERVICES_SECTION: Final = re.compile(r"^services:\n(.*?)(?=^[^\s#]|\Z)", re.MULTILINE | re.DOTALL)
"""Everything under `services:` up to the next top-level key (`volumes:`, `networks:`, ...)."""

SERVICE_KEY: Final = re.compile(r"^  ([^\s#][^:\n]*):([^\n]*)\n", re.MULTILINE)
"""Any two-space key, whatever its name, and the rest of its line (empty in block style)."""

SERVICES: Final = ["api", "migrate", "postgres", "redis", "redis-cache"]


def compose_text() -> str:
    return COMPOSE.read_text(encoding="utf-8")


def services_section(compose: str) -> str:
    section = SERVICES_SECTION.search(compose)
    assert section is not None
    return section.group(1)


def service_headers(compose: str) -> dict[str, str]:
    """Each service's name and what follows its colon on the same line."""
    return dict(SERVICE_KEY.findall(services_section(compose)))


def service_blocks(compose: str) -> dict[str, str]:
    """Each service's lines under `services:`, keyed by name."""
    parts = SERVICE_KEY.split(services_section(compose))
    assert parts[0].strip(" \n") == ""  # nothing sits between `services:` and the first service
    return dict(zip(parts[1::3], parts[3::3], strict=True))


def assert_every_service_uses_the_anchor(compose: str) -> None:
    for name, rest in service_headers(compose).items():
        assert rest.strip() == "", f"{name}: block style only (a flow mapping hides `logging:`)"
    for name, block in service_blocks(compose).items():
        assert block.count(USE) == 1, name
        assert block.count("logging:") == 1, name  # nothing overrides it
        assert "driver:" not in block, name  # no service names a driver of its own


def test_one_anchor_sets_the_local_driver_with_rotation() -> None:
    compose = compose_text()

    assert compose.count(ANCHOR) == 1
    assert compose.count("&logging") == 1


def test_every_service_uses_the_anchor_once() -> None:
    compose = compose_text()

    assert sorted(service_blocks(compose)) == SERVICES
    assert_every_service_uses_the_anchor(compose)


@pytest.mark.parametrize(
    ("name", "service"),
    [
        ("redis-spare", "  redis-spare:\n    image: redis:8-alpine\n"),
        ("redis_cache", "  redis_cache:\n    image: redis:8-alpine\n"),
        ("Redis", "  Redis:\n    image: redis:8-alpine\n"),
        ("cache2.local", "  cache2.local:\n    image: redis:8-alpine\n"),
        ("cache", "  cache: {image: redis:8-alpine}\n"),
        ("cache", "  cache: {image: redis:8-alpine, logging: {driver: json-file}}\n"),
    ],
    ids=["hyphen", "underscore", "uppercase", "dot", "flow", "flow-with-driver"],
)
def test_the_parser_sees_a_service_without_the_anchor(name: str, service: str) -> None:
    # The checks above can fail: a service added without `logging: *logging`, whatever its name or
    # style, is a service of its own (not lines of the one before it) and is caught.
    compose = compose_text().replace("\nvolumes:\n", f"\n{service}\nvolumes:\n", 1)

    assert sorted(service_blocks(compose)) == sorted([*SERVICES, name])
    with pytest.raises(AssertionError):
        assert_every_service_uses_the_anchor(compose)


def test_a_driver_outside_the_services_is_not_a_service_override() -> None:
    # A later top-level `networks:` or `volumes:` entry may name a driver of its own.
    compose = compose_text() + "\nnetworks:\n  default:\n    driver: bridge\n"

    assert sorted(service_blocks(compose)) == SERVICES
    assert_every_service_uses_the_anchor(compose)
