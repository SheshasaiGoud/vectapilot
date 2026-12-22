"""apps/api/Dockerfile.deploy and its CI jobs, read as text (M10 PR 13). Unit, no Docker.

The image itself is checked in CI's `deploy image` job (scripts/deploy_image_check.py inside the
image). These pin what can be read without building it:
- every base image by digest, both Python stages on the same one, Node's major equal to
  `.nvmrc`, uv equal to CI's setup-uv and to the dev image's (tag and digest);
- the runtime stage copies exactly the expected sources, root-owned (no `--chown`, `--chmod`),
  and ends as `USER app` (never root);
- dependencies from the lock without dev tools, `npm ci` and the product build;
- ci.yml: the build job holds no registry credential, and pushes happen in one job that runs on
  a push to main only, builds nothing and is the only holder of `packages: write`.
"""

import re
from pathlib import Path
from typing import Final

import pytest

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
DOCKERFILE: Final = REPO_ROOT / "apps" / "api" / "Dockerfile.deploy"
DEV_DOCKERFILE: Final = REPO_ROOT / "apps" / "api" / "Dockerfile"
WORKFLOW: Final = REPO_ROOT / ".github" / "workflows" / "ci.yml"
NVMRC: Final = REPO_ROOT / ".nvmrc"

PINNED: Final = re.compile(r"[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}")
"""`name:tag@sha256:<64 hex>`: the tag for people, the digest for Docker."""

RUNTIME_COPIES: Final = [
    "--from=build /app/.venv /app/.venv",
    "apps/api/alembic.ini ./",
    "apps/api/migrations ./migrations",
    "data/sandbox ./data/sandbox",
    "data/extraction ./data/extraction",
    "data/safety ./data/safety",
    "data/widget ./data/widget",
    "data/retention ./data/retention",
    "data/sample ./data/sample",
    "--from=web /src/apps/web/out-ui ./ui",
]
"""Everything the runtime image gets, in order: a new COPY (a whole folder, a `.env`, tests, the
MCP server) must be added here on purpose."""


def instructions(text: str) -> list[tuple[str, str]]:
    """(KEYWORD, arguments) per instruction: comments dropped, `\\` continuations joined."""
    joined: list[str] = []
    pending = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not pending and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue  # a comment inside a continuation
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        joined.append(pending + stripped)
        pending = ""
    assert not pending, "a continuation without an end"
    parsed = []
    for entry in joined:
        keyword, _, arguments = entry.partition(" ")
        parsed.append((keyword.upper(), " ".join(arguments.split())))
    return parsed


def stages(text: str) -> dict[str, list[tuple[str, str]]]:
    """Each stage's instructions by its `AS` name, the FROM line first."""
    found: dict[str, list[tuple[str, str]]] = {}
    current: list[tuple[str, str]] | None = None
    for keyword, arguments in instructions(text):
        if keyword == "FROM":
            name = arguments.split(" AS ")[-1].strip()
            current = found.setdefault(name, [])
        assert current is not None, f"{keyword} before the first FROM"
        current.append((keyword, arguments))
    return found


@pytest.fixture(scope="module")
def deploy() -> dict[str, list[tuple[str, str]]]:
    return stages(DOCKERFILE.read_text("utf-8"))


def image_of(from_arguments: str) -> str:
    return from_arguments.split(" AS ")[0].strip()


def test_three_stages_and_the_runtime_last(deploy: dict[str, list[tuple[str, str]]]) -> None:
    assert list(deploy) == ["build", "web", "runtime"]


def test_every_base_image_goes_by_digest(deploy: dict[str, list[tuple[str, str]]]) -> None:
    external = [image_of(stage[0][1]) for stage in deploy.values()]
    external += [
        arguments.split()[0].removeprefix("--from=")
        for stage in deploy.values()
        for keyword, arguments in stage
        if keyword == "COPY" and arguments.startswith("--from=") and ":" in arguments.split()[0]
    ]
    assert len(external) == 4  # python twice, node, uv
    assert [image for image in external if not PINNED.fullmatch(image)] == []


def test_both_python_stages_use_one_image(deploy: dict[str, list[tuple[str, str]]]) -> None:
    """The virtualenv built in `build` points at that stage's interpreter."""
    build, runtime = image_of(deploy["build"][0][1]), image_of(deploy["runtime"][0][1])
    assert build == runtime
    assert build.startswith("python:3.12.")


def test_node_is_the_nvmrc_major(deploy: dict[str, list[tuple[str, str]]]) -> None:
    node = image_of(deploy["web"][0][1])
    major = NVMRC.read_text("utf-8").strip()
    assert re.fullmatch(r"[0-9]+", major)
    assert node.startswith(f"node:{major}.")


SETUP_UV_VERSION: Final = re.compile(
    r"uses: astral-sh/setup-uv@(?P<sha>[0-9a-f]{40}) # v[0-9.]+\n        with:\n"
    r"          version: \"(?P<version>[^\"]+)\""
)
"""The pinned SHA and the `version` input right under each setup-uv step (its first `with:`)."""

SETUP_UV_NEWEST_KNOWN: Final = {"1db35dd8eee11c5894872e0b383ae6c406cf738d": (0, 13, 9)}
"""Per pinned setup-uv SHA, the newest uv in its `src/download/checksum/known-checksums.json`
(v10.4.0, "update known checksums for 0.13.9"; read with `gh api` on 2026-12-22, ledger N18).
For a uv missing from that table, setup-uv's `checksum.ts` falls back to the checksum in the
manifest it downloads alongside, so the hash is no longer one pinned in our SHA (zara's N2): a
newer `version` needs a setup-uv bump first, and a new SHA needs its row here."""


def release(version: str) -> tuple[int, ...]:
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), version
    return tuple(int(part) for part in version.split("."))


def setup_uv_problems(workflow: str) -> list[str]:
    """Each setup-uv step whose SHA has no row in `SETUP_UV_NEWEST_KNOWN`, or whose `version` is
    newer than the newest uv that SHA's checksum table lists."""
    problems = []
    for match in SETUP_UV_VERSION.finditer(workflow):
        newest = SETUP_UV_NEWEST_KNOWN.get(match["sha"])
        if newest is None:
            problems.append(f"setup-uv@{match['sha'][:12]}: no newest known uv recorded")
        elif release(match["version"]) > newest:
            problems.append(
                f"setup-uv@{match['sha'][:12]}: uv {match['version']} is newer than"
                f" {'.'.join(map(str, newest))}, the newest in its checksum table"
            )
    return problems


def uv_images(text: str) -> list[str]:
    """Every `COPY --from=…astral-sh/uv…` source in a Dockerfile, as written."""
    return [
        arguments.split()[0].removeprefix("--from=")
        for keyword, arguments in instructions(text)
        if keyword == "COPY" and "astral-sh/uv" in arguments
    ]


def test_uv_is_ci_and_compose_version(deploy: dict[str, list[tuple[str, str]]]) -> None:
    """One uv everywhere (ledger N18 (B)): the deploy image's, the dev image's (the same tag and
    digest) and every setup-uv step's `version`, so the uv that locks and syncs on CI is the one
    inside both images."""
    uvs = [
        arguments.split()[0].removeprefix("--from=")
        for keyword, arguments in deploy["build"]
        if keyword == "COPY" and "astral-sh/uv" in arguments
    ]
    assert len(uvs) == 1
    uv = uvs[0]
    assert PINNED.fullmatch(uv), uv
    version = uv.split(":")[1].split("@")[0]
    workflow = WORKFLOW.read_text("utf-8")
    setup_uv = [match["version"] for match in SETUP_UV_VERSION.finditer(workflow)]
    assert len(setup_uv) == workflow.count("uses: astral-sh/setup-uv@") == 5
    assert set(setup_uv) == {version}
    assert uv_images(DEV_DOCKERFILE.read_text("utf-8")) == [uv]
    assert setup_uv_problems(workflow) == []


@pytest.mark.parametrize(
    ("version", "sha", "problem"),
    [
        ("0.13.9", "1db35dd8eee11c5894872e0b383ae6c406cf738d", None),
        ("0.13.1", "1db35dd8eee11c5894872e0b383ae6c406cf738d", None),
        (
            "0.13.10",
            "1db35dd8eee11c5894872e0b383ae6c406cf738d",
            "setup-uv@1db35dd8eee1: uv 0.13.10 is newer than 0.13.9, the newest in its checksum"
            " table",
        ),
        (
            "0.14.0",
            "1db35dd8eee11c5894872e0b383ae6c406cf738d",
            "setup-uv@1db35dd8eee1: uv 0.14.0 is newer than 0.13.9, the newest in its checksum"
            " table",
        ),
        ("0.13.9", "f" * 40, "setup-uv@ffffffffffff: no newest known uv recorded"),
    ],
)
def test_a_uv_past_setup_uvs_checksum_table_is_refused(
    version: str, sha: str, problem: str | None
) -> None:
    step = (
        f"      - uses: astral-sh/setup-uv@{sha} # v10.4.0\n        with:\n"
        f'          version: "{version}" # x\n'
    )
    assert setup_uv_problems(step) == ([] if problem is None else [problem])


def test_the_runtime_copies_exactly_the_expected_sources(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    copies = [arguments for keyword, arguments in deploy["runtime"] if keyword == "COPY"]
    assert copies == RUNTIME_COPIES
    assert not [keyword for keyword, _ in deploy["runtime"] if keyword == "ADD"]


def test_the_runtime_is_root_owned_and_ends_as_app(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    runtime = deploy["runtime"]
    keywords = [keyword for keyword, _ in runtime]
    users = [arguments for keyword, arguments in runtime if keyword == "USER"]

    assert users == ["app"]  # one USER, never root or 0
    last_write = max(i for i, keyword in enumerate(keywords) if keyword in {"COPY", "RUN"})
    assert keywords.index("USER") > last_write  # nothing runs or lands after it as root
    assert not [a for k, a in runtime if k == "COPY" and ("--chown" in a or "--chmod" in a)]
    assert not [a for k, a in runtime if k in {"RUN", "COPY"} and re.search(r"\bchmod\b", a)]


def test_the_runtime_drops_the_base_pip_before_the_virtualenv_and_the_user(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    """N3 (zara): no installer at runtime. Before `ENV PATH` (so `python` is the base
    interpreter, the one that has pip) and before `USER app` (only root can remove it)."""
    runtime = deploy["runtime"]
    uninstall = ("RUN", "python -m pip uninstall --yes pip")
    path = next(i for i, (k, a) in enumerate(runtime) if k == "ENV" and a.startswith("PATH="))

    assert uninstall in runtime
    assert runtime.index(uninstall) < path < runtime.index(("USER", "app"))


def test_no_per_dockerfile_ignore_file_overrides_the_root_one() -> None:
    """N2 (zara): BuildKit prefers `<Dockerfile>.dockerignore` beside the Dockerfile over the
    context's `.dockerignore`, so such a file would silently replace every rule tested in
    test_build_context.py."""
    assert not (REPO_ROOT / "apps" / "api" / "Dockerfile.deploy.dockerignore").exists()
    assert not (REPO_ROOT / "Dockerfile.deploy.dockerignore").exists()
    assert (REPO_ROOT / ".dockerignore").is_file()


def test_dependencies_come_from_the_lock_without_dev_tools(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    syncs = [arguments for keyword, arguments in deploy["build"] if "uv sync" in arguments]
    assert len(syncs) == 2
    assert all("--locked" in sync and "--no-dev" in sync for sync in syncs)


def test_the_build_stage_drops_uvs_world_writable_lock_after_the_last_sync(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    # uv creates `.venv/.lock` with mode 0666; copied into the runtime it would be writable by
    # `app` (the first CI run of the image check refused exactly that).
    build = [arguments for _, arguments in deploy["build"]]
    last_sync = max(i for i, arguments in enumerate(build) if "uv sync" in arguments)
    removals = [i for i, arguments in enumerate(build) if arguments == "rm -f /app/.venv/.lock"]
    assert removals and min(removals) > last_sync


def test_the_web_stage_installs_from_the_lock_and_builds_the_product_pages(
    deploy: dict[str, list[tuple[str, str]]],
) -> None:
    runs = [arguments for keyword, arguments in deploy["web"] if keyword == "RUN"]
    assert runs == ["npm ci", "npm run build:ui"]
    environment = " ".join(arguments for keyword, arguments in deploy["web"] if keyword == "ENV")
    assert "NEXT_TELEMETRY_DISABLED=1" in environment


def test_no_secret_shaped_setting_in_the_image() -> None:
    for keyword, arguments in instructions(DOCKERFILE.read_text("utf-8")):
        if keyword in {"ENV", "ARG", "LABEL"}:
            assert re.search(r"KEY|TOKEN|SECRET|PASSWORD|DATABASE_URL", arguments) is None


def test_the_runtime_serves_like_the_dev_image(deploy: dict[str, list[tuple[str, str]]]) -> None:
    dev = stages(DEV_DOCKERFILE.read_text("utf-8"))["runtime"]
    cmd = [arguments for keyword, arguments in deploy["runtime"] if keyword == "CMD"]
    assert cmd == [arguments for keyword, arguments in dev if keyword == "CMD"]


def test_the_parser_reads_continuations_and_skips_comments() -> None:
    text = "# c\nFROM a:b@sha256:x AS one\nRUN a \\\n    # inside\n    && b\nUSER app\n"
    assert instructions(text) == [
        ("FROM", "a:b@sha256:x AS one"),
        ("RUN", "a && b"),
        ("USER", "app"),
    ]


# ── ci.yml ──────────────────────────────────────────────────────────────────────────────────


def job(name: str) -> str:
    """One job's text in ci.yml, from its key to the next job's (as tests/test_shard_gate.py)."""
    workflow = WORKFLOW.read_text("utf-8")
    start = workflow.index(f"\n  {name}:\n")
    following = re.search(r"\n(  # [^\n]*\n)*  [a-z0-9-]+:\n", workflow[start + 1 :])
    return workflow[start : start + 1 + (following.start() if following else len(workflow))]


MAIN_PUSH: Final = "github.event_name == 'push' && github.ref == 'refs/heads/main'"


def test_ci_builds_the_deploy_image_from_the_root_on_every_event() -> None:
    build = job("deploy-image")

    # `--target runtime`: the stage the contents step's `sed` reads (ledger N18, zara's N2).
    assert (
        "docker build --file apps/api/Dockerfile.deploy --target runtime "
        "--platform linux/amd64 \\\n" in build
    )
    assert "            --tag vectapilot-deploy:ci .\n" in build  # the root is the context
    assert "\n    if:" not in build  # pull requests and pushes alike
    assert "permissions" not in build  # the workflow's `contents: read` only
    assert "persist-credentials: false" in build


def test_ci_checks_the_image_contents_and_requires_the_exact_verdict() -> None:
    build = job("deploy-image")

    assert (
        "docker run --rm -i --network none vectapilot-deploy:ci python -I - "
        '--python-version "$TAG_VERSION" < apps/api/scripts/deploy_image_check.py' in build
    )
    assert "grep -qx 'deploy image check: holds'" in build
    assert 'test "$STATUS" -eq 0' in build
    assert 'test "$IMAGE_USER" = app' in build
    assert "--env VECTAPILOT_UI_DIR=/app/ui" in build
    assert "/widget/$id" in build


def test_ci_pushes_only_from_main_and_only_the_tested_image() -> None:
    push = job("deploy-image-push")

    assert f"    if: {MAIN_PUSH}\n" in push
    assert "    permissions:\n      packages: write\n    outputs:\n" in push
    assert re.search(r"docker (buildx )?build\b", push) is None  # the tested image or nothing
    assert 'test "$LOADED_ID" = "$TESTED_ID"' in push
    assert 'docker push "$IMAGE:$SHA"' in push
    assert "latest" not in push
    assert "--password-stdin" in push


def test_ci_pushes_only_after_the_required_checks() -> None:
    """S4 (zara): the build job and every required check of a later deploy, not only the
    image's own build. (`api image` is compose's dev image, not this one.)"""
    assert "    needs: [deploy-image, api, web, mcp]\n" in job("deploy-image-push")


def test_ci_checks_the_image_id_before_it_pushes() -> None:
    """N1 (zara): a mismatched image stops the job before anything reaches the registry."""
    push = job("deploy-image-push")
    assert push.index('test "$LOADED_ID" = "$TESTED_ID"') < push.index('docker push "$IMAGE:$SHA"')


def test_ci_records_the_registrys_digest_not_the_tag() -> None:
    """S1 and N4 (zara): the digest is the registry's answer for the pushed tag, checked for its
    shape, and kept as a job output and a 90-day artifact (SHA, digest, image ID); the tag is a
    label, never the record."""
    push = job("deploy-image-push")
    workflow = WORKFLOW.read_text("utf-8")

    assert (
        'DIGEST="$(docker buildx imagetools inspect "$IMAGE:$SHA" '
        "--format '{{.Manifest.Digest}}')\"" in push
    )
    assert "RepoDigests" not in push
    assert push.index("imagetools inspect") < push.index("docker logout ghcr.io")
    assert '[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]' in push
    assert "      digest: ${{ steps.push.outputs.digest }}\n" in push
    assert 'echo "digest=$DIGEST" >> "$GITHUB_OUTPUT"' in push
    assert '{"sha": "%s", "image": "%s", "digest": "%s", "image_id": "%s"}' in push
    upload = push[push.index("- name: Upload the pushed digest") :]
    assert "          name: deploy-image-digest\n" in upload
    assert "          retention-days: 90\n" in upload
    assert "          if-no-files-found: error\n" in upload
    assert "The SHA tag is a label, not a record" in workflow


SHA_PIN: Final = re.compile(r"uses: [a-z-]+/[a-z-]+@[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+\n")


def test_ci_push_job_pins_every_action_by_commit() -> None:
    """N5 (zara): the job with a write token runs no action by a movable tag."""
    push = job("deploy-image-push")
    uses = re.findall(r"uses: [^\n]*\n", push)

    assert len(uses) == 2  # download the image, upload the digest
    assert [line for line in uses if not SHA_PIN.fullmatch(line)] == []
    assert "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2" in push
    assert "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2" in push


def test_only_the_push_job_can_write_packages() -> None:
    workflow = WORKFLOW.read_text("utf-8")

    assert workflow.count("packages: write") == 1
    assert "packages: write" in job("deploy-image-push")
    assert "\npermissions:\n  contents: read\n" in workflow


def test_the_tested_image_is_saved_on_main_only() -> None:
    build = job("deploy-image")
    save = build[build.index("- name: Save the tested image (main only)") :]

    assert save.count(f"if: {MAIN_PUSH}") == 2  # the save and the upload
    assert "retention-days: 1" in save


@pytest.mark.parametrize("name", ["deploy-image", "deploy-image-push"])
def test_ci_deploy_jobs_have_nothing_that_turns_a_failure_into_a_pass(name: str) -> None:
    text = job(name)

    assert "continue-on-error" not in text
    assert re.search(r"\|\|\s*(true|:|exit 0)", text) is None
    assert "set +e" not in text
