"""M10 PR 6 (A15): every image `infra/compose.yaml` pulls is pinned by digest.

A tag can be re-pointed to another image at any time (`pgvector/pgvector:pg18` moved from Debian
12 to Debian 13 and pgvector 1.0.0 on 2026-12-08); a digest names one image forever. So every
service's `image:` is `name:tag@sha256:<64 hex>` (the tag documents the digest, the digest
decides), except `vectapilot-api:dev`, which compose builds here (`build:`) or never pulls
(`pull_policy: never`).

Read as text with PR 7a's parser (`tests/test_compose_logging.py`): no YAML parser is a
dependency of the API. So the file must stay in the shape a text check can read (zara's PR 6
review, N4): each service has exactly one `image:`, or a `build:` (no image to pull); no merge key
(`<<:`) or `extends:` could bring in an image from elsewhere; there is no top-level `include:`;
and no other YAML file sits under `infra/` (compose would read `compose.override.yaml` beside it
whenever `-f` is left out). The expected images are written out here, and Postgres's and Redis's
must equal CI's pins (Q6), so the local stack and CI's integration tests run the same images.
"""

import re
from pathlib import Path
from typing import Final

import pytest

from tests.test_compose_logging import compose_text, service_blocks, service_headers

REPO_DIR: Final = Path(__file__).resolve().parents[3]
CI: Final = REPO_DIR / ".github" / "workflows" / "ci.yml"
INFRA: Final = REPO_DIR / "infra"

POSTGRES_IMAGE: Final = (
    "pgvector/pgvector:pg18@sha256:2358fcba361ed2233a5ed81b5fe4ca779ccb304120ce531a3bf51c0ed7e2bc11"
)
"""CI's pin since M2 PR 2 (Postgres 18.6, Debian 12, pgvector 0.8.7), read again 2026-12-11."""
REDIS_IMAGE: Final = (
    "redis:8-alpine@sha256:7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2"
)
"""`redis:8-alpine`'s index digest read 2026-12-11 (Redis 8.12.2)."""
LOCAL_IMAGES: Final = frozenset({"vectapilot-api:dev"})
"""Built by compose from `apps/api`, never pulled: the one image with a tag alone."""

PINNED: Final = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}")
"""`name:tag@sha256:<64 lowercase hex>`, nothing else (no variable, no tag-less digest)."""
IMAGE_LINE: Final = re.compile(r"^ {4}image:(?P<value>[^\n]*)$", re.MULTILINE)
BUILDS_LOCALLY: Final = re.compile(r"^ {4}(?:build:|pull_policy: never$)", re.MULTILINE)
ANY_IMAGE_KEY: Final = re.compile(r"^\s*image\s*:", re.MULTILINE)
"""Every `image:` at any indent: a block may hold only the one `IMAGE_LINE` reads (N4)."""
BUILD_KEY: Final = re.compile(r"^ {4}build:", re.MULTILINE)
INDIRECTION: Final = re.compile(r"<<\s*:|^\s*extends\s*:", re.MULTILINE)
"""A YAML merge key or compose's `extends:`: either could bring in an `image:` from elsewhere."""
INCLUDE: Final = re.compile(r"^include\s*:", re.MULTILINE)
"""Compose's top-level `include:` loads another compose file's services."""

EXPECTED: Final = {
    "postgres": POSTGRES_IMAGE,
    "redis": REDIS_IMAGE,
    "redis-cache": REDIS_IMAGE,
    "migrate": "vectapilot-api:dev",
    "api": "vectapilot-api:dev",
}


def image_problems(compose: str) -> list[str]:
    """Every service whose image is not pinned (an empty list when all are), by name, and every
    shape the text check could not read (N4)."""
    problems: list[str] = []
    if INDIRECTION.search(compose):
        problems.append("no merge key (<<:) or extends: in the compose file")
    if INCLUDE.search(compose):
        problems.append("no top-level include: in the compose file")
    for name, rest in service_headers(compose).items():
        if rest.strip():  # a flow mapping could hide an `image:` from the line check below
            problems.append(f"{name}: block style only")
    for name, block in service_blocks(compose).items():
        count = len(ANY_IMAGE_KEY.findall(block))
        if count > 1 or len(IMAGE_LINE.findall(block)) != count:
            problems.append(f"{name}: exactly one image: line, at the service's own indent")
        elif count == 0 and not BUILD_KEY.search(block):
            problems.append(f"{name}: an image: or a build:")
        for line in IMAGE_LINE.finditer(block):
            image = line["value"].strip()
            if PINNED.fullmatch(image):
                continue
            if image in LOCAL_IMAGES and BUILDS_LOCALLY.search(block):
                continue
            problems.append(f"{name}: {image} is not pinned by digest")
    return problems


def images(compose: str) -> dict[str, str]:
    return {
        name: line["value"].strip()
        for name, block in service_blocks(compose).items()
        for line in IMAGE_LINE.finditer(block)
    }


def test_every_pulled_image_is_pinned_by_digest() -> None:
    assert image_problems(compose_text()) == []


def test_the_images_are_the_written_out_ones() -> None:
    assert images(compose_text()) == EXPECTED


@pytest.mark.parametrize(
    ("prefix", "image"), [("pgvector/", POSTGRES_IMAGE), ("redis:", REDIS_IMAGE)]
)
def test_ci_runs_the_compose_images(prefix: str, image: str) -> None:
    """One Postgres and one Redis image for `make up` and CI's integration shards (Q6): bump the
    compose file and ci.yml together."""
    ci_images = re.findall(
        rf"^ +image: ({re.escape(prefix)}\S*)$", CI.read_text("utf-8"), re.MULTILINE
    )

    assert ci_images != []
    assert set(ci_images) == {image}


def test_every_ci_service_image_is_pinned_by_digest() -> None:
    ci_images = re.findall(r"^ +image: (\S+)$", CI.read_text("utf-8"), re.MULTILINE)

    assert ci_images != []
    assert [image for image in ci_images if not PINNED.fullmatch(image)] == []


def test_compose_yaml_is_the_only_yaml_file_under_infra() -> None:
    # N4: `compose.override.yaml` (or any other compose file) beside it would be merged in.
    yaml = sorted(
        path.relative_to(INFRA).as_posix()
        for path in INFRA.rglob("*")
        if path.is_file() and path.suffix.lower() in {".yml", ".yaml"}
    )

    assert yaml == ["compose.yaml"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(POSTGRES_IMAGE, "pgvector/pgvector:pg18", id="tag-only"),
        pytest.param(REDIS_IMAGE, "redis:8-alpine", id="redis-tag-only"),
        pytest.param(REDIS_IMAGE, "redis", id="no-tag"),
        pytest.param(REDIS_IMAGE, REDIS_IMAGE.replace("8-alpine@", ""), id="digest-without-tag"),
        pytest.param(REDIS_IMAGE, REDIS_IMAGE[:-1], id="short-digest"),
        pytest.param(REDIS_IMAGE, REDIS_IMAGE.upper(), id="uppercase"),
        pytest.param(REDIS_IMAGE, "redis:8-alpine@sha256:${REDIS_DIGEST}", id="variable"),
    ],
)
def test_a_service_without_a_full_digest_is_refused(before: str, after: str) -> None:
    compose = compose_text().replace(f"image: {before}\n", f"image: {after}\n", 1)

    assert compose != compose_text()
    assert image_problems(compose) != []


def test_the_local_image_needs_a_local_build() -> None:
    # `vectapilot-api:dev` on a service that neither builds it nor refuses to pull it would be
    # pulled from a registry by that name.
    compose = re.sub(
        r"(\n  redis:\n(?: {4}#[^\n]*\n)*) {4}image: [^\n]+\n",
        r"\1    image: vectapilot-api:dev\n",
        compose_text(),
        count=1,
    )

    assert compose != compose_text()
    assert image_problems(compose) == ["redis: vectapilot-api:dev is not pinned by digest"]


@pytest.mark.parametrize(
    "service",
    [
        "  spare:\n    image: redis:8-alpine\n    logging: *logging\n",
        "  spare: {image: redis:8-alpine}\n",
    ],
    ids=["block", "flow"],
)
def test_a_new_service_with_a_tag_is_refused(service: str) -> None:
    compose = compose_text().replace("\nvolumes:\n", f"\n{service}\nvolumes:\n", 1)

    assert image_problems(compose) != []


@pytest.mark.parametrize(
    ("before", "after", "problem"),
    [
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            f"    image: {REDIS_IMAGE}\n    image: redis:8-alpine\n",
            "redis: exactly one image: line, at the service's own indent",
            id="two-images",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            f"    image: {REDIS_IMAGE}\n    x:\n      image: redis:8-alpine\n",
            "redis: exactly one image: line, at the service's own indent",
            id="nested-image",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            f"    image:    {REDIS_IMAGE}\n",
            None,
            id="spaces-after-colon-still-read",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            f"    image : {REDIS_IMAGE}\n",
            "redis: exactly one image: line, at the service's own indent",
            id="space-before-colon",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            "",
            "redis: an image: or a build:",
            id="no-image-no-build",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            "    <<: *spare\n",
            "no merge key (<<:) or extends: in the compose file",
            id="merge-key",
        ),
        pytest.param(
            f"    image: {REDIS_IMAGE}\n",
            f"    image: {REDIS_IMAGE}\n    extends:\n      file: other.yaml\n",
            "no merge key (<<:) or extends: in the compose file",
            id="extends",
        ),
        pytest.param(
            "\nservices:\n",
            "\ninclude:\n  - other.yaml\n\nservices:\n",
            "no top-level include: in the compose file",
            id="include",
        ),
    ],
)
def test_shapes_the_text_check_cannot_read_are_refused(
    before: str, after: str, problem: str | None
) -> None:
    compose = compose_text().replace(before, after, 1)

    assert compose != compose_text()
    if problem is None:
        assert image_problems(compose) == []
    else:
        assert problem in image_problems(compose)
