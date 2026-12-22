"""The interpreter a measurement ran on, recorded in its run metadata (ledger N18 (B)).

shesha decided on 2026-12-22 not to wait for M3's measurement window (D3) before moving the
local run, CI and the images from CPython 3.12.15 to 3.12.16. Instead every eval harness's run
metadata records `platform.python_version()`, so any measured number states its interpreter.

The rules, the same in every harness (`evalrun` with its latency report, `intenteval` with its
`model.json`, `tooleval`, `extracteval`, `convoeval`, `redteam` and the `vectapilot-llm`
measurement CLI; convoeval names it `driver_python_version`, because the API it measures runs in
another process whose interpreter it cannot see, zara's S2):

- **Recorded when the run is written, never when it is read.** A run's writer sets the field
  from `running_python()`. Re-scoring (`summarize`, `scripts/rescore_gate.py`) reads it from
  `run.json`, so a committed run re-scores byte for byte under any interpreter.
- **Never in a fingerprint, a verdict or a ledger.** It describes the run and decides nothing:
  two runs that differ only in their interpreter keep one config fingerprint, so "test once per
  config" still counts them together, and the note states the interpreter of each number.
- **Absent, not null, for a run written before ledger N18 (B).** The field is optional and left
  out of the dump when absent (`exclude_if`). An older run.json still parses and dumps to the
  same bytes, and its summary has no Python line (`python_line` gives None): a summary written
  before this change re-scores byte for byte too.
"""

import platform
import re
from typing import Annotated, Final

from pydantic import Field

PYTHON_RELEASE: Final = r"^[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?\+?$"
"""`platform.python_version()`'s shape: `3.12.16`, a pre-release such as `3.15.0rc1`, or a
development build's trailing `+`. Nothing else (a path, a build string) can enter run.json."""


def _absent(value: object) -> bool:
    return value is None


PythonVersion = Annotated[str | None, Field(pattern=PYTHON_RELEASE, exclude_if=_absent)]
"""A run model's `python_version` field: set by the run's writer, left out of the dump when
absent (a run written before ledger N18 (B)). Declared as `python_version: PythonVersion = None`."""


def running_python() -> str:
    """The release of the interpreter running now, for a run's writer only (never a reader)."""
    version = platform.python_version()
    if re.fullmatch(PYTHON_RELEASE, version) is None:
        raise ValueError(f"platform.python_version() gave {version!r}, not a release")
    return version


def python_line(version: str | None) -> str | None:
    """The summaries' text for the field: `Python 3.12.16`, or None (no line) when the run did
    not record it."""
    return None if version is None else f"Python {version}"
