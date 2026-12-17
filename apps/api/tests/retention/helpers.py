"""Folders for the retention tests (M10 PR 11): a corpus of manifests and a retention folder, built
from the committed samples so every file is one the loaders really accept."""

import json
import shutil
from pathlib import Path
from typing import Any, Final

from tests.tools.helpers import CORPUS_DIR, REPO_ROOT

RETENTION_DIR: Final = REPO_ROOT / "data" / "retention"
SAMPLE_BUSINESSES: Final = ("paws-and-co", "sunrise-clinic")


def corpus_copy(destination: Path, *, drop: str | None = None) -> Path:
    """The sample corpus's manifests only (no document is read here), optionally without one."""
    for business_id in SAMPLE_BUSINESSES:
        if business_id == drop:
            continue
        folder = destination / business_id
        folder.mkdir(parents=True)
        shutil.copy(CORPUS_DIR / business_id / "manifest.json", folder / "manifest.json")
    return destination


def retention_file(business_id: str, **changes: Any) -> dict[str, Any]:
    return {
        "business_id": business_id,
        "span_retention_days": 14,
        "call_retention_days": 90,
        "m11_window_open": False,
    } | changes


def retention_copy(destination: Path, files: dict[str, dict[str, Any]] | None = None) -> Path:
    """A retention folder: the committed sample, or exactly `files` (name -> content)."""
    if files is None:
        shutil.copytree(RETENTION_DIR, destination)
        return destination
    folder = destination / "businesses"
    folder.mkdir(parents=True)
    for business_id, content in files.items():
        (folder / f"{business_id}.json").write_text(json.dumps(content), "utf-8")
    return destination
