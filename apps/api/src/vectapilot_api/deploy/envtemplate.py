"""The committed per-environment env template, `deploy/env/<environment>.env` (M10 PR 8; ananya M4).

**Why it exists now.** The knowledge-base commands (`python -m vectapilot_api.kb`) must embed with
exactly the model the deployed API searches with: a mismatch (for example a provider's full model
against its lite one) makes every search raise `ReindexRequired`, which the widget turns into a
silent hand-off. So they read provider, model and dimension from the environment's committed
template, never from the local `Settings` or `.env` of the machine they run on. PR 14's
`deploy-plan` will validate the same file against the platform spec and extend it; until then this
module defines the **minimal format** [proposal, M10 PR 8], and only `staging.env` exists
(production's is PR 14's, with D4's key decision).

**The format.** UTF-8 text, one `NAME=value` per line; blank lines and lines starting with `#` are
ignored. No quotes, no spaces around `=`, no `export`, no variable expansion:

- `NAME` is `VECTAPILOT_` and capitals, digits or `_`, each name once, and **one of
  `ALLOWED_NAMES`** (zara's PR 8 review, S1): the environment, the three embedding settings,
  the staff surface's origin and (M10 PR 15) the two session-creation windows. PR 14's
  `deploy-plan` widens the list on purpose, name by name; until then any other name is refused,
  so a credential under an unexpected name (`..._DSN`, `..._APIKEY`, a webhook with a secret
  path) cannot be committed here;
- `value` is plain: letters, digits and `._:/+-`, at most 200 characters (no space, quote, `$`,
  backslash or `@`, so no shell can expand it and no credential-shaped URL fits);
- **non-secret settings only**, a second layer under the list: a name ending in `_URL`, `_KEY`,
  `_PASSWORD`, `_SECRET` or `_TOKEN` is refused even if a later list allows it;
- `VECTAPILOT_ENVIRONMENT` is present and names the file's own environment.

**Read from HEAD** (`committed_template`, `llm_cli.read_head_file`): the committed bytes, never the
working copy's, so an uncommitted edit cannot change what a command embeds with or which origin a
staff link names. (Which commit HEAD is, against the deployed one, is PR 14's to pin.) Every error
names the file, the line number and the rule, never a value (R7).
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from pydantic import TypeAdapter, ValidationError

from vectapilot_api.embeddings.base import EmbeddingSpec
from vectapilot_api.embeddings.catalog import (
    EmbeddingCatalog,
    EmbeddingCatalogError,
    EmbeddingsProvider,
)
from vectapilot_api.llm_cli import GitError, GitInfo, read_git, read_head_file

TEMPLATE_DIR: Final = PurePosixPath("deploy", "env")
"""Relative to the repository root."""
NAME: Final = re.compile(r"VECTAPILOT_[A-Z0-9_]+")
VALUE: Final = re.compile(r"[A-Za-z0-9._:/+-]{0,200}")
SECRET_SUFFIXES: Final = ("_URL", "_KEY", "_PASSWORD", "_SECRET", "_TOKEN")
MAX_TEMPLATE_BYTES: Final = 64 * 1024
_PROVIDER: Final = TypeAdapter[EmbeddingsProvider](EmbeddingsProvider)

ENVIRONMENT: Final = "VECTAPILOT_ENVIRONMENT"
EMBEDDINGS_PROVIDER: Final = "VECTAPILOT_EMBEDDINGS_PROVIDER"
EMBEDDINGS_MODEL: Final = "VECTAPILOT_EMBEDDINGS_MODEL"
EMBEDDINGS_DIMENSION: Final = "VECTAPILOT_EMBEDDINGS_DIMENSION"
EMBEDDING_NAMES: Final = (EMBEDDINGS_PROVIDER, EMBEDDINGS_MODEL, EMBEDDINGS_DIMENSION)
"""All three are required in a template a command embeds from: nothing falls back to a default."""
STAFF_PUBLIC_ORIGIN: Final = "VECTAPILOT_STAFF_PUBLIC_ORIGIN"
"""The staff surface's https origin, which a staff login link names (`staff issue-link`, zara's PR
8 review, S6). Named for the staff surface because PR 9 splits the origins; no template sets it
yet (PR 14 writes the real one), so `issue-link` is refused on a deployed environment until then."""
SESSION_LIMIT_CLIENT: Final = "VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE"
SESSION_LIMIT_BUSINESS: Final = "VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE"
SESSION_LIMIT_NAMES: Final = (SESSION_LIMIT_CLIENT, SESSION_LIMIT_BUSINESS)
"""M10 PR 15 (zara's review, S2): the session-creation windows (`Settings.session_limit_client_
per_minute`, `session_limit_business_per_minute`) the deploy smoke's client-window check reads, from
the same committed file PR 14 renders the platform spec from, so the number the smoke probes is
the number the stack runs (D18 requires both explicitly on a deployed environment)."""
ALLOWED_NAMES: Final = frozenset(
    {ENVIRONMENT, *EMBEDDING_NAMES, STAFF_PUBLIC_ORIGIN, *SESSION_LIMIT_NAMES}
)
"""Every name a template may hold (module docstring). Widened by PR 14, on purpose."""


class TemplateError(ValueError):
    """The template cannot be used. Fixed text: the file, a line number and the rule."""


def template_path(environment: str) -> PurePosixPath:
    return TEMPLATE_DIR / f"{environment}.env"


@dataclass(frozen=True)
class EnvTemplate:
    environment: str
    values: Mapping[str, str]


def parse_template(data: bytes, *, environment: str) -> EnvTemplate:
    """`data` as `environment`'s template (module docstring), or `TemplateError`."""
    where = str(template_path(environment))
    if len(data) > MAX_TEMPLATE_BYTES:
        raise TemplateError(f"{where} is larger than {MAX_TEMPLATE_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise TemplateError(f"{where} is not UTF-8") from None
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not NAME.fullmatch(name):
            raise TemplateError(f"{where}:{number}: not a NAME=value line with a VECTAPILOT_ name")
        if name.endswith(SECRET_SUFFIXES):
            raise TemplateError(
                f"{where}:{number}: {name} looks like a secret; a template holds non-secret"
                " settings only"
            )
        if name not in ALLOWED_NAMES:
            raise TemplateError(
                f"{where}:{number}: {name} is not a name a template may hold yet (PR 14 widens"
                " the list on purpose)"
            )
        if not VALUE.fullmatch(value):
            raise TemplateError(f"{where}:{number}: {name}'s value is not plain text")
        if name in values:
            raise TemplateError(f"{where}:{number}: {name} is set twice")
        values[name] = value
    if values.get(ENVIRONMENT) != environment:
        raise TemplateError(f"{where}: {ENVIRONMENT} must name this file's environment")
    return EnvTemplate(environment, values)


def committed_template(
    environment: str,
    *,
    git: Callable[[], GitInfo] = read_git,
    head_file: Callable[[Path, PurePosixPath], bytes | None] = read_head_file,
) -> bytes | None:
    """`deploy/env/<environment>.env` as committed in HEAD, byte for byte, or None (no such file,
    or no repository here, or no git)."""
    try:
        root = git().root
    except (GitError, OSError):
        return None
    return head_file(root, template_path(environment))


@dataclass(frozen=True)
class EmbeddingChoice:
    """What a command embeds with: the provider and the catalog's spec for the model."""

    provider: EmbeddingsProvider
    spec: EmbeddingSpec


def embedding_choice(template: EnvTemplate, catalog: EmbeddingCatalog) -> EmbeddingChoice:
    """The template's provider, model and dimension, resolved by the catalog. `TemplateError` when
    one is missing or the catalog refuses them."""
    where = str(template_path(template.environment))
    missing = [name for name in EMBEDDING_NAMES if name not in template.values]
    if missing:
        raise TemplateError(f"{where}: {', '.join(missing)} must be set (no default is assumed)")
    try:
        provider = _PROVIDER.validate_python(template.values[EMBEDDINGS_PROVIDER])
    except ValidationError:
        raise TemplateError(
            f"{where}: {EMBEDDINGS_PROVIDER} is not a provider of the catalog"
        ) from None
    dimension = template.values[EMBEDDINGS_DIMENSION]
    if not dimension.isdigit():
        raise TemplateError(f"{where}: {EMBEDDINGS_DIMENSION} is not a whole number")
    try:
        spec = catalog.resolve(provider, template.values[EMBEDDINGS_MODEL], int(dimension))
    except EmbeddingCatalogError as error:
        raise TemplateError(f"{where}: {error}") from None
    return EmbeddingChoice(provider, spec)
