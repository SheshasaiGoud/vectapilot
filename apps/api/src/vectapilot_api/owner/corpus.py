"""One business's corpus manifest, as the owner commands read it (M10 PR 8; D11 (a)).

Under D11 (a) the commands run from shesha's machine and read `data/sample/<business_id>/` from
shesha's working copy (or `VECTAPILOT_CORPUS_DIR`, or `--corpus-dir`). A business is registered
or ingested only when its own folder holds a valid `manifest.json` that names it (rule 9: a
configured business, never a typo), and `CorpusManifest` itself refuses one that does not say
`"synthetic": true` (R11: synthetic data only on every deployed stack).
"""

from pathlib import Path
from typing import Final

from vectapilot_api.deploy.preflight import MAX_MANIFEST_BYTES
from vectapilot_api.evalset.corpus import (
    CORPUS_MANIFEST_FILE,
    CorpusError,
    CorpusManifest,
    load_corpus_manifest,
)

SAMPLE_CORPUS: Final = Path("data", "sample")
"""The repository's corpus folder, relative to its root."""


def find_corpus_dir(start: Path) -> Path | None:
    """The nearest `data/sample` at or above `start`."""
    for folder in (start.resolve(), *start.resolve().parents):
        if (folder / SAMPLE_CORPUS).is_dir():
            return folder / SAMPLE_CORPUS
    return None


def read_manifest(corpus_dir: Path, business_id: str) -> CorpusManifest:
    """`<corpus_dir>/<business_id>/manifest.json`, validated, naming `business_id`. `CorpusError`
    names the file and the rule, never a value (`evalset.corpus`)."""
    return read_manifest_bytes(corpus_dir, business_id)[0]


def manifest_path(corpus_dir: Path, business_id: str) -> Path:
    return corpus_dir / business_id / CORPUS_MANIFEST_FILE


def read_manifest_bytes(corpus_dir: Path, business_id: str) -> tuple[CorpusManifest, bytes]:
    """`read_manifest`, with the exact bytes it parsed (the KB command compares them with HEAD on
    a deployed environment)."""
    where = f"{business_id}/{CORPUS_MANIFEST_FILE}"
    path = manifest_path(corpus_dir, business_id)
    if not path.is_file():
        raise CorpusError(f"{where} is missing in the corpus folder: only a configured business")
    if path.stat().st_size > MAX_MANIFEST_BYTES:
        raise CorpusError(f"{where} is larger than {MAX_MANIFEST_BYTES} bytes")
    try:
        data = path.read_bytes()
        content = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise CorpusError(f"{where} cannot be read as UTF-8 text") from None
    if len(data) > MAX_MANIFEST_BYTES:
        raise CorpusError(f"{where} is larger than {MAX_MANIFEST_BYTES} bytes")
    manifest = load_corpus_manifest(content, where=where)
    if manifest.business_id != business_id:
        raise CorpusError(f"{where} names another business than its folder")
    return manifest, data
