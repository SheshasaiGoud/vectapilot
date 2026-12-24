"""The committed per-environment env template, `deploy/env/<environment>.env` (M10 PR 8; ananya M4).

**Why it exists now.** The knowledge-base commands (`python -m vectapilot_api.kb`) must embed with
exactly the model the deployed API searches with: a mismatch (for example a provider's full model
against its lite one) makes every search raise `ReindexRequired`, which the widget turns into a
silent hand-off. So they read provider, model and dimension from the environment's committed
template, never from the local `Settings` or `.env` of the machine they run on. PR 14a's
`deploy plan` (`make plan-deploy`) validates the same file against the API's startup rules, and
PR 14b renders the platform spec from it; this module defines the **minimal format** [proposal,
M10 PR 8], kept as it is by shesha's D-c (a) (2026-12-23), and only `staging.env` exists
(production's is PR 14's, with D4's key decision).

**The format.** UTF-8 text, one `NAME=value` per line; blank lines and lines starting with `#` are
ignored. No quotes, no spaces around `=`, no `export`, no variable expansion:

- `NAME` is `VECTAPILOT_` and capitals, digits or `_`, each name once, and **one of
  `ALLOWED_NAMES`** (zara's PR 8 review, S1): the environment, the three embedding settings,
  the staff surface's origin, (M10 PR 15) the two session-creation windows, (ledger N11) the
  database CA's pin and (M10 PR 14b, name by name, each one routed to the spec's components by
  `appspec.TEMPLATE_ROUTES`) D18's other limits, D16's sizing and pools, the app role's
  connection limit, the widget's turn bound and D18's hand-off-only acknowledgement. Any other
  name is refused, so a credential under an unexpected name (`..._DSN`, `..._APIKEY`, a webhook
  with a secret path) cannot be committed here;
- `value` is plain: letters, digits and `._:/+-`, at most 200 characters (no space, quote, `$`,
  backslash or `@`, so no shell can expand it and no credential-shaped URL fits); and each name
  PR 14b added has its own grammar (`VALUE_GRAMMARS`, zara's S3 on PR 14b): counts are 1 to 6
  digits, the day's budget dollars with at most two decimals, the acknowledgement `true` or
  `false`, so no word, `nan`, `inf`, sign or exponent fits there (the two session windows keep the
  deploy smoke's own whole-number check);
- **non-secret settings only**, a second layer under the list: a name ending in `_URL`, `_KEY`,
  `_PASSWORD`, `_SECRET` or `_TOKEN` is refused even if a later list allows it;
- `VECTAPILOT_ENVIRONMENT` is present and names the file's own environment;
- `VECTAPILOT_DATABASE_CA_SHA256` (ledger N11), when present, is 64 lowercase hex digits or
  **empty**: empty is how a template says "to verify on the day" (the provider's CA is known only
  once shesha creates the database), so the file still parses for what else it holds, while
  `database_ca_pin` refuses it for every reader that needs the pin. The deployed database check
  (`transport.postgres_root_cert_problem`) reads the pin from the process environment, which PR
  14 renders from this file; empty there, it refuses too.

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
from vectapilot_api.transport import CA_PIN, CA_PIN_VARIABLE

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
DATABASE_CA_SHA256: Final = CA_PIN_VARIABLE
"""Ledger N11: the SHA-256 of the database provider's CA certificate's DER (64 lowercase hex), the
pin every deployed database connection checks `PGSSLROOTCERT`'s file against. Not a secret (a CA
certificate is public). Empty until shesha fills it on the day [to verify on the day; shesha]."""
GUARD_BUDGET: Final = "VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY"
DEPLOYED_LIMIT_NAMES: Final = (
    "VECTAPILOT_GUARD_LIMIT_BUSINESS_PER_MINUTE",
    "VECTAPILOT_GUARD_LIMIT_CUSTOMER_PER_MINUTE",
    GUARD_BUDGET,
    "VECTAPILOT_HANDOFF_POLL_LIMIT_SESSION_PER_MINUTE",
    "VECTAPILOT_HANDOFF_POLL_LIMIT_BUSINESS_PER_MINUTE",
    "VECTAPILOT_STAFF_LOGIN_LIMIT_CLIENT_PER_MINUTE",
    "VECTAPILOT_STAFF_IDLE_TIMEOUT_SECONDS",
)
"""M10 PR 14b: D18 (a)'s limits besides the two session windows above (`config.DEPLOYED_LIMITS`;
a test keeps the two lists equal), which a deployed API refuses to start without."""
DB_API_INSTANCES: Final = "VECTAPILOT_DB_API_INSTANCES"
DB_CONNECTION_BUDGET: Final = "VECTAPILOT_DB_CONNECTION_BUDGET"
SIZING_NAMES: Final = (
    "VECTAPILOT_DB_POOL_SIZE",
    "VECTAPILOT_DB_MAX_OVERFLOW",
    DB_API_INSTANCES,
    DB_CONNECTION_BUDGET,
)
"""M10 PR 14b: D16 (a)'s pools and connection budget (`config.DEPLOYED_SIZING` and the pool sizes
its budget rule binds), PR 6's proposal for PR 14's spec."""
APP_CONNECTION_LIMIT: Final = "VECTAPILOT_APP_CONNECTION_LIMIT"
"""M10 PR 14b: the app role's `CONNECTION LIMIT` that provisioning sets (the release job only;
PR 6's N6: at least the budget plus 2)."""
WIDGET_TURN_BOUND: Final = "VECTAPILOT_WIDGET_TURN_BOUND_SECONDS"
"""M10 PR 14b: the deployed request path's bound (D14 (a)), written out so the spec's timing checks
and the API read one number."""
HEALTH_ACKNOWLEDGED: Final = "VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED"
"""M10 PR 14b: D18 (a)'s acknowledgement that a deployed stack with the router off is hand-off-only
for health businesses ("staging's demo then runs with the acknowledgement, and says so")."""
ALLOWED_NAMES: Final = frozenset(
    {
        ENVIRONMENT,
        *EMBEDDING_NAMES,
        STAFF_PUBLIC_ORIGIN,
        *SESSION_LIMIT_NAMES,
        DATABASE_CA_SHA256,
        *DEPLOYED_LIMIT_NAMES,
        *SIZING_NAMES,
        APP_CONNECTION_LIMIT,
        WIDGET_TURN_BOUND,
        HEALTH_ACKNOWLEDGED,
    }
)
"""Every name a template may hold (module docstring). Widened on purpose, name by name (PR 14b)."""
COUNT: Final = re.compile(r"[0-9]{1,6}")
BUDGET: Final = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,2})?")
FLAG: Final = re.compile(r"true|false")
GRAMMAR_TEXT: Final[Mapping[re.Pattern[str], str]] = {
    COUNT: "a whole number of 1 to 6 digits",
    BUDGET: "dollars with at most two decimals",
    FLAG: "true or false",
}
VALUE_GRAMMARS: Final[Mapping[str, re.Pattern[str]]] = {
    **{name: COUNT for name in DEPLOYED_LIMIT_NAMES if name != GUARD_BUDGET},
    GUARD_BUDGET: BUDGET,
    **{name: COUNT for name in SIZING_NAMES},
    APP_CONNECTION_LIMIT: COUNT,
    WIDGET_TURN_BOUND: COUNT,
    HEALTH_ACKNOWLEDGED: FLAG,
}
"""The value grammar of each name PR 14b added (module docstring; a test keeps the keys equal to
those names). Whole seconds for the turn bound [proposal]: Settings reads a float, the spec's
timing checks whole numbers."""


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
        if (grammar := VALUE_GRAMMARS.get(name)) is not None and not grammar.fullmatch(value):
            raise TemplateError(f"{where}:{number}: {name}'s value must be {GRAMMAR_TEXT[grammar]}")
        if name == DATABASE_CA_SHA256 and value and not CA_PIN.fullmatch(value):
            raise TemplateError(
                f"{where}:{number}: {name} must be 64 lowercase hex digits (a SHA-256"
                " fingerprint), or empty until it is filled on the day"
            )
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


CA_PIN_EMPTY: Final = (
    "{where}: {name} is empty [to verify on the day; shesha]: every database connection on this"
    " environment is refused until it holds the provider's CA fingerprint (M10 ledger N11)"
)
CA_PIN_MISSING: Final = (
    "{where}: {name} must be present, the provider's CA fingerprint (M10 ledger N11)"
)


def database_ca_pin(template: EnvTemplate) -> str:
    """The template's database CA pin (ledger N11), or `TemplateError` when the name is missing or
    its value empty (`parse_template` already refused any other value)."""
    where = str(template_path(template.environment))
    value = template.values.get(DATABASE_CA_SHA256)
    if value is None:
        raise TemplateError(CA_PIN_MISSING.format(where=where, name=DATABASE_CA_SHA256))
    if not value:
        raise TemplateError(CA_PIN_EMPTY.format(where=where, name=DATABASE_CA_SHA256))
    return value
