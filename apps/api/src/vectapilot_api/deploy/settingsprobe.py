"""`deploy plan`'s settings check: the API's own startup rules against a committed template, in a
child process with a clean environment (M10 PR 14a).

**Why a child process.** `Settings` and its startup rules read the process environment directly,
not only their fields: provider keys and TLS variables (`_llm_rules`), uvicorn's proxy trust, the
owner's, purge and restored URLs, `PGSSLROOTCERT` and `~/.postgresql/root.crl`
(`require_deployed_settings`). In the plan's own process those would be the caller's shell, so the
answer would describe the machine, not the deploy. The child gets exactly the environment the plan
builds: since PR 14b each surface's service environment from the rendered platform spec
(`appspec.probe_environments`: its values, these placeholders in its secret slots, a placeholder
origin for `${APP_URL}`, and `PGSSLROOTCERT` a 0444 temporary copy of HEAD's committed database CA
PEM, Q4 (a)), before it the template's values (`probe_environment`, still the refusal table's
fixture), and `HOME=/nonexistent` (so no `root.crl` can exist; ledger N13: never a writable home).
It runs in an empty temporary folder with `python -I` (no `.env`, no `PYTHON*` variable, no
working-directory import), and the plan's process is never changed.

**What it checks**, in `create_app`'s order (`main.py`): `Settings(_env_file=None)` with every field
and model validator, then `require_api_paid_provider_opt_in`, `require_guard_config`,
`require_public_origin`, `require_deployed_settings`, and the embedding catalog's resolution.
The database CA file is read (Q4 (a), decided 2026-12-24 by shesha; zara's S2): the plan hands the
child HEAD's committed PEM as a 0444 temporary copy in `PGSSLROOTCERT`, so the startup rule checks
the pin against that file's DER exactly as the image would (without a committed PEM the copy is
absent and the rule refuses). Not the retention files or anything else under the image's folders:
the platform spec's checks name those paths (PR 14b), and the image holds the files. It prints
one JSON document (`SCHEMA`) and exits 0; any other outcome is "cannot run" in the plan.

**Placeholders, never secrets.** The database and Redis URLs are fixed, invalid-host placeholders
of the deployed form (`ssl=verify-full`, `rediss://` with a password). Messages are the rules'
fixed texts, which name settings, never values (R7); the child's stderr is dropped.
"""

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Final, get_args

from pydantic import ValidationError

from vectapilot_api.config import Settings, Surface
from vectapilot_api.embeddings.catalog import EmbeddingCatalogError, load_embedding_catalog

SCHEMA: Final = "vectapilot.deploy-plan.settings/1"
MODULE: Final = "vectapilot_api.deploy.settingsprobe"
SURFACES: Final[tuple[str, ...]] = get_args(Surface)
PLACEHOLDER_DATABASE_URL: Final = (
    "postgresql+asyncpg://vectapilot_app:placeholder@db.placeholder.invalid:25060/vectapilot"
    "?ssl=verify-full"
)
PLACEHOLDER_REDIS_URL: Final = "rediss://default:placeholder@redis.placeholder.invalid:25061/0"
PLACEHOLDERS: Final[Mapping[str, str]] = {
    "VECTAPILOT_DATABASE_URL": PLACEHOLDER_DATABASE_URL,
    "VECTAPILOT_REDIS_URL": PLACEHOLDER_REDIS_URL,
}
"""The only secrets a deployed API needs that no template may hold, as placeholders."""
HOME: Final = "/nonexistent"
SURFACE_VARIABLE: Final = "VECTAPILOT_SURFACE"
TIMEOUT_SECONDS: Final = 60
MAX_TEXT: Final = 600
"""A rule's text is cut here (they are a few hundred characters at most)."""
RULES: Final = (
    "require_api_paid_provider_opt_in",
    "require_guard_config",
    "require_public_origin",
    "require_deployed_settings",
)
"""`create_app`'s Settings-only startup rules, in its order."""


class ProbeError(Exception):
    """The child did not answer as agreed (the plan cannot run): fixed text."""


@dataclass(frozen=True)
class Problem:
    rule: str
    """`settings` (construction), one of `RULES`, or `embedding catalog`."""
    setting: str
    text: str


def probe_environment(template: Mapping[str, str], surface: str) -> dict[str, str]:
    """The child's whole environment: the template, the placeholders, the surface and `HOME`."""
    return {**template, **PLACEHOLDERS, SURFACE_VARIABLE: surface, "HOME": HOME}


def parse_output(raw: bytes, surface: str) -> list[Problem]:
    """The child's stdout as problems, or `ProbeError` when it is not the agreed document."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProbeError("the settings probe printed no JSON") from None
    if (
        not isinstance(document, dict)
        or document.get("schema") != SCHEMA
        or document.get("surface") != surface
        or not isinstance(document.get("problems"), list)
    ):
        raise ProbeError("the settings probe's JSON is of another schema or surface")
    problems = []
    for item in document["problems"]:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) for key in ("rule", "setting", "text")
        ):
            raise ProbeError("the settings probe's JSON has a malformed problem")
        problems.append(Problem(item["rule"], item["setting"], item["text"][:MAX_TEXT]))
    return problems


Runner = Callable[[Mapping[str, str], str], list[Problem]]


def run_probe(environment: Mapping[str, str], surface: str) -> list[Problem]:
    """Run the child for one surface with exactly `environment` (`probe_environment`)."""
    with tempfile.TemporaryDirectory(prefix="vectapilot-plan-") as empty:
        try:
            # S603: a fixed argument list, no shell; this interpreter, isolated (-I).
            done = subprocess.run(  # noqa: S603
                [sys.executable, "-I", "-m", MODULE],
                env=dict(environment),
                cwd=empty,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ProbeError(f"the settings probe took longer than {TIMEOUT_SECONDS} s") from None
    if done.returncode != 0:
        raise ProbeError(f"the settings probe exited {done.returncode}")
    return parse_output(done.stdout, surface)


# ── The child ───────────────────────────────────────────────────────────────────────────────────


def _problems_of(error: ValidationError, rule: str) -> list[Problem]:
    return [
        Problem(rule, ".".join(str(part) for part in item["loc"]), item["msg"][:MAX_TEXT])
        for item in error.errors(include_input=False, include_url=False)
    ]


def child_problems() -> list[Problem]:
    """What the API's startup would refuse in this process's environment (module docstring)."""
    try:
        settings = Settings(_env_file=None)
    except ValidationError as error:
        return _problems_of(error, "settings")
    problems: list[Problem] = []
    for rule in RULES:
        try:
            getattr(settings, rule)()
        except ValidationError as error:
            problems += _problems_of(error, rule)
    try:
        load_embedding_catalog().resolve(
            settings.embeddings_provider, settings.embeddings_model, settings.embeddings_dimension
        )
    except EmbeddingCatalogError as error:
        problems.append(Problem("embedding catalog", "embeddings_model", str(error)[:MAX_TEXT]))
    return problems


def child_main(environ: Mapping[str, str]) -> int:
    """The child's whole run: one JSON document on stdout, exit 0."""
    document = {
        "schema": SCHEMA,
        "surface": environ.get(SURFACE_VARIABLE, ""),
        "problems": [asdict(problem) for problem in child_problems()],
    }
    sys.stdout.write(json.dumps(document) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover (run as the child; tests call child_main)
    sys.exit(child_main(os.environ))
