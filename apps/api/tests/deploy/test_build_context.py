"""What enters the deploy image's build context (M10 PR 13; zara m3). Unit, no Docker.

The context is the repository root, so the root `.dockerignore` alone decides what BuildKit may
send; `apps/api/.dockerignore` no longer applies. Checked here against the real file list (not
only what ends up in the image, which CI's `deploy image` job checks):
- every tracked file (`git ls-files`) that enters is one the Dockerfile needs, and none is a
  hazard; every file the Dockerfile copies does enter (the positive control);
- from the corpus only `<business_id>/manifest.json`, never a document;
- planted hazards (`.env` files inside folders that do enter, `node_modules`, `.git`, a
  virtualenv, build output) stay out, and so do the untracked files on the machine that runs
  this (`git ls-files --others`: in this checkout, `apps/api/.env` and `apps/web/node_modules`);
- the plan's never-in lines are in the file, after every re-include.

Only paths are read, never a file's contents. `tests/deploy/dockerignore.py` is the matcher; the
conformance tests below hold it to Docker's documented examples.
"""

import re
import subprocess
from pathlib import Path
from typing import Final

import pytest

from tests.deploy.dockerignore import Kind, Rule, compile_pattern, in_context, read_rules

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
IGNORE_FILE: Final = REPO_ROOT / ".dockerignore"

NEEDED_FILES: Final = frozenset(
    {"apps/api/pyproject.toml", "apps/api/uv.lock", "apps/api/alembic.ini"}
)
NEEDED_FOLDERS: Final = (
    "apps/api/src/",
    "apps/api/migrations/",
    "apps/web/",
    "data/sandbox/",
    "data/extraction/",
    "data/safety/",
    "data/widget/",
    "data/retention/",
)
"""Everything `apps/api/Dockerfile.deploy` copies from the context, and nothing else."""
MANIFEST: Final = re.compile(r"data/sample/[^/]+/manifest\.json")

NEVER_IN_LINES: Final = (
    "**/.env*",
    ".git",
    "evals",
    "docs",
    "**/node_modules",
    "**/.npmrc",
    "**/.netrc",
    "**/*.p12",
    "**/id_*",
)
"""The plan's list (PR 13, zara m3) and zara's PR 13 review (N6), verbatim in the file."""

HAZARD_PARTS: Final = frozenset({"node_modules", ".git", ".venv", "__pycache__"})


def hazard(path: str) -> bool:
    """A path that must never enter, judged without the ignore file."""
    parts = path.split("/")
    return (
        any(part.startswith(".env") for part in parts)
        or not HAZARD_PARTS.isdisjoint(parts)
        or parts[0] in {"evals", "docs"}
        or path.endswith((".pem", ".key", ".p12"))
        or parts[-1] in {".npmrc", ".netrc"}
        or parts[-1].startswith("id_")
    )


def needed(path: str) -> bool:
    return (
        path in NEEDED_FILES
        or path.startswith(NEEDED_FOLDERS)
        or MANIFEST.fullmatch(path) is not None
    )


def git_paths(*args: str) -> list[str]:
    # Fixed arguments, no shell (S603, S607: git from PATH, as CI's checkout has it).
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", *args],  # noqa: S607
        capture_output=True,
        check=True,
        timeout=60,
    )
    return [path for path in done.stdout.decode("utf-8").split("\0") if path]


@pytest.fixture(scope="module")
def rules() -> list[Rule]:
    return read_rules(IGNORE_FILE.read_text("utf-8"))


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    paths = git_paths()
    assert "apps/api/pyproject.toml" in paths  # the positive control: a real listing
    return paths


# ── The real file list ──────────────────────────────────────────────────────────────────────


def test_every_tracked_file_that_enters_is_needed_and_safe(
    rules: list[Rule], tracked: list[str]
) -> None:
    entering = [path for path in tracked if in_context(rules, path)]
    assert entering  # the positive control: the build has inputs
    assert [path for path in entering if not needed(path)] == []
    assert [path for path in entering if hazard(path)] == []


def test_every_file_the_dockerfile_copies_enters(rules: list[Rule], tracked: list[str]) -> None:
    copied = [path for path in tracked if needed(path) and not hazard(path)]
    assert set(copied) >= NEEDED_FILES
    for folder in NEEDED_FOLDERS:
        assert any(path.startswith(folder) for path in copied), folder
    assert [path for path in copied if not in_context(rules, path)] == []


def test_only_the_corpus_manifests_enter(rules: list[Rule], tracked: list[str]) -> None:
    corpus = [path for path in tracked if path.startswith("data/sample/")]
    manifests = [path for path in corpus if MANIFEST.fullmatch(path)]
    documents = [path for path in corpus if not MANIFEST.fullmatch(path)]

    assert manifests and documents  # both kinds exist, so both checks below look at something
    assert [path for path in manifests if not in_context(rules, path)] == []
    assert [path for path in documents if in_context(rules, path)] == []


PLANTED: Final = (
    ".env",
    ".env.local",
    "apps/api/.env",
    "apps/api/.env.example",
    "apps/api/src/vectapilot_api/.env",
    "apps/api/migrations/.env.production",
    "apps/web/.env.local",
    "apps/web/src/widget/.env",
    "data/widget/.env",
    "data/sample/paws-and-co/.env",
    "apps/web/node_modules/next/package.json",
    "apps/web/src/node_modules/left-pad/index.js",
    "node_modules/.package-lock.json",
    ".git/config",
    ".git",
    "apps/web/.git",
    "evals/datasets/support_qa/v0/questions.jsonl",
    "docs/adr/0021-deploy-and-ci-evals.md",
    "apps/api/.venv/bin/python",
    "apps/api/src/vectapilot_api/__pycache__/main.cpython-312.pyc",
    "apps/web/.next/cache/webpack/x.pack",
    "apps/web/out/index.html",
    "apps/web/out-ui/widget.html",
    "apps/web/src/server.pem",
    "data/safety/signing.key",
    "apps/web/.npmrc",
    "apps/web/src/.npmrc",
    ".netrc",
    "apps/api/src/vectapilot_api/.netrc",
    "data/widget/client.p12",
    "apps/web/public/id_ed25519",
    "data/sandbox/paws-and-co/id_rsa.pub",
    "apps/api/tests/conftest.py",
    "packages/mcp_server/pyproject.toml",
    "infra/compose.yaml",
    ".github/workflows/ci.yml",
    ".claude/agents/sofia-frontend.md",
)
"""Paths that must stay out whether or not they exist here: `.env` files planted inside folders
that do enter (only the `**/.env*` line keeps those out), dependencies, history, datasets, docs,
a virtualenv, build output, key files, the API's tests and the MCP server (ADR 0016 decision 8)."""


@pytest.mark.parametrize("path", PLANTED)
def test_a_planted_hazard_stays_out(rules: list[Rule], path: str) -> None:
    assert not in_context(rules, path)


def test_untracked_files_on_this_machine_stay_out_or_are_needed(rules: list[Rule]) -> None:
    """Ignored and untracked paths of this checkout: a `.env` symlink, `node_modules`, `.venv`,
    caches. A folder git lists as `name/` is checked as itself and as a file inside it."""
    found = git_paths("--others", "--ignored", "--exclude-standard", "--directory")
    found += git_paths("--others", "--exclude-standard")
    entering: list[str] = []
    for listed in found:
        path = listed.rstrip("/")
        for candidate in (path, f"{path}/probe") if listed.endswith("/") else (path,):
            if in_context(rules, candidate):
                entering.append(candidate)
    assert [path for path in entering if hazard(path) or not needed(path)] == []


def test_the_plans_never_in_lines_come_after_every_reinclude() -> None:
    lines = [line.strip() for line in IGNORE_FILE.read_text("utf-8").splitlines()]
    reincludes = [index for index, line in enumerate(lines) if line.startswith("!")]

    assert reincludes
    for never_in in NEVER_IN_LINES:
        assert never_in in lines, never_in
        assert lines.index(never_in) > max(reincludes), never_in


def test_the_file_starts_by_excluding_everything(rules: list[Rule]) -> None:
    assert rules[0] == Rule("*", reinclude=False)


# ── The matcher against Docker's documented behaviour ───────────────────────────────────────


@pytest.mark.parametrize(
    ("patterns", "path", "enters"),
    [
        # docs.docker.com, "Build context", .dockerignore examples
        (["*/temp*"], "somedir/temporary.txt", False),
        (["*/temp*"], "somedir/temp", False),
        (["*/temp*"], "temp", True),
        (["*/*/temp*"], "somedir/subdir/temporary.txt", False),
        (["*/*/temp*"], "somedir/temporary.txt", True),
        (["temp?"], "tempa", False),
        (["temp?"], "temp", True),
        (["**/*.go"], "a/b/c.go", False),
        (["**/*.go"], "c.go", False),
        (["*.md", "!README.md"], "README.md", True),
        (["*.md", "!README.md"], "CHANGES.md", False),
        (["*.md", "README-secret.md", "!README*.md"], "README-secret.md", True),
        (["*.md", "!README*.md", "README-secret.md"], "README-secret.md", False),
        # a line matches a parent folder, and the last matching line decides
        (["docs"], "docs/adr/x.md", False),
        (["*"], "apps/web/package.json", False),
        (["*", "!apps/web"], "apps/web/package.json", True),
        (["*", "!apps/web", "**/node_modules"], "apps/web/node_modules/a/b.js", False),
        (["*", "!data/sample/*/manifest.json"], "data/sample/x/manifest.json", True),
        (["*", "!data/sample/*/manifest.json"], "data/sample/x/faq.md", False),
        (["*", "!data/sample/*/manifest.json"], "data/sample/x/y/manifest.json", False),
        # `**/` also matches at the top; `*` and `?` never cross a folder
        (["**/.env*"], ".env", False),
        (["**/.env*"], "a/b/.env.local", False),
        (["**/.env*"], "a/env", True),
        (["**/node_modules"], "node_modules", False),
        (["*.json"], "a/b.json", True),
        # a leading slash is dropped, `.` is literal, comments and blank lines are skipped
        (["/docs"], "docs/x", False),
        (["a.b"], "aXb", True),
        (["# docs", "", "  "], "docs/x", True),
        (["a/**"], "a/b/c", False),
        (["a/**"], "ab", True),
    ],
)
def test_the_matcher_follows_docker(patterns: list[str], path: str, enters: bool) -> None:
    assert in_context(read_rules("\n".join(patterns)), path) is enters


@pytest.mark.parametrize(
    ("pattern", "kind"),
    [
        ("docs", Kind.EXACT),
        ("a/**", Kind.PREFIX),
        ("**/node_modules", Kind.SUFFIX),
        ("**/.env*", Kind.REGEXP),
        ("a/**/b", Kind.REGEXP),
    ],
)
def test_the_matcher_picks_gos_match_kind(pattern: str, kind: Kind) -> None:
    assert compile_pattern(pattern)[0] is kind


def test_a_lone_bang_is_refused_as_docker_does() -> None:
    with pytest.raises(ValueError, match="illegal exclusion pattern"):
        read_rules("*\n!\n")
