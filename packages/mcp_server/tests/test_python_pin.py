"""This project's interpreter is the pinned release (ledger N18). Unit.

The MCP server runs the API's code from its path, so it must run the interpreter the API's tests
ran. `.python-version` names one exact release (apps/api/tests/test_python_pin.py checks the two
files are equal and the images follow), and CI's `UV_PYTHON_PREFERENCE: only-managed` makes uv
use exactly that build here. A partial bump fails this test.
"""

import platform
import re
from typing import Final

import pytest

from tests.fakes import REPO_ROOT

PIN: Final = REPO_ROOT / "packages" / "mcp_server" / ".python-version"
PIN_TEXT: Final = re.compile(r"(?P<version>[0-9]+\.[0-9]+\.[0-9]+)\n")


def parse_pin(text: str) -> str:
    match = PIN_TEXT.fullmatch(text)
    assert match is not None, (
        f"packages/mcp_server/.python-version holds {text!r}: write one exact release and a"
        " newline, such as '3.12.15\\n' (ledger N18)"
    )
    return match["version"]


def interpreter_problem(running: str, pin: str) -> str | None:
    if running == pin:
        return None
    return (
        f"Python {running} runs the MCP server's tests, but packages/mcp_server/.python-version"
        f" pins {pin} (ledger N18): run `uv python install {pin}` and `uv sync`, or finish the"
        " bump (CLAUDE.md, Environment)"
    )


def test_the_running_interpreter_is_the_pinned_release() -> None:
    problem = interpreter_problem(platform.python_version(), parse_pin(PIN.read_text("utf-8")))
    assert problem is None, problem


def test_the_message_names_both_releases_and_the_fix() -> None:
    assert interpreter_problem("3.12.15", "3.12.15") is None
    assert interpreter_problem("3.12.3", "3.12.15") == (
        "Python 3.12.3 runs the MCP server's tests, but packages/mcp_server/.python-version pins"
        " 3.12.15 (ledger N18): run `uv python install 3.12.15` and `uv sync`, or finish the bump"
        " (CLAUDE.md, Environment)"
    )


@pytest.mark.parametrize("text", ["3.12\n", "3.12.15", " 3.12.15\n"])
def test_a_pin_that_is_not_one_release_is_refused(text: str) -> None:
    message = (
        f"packages/mcp_server/.python-version holds {text!r}: write one exact release and a"
        " newline, such as '3.12.15\\n' (ledger N18)"
    )
    with pytest.raises(AssertionError, match=re.escape(message)):
        parse_pin(text)
