"""The deploy image's contents (M10 PR 13; ADR 0021 decision 2, D5; ADR 0016 decision 8).

Run INSIDE the built image, by its own Python and as its default user, so it sees exactly what
ships (CI's `deploy image` job pipes this file in; nothing is mounted):

    docker run --rm -i --network none --entrypoint python IMAGE -I - < scripts/deploy_image_check.py

Standard library only: the image has no test tools. Fails on any of:
- running as root, or as a user other than `--user` (the image's `USER app`);
- a missing product page (`ui/widget.html`, `ui/staff.html`), or no static assets under
  `ui/_next/static/`;
- a missing or empty configuration folder (`data/sandbox`, `data/extraction`, `data/safety`,
  `data/widget`, `data/retention`), or a missing `alembic.ini` or `migrations/env.py` (the release
  task's);
- under `data/sample/`, anything but `<business_id>/manifest.json`, or no manifest at all (the
  documents never ship: they are ingested from shesha's machine, M10 PR 8);
- anywhere under the root: a name starting with `.env` or `id_`, a `node_modules`, `.git`,
  `.npmrc` or `.netrc` entry, or a key file (`*.pem`, `*.key`, `*.p12`);
- any entry under the root not owned by `--owner-uid` (root), or writable by the current user;
- a symbolic link under the root that resolves outside it, or to nothing; the one exception is
  the virtualenv's interpreter links (`.venv/bin/python*`), whose target must be owned by
  `--owner-uid` and not writable (zara's PR 13 review, N7);
- `mcp`, `vectapilot_mcp`, classic `httpx`, `httpcore`, `sse_starlette` or `pip` importable (the
  MCP SDK and its transport stay out of the API's image, ADR 0016 decision 8; no installer at
  runtime, N3), or `vectapilot_api` not importable (the positive control: this runs in the app's
  own environment);
- pip still installed in the base interpreter (`--base-prefix`, default `sys.base_prefix`): the
  virtualenv never sees the base's packages, so "not importable" alone would pass with it there.

Output: relative paths and module names only, never a file's contents. The last line is exactly
`deploy image check: holds` (exit 0) or `deploy image check: refused` (exit 1); CI requires the
former. `--root`, `--user`, `--owner-uid` and `--base-prefix` exist for the unit tests' fake tree
(tests/deploy/test_image_check.py); CI uses the defaults.
"""

import argparse
import importlib.util
import os
import pwd
import stat
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

HOLDS: Final = "deploy image check: holds"
REFUSED: Final = "deploy image check: refused"

REQUIRED_FILES: Final = (
    "ui/widget.html",
    "ui/staff.html",
    "alembic.ini",
    "migrations/env.py",
)
"""The widget page and the dashboard (ADR 0019 decision 4: `/widget/{id}` serves `widget.html`,
`/staff/` serves `staff.html`), and the release task's migration entry point."""
REQUIRED_TREES: Final = (
    "ui/_next/static",
    "data/sandbox",
    "data/extraction",
    "data/safety",
    "data/widget",
    "data/retention",
)
"""Folders that must hold at least one file: the pages' assets and the configuration folders."""
SAMPLE: Final = "data/sample"
MANIFEST: Final = "manifest.json"

KEPT_OUT_MODULES: Final = ("mcp", "vectapilot_mcp", "httpx", "httpcore", "sse_starlette", "pip")
"""ADR 0016 decision 8: the MCP SDK, the MCP server's own package, classic httpx and its
transport, and the SDK's SSE server (as tests/test_mcp_isolation.py, plus `vectapilot_mcp`); and
pip, no installer at runtime (N3)."""
REQUIRED_MODULES: Final = ("vectapilot_api",)

FORBIDDEN_NAMES: Final = frozenset({"node_modules", ".git", ".npmrc", ".netrc"})
FORBIDDEN_SUFFIXES: Final = (".pem", ".key", ".p12")
KEY_PREFIX: Final = "id_"
"""SSH keys' names (`id_rsa`, `id_ed25519`, ...), as the root .dockerignore's `**/id_*` (N6)."""
INTERPRETER_LINKS: Final = (".venv", "bin")
"""The virtualenv's `python*` links point at the base interpreter outside the root (N7)."""


def walk(root: Path) -> Iterator[Path]:
    """Every entry under `root` (itself excluded), symbolic links listed but never followed."""
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        for name in [*dirs, *sorted(files)]:
            yield Path(folder) / name


def user_problems(expected: str) -> list[str]:
    uid = os.geteuid()
    if uid == 0:
        return ["runs as root (uid 0)"]
    name = pwd.getpwuid(uid).pw_name
    return [] if name == expected else [f"runs as {name!r}, not {expected!r}"]


def layout_problems(root: Path) -> list[str]:
    problems = [f"{name}: missing" for name in REQUIRED_FILES if not (root / name).is_file()]
    for name in REQUIRED_TREES:
        folder = root / name
        if not folder.is_dir():
            problems.append(f"{name}/: missing")
        elif not any(path.is_file() for path in walk(folder)):
            problems.append(f"{name}/: holds no file")
    sample = root / SAMPLE
    manifests = 0
    if not sample.is_dir():
        problems.append(f"{SAMPLE}/: missing")
    else:
        for path in walk(sample):
            parts = path.relative_to(sample).parts
            if len(parts) == 1 and path.is_dir() and not path.is_symlink():
                continue  # a business folder
            if len(parts) == 2 and parts[1] == MANIFEST and path.is_file():
                manifests += 1
                continue
            problems.append(f"{SAMPLE}/{'/'.join(parts)}: not a business manifest")
        if manifests == 0:
            problems.append(f"{SAMPLE}/: no <business_id>/{MANIFEST}")
    return problems


def hazard_problems(root: Path) -> list[str]:
    problems: list[str] = []
    for path in walk(root):
        name = path.name
        if name.startswith(".env"):
            problems.append(f"{path.relative_to(root)}: an environment file")
        elif name in FORBIDDEN_NAMES:
            problems.append(f"{path.relative_to(root)}: must not ship")
        elif name.endswith(FORBIDDEN_SUFFIXES) or name.startswith(KEY_PREFIX):
            problems.append(f"{path.relative_to(root)}: a key file")
    return problems


def link_problems(root: Path, owner_uid: int) -> list[str]:
    """No symbolic link leads out of the root, except the interpreter links (to a target owned
    by `owner_uid` and not writable). Targets inside the root are checked where they live."""
    problems: list[str] = []
    real_root = Path(os.path.realpath(root))
    for path in walk(root):
        if not path.is_symlink():
            continue
        shown = path.relative_to(root)
        target = Path(os.path.realpath(path))
        if not target.exists():
            problems.append(f"{shown}: a link to nothing")
        elif shown.parent.parts == INTERPRETER_LINKS and shown.name.startswith("python"):
            info = target.stat()
            if info.st_uid != owner_uid or os.access(target, os.W_OK):
                problems.append(f"{shown}: an interpreter link to a target not owned read-only")
        elif not target.is_relative_to(real_root):
            problems.append(f"{shown}: a link out of the root")
    return problems


def ownership_problems(root: Path, owner_uid: int) -> list[str]:
    """Owned by `owner_uid` and not writable by this process, the root folder included. A
    symbolic link's own owner is checked (lstat); its target is checked where it lives."""
    problems: list[str] = []
    for path in [root, *walk(root)]:
        shown = "." if path == root else str(path.relative_to(root))
        info = path.lstat()
        if info.st_uid != owner_uid:
            problems.append(f"{shown}: owned by uid {info.st_uid}, not {owner_uid}")
        if not stat.S_ISLNK(info.st_mode) and os.access(path, os.W_OK):
            problems.append(f"{shown}: writable by the running user")
    return problems


def module_problems() -> list[str]:
    importlib.invalidate_caches()
    problems = [
        f"{name}: importable (must stay out of the image)"
        for name in KEPT_OUT_MODULES
        if importlib.util.find_spec(name) is not None
    ]
    problems += [
        f"{name}: not importable (is this the app's environment?)"
        for name in REQUIRED_MODULES
        if importlib.util.find_spec(name) is None
    ]
    return problems


def base_pip_problems(base_prefix: Path) -> list[str]:
    """pip in the base interpreter's own install (N3: the Dockerfile uninstalls it)."""
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    problems = []
    if (base_prefix / "lib" / version / "site-packages" / "pip").exists():
        problems.append(f"pip: installed in the base interpreter ({base_prefix})")
    bin_dir = base_prefix / "bin"
    if bin_dir.is_dir() and any(path.name.startswith("pip") for path in bin_dir.iterdir()):
        problems.append(f"pip: a pip command in {bin_dir}")
    return problems


def problems_of(root: Path, user: str, owner_uid: int, base_prefix: Path) -> list[str]:
    if not root.is_dir():
        return [f"{root}: not a folder"]
    return [
        *user_problems(user),
        *layout_problems(root),
        *hazard_problems(root),
        *ownership_problems(root, owner_uid),
        *link_problems(root, owner_uid),
        *module_problems(),
        *base_pip_problems(base_prefix),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the deploy image's contents.")
    parser.add_argument("--root", type=Path, default=Path("/app"))
    parser.add_argument("--user", default="app")
    parser.add_argument("--owner-uid", type=int, default=0)
    parser.add_argument("--base-prefix", type=Path, default=Path(sys.base_prefix))
    args = parser.parse_args(argv)
    problems = problems_of(args.root, args.user, args.owner_uid, args.base_prefix)
    for problem in problems:
        print(f"- {problem}")
    print(REFUSED if problems else HOLDS)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
