"""The DigitalOcean App Platform app specs for a deployed environment, rendered from committed files
(M10 PR 14b; D-b (a), D-c (a), D-d (a), D-e (a), D7 (a), D13 (a), D14 (a), D16 (a), D19 (b);
zara's review and shesha's decisions of 2026-12-24: Q1 (a), Q3 (a), Q4 (a), D-i (b)).

**Inputs** (both read from HEAD by `deploy plan`, from the working tree by `deploy spec --write`):
the env template `deploy/env/<environment>.env` (`envtemplate`: the `VECTAPILOT_` settings) and the
facts file `deploy/spec/<environment>.facts.toml` (`facts`: platform choices and D-c (a)'s three
process variables), plus this module's constants (the image's layout and commands). Standard
library only: no YAML package, no network, no credential.

**Output**: one JSON document (`render_document`, written by `golden_text`) committed as
`deploy/spec/<environment>.spec.json`, the golden. `deploy plan` renders HEAD's inputs again and
refuses when the golden differs by one byte, so the reviewed file is exactly what PR 14d sends.
**JSON, not YAML**: DigitalOcean's app spec reference writes YAML, but its API takes the spec as
`application/json` (`POST /v2/apps`, `PUT /v2/apps/{id}`, `POST /v2/apps/propose`: OpenAPI document,
https://docs.digitalocean.com/reference/api/reference/openapi.json, read 2026-12-24), and Python's
standard library writes JSON but no YAML. The document wraps the specs with what a reviewer needs
(the on-the-day values still empty, D-i's placeholder); PR 14d sends `specs.<surface>` only.

**Two apps** (D7 (a), D1 (a)): `vectapilot-<environment>-widget` (surface `widget`) holds the one
PRE_DEPLOY release job (D-e (a)) and the scheduled purge (D13 (a)); `vectapilot-<environment>-staff`
(surface `staff`) holds none. Each app has one service, `api`, with **no `run_command`** (Q3 (a),
decided 2026-12-24 by shesha; zara's S5): it runs the image's exec-form CMD (`IMAGE_CMD`, a test
keeps it equal to `apps/api/Dockerfile.deploy`'s), so uvicorn is the container's process and gets
the platform's SIGTERM itself, whether or not the platform would run a `run_command` through a
shell [to verify on the day]. That CMD carries no uvicorn flag that would override the environment
(`FORBIDDEN_FLAGS`; `proxy.py`'s blind spot) and runs one process [proposal]. The jobs keep their
commands, `python -P -m …` (zara's N5: no working directory or script folder on `sys.path`): the
release job `RELEASE_COMMANDS[mode]` (PR 14c builds the command; the plan refuses until it
exists), so the document holds the widget app twice: `specs` (deploy mode) and `rollback_specs`
(rollback mode; the staff app is the same in both).

**The image** goes by `@sha256:` digest only, never a tag (S1): `{"registry_type": "GHCR",
"registry", "repository", "digest"}`. The golden carries `PLACEHOLDER_DIGEST`; PR 14d sets the
real one from the verified CI record and refuses the placeholder (`app_problems(..., sent=True)`).

**Secrets** (D-d (a)): the renderer never holds one. Each secret is a slot, `{"key", "scope":
"RUN_TIME", "type": "SECRET"}` with no value, which shesha fills once in DigitalOcean's console and
PR 14d fills on every update by copying the live spec's encrypted value ("If the type is `SECRET`,
the value will be encrypted on first submission. On following submissions, the encrypted value
should be used": OpenAPI `app_variable_definition`). Every variable is component-scoped, never
app-level ("app-level variables are accessible to all components": use-environment-variables
page), so the owner's URL is the release job's alone and the purge role's the two jobs' (R5); no
component is bound to a managed database (a binding injects its URL), so no spec has `databases`.

**The slot contract for PR 14d** (zara's S7): fill a slot only from the live spec's **same app,
same component, same key**, never across components or apps (the release job's owner URL must
never reach a service); **refuse** when the live spec holds a SECRET anywhere that is not one of
the golden's slots, an app-level one included (an owner URL typed into the console at app level
would reach both services); then run `app_problems(..., sent=True)` on exactly the body it sends.
Whether an encrypted value is bound to its app (a value copied to the other app would not decrypt)
is [to verify on the day].

**Static checks** (`spec_problems` on a whole document, `app_problems` on one app's body, so PR 14d
can run them again on what it sends; the plan's PR 14 list and zara's S4: an exact field set per
app, component kind and nested object): run on every rendering by `deploy plan` and by the tests
on mutated documents. Every problem is fixed text naming an app, a component and a key, never a
value.

**The database CA file** (Q4 (a), decided 2026-12-24 by shesha; zara's S2): the provider's CA PEM
is committed as `ca_source_path(environment)` [proposal: the source of D-h (b)(i)'s `COPY` line,
not committed yet], baked into the image at the facts file's `PGSSLROOTCERT`, and the plan's
settings check reads a 0444 temporary copy of HEAD's file in its place (`probe_environments`'s
`root_cert`), so the pin is checked against the file's DER on the machine that runs the plan.
"""

import json
import re
import shlex
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Final, Literal

from vectapilot_api.config import WIDGET_CLIENT_MARGIN_SECONDS
from vectapilot_api.deploy import envtemplate as t
from vectapilot_api.deploy.envtemplate import EnvTemplate, template_path
from vectapilot_api.deploy.facts import (
    FORWARDED_ALLOW_IPS,
    GRACEFUL_SHUTDOWN,
    PGSSLROOTCERT,
    Facts,
    facts_path,
)

Kind = Literal["service", "release", "purge"]
Mode = Literal["deploy", "rollback"]
MODES: Final[tuple[Mode, ...]] = ("deploy", "rollback")
SURFACES: Final = ("widget", "staff")
"""`config.Surface`'s values (a test keeps them equal), in the order PR 14d deploys them (D7 (a):
the app holding the release job first)."""

SPEC_DIR: Final = PurePosixPath("deploy", "spec")
DOCUMENT_SCHEMA: Final = "vectapilot.deploy-spec/1"
PLACEHOLDER_DIGEST: Final = "sha256:" + "0" * 64
"""The golden's digest. Digest-shaped, so the static checks run on it; PR 14d replaces it with
CI's recorded digest and must refuse to send it (`is_placeholder_digest`)."""
DIGEST: Final = re.compile(r"sha256:[0-9a-f]{64}")
"""DigitalOcean writes the digest with its `sha256:` prefix (deploy-from-container-images page)."""
REGISTRY_TYPE: Final = "GHCR"

SERVICE_NAME: Final = "api"
RELEASE_JOB: Final = "release"
PURGE_JOB: Final = "purge"
HTTP_PORT: Final = 8000
"""`Dockerfile.deploy`'s EXPOSE and CMD `--port`. DigitalOcean adds `PORT` with this value unless
the spec sets one (OpenAPI `http_port`); the app never reads it."""
HEALTH_PATH: Final = "/healthz"
"""D14 (a): `/healthz` for the platform's health and liveness checks; `/readyz` only after cutover,
in PR 14d's verify step."""
IMAGE_CMD: Final = (
    "uvicorn",
    "--factory",
    "vectapilot_api.main:create_app",
    "--host",
    "0.0.0.0",  # noqa: S104 (the image's CMD written out to compare, never a bind here)
    "--port",
    str(HTTP_PORT),
)
"""`Dockerfile.deploy`'s exec-form CMD, which every service runs: no service carries a
`run_command` (Q3 (a); a test keeps the two equal and free of `FORBIDDEN_FLAGS`)."""
RELEASE_SUBCOMMAND: Final = "release"
RELEASE_COMMANDS: Final[Mapping[Mode, str]] = {
    mode: f"python -P -m vectapilot_api.deploy {RELEASE_SUBCOMMAND} --mode {mode}" for mode in MODES
}
"""[proposal: the name PR 14c builds, accepted 2026-12-24 by shesha] The release task (plan PR 14
step 2): deploy mode runs the preflight, `alembic upgrade head && vectapilot-db-provision` (its
line must end `; database marked`, N3) and the preflight with `--after-migrate`; rollback mode
runs no upgrade, only the preflight (`--mode rollback`) and provisioning. `-P` (zara's N5): no
working directory or script folder on `sys.path`."""
PURGE_COMMAND: Final = "python -P -m vectapilot_api.retention purge"
FORBIDDEN_FLAGS: Final = (
    "--forwarded-allow-ips",
    "--uds",
    "--fd",
    "--no-proxy-headers",
    "--proxy-headers",
    "--timeout-graceful-shutdown",
    "--workers",
    "--reload",
    "--env-file",
)
"""Flags neither the image's CMD nor a job's command may carry: the first five override the proxy
trust `proxy.py` checks (D19 (b)), the graceful shutdown lives in the environment (D-c (a)), one
uvicorn process per container [proposal] (no `--workers`, no reloader), and no `.env` file is read
on a deployed environment."""

APP_URL_BINDING: Final = "${APP_URL}"
"""DigitalOcean's app-wide bindable "the primary domain in HTTP format" (example
`https://my-domain.com`: use-environment-variables page), substituted at run time [proposal: each
app's `VECTAPILOT_PUBLIC_ORIGIN`; to verify on the day that it is exactly `https://<host>`, no
path or trailing slash, else the API refuses to start]. The only binding a spec may hold."""
PUBLIC_ORIGIN: Final = "VECTAPILOT_PUBLIC_ORIGIN"
SURFACE_VARIABLE: Final = "VECTAPILOT_SURFACE"
TRACE_STORE: Final = ("VECTAPILOT_TRACE_STORE", "on")
"""P1: a deployed API refuses to start without the trace store."""
CORPUS_DIR: Final = ("VECTAPILOT_CORPUS_DIR", "/app/data/sample")
RETENTION_DIR: Final = ("VECTAPILOT_RETENTION_CONFIG_DIR", "/app/data/retention")
IMAGE_LAYOUT: Final = (
    ("VECTAPILOT_TOOLS_CONFIG_DIR", "/app/data/sandbox"),
    CORPUS_DIR,
    ("VECTAPILOT_EXTRACTION_CONFIG_DIR", "/app/data/extraction"),
    ("VECTAPILOT_GUARD_CONFIG_DIR", "/app/data/safety"),
    ("VECTAPILOT_WIDGET_CONFIG_DIR", "/app/data/widget"),
    RETENTION_DIR,
    ("VECTAPILOT_UI_DIR", "/app/ui"),
)
"""`Dockerfile.deploy`'s runtime layout, as `infra/compose.yaml` mounts it (a test reads the
Dockerfile's COPY lines). Both services get all of it [proposal: one layout for both surfaces]."""

DATABASE_URL: Final = "VECTAPILOT_DATABASE_URL"
REDIS_URL: Final = "VECTAPILOT_REDIS_URL"
MIGRATION_URL: Final = "VECTAPILOT_MIGRATION_DATABASE_URL"
PURGE_URL: Final = "VECTAPILOT_PURGE_DATABASE_URL"
RESTORED_URL: Final = "VECTAPILOT_RESTORED_DATABASE_URL"
SECRET_SLOTS: Final[Mapping[Kind, tuple[str, ...]]] = {
    "service": (DATABASE_URL, REDIS_URL),
    "release": (MIGRATION_URL, DATABASE_URL, PURGE_URL),
    "purge": (PURGE_URL,),
}
"""Each component's secrets, as slots (D-d (a)). The release job holds the owner's, the app's and
the purge role's URLs (plan step 2: provisioning sets both roles' passwords); the purge job the
purge role's only (it refuses the others, `retention.cli`); services the app's and Redis's."""
FORBIDDEN_KEYS: Final[Mapping[Kind, frozenset[str]]] = {
    "service": frozenset({MIGRATION_URL, PURGE_URL, RESTORED_URL}),
    "release": frozenset({RESTORED_URL}),
    "purge": frozenset({MIGRATION_URL, DATABASE_URL, RESTORED_URL}),
}
"""R5 and ledger N7 (plan PR 14's static tests), compared in any letter case."""
PROCESS_KEYS: Final[Mapping[Kind, tuple[str, ...]]] = {
    "service": (FORWARDED_ALLOW_IPS, PGSSLROOTCERT, GRACEFUL_SHUTDOWN),
    "release": (PGSSLROOTCERT,),
    "purge": (PGSSLROOTCERT,),
}
"""The only names outside `VECTAPILOT_` a component may hold (D-c (a)). An allowlist: so no spec
sets `HOME` (N13), `WEB_CONCURRENCY` or another `UVICORN_*` variable, `SSL_*`, `OPENSSL_CONF` or
another `PGSSL*` variable (N8, N12), or a `PYTHON*` variable."""
TEMPLATE_ROUTES: Final[Mapping[str, frozenset[Kind]]] = {
    t.ENVIRONMENT: frozenset({"service", "release", "purge"}),
    **{name: frozenset({"service", "release"}) for name in t.EMBEDDING_NAMES},
    t.STAFF_PUBLIC_ORIGIN: frozenset(),
    **{name: frozenset({"service"}) for name in t.SESSION_LIMIT_NAMES},
    t.DATABASE_CA_SHA256: frozenset({"service", "release", "purge"}),
    **{name: frozenset({"service"}) for name in t.DEPLOYED_LIMIT_NAMES},
    **{name: frozenset({"service"}) for name in t.SIZING_NAMES},
    t.APP_CONNECTION_LIMIT: frozenset({"release"}),
    t.WIDGET_TURN_BOUND: frozenset({"service"}),
    t.HEALTH_ACKNOWLEDGED: frozenset({"service"}),
}
"""Which components each template name reaches (a test keeps the keys equal to
`envtemplate.ALLOWED_NAMES`, so widening the template forces a decision here). The staff origin
reaches none: only the owner's `staff issue-link` reads it. The release job carries the API's
embedding settings and corpus folder, or its model check would compare the chunks with another
model than the one the API searches (plan step 2, ananya's PR 7 review, N5)."""

SHUTDOWN_RESERVE_SECONDS: Final = 10
"""[proposal] The app's own shutdown after uvicorn's graceful wait: the trace writer's stop and
final flush, each bounded by `trace_write_timeout_seconds` (2 s by default), and closing the
pools. UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN plus this must fit under the platform's SIGTERM grace."""
PLAIN_VALUE: Final = re.compile(r"[A-Za-z0-9._:/+,-]{0,500}")
"""A rendered value: no `@`, space, quote, `$`, bracket or backslash, so no credential-shaped URL
fits, and neither does an encrypted value read back from a live spec (`EV[1:…]`, as the app spec
reference and the jobs page both show it, read 2026-12-24). A value holding `://` is refused too:
the only URL a GENERAL variable may name is `APP_URL_BINDING`."""
SECRET_SUFFIXES: Final = t.SECRET_SUFFIXES
DI_PLACEHOLDER: Final = (
    "D-i (b), decided 2026-12-24 (shesha): App Platform's alert rules name no failed job (OpenAPI"
    " app_alert_spec_rule, read 2026-12-24: DEPLOYMENT_FAILED and others, no JOB_FAILED), so on"
    " staging shesha checks the purge job's runs by hand once a week (runbook section 8.2); before"
    " production an automatic alert on its exit 1 is required and decided then (an option: zara's"
    " heartbeat, each passed run recording its time and an outside check alerting when the last"
    " one is more than a day old). deploy plan refuses production until it is."
)
PURGE_ROLE_CONNECTIONS: Final = 2
"""The purge role's `CONNECTION LIMIT` provisioning sets (`purge_connection_limit`'s default; a
test keeps them equal): the release job sets no other value."""
OWNER_CONNECTIONS: Final = 1
"""One owner connection beside the roles (the release task or one owner command at a time)."""

ALERTS: Final = ({"rule": "DEPLOYMENT_FAILED"},)
"""[proposal] The app-level alert: a failed deployment. Its destinations (e-mail, Slack) are
[to verify on the day] with `POST /v2/apps/propose` (runbook section 17)."""
APP_FIELDS: Final = frozenset({"name", "region", "alerts", "ingress", "services", "jobs"})
SERVICE_FIELDS: Final = frozenset(
    {
        "name",
        "image",
        "http_port",
        "instance_count",
        "instance_size_slug",
        "health_check",
        "liveness_health_check",
        "termination",
        "envs",
    }
)
"""A service's exact fields (zara's S4): no `run_command` (Q3 (a)), `cors`, `routes`,
`internal_ports`, `log_destinations`, `source_dir`, `github` or any other."""
JOB_FIELDS: Final[Mapping[Kind, frozenset[str]]] = {
    "release": frozenset(
        {"name", "kind", "image", "run_command", "instance_count", "instance_size_slug"}
        | {"termination", "envs"}
    ),
    "purge": frozenset(
        {"name", "kind", "schedule", "image", "run_command", "instance_count"}
        | {"instance_size_slug", "termination", "envs"}
    ),
}
"""Each job's exact fields (zara's S4)."""
IMAGE_FIELDS: Final = frozenset({"registry_type", "registry", "repository", "digest"})
WHOLE: Final = re.compile(r"[0-9]{1,6}")
"""A number in a variable's value: digits only (zara's S3: never a float, `nan` or `inf`)."""


def app_name(environment: str, surface: str) -> str:
    return f"vectapilot-{environment}-{surface}"


def spec_path(environment: str) -> PurePosixPath:
    return SPEC_DIR / f"{environment}.spec.json"


def ca_source_path(environment: str) -> PurePosixPath:
    """[proposal, Q4 (a)] The committed CA PEM: the source of D-h (b)(i)'s `COPY` line and of the
    plan's settings check. `.gitignore` and `.dockerignore` ignore `*.pem`, so committing it (on
    the day) needs a narrow exception for this one path in each."""
    return SPEC_DIR / f"{environment}.database-ca.pem"


def is_placeholder_digest(digest: str) -> bool:
    return digest == PLACEHOLDER_DIGEST


class RenderError(ValueError):
    """The inputs cannot be rendered (fixed text, never a value)."""


@dataclass(frozen=True)
class _Env:
    key: str
    value: str | None
    """None: a SECRET slot."""

    def entry(self) -> dict[str, str]:
        if self.value is None:
            return {"key": self.key, "scope": "RUN_TIME", "type": "SECRET"}
        return {"key": self.key, "value": self.value, "scope": "RUN_TIME", "type": "GENERAL"}


def _template_envs(template: EnvTemplate, kind: Kind) -> list[_Env]:
    envs = []
    for name, value in template.values.items():
        if name not in TEMPLATE_ROUTES:
            raise RenderError(
                f"{template_path(template.environment)}: {name} reaches no component"
                " (appspec.TEMPLATE_ROUTES must route every name the template may hold)"
            )
        if name != t.ENVIRONMENT and kind in TEMPLATE_ROUTES[name]:
            envs.append(_Env(name, value))
    return envs


def _envs(template: EnvTemplate, facts: Facts, kind: Kind, surface: str) -> list[dict[str, str]]:
    environment = template.values.get(t.ENVIRONMENT)
    if environment != template.environment:
        raise RenderError(f"{template_path(template.environment)}: no matching environment")
    envs = [_Env(t.ENVIRONMENT, environment)]
    if kind == "service":
        envs.append(_Env(SURFACE_VARIABLE, surface))
    envs += [_Env(key, None) for key in SECRET_SLOTS[kind]]
    match kind:
        case "service":
            envs.append(_Env(PUBLIC_ORIGIN, APP_URL_BINDING))
            envs += [_Env(key, value) for key, value in IMAGE_LAYOUT]
            envs.append(_Env(*TRACE_STORE))
        case "release":
            envs.append(_Env(*CORPUS_DIR))
        case "purge":
            envs += [_Env(*CORPUS_DIR), _Env(*RETENTION_DIR)]
    envs += _template_envs(template, kind)
    process = {
        FORWARDED_ALLOW_IPS: facts.forwarded_allow_ips,
        PGSSLROOTCERT: facts.pgsslrootcert,
        GRACEFUL_SHUTDOWN: str(facts.graceful_shutdown_seconds),
    }
    envs += [_Env(key, process[key]) for key in PROCESS_KEYS[kind]]
    return [env.entry() for env in envs]


def _image(facts: Facts, digest: str) -> dict[str, str]:
    if not DIGEST.fullmatch(digest):
        raise RenderError("the image digest must be sha256: and 64 lowercase hex digits (S1)")
    return {
        "registry_type": REGISTRY_TYPE,
        "registry": facts.registry,
        "repository": facts.repository,
        "digest": digest,
    }


def _health(facts: Facts, liveness: bool) -> dict[str, object]:
    numbers = asdict(facts.liveness_health_check if liveness else facts.health_check)
    return {"http_path": HEALTH_PATH, "port": HTTP_PORT, **numbers}


def render_app(
    template: EnvTemplate, facts: Facts, surface: str, mode: Mode, digest: str
) -> dict[str, object]:
    """One app's spec (module docstring), as DigitalOcean's API takes it."""
    if surface not in SURFACES:
        raise RenderError(f"{surface!r} is not a surface")
    image = _image(facts, digest)
    service: dict[str, object] = {
        "name": SERVICE_NAME,
        "image": image,
        "http_port": HTTP_PORT,
        "instance_count": facts.instance_count,
        "instance_size_slug": facts.instance_size_slug,
        "health_check": _health(facts, liveness=False),
        "liveness_health_check": _health(facts, liveness=True),
        "termination": {
            "drain_seconds": facts.drain_seconds,
            "grace_period_seconds": facts.grace_period_seconds,
        },
        "envs": _envs(template, facts, "service", surface),
    }
    spec: dict[str, object] = {
        "name": app_name(template.environment, surface),
        "region": facts.region,
        "alerts": [dict(alert) for alert in ALERTS],
        "ingress": {
            "rules": [{"match": {"path": {"prefix": "/"}}, "component": {"name": SERVICE_NAME}}]
        },
        "services": [service],
    }
    if surface == SURFACES[0]:
        spec["jobs"] = [
            {
                "name": RELEASE_JOB,
                "kind": "PRE_DEPLOY",
                "image": image,
                "run_command": RELEASE_COMMANDS[mode],
                "instance_count": 1,
                "instance_size_slug": facts.instance_size_slug,
                "termination": {"grace_period_seconds": facts.release_grace_period_seconds},
                "envs": _envs(template, facts, "release", surface),
            },
            {
                "name": PURGE_JOB,
                "kind": "SCHEDULED",
                "schedule": {"cron": facts.purge_cron, "time_zone": facts.purge_time_zone},
                "image": image,
                "run_command": PURGE_COMMAND,
                "instance_count": 1,
                "instance_size_slug": facts.instance_size_slug,
                "termination": {"grace_period_seconds": facts.purge_grace_period_seconds},
                "envs": _envs(template, facts, "purge", surface),
            },
        ]
    return spec


def render_document(
    template: EnvTemplate, facts: Facts, *, digest: str = PLACEHOLDER_DIGEST
) -> dict[str, object]:
    """The golden's content (module docstring): both apps in deploy mode, the widget app in
    rollback mode, and the notes a reviewer needs."""
    if facts.environment != template.environment:
        raise RenderError("the template and the facts file name different environments")
    environment = template.environment
    return {
        "schema": DOCUMENT_SCHEMA,
        "environment": environment,
        "generated_by": (
            f"vectapilot_api.deploy.appspec from {template_path(environment)} and"
            f" {facts_path(environment)}; never edit by hand: cd apps/api && uv run python -m"
            f" vectapilot_api.deploy spec --environment {environment} --write"
        ),
        "format": (
            "DigitalOcean App Platform app specs as JSON, the body PR 14d sends (POST"
            " /v2/apps/propose, PUT /v2/apps/{id}): specs.<surface> only"
        ),
        "image_digest": ("placeholder" if is_placeholder_digest(digest) else "set")
        + ": PR 14d sets every component's image.digest from the verified ci.yml push run's"
        " record, never a tag (S1), and refuses the placeholder",
        "secret_slots": (
            "type SECRET without a value: shesha sets each once in DigitalOcean's console; PR 14d"
            " copies the live spec's encrypted values into them (D-d (a)); this file never holds"
            " one"
        ),
        "unresolved": list(facts.unresolved),
        "placeholders": {"purge_failure_alert": DI_PLACEHOLDER},
        "specs": {
            surface: render_app(template, facts, surface, "deploy", digest) for surface in SURFACES
        },
        "rollback_specs": {
            SURFACES[0]: render_app(template, facts, SURFACES[0], "rollback", digest),
        },
        "rollback_note": "the staff app's spec is the same in both modes",
    }


def golden_text(document: Mapping[str, object]) -> str:
    """The golden's exact bytes (as text): two-space JSON, ASCII, one final newline."""
    return json.dumps(document, indent=2, ensure_ascii=True) + "\n"


# ── What the settings probe runs on ─────────────────────────────────────────────────────────────


def probe_environments(
    document: Mapping[str, object],
    placeholders: Mapping[str, str],
    home: str,
    *,
    root_cert: str,
) -> dict[str, dict[str, str]]:
    """Each surface's service environment as the API process would see it, for `settingsprobe`:
    the GENERAL values as rendered (an empty on-the-day value stays empty, which the API reads as
    unset), each SECRET slot the probe's placeholder, `APP_URL_BINDING` a placeholder https origin
    on a host that cannot resolve, `PGSSLROOTCERT` `root_cert` (the plan's 0444 temporary copy of
    HEAD's committed CA PEM, Q4 (a): the image's path does not exist where the plan runs) and
    `HOME` the probe's. `RenderError` for any other slot."""
    found: dict[str, dict[str, str]] = {}
    for label, spec, component, kind in components(document):
        if kind != "service" or not label.startswith("specs."):
            continue
        surface = label.removeprefix("specs.")
        environment: dict[str, str] = {}
        for entry in _entries(component):
            key = str(entry.get("key", ""))
            if entry.get("type") == "SECRET":
                if key not in placeholders:
                    raise RenderError(f"{label}: no probe placeholder for the slot {key}")
                environment[key] = placeholders[key]
            elif entry.get("value") == APP_URL_BINDING:
                environment[key] = f"https://{spec.get('name')}.app-url.invalid"
            elif key == PGSSLROOTCERT:
                environment[key] = root_cert
            else:
                environment[key] = str(entry.get("value", ""))
        found[surface] = {**environment, "HOME": home}
    return found


# ── The static checks ───────────────────────────────────────────────────────────────────────────


def _entries(component: Mapping[str, object]) -> list[Mapping[str, object]]:
    envs = component.get("envs")
    if not isinstance(envs, list):
        return []
    return [entry for entry in envs if isinstance(entry, Mapping)]


def _app_components(
    spec: Mapping[str, object],
) -> Iterator[tuple[Mapping[str, object], Kind]]:
    """(component, kind) for every service and job of one app spec."""
    services = spec.get("services")
    for service in services if isinstance(services, list) else []:
        if isinstance(service, Mapping):
            yield service, "service"
    jobs = spec.get("jobs")
    for job in jobs if isinstance(jobs, list) else []:
        if isinstance(job, Mapping):
            yield job, "release" if job.get("name") == RELEASE_JOB else "purge"


def components(
    document: Mapping[str, object],
) -> Iterator[tuple[str, Mapping[str, object], Mapping[str, object], Kind]]:
    """(label, app spec, component, kind) for every service and job of every spec."""
    for group in ("specs", "rollback_specs"):
        specs = document.get(group)
        if not isinstance(specs, Mapping):
            continue
        for surface, spec in specs.items():
            if not isinstance(spec, Mapping):
                continue
            for component, kind in _app_components(spec):
                yield f"{group}.{surface}", spec, component, kind


def _values(component: Mapping[str, object]) -> dict[str, str]:
    return {
        str(e.get("key")): str(e.get("value"))
        for e in _entries(component)
        if e.get("type") == "GENERAL"
    }


def _env_problems(
    where: str, component: Mapping[str, object], kind: Kind, *, sent: bool
) -> list[str]:
    problems = []
    entries = _entries(component)
    envs = component.get("envs")
    if not isinstance(envs, list) or len(entries) != len(envs):
        problems.append(f"{where}: envs must be a list of variables")
    keys = [str(entry.get("key")) for entry in entries]
    if len(set(keys)) != len(keys):
        problems.append(f"{where}: a variable is set twice")
    secrets = []
    for entry in entries:
        key = str(entry.get("key"))
        at = f"{where}: {key}"
        if set(entry) - {"key", "value", "scope", "type"}:
            problems.append(f"{at} has a field other than key, value, scope and type")
        if entry.get("scope") != "RUN_TIME":
            problems.append(f"{at} must be scoped RUN_TIME (an image has no build)")
        if key.upper() in FORBIDDEN_KEYS[kind]:
            problems.append(f"{at} must not be in a {kind} component (R5, ledger N7)")
        if not key.startswith("VECTAPILOT_") and key not in PROCESS_KEYS[kind]:
            problems.append(f"{at} is not a name a {kind} component may hold (D-c (a) allowlist)")
        if entry.get("type") == "SECRET":
            secrets.append(key)
            value = entry.get("value")
            if not sent and "value" in entry:
                problems.append(f"{at} is a SECRET slot and must carry no value (D-d (a))")
            elif sent and (not isinstance(value, str) or not value):
                problems.append(
                    f"{at} is a SECRET slot and must carry the live spec's encrypted value"
                    " (PR 14d, D-d (a))"
                )
            continue
        if entry.get("type") != "GENERAL":
            problems.append(f"{at} must be GENERAL or SECRET")
        if key.endswith(SECRET_SUFFIXES):
            problems.append(f"{at} looks like a secret and must be a SECRET slot (D-d (a))")
        value = entry.get("value")
        binding = kind == "service" and key == PUBLIC_ORIGIN and value == APP_URL_BINDING
        if not isinstance(value, str) or not (binding or PLAIN_VALUE.fullmatch(value)):
            problems.append(f"{at}'s value is not plain text (no '@', space, quote or binding)")
        elif not binding and "://" in value:
            problems.append(f"{at}'s value is a URL; only {APP_URL_BINDING} may name one")
    if secrets != list(SECRET_SLOTS[kind]):
        problems.append(
            f"{where}: its SECRET slots must be exactly {', '.join(SECRET_SLOTS[kind])}"
        )
    return problems


def _command_problems(where: str, command: object, expected: str) -> list[str]:
    if not isinstance(command, str):
        return [f"{where}: run_command must be set"]
    try:
        tokens = shlex.split(command)
    except ValueError:
        return [f"{where}: run_command is not one command"]
    problems = [
        f"{where}: run_command carries {flag} (D19 (b), D-c (a), one process per container)"
        for flag in FORBIDDEN_FLAGS
        if any(token == flag or token.startswith(f"{flag}=") for token in tokens)
    ]
    if tokens != shlex.split(expected):
        problems.append(f"{where}: run_command must be exactly {expected!r}")
    return problems


def _same(found: object, expected: object) -> bool:
    """`found` equals `expected` as JSON text, so `true` never passes for `1`, nor `1.0` for `1`
    (Python's `==` says both do)."""
    try:
        return json.dumps(found, sort_keys=True) == json.dumps(expected, sort_keys=True)
    except (TypeError, ValueError):
        return False


def _number(values: Mapping[str, str], key: str) -> int | None:
    """`values[key]` as a whole number (`WHOLE`), else None (missing, a float, `nan`, a word)."""
    value = values.get(key)
    if value is None or not WHOLE.fullmatch(value):
        return None
    return int(value)


def _field_problems(where: str, component: Mapping[str, object], kind: Kind) -> list[str]:
    """zara's S4: exactly the fields this module renders for `kind` (a service's `run_command`
    has its own message, Q3 (a))."""
    problems = []
    allowed = SERVICE_FIELDS if kind == "service" else JOB_FIELDS[kind]
    if kind == "service" and "run_command" in component:
        problems.append(
            f"{where}: a service must carry no run_command: it runs the image's exec-form CMD,"
            " which gets the platform's SIGTERM itself (Q3 (a), zara's S5)"
        )
    for name in sorted(set(component) - allowed - {"run_command"}):
        problems.append(f"{where}: {name} is not a field a {kind} component may set (S4)")
    for name in sorted(allowed - set(component)):
        problems.append(f"{where}: {name} must be set")
    return problems


def _service_problems(
    where: str, service: Mapping[str, object], facts: Facts, turn_bound: int | None
) -> list[str]:
    problems = []
    if not _same(service.get("http_port"), HTTP_PORT):
        problems.append(f"{where}: http_port must be {HTTP_PORT}, the image's --port")
    for name in ("health_check", "liveness_health_check"):
        check = service.get(name)
        if not isinstance(check, Mapping) or check.get("http_path") != HEALTH_PATH:
            problems.append(f"{where}: {name}.http_path must be {HEALTH_PATH} (D14 (a))")
        elif not _same(check.get("port"), HTTP_PORT):
            problems.append(f"{where}: {name}.port must be {HTTP_PORT}")
        elif not _same(dict(check), _health(facts, liveness=name == "liveness_health_check")):
            problems.append(f"{where}: {name} must be exactly the facts file's fields and numbers")
    termination = service.get("termination")
    expected = {
        "drain_seconds": facts.drain_seconds,
        "grace_period_seconds": facts.grace_period_seconds,
    }
    if not isinstance(termination, Mapping) or not _same(dict(termination), expected):
        problems.append(f"{where}: termination must be exactly the facts file's drain and grace")
    grace = termination.get("grace_period_seconds") if isinstance(termination, Mapping) else None
    graceful = _number(_values(service), GRACEFUL_SHUTDOWN)
    if not isinstance(grace, int) or graceful is None:
        problems.append(
            f"{where}: termination.grace_period_seconds and {GRACEFUL_SHUTDOWN} are set"
        )
    elif graceful + SHUTDOWN_RESERVE_SECONDS > grace:
        problems.append(
            f"{where}: {GRACEFUL_SHUTDOWN} + {SHUTDOWN_RESERVE_SECONDS} s must fit under"
            " termination.grace_period_seconds (D14 (a): shutdown below the platform's grace)"
        )
    if turn_bound is None:
        problems.append(f"{where}: {t.WIDGET_TURN_BOUND} must be set (D14 (a))")
    elif graceful is not None and graceful < turn_bound + WIDGET_CLIENT_MARGIN_SECONDS:
        problems.append(
            f"{where}: {GRACEFUL_SHUTDOWN} must be at least {t.WIDGET_TURN_BOUND} +"
            f" {WIDGET_CLIENT_MARGIN_SECONDS:g} s, so a turn in flight at SIGTERM can answer"
        )
    if (
        turn_bound is not None
        and facts.request_timeout_seconds is not None
        and facts.request_timeout_seconds <= turn_bound + WIDGET_CLIENT_MARGIN_SECONDS
    ):
        problems.append(
            f"{where}: the platform's request timeout must be above {t.WIDGET_TURN_BOUND} +"
            f" {WIDGET_CLIENT_MARGIN_SECONDS:g} s (D14 (a), ledger A7)"
        )
    if not _same(service.get("instance_count"), facts.instance_count):
        problems.append(f"{where}: instance_count must be the facts file's")
    return problems


def _job_problems(
    where: str, job: Mapping[str, object], kind: Kind, template: EnvTemplate, facts: Facts
) -> list[str]:
    problems = []
    if not _same(job.get("instance_count"), 1):
        problems.append(f"{where}: instance_count must be 1")
    grace = {
        "release": facts.release_grace_period_seconds,
        "purge": facts.purge_grace_period_seconds,
    }
    termination = job.get("termination")
    expected = {"grace_period_seconds": grace.get(kind)}
    if not isinstance(termination, Mapping) or not _same(dict(termination), expected):
        problems.append(f"{where}: termination must be exactly the facts file's grace")
    if kind == "release":
        if job.get("kind") != "PRE_DEPLOY":
            problems.append(f"{where}: kind must be PRE_DEPLOY (D-e (a))")
        problems += _connection_problems(where, _values(job), template, facts)
        return problems
    schedule = job.get("schedule")
    if job.get("kind") != "SCHEDULED" or not isinstance(schedule, Mapping):
        problems.append(f"{where}: kind must be SCHEDULED with a schedule (D13 (a))")
    elif set(schedule) != {"cron", "time_zone"}:
        problems.append(f"{where}: schedule must name cron and time_zone only")
    elif not _same(dict(schedule), {"cron": facts.purge_cron, "time_zone": facts.purge_time_zone}):
        problems.append(f"{where}: schedule must be the facts file's cron and time zone")
    return problems


def _image_problems(where: str, image: object, facts: Facts, *, sent: bool) -> list[str]:
    if not isinstance(image, Mapping) or set(image) != IMAGE_FIELDS:
        return [f"{where}: image must name registry_type, registry, repository, digest"]
    digest = image.get("digest")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        return [f"{where}: image.digest must be sha256: and 64 hex digits (S1)"]
    if (image.get("registry_type"), image.get("registry"), image.get("repository")) != (
        REGISTRY_TYPE,
        facts.registry,
        facts.repository,
    ):
        return [f"{where}: image must be the facts file's GHCR repository"]
    if sent and is_placeholder_digest(digest):
        return [f"{where}: image.digest is the golden's placeholder (PR 14d sets CI's record)"]
    return []


def app_problems(
    label: str,
    spec: Mapping[str, object],
    *,
    surface: str,
    mode: Mode,
    template: EnvTemplate,
    facts: Facts,
    sent: bool = False,
) -> list[str]:
    """Every check one app spec must pass on its own (module docstring): the golden's
    `specs.<surface>` or `rollback_specs.<surface>`, or (`sent=True`) the body PR 14d sends, whose
    SECRET slots carry the live spec's encrypted values (never inspected here) and whose digest
    must not be the placeholder. `label` names the app in each problem."""
    problems = []
    for key in sorted(set(spec) - APP_FIELDS):
        problems.append(f"{label}: {key} is not a field this app may set (R5: no database binding)")
    if spec.get("name") != app_name(template.environment, surface):
        problems.append(f"{label}: name must be {app_name(template.environment, surface)!r}")
    if spec.get("region") != facts.region:
        problems.append(f"{label}: region must be the facts file's")
    if not _same(spec.get("alerts"), list(ALERTS)):
        problems.append(f"{label}: alerts must be exactly {list(ALERTS)} [proposal]")
    services = spec.get("services")
    if not isinstance(services, list) or [
        s.get("name") for s in services if isinstance(s, Mapping)
    ] != [SERVICE_NAME]:
        problems.append(f"{label}: exactly one service, {SERVICE_NAME!r}")
    jobs = spec.get("jobs") or []
    names = (
        [j.get("name") for j in jobs if isinstance(j, Mapping)] if isinstance(jobs, list) else []
    )
    expected = [RELEASE_JOB, PURGE_JOB] if surface == SURFACES[0] else []
    if names != expected:
        problems.append(f"{label}: its jobs must be exactly {expected} (D7 (a), D13 (a))")
    route = [{"match": {"path": {"prefix": "/"}}, "component": {"name": SERVICE_NAME}}]
    ingress = spec.get("ingress")
    if not isinstance(ingress, Mapping) or not _same(dict(ingress), {"rules": route}):
        problems.append(f"{label}: ingress must route / to {SERVICE_NAME!r} only")
    images: list[object] = []
    for component, kind in _app_components(spec):
        where = f"{label}.{component.get('name')}"
        images.append(component.get("image"))
        problems += _field_problems(where, component, kind)
        problems += _image_problems(where, component.get("image"), facts, sent=sent)
        problems += _env_problems(where, component, kind, sent=sent)
        if component.get("instance_size_slug") != facts.instance_size_slug:
            problems.append(f"{where}: instance_size_slug must be the facts file's")
        if kind == "service":
            turn_bound = _number(_values(component), t.WIDGET_TURN_BOUND)
            problems += _service_problems(where, component, facts, turn_bound)
            continue
        command = RELEASE_COMMANDS[mode] if kind == "release" else PURGE_COMMAND
        problems += _command_problems(where, component.get("run_command"), command)
        problems += _job_problems(where, component, kind, template, facts)
    if any(image != images[0] for image in images):
        problems.append(f"{label}: its components must run one image (one digest per deploy)")
    return problems


def spec_problems(document: Mapping[str, object], template: EnvTemplate, facts: Facts) -> list[str]:
    """Every static check of the plan's PR 14 list on a rendered document (module docstring):
    `app_problems` for each app, then what only the whole set can show."""
    problems = []
    expected_surfaces = {"specs": list(SURFACES), "rollback_specs": [SURFACES[0]]}
    for group, surfaces in expected_surfaces.items():
        specs = document.get(group)
        if not isinstance(specs, Mapping) or list(specs) != surfaces:
            problems.append(f"{group}: must hold exactly {surfaces}")
            continue
        mode: Mode = "rollback" if group == "rollback_specs" else "deploy"
        for surface, spec in specs.items():
            if not isinstance(spec, Mapping):
                problems.append(f"{group}.{surface}: must be an app spec")
                continue
            problems += app_problems(
                f"{group}.{surface}",
                spec,
                surface=surface,
                mode=mode,
                template=template,
                facts=facts,
            )
    images = [component.get("image") for _l, _s, component, _k in components(document)]
    if any(image != images[0] for image in images):
        problems.append("every component must run the same image (one digest per deploy)")
    pre_deploy = sum(
        label.startswith("specs.") and component.get("kind") == "PRE_DEPLOY"
        for label, _s, component, _k in components(document)
    )
    if pre_deploy != 1:
        problems.append("exactly one PRE_DEPLOY job across both apps (two would race, D7 (a))")
    instances = 0
    for label, _s, component, kind in components(document):
        count = component.get("instance_count")
        if kind == "service" and label.startswith("specs.") and type(count) is int:
            instances += count
    declared = _number(template.values, t.DB_API_INSTANCES)
    if declared is None or instances != declared:
        problems.append(
            f"the services' instance counts must add up to {t.DB_API_INSTANCES} (D16 (a))"
        )
    return problems


def _connection_problems(
    where: str, values: Mapping[str, str], template: EnvTemplate, facts: Facts
) -> list[str]:
    limit = _number(values, t.APP_CONNECTION_LIMIT)
    budget = _number(template.values, t.DB_CONNECTION_BUDGET)
    if limit is None or budget is None:
        return [f"{where}: {t.APP_CONNECTION_LIMIT} and {t.DB_CONNECTION_BUDGET} must be set"]
    problems = []
    if limit < budget + 2:
        problems.append(
            f"{where}: {t.APP_CONNECTION_LIMIT} must be at least {t.DB_CONNECTION_BUDGET} + 2"
            " (PR 6's N6: room for the release task and one owner command)"
        )
    others = PURGE_ROLE_CONNECTIONS + OWNER_CONNECTIONS
    if limit + others > facts.database_backend_connections:
        problems.append(
            f"{where}: {t.APP_CONNECTION_LIMIT} + {others} (the purge role's limit"
            f" {PURGE_ROLE_CONNECTIONS} and one owner connection, zara's N1) must fit under the"
            " node's backend connections (D16 (a)) [proposal; the provider's reserved"
            " connections to verify on the day]"
        )
    return problems


def unresolved_lines(facts: Facts) -> Sequence[str]:
    """One fixed sentence per on-the-day value still empty."""
    why = {
        "platform.request_timeout_seconds": (
            "the platform's request timeout, checked against the widget's turn bound + 5 s"
            " (D14 (a), ledger A7)"
        ),
        f"process.{FORWARDED_ALLOW_IPS}": (
            "the platform proxy's addresses or networks (D19 (b)); empty, every deployed API"
            " refuses to start"
        ),
    }
    return [
        f"{facts_path(facts.environment)}: {key} is empty [to verify on the day]: {why[key]}"
        for key in facts.unresolved
    ]
