"""Each business's retention from its own configuration file (M10 PR 11; rule 9, M9 D4 (a), M9
close-out item 4).

**Files** (rule 9): `<retention_config_dir>/businesses/<business_id>.json`, each

    {"business_id": "...", "span_retention_days": 14, "call_retention_days": 90,
     "m11_window_open": false}

(`RetentionFile`, every key required, no other key, no key twice, strict JSON types). Spans are
`trace_spans`;
calls are `llm_calls`, `embedding_calls` and `trace_drops` (`trace.rows.Retention`'s two fields).
Days are whole numbers from 1 to 90 (`trace.rows.RETENTION_DAYS`, the migrations' CHECKs). A README
and dot-files are skipped; anything else in the folder is refused, as the cache and widget folders'
loaders do. Errors name the file and the location, never a value.

**What a file changes.** The trace writer stamps each new row with its business's days
(`retention_days`; the database derives `expires_at`), so a changed file applies to rows written
after the next start, never to rows already stored. The staff metrics route's `retention` window
reads the span days. Turns and ratings keep their column default (90 days): the widget store
sets none (a known gap since M9, now a question for shesha).

**One function** (`load_retention`): `create_app` builds it once and puts it on `app.state`; the
trace writer and the metrics route both receive that very object
(`tests/staff/test_metrics.py` pins it). Without a folder it is `trace.rows.default_retention`
(D4 (a)'s defaults for every business), allowed only in `RETENTION_DEFAULT_ENVIRONMENTS`
(`Settings.require_deployed_settings` refuses a deployed API without it). A business without a
file gets the defaults in local, test and ci; on any other environment every business of the
corpus manifests needs its file (`require_complete`), so a deployed business always states its
own values and whether an M11 window is open.

**Every file names a configured business** (`require_known`): a file named after a business no
corpus manifest configures is refused (a typo would otherwise apply nobody's retention). The
businesses come from the manifests (`deploy.preflight.manifest_businesses`), never from the
`businesses` table, which is FORCE RLS.

**`m11_window_open`**: true while an M11 measurement window is open for the business (M9 open
question 10, answered 2026-12-07: nobody purges across an open M11 window). The scheduled purge
skips that business and says so (`retention.purge`). The API does not read it.

**The hold fails closed** (zara S1, M10 PR 11 review): a purge reads the folder through
`purge_files`, which requires the folder, the corpus and a file for every configured business in
every environment, local included: a business whose file is missing could be in an open window
nobody can see, so the purge refuses instead of guessing. The API may still run on the days'
defaults locally (`checked_files`). The owner's purges (`trace purge`, `staff purge-handoffs`,
local, test and ci) read the hold too when a folder is set (`hold_refusal`).
"""

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vectapilot_api.config import RETENTION_DEFAULT_ENVIRONMENTS
from vectapilot_api.db import InvalidBusinessId, parse_business_id
from vectapilot_api.deploy.preflight import manifest_businesses
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.config import describe_validation_error
from vectapilot_api.trace.rows import (
    DEFAULT_RETENTION,
    Retention,
    RetentionFor,
    default_retention,
)

if TYPE_CHECKING:
    from vectapilot_api.config import Settings

BUSINESSES: Final = "businesses"
README: Final = "README.md"
JSON_SUFFIX: Final = ".json"
MAX_FILE_BYTES: Final = 4 * 1024
"""A bound, not a measurement: a retention file is four keys."""
FOLDER: Final = "the retention configuration folder (VECTAPILOT_RETENTION_CONFIG_DIR)"

Days = Annotated[int, Field(ge=1, le=90)]
"""Whole days from 1 to 90 (`trace.rows.RETENTION_DAYS`, a test compares)."""

INCOMPLETE: Final = (
    "{count} configured business(es) have no retention file: every business of the corpus"
    " manifests needs businesses/<business_id>.json here (M10 PR 11, rule 9)"
)
"""Fixed text with a count, never which businesses (R7)."""
PURGE_NEEDS_FOLDER: Final = (
    f"a purge needs {FOLDER} in every environment: without each business's file its M11 hold"
    " cannot be read (M10 PR 11)"
)
PURGE_NEEDS_CORPUS: Final = (
    "a purge needs corpus_dir (VECTAPILOT_CORPUS_DIR): the corpus manifests name the businesses"
)
HELD: Final = (
    "an M11 measurement window is open for this business (its retention file says"
    " m11_window_open): nothing purged"
)
DUPLICATE_KEY: Final = "a key appears twice"
NOT_JSON: Final = "not valid JSON"


class RetentionConfigError(ValueError):
    """The retention folder cannot be used. The message names the file and the rule, never a
    value."""


class RetentionFile(BaseModel):
    """One business's retention file (module docstring)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    business_id: BusinessId
    span_retention_days: Days
    call_retention_days: Days
    m11_window_open: bool

    def retention(self) -> Retention:
        return Retention(spans=self.span_retention_days, calls=self.call_retention_days)


RetentionFiles = Mapping[BusinessId, RetentionFile]


def _read(path: Path, where: str) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        raise RetentionConfigError(f"{where} cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise RetentionConfigError(f"{where} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise RetentionConfigError(f"{where} is not UTF-8") from None


class _DuplicateKey(ValueError):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """`json.loads`' `object_pairs_hook`: a key twice is refused, never silently the last one
    (zara N1: `"m11_window_open": true, ..., "m11_window_open": false` would read as false)."""
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise _DuplicateKey
        found[key] = value
    return found


def parse_retention_file(text: str, where: str) -> RetentionFile:
    """Duplicate keys refused while parsing, then a strict validation of the object."""
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except _DuplicateKey:
        detail = DUPLICATE_KEY
    except ValueError:  # json.JSONDecodeError; its text quotes the document, so never shown
        detail = NOT_JSON
    else:
        try:
            return RetentionFile.model_validate(data, strict=True)
        except ValidationError as error:
            detail = describe_validation_error(error)
    raise RetentionConfigError(f"{where} is not a valid retention file: {detail}")


def read_retention_dir(directory: Path) -> RetentionFiles:
    """Every business file in the folder, validated (module docstring)."""
    if not directory.is_dir():
        raise RetentionConfigError(f"{FOLDER} is missing")
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(".") or (entry.name == README and entry.is_file()):
            continue
        if entry.name != BUSINESSES or not entry.is_dir():
            raise RetentionConfigError(
                f"unexpected entry {entry.name!r} in the retention configuration folder"
            )
    folder = directory / BUSINESSES
    if not folder.is_dir():
        raise RetentionConfigError(f"the retention configuration folder has no {BUSINESSES} folder")
    found: dict[BusinessId, RetentionFile] = {}
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_file() or entry.suffix != JSON_SUFFIX:
            raise RetentionConfigError(f"unexpected entry {entry.name!r} in {BUSINESSES}/")
        where = f"{BUSINESSES}/{entry.name}"
        try:
            business_id = parse_business_id(entry.stem)
        except InvalidBusinessId:
            raise RetentionConfigError(
                f"{where}: the file is not named after a business id"
            ) from None
        file = parse_retention_file(_read(entry, where), where)
        if file.business_id != business_id:
            raise RetentionConfigError(f"{where} names a different business_id")
        found[business_id] = file
    return MappingProxyType(found)


def configured_businesses(corpus_dir: Path) -> tuple[str, ...]:
    """The businesses of the corpus manifests (`manifest_businesses`), as a
    `RetentionConfigError` when the corpus cannot be read (its text names files and rules)."""
    try:
        return manifest_businesses(corpus_dir)
    except (CorpusError, OSError) as error:
        message = f"the corpus folder cannot be read for retention ({type(error).__name__})"
        if isinstance(error, CorpusError):
            message = f"{message}: {error}"
    raise RetentionConfigError(message)


def require_known(files: RetentionFiles, businesses: Collection[str]) -> None:
    """Every file names a business of the corpus manifests (module docstring)."""
    for business_id in sorted(files):
        if business_id not in businesses:
            raise RetentionConfigError(
                f"{BUSINESSES}/{business_id}{JSON_SUFFIX} names a business no corpus manifest"
                " configures"
            )


def require_complete(files: RetentionFiles, businesses: Collection[str]) -> None:
    """Every business of the corpus manifests has its file (the API outside
    `RETENTION_DEFAULT_ENVIRONMENTS`; every purge, everywhere)."""
    if missing := sum(1 for business_id in businesses if business_id not in files):
        raise RetentionConfigError(INCOMPLETE.format(count=missing))


def retention_for(files: RetentionFiles) -> RetentionFor:
    """The one `RetentionFor` over `files`: a business's own values, D4 (a)'s defaults for a
    business without a file. Each `Retention` is built (and checked) here, once."""
    table = MappingProxyType({business_id: file.retention() for business_id, file in files.items()})

    def retention(business_id: str) -> Retention:
        return table.get(business_id, DEFAULT_RETENTION)

    return retention


def checked_files(
    directory: Path | None, corpus_dir: Path | None, environment: str
) -> RetentionFiles:
    """The folder read and checked against the corpus for `environment` (module docstring): no
    folder is allowed (and reads as no files) only in `RETENTION_DEFAULT_ENVIRONMENTS`; with one,
    `corpus_dir` is required, every file names a configured business, and outside those
    environments every configured business has its file."""
    defaults_allowed = environment in RETENTION_DEFAULT_ENVIRONMENTS
    if directory is None:
        if defaults_allowed:
            return MappingProxyType({})
        raise RetentionConfigError(f"{FOLDER} is required outside local, test and ci")
    if corpus_dir is None:
        raise RetentionConfigError(
            "corpus_dir (VECTAPILOT_CORPUS_DIR) is required with the retention folder"
        )
    files = read_retention_dir(directory)
    businesses = configured_businesses(corpus_dir)
    require_known(files, businesses)
    if not defaults_allowed:
        require_complete(files, businesses)
    return files


def purge_files(
    directory: Path | None, corpus_dir: Path | None
) -> tuple[RetentionFiles, tuple[str, ...]]:
    """The folder as a purge reads it (module docstring, "The hold fails closed"): the folder and
    the corpus required, every file naming a configured business, every configured business with
    its file, in every environment. The files, and the businesses of the manifests."""
    if directory is None:
        raise RetentionConfigError(PURGE_NEEDS_FOLDER)
    if corpus_dir is None:
        raise RetentionConfigError(PURGE_NEEDS_CORPUS)
    files = read_retention_dir(directory)
    businesses = configured_businesses(corpus_dir)
    require_known(files, businesses)
    require_complete(files, businesses)
    return files, businesses


def hold_refusal(directory: Path | None, corpus_dir: Path | None, business_id: str) -> str | None:
    """For the owner's purges (local, test and ci): without a folder, None (they read no
    configuration, as before); with one, the folder read as `purge_files` reads it, and a refusal
    (fixed text) when the folder cannot be used or `business_id`'s window is open. A business no
    manifest configures any more has no file and is not held: its rows must still expire."""
    if directory is None:
        return None
    try:
        files, _ = purge_files(directory, corpus_dir)
    except RetentionConfigError as problem:
        return str(problem)
    file = files.get(business_id)
    return HELD if file is not None and file.m11_window_open else None


def load_retention(settings: "Settings") -> RetentionFor:
    """`create_app`'s entry (module docstring): `default_retention` itself without a folder (in
    `RETENTION_DEFAULT_ENVIRONMENTS`), else `retention_for` over the checked files.
    `RetentionConfigError` stops startup."""
    if settings.retention_config_dir is None and (
        settings.environment in RETENTION_DEFAULT_ENVIRONMENTS
    ):
        return default_retention
    files = checked_files(settings.retention_config_dir, settings.corpus_dir, settings.environment)
    return retention_for(files)
