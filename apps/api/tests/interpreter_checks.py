"""TEST-ONLY checks that a harness records its interpreter (ledger N18 (B), `interpreter.py`).

Each harness's own tests call these on a run folder its real dry-run path wrote:

- `assert_recorded`: run.json (or `model.json`) holds `platform.python_version()` and every
  summary named states it.
- `assert_rescored_from_run_json`: `summarize` reads the release from run.json, never from the
  interpreter that re-scores: the same run.json gives the same bytes; another release in run.json
  is the one shown; and with the key removed (a run written before ledger N18 (B)) every summary
  is the original without its Python line, so a committed older run re-scores byte for byte.
"""

import json
import platform
import re
from collections.abc import Callable
from pathlib import Path
from typing import Final

OTHER_RELEASE: Final = "3.11.9"
"""A release no test runs on, written into run.json to show where the summary reads from."""


KEY: Final = "python_version"
"""The field's name in run.json and summary.json; convoeval's is `driver_python_version` (zara's
S2: the driver's interpreter, not the measured API's)."""


def python_mentions(text: str, version: str, key: str = KEY) -> list[str]:
    """The lines that state `version` as the interpreter: a `Python 3.12.16` line or a
    `| Python | 3.12.16 |` table row, or a JSON `"<key>": "3.12.16"`."""
    pattern = re.compile(
        rf"(\bPython\b[ |]+{re.escape(version)}\b)|(\"{key}\": \"{re.escape(version)}\")"
    )
    return [line for line in text.splitlines() if pattern.search(line)]


def assert_recorded(
    folder: Path, summaries: tuple[str, ...], record: str = "run.json", key: str = KEY
) -> None:
    running = platform.python_version()
    assert json.loads((folder / record).read_text("utf-8"))[key] == running
    for name in summaries:
        assert python_mentions((folder / name).read_text("utf-8"), running, key), name


def _drop_python_lines(text: str, key: str) -> str:
    kept = [
        line
        for line in text.splitlines(keepends=True)
        if not python_mentions(line, platform.python_version(), key)
    ]
    return "".join(kept)


def _without_key(value: object, key: str) -> object:
    if isinstance(value, dict):
        return {k: _without_key(v, key) for k, v in value.items() if k != key}
    if isinstance(value, list):
        return [_without_key(v, key) for v in value]
    return value


def assert_rescored_from_run_json(
    folder: Path,
    summaries: tuple[str, ...],
    summarize: Callable[[], int],
    *,
    ok: frozenset[int] = frozenset({0}),
    key: str = KEY,
) -> None:
    run_json = folder / "run.json"
    original_run = run_json.read_bytes()
    before = {name: (folder / name).read_bytes() for name in summaries}
    running = platform.python_version()

    # The same run.json: the same bytes (what the re-score gate compares).
    assert summarize() in ok
    assert {name: (folder / name).read_bytes() for name in summaries} == before

    # Another release recorded: that one is shown, never the one re-scoring.
    data = json.loads(original_run)
    data[key] = OTHER_RELEASE
    run_json.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    assert summarize() in ok
    for name in summaries:
        text = (folder / name).read_text("utf-8")
        assert python_mentions(text, OTHER_RELEASE, key), name
        assert not python_mentions(text, running, key), name

    # No key (a run written before ledger N18 (B)): the summaries without their Python line.
    del data[key]
    run_json.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    assert summarize() in ok
    for name in summaries:
        text = (folder / name).read_text("utf-8")
        old = before[name].decode("utf-8")
        assert key not in text and not re.search(r"\bPython\b[ |]+[0-9]", text)
        if name.endswith(".json"):
            assert json.loads(text) == _without_key(json.loads(old), key), name
        else:
            assert text == _drop_python_lines(old, key), name

    run_json.write_bytes(original_run)
