"""scripts/deploy_image_check.py against a fake image tree (M10 PR 13). Unit, no Docker.

CI runs the check inside the real image as `app`, with root as the owner. Here the tree is built
in a temporary folder owned by the test's user and made read-only, so `--owner-uid` is that
user's id: each test plants one problem and the check must name it. Without a red proof per rule,
a check that looked at nothing would pass the real image too.
"""

import getpass
import importlib
import os
import platform
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from scripts.deploy_image_check import (
    HOLDS,
    INFO,
    KEPT_OUT_MODULES,
    REFUSED,
    interpreter_problems,
    library_lines,
    main,
)

pytestmark = pytest.mark.skipif(
    os.geteuid() == 0, reason="root may write anything: the read-only check cannot be shown"
)


def write(path: Path, text: str = "{}") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def build_tree(root: Path) -> None:
    """The image's /app as the Dockerfile lays it out, minus the virtualenv."""
    for name in ("ui/widget.html", "ui/staff.html", "ui/staff/login.html"):
        write(root / name, "<html></html>")
    write(root / "ui/_next/static/chunks/app.js", "")
    write(root / "alembic.ini", "[alembic]")
    write(root / "migrations/env.py", "")
    for folder in ("sandbox", "extraction", "safety", "widget", "retention"):
        write(root / "data" / folder / "businesses" / "shop.json")
    write(root / "data/sample/shop/manifest.json")
    write(root / "data/sample/clinic/manifest.json")


def entries(root: Path) -> Iterator[tuple[Path, bool]]:
    """(path, is a folder) under `root`, symbolic links left out: `chmod` follows a link, so it
    would change the target, possibly outside the tree."""
    for folder, dirs, files in os.walk(root):
        for name in dirs:
            if not (Path(folder) / name).is_symlink():
                yield Path(folder) / name, True
        for name in files:
            if not (Path(folder) / name).is_symlink():
                yield Path(folder) / name, False


def read_only(root: Path) -> None:
    for path, folder in list(entries(root)):
        path.chmod(0o555 if folder else 0o444)
    root.chmod(0o555)


def writable_again(root: Path) -> None:
    root.chmod(0o755)
    for parent, dirs, _ in os.walk(root):
        for name in dirs:
            if not (Path(parent) / name).is_symlink():
                (Path(parent) / name).chmod(0o755)
    for path, is_folder in list(entries(root)):
        path.chmod(0o755 if is_folder else 0o644)


@pytest.fixture
def tree(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "app"
    build_tree(root)
    (tmp_path / "base").mkdir()  # a base interpreter's prefix without pip (N3)
    yield root
    writable_again(root)


def base_of(root: Path) -> Path:
    return root.parent / "base"


THIS_PYTHON: Final = platform.python_version()
"""The interpreter running these tests, as the fake image's (the check reads the real one)."""


def check(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    user: str | None = None,
    python_version: str = THIS_PYTHON,
) -> list[str]:
    code = main(
        [
            *("--root", str(root), "--user", user or getpass.getuser()),
            *("--owner-uid", str(os.getuid()), "--base-prefix", str(base_of(root))),
            *("--python-version", python_version),
        ]
    )
    lines = capsys.readouterr().out.splitlines()
    assert code == (0 if lines[-1] == HOLDS else 1)
    return [line for line in lines if not line.startswith(INFO)]  # tested on their own below


def test_a_complete_read_only_tree_holds(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    read_only(tree)
    assert check(tree, capsys) == [HOLDS]


@pytest.mark.parametrize(
    ("planted", "problem"),
    [
        ("data/widget/.env", "data/widget/.env: an environment file"),
        ("ui/.env.production", "ui/.env.production: an environment file"),
        ("ui/node_modules/next/package.json", "ui/node_modules: must not ship"),
        (".git/config", ".git: must not ship"),
        ("data/safety/signing.key", "data/safety/signing.key: a key file"),
        ("data/safety/client.p12", "data/safety/client.p12: a key file"),
        ("ui/id_ed25519", "ui/id_ed25519: a key file"),
        ("migrations/.npmrc", "migrations/.npmrc: must not ship"),
        (".netrc", ".netrc: must not ship"),
        ("data/sample/shop/faq.md", "data/sample/shop/faq.md: not a business manifest"),
        ("data/sample/README.md", "data/sample/README.md: not a business manifest"),
        ("data/sample/shop/docs/manifest.json", "data/sample/shop/docs: not a business manifest"),
    ],
)
def test_a_planted_file_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str], planted: str, problem: str
) -> None:
    write(tree / planted)
    read_only(tree)
    lines = check(tree, capsys)

    assert f"- {problem}" in lines
    assert lines[-1] == REFUSED


@pytest.mark.parametrize(
    ("removed", "problem"),
    [
        ("ui/widget.html", "ui/widget.html: missing"),
        ("ui/staff.html", "ui/staff.html: missing"),
        ("migrations/env.py", "migrations/env.py: missing"),
        ("data/safety/businesses/shop.json", "data/safety/: holds no file"),
        ("ui/_next/static/chunks/app.js", "ui/_next/static/: holds no file"),
    ],
)
def test_a_missing_file_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str], removed: str, problem: str
) -> None:
    (tree / removed).unlink()
    read_only(tree)
    assert f"- {problem}" in check(tree, capsys)


def test_a_corpus_without_manifests_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for business in ("shop", "clinic"):
        (tree / "data/sample" / business / "manifest.json").unlink()
    read_only(tree)
    assert "- data/sample/: no <business_id>/manifest.json" in check(tree, capsys)


def test_a_writable_file_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    read_only(tree)
    (tree / "ui/widget.html").chmod(0o644)
    assert "- ui/widget.html: writable by the running user" in check(tree, capsys)


def test_a_writable_folder_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    read_only(tree)
    (tree / "data/widget").chmod(0o755)
    assert "- data/widget: writable by the running user" in check(tree, capsys)


def test_another_owner_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    read_only(tree)
    code = main(
        [
            *("--root", str(tree), "--user", getpass.getuser(), "--owner-uid", "0"),
            *("--base-prefix", str(base_of(tree)), "--python-version", THIS_PYTHON),
        ]
    )
    lines = capsys.readouterr().out.splitlines()

    assert code == 1
    assert f"- .: owned by uid {os.getuid()}, not 0" in lines


def test_running_as_root_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The image's `USER app` dropped: the process is uid 0, refused by uid, not only by name."""
    read_only(tree)
    monkeypatch.setattr("scripts.deploy_image_check.os.geteuid", lambda: 0)
    assert "- runs as root (uid 0)" in check(tree, capsys)


def test_another_user_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    read_only(tree)
    lines = check(tree, capsys, user="app-that-is-not-me")
    assert f"- runs as {getpass.getuser()!r}, not 'app-that-is-not-me'" in lines


@pytest.mark.parametrize("module", KEPT_OUT_MODULES)
def test_an_importable_kept_out_module_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path, module: str
) -> None:
    """ADR 0016 decision 8: a planted package of that name on the path must be found."""
    site = tmp_path / "site"
    write(site / module / "__init__.py", "")
    read_only(tree)
    sys.path.insert(0, str(site))
    try:
        importlib.invalidate_caches()
        lines = check(tree, capsys)
    finally:
        sys.path.remove(str(site))
        importlib.invalidate_caches()

    assert f"- {module}: importable (must stay out of the image)" in lines


def test_the_kept_out_list_covers_the_mcp_server_and_the_sdk() -> None:
    assert {"mcp", "vectapilot_mcp", "httpx"} <= set(KEPT_OUT_MODULES)


def test_a_root_that_is_not_a_folder_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--root", str(tmp_path / "absent"), "--python-version", THIS_PYTHON]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == REFUSED


# ── The interpreter's version (ledger N18) ──────────────────────────────────────────────────


def test_another_python_patch_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A digest whose interpreter is not its tag's version (or a tag bumped without its digest)."""
    read_only(tree)
    lines = check(tree, capsys, python_version="3.12.3")
    assert f"- Python {THIS_PYTHON} runs in the image, not 3.12.3 (ledger N18)" in lines
    assert lines[-1] == REFUSED


@pytest.mark.parametrize("expected", ["", "3.12", "3.12.15 ", ">=3.12", "3.12.15rc1", "v3.12.15"])
def test_a_python_version_that_is_not_one_release_is_refused(expected: str) -> None:
    """CI's `sed` finding no tag gives "": refused, never read as "any version"."""
    assert interpreter_problems(expected, running="3.12.15") == [
        f"--python-version {expected!r}: not one exact version such as 3.12.15"
    ]


@pytest.mark.parametrize(
    ("running", "expected", "problems"),
    [
        ("3.12.15", "3.12.15", []),
        ("3.12.16", "3.12.15", ["Python 3.12.16 runs in the image, not 3.12.15 (ledger N18)"]),
        ("3.12.15", "3.12.1", ["Python 3.12.15 runs in the image, not 3.12.1 (ledger N18)"]),
        ("3.13.15", "3.12.15", ["Python 3.13.15 runs in the image, not 3.12.15 (ledger N18)"]),
    ],
)
def test_the_interpreter_must_be_exactly_the_expected_release(
    running: str, expected: str, problems: list[str]
) -> None:
    """Exact string equality: no prefix match (3.12.1 is not 3.12.15) and no minor-only match."""
    assert interpreter_problems(expected, running=running) == problems


def test_the_library_lines_come_first_and_the_verdict_stays_last(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S3 (zara): information above everything, the exact verdict still the last line (CI greps
    it), whether the check holds or refuses."""
    read_only(tree)
    for python_version, verdict in ((THIS_PYTHON, HOLDS), ("3.12.3", REFUSED)):
        main(
            [
                *("--root", str(tree), "--user", getpass.getuser()),
                *("--owner-uid", str(os.getuid()), "--base-prefix", str(base_of(tree))),
                *("--python-version", python_version),
            ]
        )
        lines = capsys.readouterr().out.splitlines()
        infos = [line for line in lines if line.startswith(INFO)]

        assert lines[: len(infos)] == infos == library_lines()
        assert lines[-1] == verdict
        assert [line for line in lines[len(infos) : -1] if not line.startswith("- ")] == []


def test_the_library_lines_name_the_interpreter_and_three_libraries() -> None:
    import pyexpat
    import sqlite3
    import ssl

    assert library_lines() == [
        f"info: python: {THIS_PYTHON}",
        f"info: openssl: {ssl.OPENSSL_VERSION}",
        f"info: expat: {pyexpat.EXPAT_VERSION}",
        f"info: sqlite: {sqlite3.sqlite_version}",
    ]


def test_a_missing_library_is_information_not_a_problem(
    tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An image without `_sqlite3` still gets its verdict from the rules, not from this line."""
    real = importlib.import_module

    def without_sqlite(name: str, package: str | None = None) -> object:
        if name == "sqlite3":
            raise ImportError(name)
        return real(name, package)

    monkeypatch.setattr("scripts.deploy_image_check.importlib.import_module", without_sqlite)
    read_only(tree)
    assert "info: sqlite: not importable" in library_lines()
    assert check(tree, capsys) == [HOLDS]


def test_the_python_version_argument_is_required(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Left out, argparse stops with exit 2 and no verdict line: CI's step fails."""
    with pytest.raises(SystemExit) as stopped:
        main(["--root", str(tmp_path)])
    assert stopped.value.code == 2
    assert "--python-version" in capsys.readouterr().err


def test_the_read_only_helper_really_removes_write_access(tree: Path) -> None:
    read_only(tree)
    mode = (tree / "ui/widget.html").stat().st_mode
    assert not mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)


# ── Links (N7) and pip in the base interpreter (N3) ─────────────────────────────────────────


def test_a_link_inside_the_root_holds(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "ui/index.html").symlink_to("widget.html")
    read_only(tree)
    assert check(tree, capsys) == [HOLDS]


def test_a_link_out_of_the_root_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    outside = tree.parent / "outside.txt"
    write(outside)
    (tree / "ui/escape.html").symlink_to(outside)
    read_only(tree)
    assert "- ui/escape.html: a link out of the root" in check(tree, capsys)


def test_a_link_to_nothing_is_refused(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tree / "data/widget/gone.json").symlink_to(tree.parent / "absent.json")
    read_only(tree)
    assert "- data/widget/gone.json: a link to nothing" in check(tree, capsys)


def interpreter(tree: Path, mode: int) -> Path:
    """`.venv/bin/python3` linked to a base interpreter outside the root, with `mode`."""
    target = tree.parent / "base-bin" / "python3.12"
    write(target, "")
    target.chmod(mode)
    link = tree / ".venv/bin/python3"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    return target


def test_the_interpreter_link_to_a_read_only_target_holds(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = interpreter(tree, 0o555)
    read_only(tree)
    try:
        assert check(tree, capsys) == [HOLDS]
    finally:
        target.chmod(0o755)


def test_the_interpreter_link_to_a_writable_target_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    interpreter(tree, 0o755)
    read_only(tree)
    lines = check(tree, capsys)
    assert "- .venv/bin/python3: an interpreter link to a target not owned read-only" in lines


def test_only_the_venv_bin_python_links_are_exempt(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = interpreter(tree, 0o555)
    (tree / "ui/python").symlink_to(target)
    read_only(tree)
    try:
        assert "- ui/python: a link out of the root" in check(tree, capsys)
    finally:
        target.chmod(0o755)


@pytest.mark.parametrize(
    ("planted", "problem"),
    [
        ("lib/python{v}/site-packages/pip/__init__.py", "pip: installed in the base interpreter"),
        ("bin/pip3", "pip: a pip command in"),
    ],
)
def test_pip_in_the_base_interpreter_is_refused(
    tree: Path, capsys: pytest.CaptureFixture[str], planted: str, problem: str
) -> None:
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    write(base_of(tree) / planted.format(v=version), "")
    read_only(tree)
    lines = check(tree, capsys)

    assert any(line.startswith(f"- {problem}") for line in lines), lines
    assert lines[-1] == REFUSED


def test_the_kept_out_list_holds_pip() -> None:
    assert "pip" in KEPT_OUT_MODULES
