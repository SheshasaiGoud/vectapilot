"""One Python patch release for the local run, CI and the images (ledger N18). Unit, no Docker.

#139 passed the full local run on uv's managed CPython 3.12.15 and failed on CI, where uv had
picked the runner's /usr/bin/python3.12 (3.12.3): `base64.b64decode(validate=True)` treats
excess padding differently in the two. So `.python-version` names one exact release and
everything else follows it:

- the interpreter running these tests is exactly `apps/api/.python-version` (this file sits in
  one CI shard, ADR 0022 splits by file, and all four shards run the same job definition);
- `packages/mcp_server/.python-version` is the same release (its own tests check its
  interpreter: packages/mcp_server/tests/test_python_pin.py);
- every `FROM python:<version>-…` in apps/api/Dockerfile and apps/api/Dockerfile.deploy carries
  that release (and CI's `deploy image` job checks the built image's interpreter against the
  runtime stage's tag, scripts/deploy_image_check.py);
- ci.yml makes uv use only managed interpreters (`UV_PYTHON_PREFERENCE: only-managed`), so it
  reads `.python-version` and never a system Python; it names the version nowhere else and sets
  no uv mirror, download list or interpreter option (zara's N1); the API jobs print the release
  they ran (N5); and the `api image` and `deploy image` jobs build `--target runtime` and compare
  each image's interpreter with the release its runtime tag names (S2, N2), read by one `sed`.

A partial bump fails a test: the pins or a Dockerfile's tags here (and in the MCP server's), a
tag whose digest holds another release in CI's image jobs. One CPython release, not one OpenSSL,
SQLite or expat (python-build-standalone's locally and on CI, Debian's in the images; S3). How
to bump: CLAUDE.md, Environment.
"""

import platform
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Final

import pytest
import yaml  # type: ignore[import-untyped]  # via uvicorn[standard]; no stubs installed

from tests.deploy.test_dockerfile_deploy import job

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
API_PIN: Final = REPO_ROOT / "apps" / "api" / ".python-version"
MCP_PIN: Final = REPO_ROOT / "packages" / "mcp_server" / ".python-version"
DEV_DOCKERFILE: Final = REPO_ROOT / "apps" / "api" / "Dockerfile"
DEPLOY_DOCKERFILE: Final = REPO_ROOT / "apps" / "api" / "Dockerfile.deploy"
WORKFLOW: Final = REPO_ROOT / ".github" / "workflows" / "ci.yml"

PIN_TEXT: Final = re.compile(r"(?P<version>[0-9]+\.[0-9]+\.[0-9]+)\n")
"""A `.python-version` file: one exact release and a newline (`3.12` would let uv choose)."""
PYTHON_FROM: Final = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?python:(?P<tag>\S+)", re.MULTILINE | re.IGNORECASE
)
"""Every `FROM python:<tag>` stage, with or without `--platform=` (CI's `sed` reads it too)."""
TAG_VERSION: Final = re.compile(r"(?P<version>[0-9]+\.[0-9]+\.[0-9]+)-")
"""The release at the start of a tag such as `3.12.15-slim-trixie@sha256:…`."""


def read_pin(path: Path) -> str:
    return parse_pin(path.read_text("utf-8"), str(path.relative_to(REPO_ROOT)))


def parse_pin(text: str, name: str) -> str:
    match = PIN_TEXT.fullmatch(text)
    assert match is not None, pin_shape_problem(name, text)
    return match["version"]


def pin_shape_problem(name: str, text: str) -> str:
    return (
        f"{name} holds {text!r}: write one exact release and a newline, such as '3.12.15\\n'"
        " (ledger N18)"
    )


def interpreter_problem(running: str, pin: str, pin_file: str) -> str | None:
    if running == pin:
        return None
    return (
        f"Python {running} runs these tests, but {pin_file} pins {pin} (ledger N18): run"
        f" `uv python install {pin}` and `uv sync`, or finish the bump (CLAUDE.md, Environment)"
    )


def dockerfile_python_tags(text: str) -> list[str]:
    """The tag of each `FROM python:<tag>` line, in order (comments and other images skipped)."""
    return [match["tag"] for match in PYTHON_FROM.finditer(text)]


def dockerfile_problem(name: str, tags: list[str], pin: str) -> str | None:
    if not tags:
        return f"{name}: no `FROM python:` stage found (ledger N18)"
    off = [tag for tag in tags if (m := TAG_VERSION.match(tag)) is None or m["version"] != pin]
    if not off:
        return None
    return (
        f"{name}: `FROM python:{off[0]}` is not Python {pin}, the release in"
        " apps/api/.python-version (ledger N18): bump every stage's tag and digest together"
    )


# ── The pins ────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [API_PIN, MCP_PIN], ids=["api", "mcp"])
def test_each_pin_is_one_exact_release(path: Path) -> None:
    read_pin(path)


def test_both_projects_pin_the_same_release() -> None:
    """The MCP server imports the API's code from its path, so both run one interpreter."""
    assert read_pin(MCP_PIN) == read_pin(API_PIN), (
        "packages/mcp_server/.python-version and apps/api/.python-version differ (ledger N18)"
    )


def test_the_running_interpreter_is_the_pinned_release() -> None:
    problem = interpreter_problem(
        platform.python_version(), read_pin(API_PIN), "apps/api/.python-version"
    )
    assert problem is None, problem


# ── The images ──────────────────────────────────────────────────────────────────────────────


def test_the_dev_images_python_is_the_pinned_release() -> None:
    tags = dockerfile_python_tags(DEV_DOCKERFILE.read_text("utf-8"))
    assert len(tags) == 2  # build and runtime
    problem = dockerfile_problem("apps/api/Dockerfile", tags, read_pin(API_PIN))
    assert problem is None, problem


DEPLOY_TAG_UNTIL_N18_CLOSES: Final = (
    "3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)
"""PR 13's pin, one release ahead of `.python-version` (uv 0.12.24 cannot install 3.12.16)."""


def test_the_deploy_image_is_exactly_n18s_known_exception() -> None:
    """Ledger N18 (B), decided by shesha 2026-12-22: Dockerfile.deploy stays on 3.12.16 until a
    later PR bumps uv and moves every pin to 3.12.16. This pins today's state exactly, both
    stages and the message, so any change to the deploy image's Python or to the pins turns it
    red (zara's S1: an xfail would also pass a second, unrelated drift). Whoever closes N18
    replaces it with the equality test:

        tags = dockerfile_python_tags(DEPLOY_DOCKERFILE.read_text("utf-8"))
        assert len(tags) == 2  # build and runtime
        problem = dockerfile_problem("apps/api/Dockerfile.deploy", tags, read_pin(API_PIN))
        assert problem is None, problem
    """
    tags = dockerfile_python_tags(DEPLOY_DOCKERFILE.read_text("utf-8"))
    assert len(tags) == 2  # build and runtime
    assert tags == [DEPLOY_TAG_UNTIL_N18_CLOSES, DEPLOY_TAG_UNTIL_N18_CLOSES]
    assert dockerfile_problem("apps/api/Dockerfile.deploy", tags, read_pin(API_PIN)) == (
        f"apps/api/Dockerfile.deploy: `FROM python:{DEPLOY_TAG_UNTIL_N18_CLOSES}` is not Python"
        " 3.12.15, the release in apps/api/.python-version (ledger N18): bump every stage's tag"
        " and digest together"
    )


# ── CI ──────────────────────────────────────────────────────────────────────────────────────


def test_ci_uses_only_managed_interpreters_for_every_job() -> None:
    """Workflow level, so no job can fall back to the runner's /usr/bin/python3.12."""
    workflow = WORKFLOW.read_text("utf-8")
    assert "\nenv:\n  UV_PYTHON_PREFERENCE: only-managed\n" in workflow
    assert workflow.count("UV_PYTHON_PREFERENCE") == 1


FORBIDDEN_UV_SETTINGS: Final = (
    "UV_PYTHON_DOWNLOADS",
    "UV_PYTHON_DOWNLOADS_JSON_URL",
    "UV_PYTHON_INSTALL_MIRROR",
    "UV_ASTRAL_MIRROR_URL",
    "UV_INSECURE_HOST",
    "UV_MANAGED_PYTHON",
    "UV_NO_MANAGED_PYTHON",
)
"""uv environment variables that would change which interpreter CI gets or where it comes from:
downloads off, another download list or mirror (zara's N1), TLS off for a host, or the managed
preference replaced."""


def test_ci_names_the_version_only_through_python_version_files() -> None:
    """No setup-uv `python-version` input and no `UV_PYTHON`: either would override the file,
    and a second copy of the version is the drift this ledger row is about. Downloads stay on
    (uv's default) and come from uv's own list and mirror, checked against its built-in hashes."""
    workflow = WORKFLOW.read_text("utf-8")
    assert re.search(r"^\s+python-version\s*:", workflow, re.MULTILINE) is None
    assert re.search(r"\bUV_PYTHON\s*:", workflow) is None
    assert [name for name in FORBIDDEN_UV_SETTINGS if name in workflow] == []
    # No setup-uv `cache-python` input: every copy downloaded and hash-checked (shesha).
    assert re.search(r"^\s+cache-python\s*:", workflow, re.MULTILINE) is None


FORBIDDEN_UV_OPTIONS: Final = frozenset(
    {"--python", "-p", "--no-managed-python", "--python-preference"}
)
"""uv's own options that pick another interpreter than `.python-version`'s managed build."""
UV_CALL: Final = re.compile(r"(?:^|[\s;&|(])uv\s+(?P<rest>[^\n]*)")
SHELL_STOPS: Final = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "2>&1"})


def uv_option_problems(line: str) -> list[str]:
    """uv's own forbidden options on one shell line. `uv run` and `uv tool run` take options only
    before their command (`uv run pytest -p no:cacheprovider` passes `-p` to pytest); the other
    subcommands up to a shell operator. Comment lines are skipped."""
    if line.strip().startswith("#"):
        return []
    problems: list[str] = []
    for call in UV_CALL.finditer(line):
        tokens = call["rest"].split()
        runs = tokens[:1] == ["run"] or tokens[:2] == ["tool", "run"]
        for token in tokens[2 if tokens[:1] == ["tool"] else 1 :]:
            if token in SHELL_STOPS or (runs and not token.startswith("-")):
                break
            name = token.split("=", 1)[0]
            short_p = token.startswith("-p") and not token.startswith("--")
            if name in FORBIDDEN_UV_OPTIONS or short_p:
                problems.append(f"uv {tokens[0]}: {name if not short_p else '-p'}")
    return problems


def test_no_uv_call_in_ci_picks_another_interpreter() -> None:
    lines = WORKFLOW.read_text("utf-8").splitlines()
    assert [(n, p) for n, line in enumerate(lines, 1) for p in uv_option_problems(line)] == []


@pytest.mark.parametrize(
    ("line", "problems"),
    [
        ("          uv run --python 3.12 pytest", ["uv run: --python"]),
        ("      - run: uv sync --python=3.12.3 --locked", ["uv sync: --python"]),
        ("      - run: uv run -p 3.12 pytest", ["uv run: -p"]),
        ("      - run: uv sync -p3.12", ["uv sync: -p"]),
        ("      - run: uv sync --no-managed-python", ["uv sync: --no-managed-python"]),
        ("      - run: uv run --python-preference system x", ["uv run: --python-preference"]),
        ('      - run: echo "$(uv run --python 3.12 python -c x)"', ["uv run: --python"]),
        ("      - run: uv tool run --python 3.11 ruff", ["uv tool: --python"]),
        # Negatives: an argument of the command, not uv's own option, and other false friends.
        ("          uv run python -I scripts/eval_gate.py run --base x", []),
        ("          uv run pytest --collect-only -q -p no:cacheprovider", []),
        ("          uv run scripts/x.py --python 3.12", []),
        ('          docker run --rm -i img python -I - --python-version "$V" < f', []),
        ("      # uv run --python 3.12 would break this", []),
        ("      - uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0", []),
        ("      - run: uv sync --locked > out.txt --python x", []),
    ],
)
def test_the_uv_option_reader(line: str, problems: list[str]) -> None:
    assert uv_option_problems(line) == problems


@pytest.mark.parametrize("project", ["apps/api", "packages/mcp_server"])
def test_no_project_configures_another_python_source(project: str) -> None:
    """zara's N1: a `[tool.uv]` download list or mirror would apply locally and on CI alike, and
    a `uv.toml` beside the project would add settings this test cannot see in pyproject."""
    pyproject = tomllib.loads((REPO_ROOT / project / "pyproject.toml").read_text("utf-8"))
    uv_settings = pyproject.get("tool", {}).get("uv", {})
    assert [
        key
        for key in ("python-downloads-json-url", "python-install-mirror", "python-downloads")
        if key in uv_settings
    ] == []
    assert not (REPO_ROOT / project / "uv.toml").exists()
    assert not (REPO_ROOT / "uv.toml").exists()


def test_every_setup_uv_project_has_a_pin() -> None:
    """uv finds `.python-version` from its project folder: each setup-uv `working-directory`
    must hold one, or `only-managed` would pick the newest managed 3.x it knows."""
    workflow = WORKFLOW.read_text("utf-8")
    folders = re.findall(
        r"uses: astral-sh/setup-uv@[0-9a-f]{40} # v[0-9.]+\n        with:\n"
        r"(?:          [^\n]*\n)*?          working-directory: (?P<folder>\S+)\n",
        workflow,
    )
    assert workflow.count("uses: astral-sh/setup-uv@") == len(folders) == 5
    assert set(folders) == {"apps/api", "packages/mcp_server"}
    for folder in folders:
        assert read_pin(REPO_ROOT / folder / ".python-version") == read_pin(API_PIN)


PYTHON_ECHO: Final = (
    "      # Information only (ledger N18): the interpreter this job runs; never fails the step.\n"
    "      - run: |\n"
    "          echo \"python: $(uv run python -I -c 'import platform;"
    " print(platform.python_version())')\"\n"
)


def test_every_workflow_is_valid_yaml_with_string_run_steps() -> None:
    """#140's first push: an unquoted `- run: echo "python: $(…)"` holds `: `, so YAML reads a
    second mapping and GitHub rejects the whole file before any job runs ("workflow file issue"),
    while the text checks above still passed. Every workflow parses, and every `run` is a string.
    PyYAML comes with `uvicorn[standard]` (already locked); YAML 1.1, as GitHub's own parser
    differs in corners, so this catches syntax errors, not every GitHub-only rule."""
    workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows
    for path in workflows:
        document = yaml.safe_load(path.read_text("utf-8"))
        assert isinstance(document, dict), path.name
        for job_name, job_body in document["jobs"].items():
            for step in job_body.get("steps", []):
                if "run" in step:
                    assert isinstance(step["run"], str), (path.name, job_name, step)


@pytest.mark.parametrize("name", ["api-lint", "eval-gate", "api"])
def test_the_api_jobs_print_their_interpreter(name: str) -> None:
    """zara's N5: the release each job ran, in its log, right after its sync. Information only:
    a failing substitution leaves `python: ` and the step still passes."""
    text = job(name)
    assert text.count(PYTHON_ECHO) == 1
    assert "      - run: uv sync --locked\n" + PYTHON_ECHO in text


CI_SED: Final = re.compile(
    r"TAG_VERSION=\"\$\(sed -n -E '(?P<expression>[^']+)' "
    r"(?P<file>apps/api/Dockerfile(?:\.deploy)?)\)\"\n"
)


def ci_seds() -> dict[str, str]:
    """Each Dockerfile CI reads a tag from, and the expression it reads it with."""
    found = {m["file"]: m["expression"] for m in CI_SED.finditer(WORKFLOW.read_text("utf-8"))}
    assert sorted(found) == ["apps/api/Dockerfile", "apps/api/Dockerfile.deploy"]
    assert len(set(found.values())) == 1  # one expression for both images
    return found


def run_sed(expression: str, path: Path) -> str:
    sed = shutil.which("sed")
    assert sed is not None
    # No shell; the expression is the repository's own ci.yml (S603: the arguments are ours).
    done = subprocess.run(  # noqa: S603
        [sed, "-n", "-E", expression, str(path)], capture_output=True, text=True, check=True
    )
    return done.stdout


NEEDS_SED: Final = pytest.mark.skipif(
    shutil.which("sed") is None, reason="needs a POSIX sed, as CI's runner has"
)


@NEEDS_SED
@pytest.mark.parametrize("dockerfile", ["apps/api/Dockerfile", "apps/api/Dockerfile.deploy"])
def test_cis_sed_reads_each_images_runtime_tag(dockerfile: str) -> None:
    """The exact expression CI runs gives the release in the runtime stage's tag."""
    path = REPO_ROOT / dockerfile
    runtime_tag = dockerfile_python_tags(path.read_text("utf-8"))[-1]
    version = TAG_VERSION.match(runtime_tag)
    assert version is not None
    assert run_sed(ci_seds()[dockerfile], path) == f"{version['version']}\n"


@NEEDS_SED
@pytest.mark.parametrize(
    ("text", "read"),
    [
        (
            "FROM python:3.11.1-slim@sha256:aa AS build\n"
            "FROM python:3.12.9-slim@sha256:bb AS runtime\n",
            "3.12.9\n",
        ),
        ("FROM --platform=linux/amd64 python:3.12.9-slim@sha256:bb AS runtime\n", "3.12.9\n"),
        ("FROM --platform=$BUILDPLATFORM python:3.12.9-slim AS runtime\n", "3.12.9\n"),
        # Nothing read, so CI refuses: `test -n` (api image) or the check's '' (deploy image).
        ("FROM python:3.12-slim@sha256:bb AS runtime\n", ""),
        ("ARG PYTHON=3.12.9\nFROM python:${PYTHON}-slim AS runtime\n", ""),
        ("FROM python:3.12.9-slim AS build\n", ""),  # no runtime stage
        ("FROM docker.io/library/python:3.12.9-slim AS runtime\n", ""),
    ],
    ids=["two-stages", "platform", "platform-arg", "minor-only", "arg", "no-runtime", "registry"],
)
def test_cis_sed_reads_only_a_literal_release_in_the_runtime_stage(
    tmp_path: Path, text: str, read: str
) -> None:
    made_up = tmp_path / "Dockerfile"
    made_up.write_text(text, "utf-8")
    assert run_sed(ci_seds()["apps/api/Dockerfile.deploy"], made_up) == read


def test_the_tag_reader_reports_what_the_sed_cannot_read() -> None:
    """The unit side of the same cases: an ARG tag is named as itself, never skipped."""
    tags = dockerfile_python_tags("ARG PYTHON=3.12.9\nFROM python:${PYTHON}-slim AS runtime\n")
    assert tags == ["${PYTHON}-slim"]
    assert dockerfile_problem("Dockerfile", tags, "3.12.9") == (
        "Dockerfile: `FROM python:${PYTHON}-slim` is not Python 3.12.9, the release in"
        " apps/api/.python-version (ledger N18): bump every stage's tag and digest together"
    )
    assert dockerfile_python_tags("FROM --platform=linux/amd64 python:3.12.9-slim AS x\n") == [
        "3.12.9-slim"
    ]


def test_ci_checks_the_dev_images_interpreter_against_its_tag() -> None:
    """zara's S2: the `api image` job builds the runtime stage by name, then compares the
    image's `platform.python_version()` with the tag CI's `sed` reads, failing on an empty one."""
    text = job("api-image")
    build = "      - run: docker build --target runtime --tag vectapilot-api:ci apps/api\n"
    run = (
        'IMAGE_VERSION="$(docker run --rm --network none --entrypoint python vectapilot-api:ci'
        " -I -c 'import platform; print(platform.python_version())')\"\n"
    )
    assert build in text
    assert run in text
    assert '          test -n "$TAG_VERSION"\n' in text
    assert '          test "$IMAGE_VERSION" = "$TAG_VERSION"\n' in text
    assert text.index(build) < text.index('apps/api/Dockerfile)"') < text.index(run)
    assert "continue-on-error" not in text
    assert re.search(r"\|\|\s*(true|:|exit 0)", text) is None


def test_ci_checks_the_deploy_images_interpreter_against_its_tag() -> None:
    text = job("deploy-image")
    assert "apps/api/Dockerfile.deploy --target runtime --platform linux/amd64" in text
    assert (
        'python -I - --python-version "$TAG_VERSION" < apps/api/scripts/deploy_image_check.py'
        in text
    )


# ── The guards' own messages ────────────────────────────────────────────────────────────────


def test_the_interpreter_message_names_both_releases_and_the_fix() -> None:
    assert interpreter_problem("3.12.15", "3.12.15", "apps/api/.python-version") is None
    assert interpreter_problem("3.12.3", "3.12.15", "apps/api/.python-version") == (
        "Python 3.12.3 runs these tests, but apps/api/.python-version pins 3.12.15 (ledger N18):"
        " run `uv python install 3.12.15` and `uv sync`, or finish the bump (CLAUDE.md,"
        " Environment)"
    )


@pytest.mark.parametrize(
    ("tags", "problem"),
    [
        (["3.12.15-slim-trixie@sha256:aa", "3.12.15-slim-trixie@sha256:aa"], None),
        (
            ["3.12.15-slim-trixie@sha256:aa", "3.12.16-slim-trixie@sha256:bb"],
            "Dockerfile: `FROM python:3.12.16-slim-trixie@sha256:bb` is not Python 3.12.15, the"
            " release in apps/api/.python-version (ledger N18): bump every stage's tag and digest"
            " together",
        ),
        (
            ["3.12-slim"],
            "Dockerfile: `FROM python:3.12-slim` is not Python 3.12.15, the release in"
            " apps/api/.python-version (ledger N18): bump every stage's tag and digest together",
        ),
        (
            ["3.12.1-slim"],
            "Dockerfile: `FROM python:3.12.1-slim` is not Python 3.12.15, the release in"
            " apps/api/.python-version (ledger N18): bump every stage's tag and digest together",
        ),
        ([], "Dockerfile: no `FROM python:` stage found (ledger N18)"),
    ],
)
def test_the_dockerfile_message_names_the_first_stage_off_the_pin(
    tags: list[str], problem: str | None
) -> None:
    assert dockerfile_problem("Dockerfile", tags, "3.12.15") == problem


def test_the_tag_reader_finds_every_python_stage_and_only_those() -> None:
    text = (
        "# FROM python:9.9.9 in a comment\n"
        "FROM python:3.12.15-slim AS build\n"
        "COPY --from=ghcr.io/astral-sh/uv:0.12.24 /uv /bin/uv\n"
        "FROM node:24.24.0-slim AS web\n"
        "from python:3.12.15-slim AS runtime\n"
    )
    assert dockerfile_python_tags(text) == ["3.12.15-slim", "3.12.15-slim"]


@pytest.mark.parametrize(
    "text", ["3.12\n", "3.12.15", "3.12.15\n\n", " 3.12.15\n", "cpython-3.12.15\n", "3.12.15rc1\n"]
)
def test_a_pin_that_is_not_one_release_is_refused(text: str) -> None:
    message = (
        f"pin holds {text!r}: write one exact release and a newline, such as '3.12.15\\n'"
        " (ledger N18)"
    )
    assert pin_shape_problem("pin", text) == message
    with pytest.raises(AssertionError, match=re.escape(message)):
        parse_pin(text, "pin")


def test_a_release_pin_is_read() -> None:
    assert parse_pin("3.12.15\n", "pin") == "3.12.15"
