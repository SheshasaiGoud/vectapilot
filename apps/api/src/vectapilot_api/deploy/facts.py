"""The committed platform facts file, `deploy/spec/<environment>.facts.toml` (M10 PR 14b; D-b (a),
D-c (a)): the app spec renderer's second input, beside the env template (`envtemplate`).

**What it holds.** Platform choices and facts that are not `VECTAPILOT_` settings: the region and
instance size, the image's registry and repository (never its digest: PR 14d sets that from CI's
record), instance count, termination and health-check numbers, the job settings, and (D-c (a)) the
three process variables `FORWARDED_ALLOW_IPS`, `PGSSLROOTCERT` and
`UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`, so the template's grammar (`VECTAPILOT_` names, no commas)
stays as it is.

**The format.** TOML (read with the standard library's `tomllib`; nothing writes it but a person),
with exactly the tables and keys of `KEYS`: a missing or unknown key is a problem. Every value has
its own strict check, so no secret fits anywhere: strings are short and plain (no `@`, no space,
no quote), numbers are integers (never booleans) inside the ranges DigitalOcean's OpenAPI document
gives (read 2026-12-24; `app_service_spec_termination`, `app_health_check_spec`,
`app_job_spec_termination`, `AppSpec.region`, `instance_size_slug`).

**On the day.** `platform.request_timeout_seconds` and `process.FORWARDED_ALLOW_IPS` may be written
`""`: the value is [to verify on the day] (`Facts.unresolved`). The spec then renders the
variable empty and the plan refuses the deploy until it is filled; no check passes on an empty
value.

Every problem names the file, the key and the rule, never a value (R7).
"""

import re
import tomllib
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from vectapilot_api.proxy import proxy_trust_problems

FACTS_DIR: Final = PurePosixPath("deploy", "spec")
"""Relative to the repository root."""
SCHEMA: Final = "vectapilot.deploy-facts/1"
MAX_FACTS_BYTES: Final = 64 * 1024

REGIONS: Final = frozenset({"atl", "nyc", "sfo", "tor", "ams", "fra", "lon", "blr", "sgp", "syd"})
"""The OpenAPI `AppSpec.region` enum (read 2026-12-24)."""
DECIDED_REGION: Final = "blr"
"""D1 (a): BLR1, Bangalore (D2 (a): one India-region stack)."""
INSTANCE_SIZES: Final = frozenset(
    {
        "apps-s-1vcpu-0.5gb",
        "apps-s-1vcpu-1gb-fixed",
        "apps-s-1vcpu-1gb",
        "apps-s-1vcpu-2gb",
        "apps-s-2vcpu-4gb",
        "apps-d-1vcpu-0.5gb",
        "apps-d-1vcpu-1gb",
        "apps-d-1vcpu-2gb",
        "apps-d-1vcpu-4gb",
        "apps-d-2vcpu-4gb",
        "apps-d-2vcpu-8gb",
        "apps-d-4vcpu-8gb",
        "apps-d-4vcpu-16gb",
        "apps-d-8vcpu-32gb",
    }
)
"""The OpenAPI `instance_size_slug` enum's current (non-deprecated) slugs (read 2026-12-24)."""

FORWARDED_ALLOW_IPS: Final = "FORWARDED_ALLOW_IPS"
PGSSLROOTCERT: Final = "PGSSLROOTCERT"
GRACEFUL_SHUTDOWN: Final = "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN"
PROCESS_VARIABLES: Final = (FORWARDED_ALLOW_IPS, PGSSLROOTCERT, GRACEFUL_SHUTDOWN)
"""D-c (a): the facts file's process variables, in the order the spec lists them."""

HEALTH_KEYS: Final = (
    "initial_delay_seconds",
    "period_seconds",
    "timeout_seconds",
    "success_threshold",
    "failure_threshold",
)
KEYS: Final[Mapping[str, tuple[str, ...]]] = {
    "": ("schema", "environment"),
    "platform": (
        "region",
        "instance_size_slug",
        "request_timeout_seconds",
        "database_backend_connections",
    ),
    "image": ("registry", "repository"),
    "service": ("instance_count", "drain_seconds", "grace_period_seconds"),
    "service.health_check": HEALTH_KEYS,
    "service.liveness_health_check": HEALTH_KEYS,
    "process": PROCESS_VARIABLES,
    "release": ("grace_period_seconds",),
    "purge": ("cron", "time_zone", "grace_period_seconds"),
}
"""Every table and its keys, exactly ("" is the top level)."""

RANGES: Final[Mapping[str, tuple[int, int]]] = {
    "platform.request_timeout_seconds": (1, 3600),
    "platform.database_backend_connections": (1, 10_000),
    "service.instance_count": (1, 250),
    "service.drain_seconds": (1, 110),
    "service.grace_period_seconds": (1, 600),
    "process.UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN": (1, 600),
    "release.grace_period_seconds": (1, 600),
    "purge.grace_period_seconds": (1, 600),
    "service.health_check.initial_delay_seconds": (0, 3600),
    "service.health_check.period_seconds": (1, 300),
    "service.health_check.timeout_seconds": (1, 120),
    "service.health_check.success_threshold": (1, 50),
    "service.health_check.failure_threshold": (1, 50),
    "service.liveness_health_check.initial_delay_seconds": (0, 3600),
    "service.liveness_health_check.period_seconds": (1, 300),
    "service.liveness_health_check.timeout_seconds": (1, 120),
    "service.liveness_health_check.success_threshold": (1, 1),
    "service.liveness_health_check.failure_threshold": (1, 50),
}
"""Inclusive integer ranges: DigitalOcean's (OpenAPI and the app spec reference, 2026-12-24), or
ours where it gives none (the request timeout, the backend connections)."""
ON_THE_DAY: Final = frozenset({"platform.request_timeout_seconds", "process.FORWARDED_ALLOW_IPS"})
"""The keys that may be `""` until shesha reads them on the day."""

REGISTRY: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?")
"""A GitHub owner's name, lowercase (GHCR names are lowercase; ci.yml pushes `${OWNER,,}`)."""
REPOSITORY: Final = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+){0,20}")
PROXY_LIST: Final = re.compile(r"[0-9A-Fa-f.:/,]{1,500}")
"""Addresses and networks separated by commas, no space (proxy.py then judges each entry)."""
ROOT_CERT_PATH: Final = re.compile(r"/app/[A-Za-z0-9._/-]{1,150}")
"""[proposal] Under the image's `/app`, where everything is root-owned and read-only."""
CRON_DAILY: Final = re.compile(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* \*")
"""[proposal] A daily schedule (D13 (a), plan PR 11: "daily by PR 14's schedule"): minute and hour
fixed, every day. DigitalOcean's minimum is every 15 minutes (manage-jobs page)."""
TIME_ZONE: Final = re.compile(r"UTC|[A-Z][A-Za-z_]{1,30}(?:/[A-Z][A-Za-z_]{1,30}){1,2}")
"""The shape; the name must also be one of the IANA zones this machine's tz database holds
(`zoneinfo.available_timezones()`, zara's N9), so a typo such as `Asia/Kolkatta` is refused. An
empty tz database refuses every zone (fail closed). Which names DigitalOcean's scheduler accepts is
[to verify on the day] (its jobs page shows IANA names)."""


class FactsError(ValueError):
    """The facts file cannot be used; `problems` lists every one (fixed text, never a value)."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def facts_path(environment: str) -> PurePosixPath:
    return FACTS_DIR / f"{environment}.facts.toml"


@dataclass(frozen=True)
class HealthCheck:
    initial_delay_seconds: int
    period_seconds: int
    timeout_seconds: int
    success_threshold: int
    failure_threshold: int


@dataclass(frozen=True)
class Facts:
    environment: str
    region: str
    instance_size_slug: str
    request_timeout_seconds: int | None
    """None: [to verify on the day]."""
    database_backend_connections: int
    registry: str
    repository: str
    instance_count: int
    drain_seconds: int
    grace_period_seconds: int
    health_check: HealthCheck
    liveness_health_check: HealthCheck
    forwarded_allow_ips: str
    """"": [to verify on the day]."""
    pgsslrootcert: str
    graceful_shutdown_seconds: int
    release_grace_period_seconds: int
    purge_cron: str
    purge_time_zone: str
    purge_grace_period_seconds: int

    @property
    def unresolved(self) -> tuple[str, ...]:
        """The on-the-day keys still empty, in `ON_THE_DAY`'s file order."""
        empty = []
        if self.request_timeout_seconds is None:
            empty.append("platform.request_timeout_seconds")
        if not self.forwarded_allow_ips:
            empty.append(f"process.{FORWARDED_ALLOW_IPS}")
        return tuple(empty)


class _Reader:
    """Collects every problem of one file while reading its values."""

    def __init__(self, where: str, document: Mapping[str, object]) -> None:
        self.where = where
        self.document = document
        self.problems: list[str] = []

    def problem(self, key: str, rule: str) -> None:
        self.problems.append(f"{self.where}: {key} {rule}")

    def table(self, name: str) -> Mapping[str, object]:
        node: object = self.document
        for part in name.split(".") if name else []:
            node = node.get(part) if isinstance(node, Mapping) else None
        return node if isinstance(node, Mapping) else {}

    def raw(self, key: str) -> object:
        table, _, name = key.rpartition(".")
        return self.table(table).get(name)

    def integer(self, key: str) -> int:
        value = self.raw(key)
        low, high = RANGES[key]
        if isinstance(value, bool) or not isinstance(value, int):
            self.problem(key, "must be a whole number")
            return low
        if not low <= value <= high:
            self.problem(key, f"must be between {low} and {high}")
            return low
        return value

    def text(self, key: str, pattern: re.Pattern[str], rule: str) -> str:
        value = self.raw(key)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            self.problem(key, rule)
            return ""
        return value

    def zone(self, key: str) -> str:
        zone = self.text(key, TIME_ZONE, "must be UTC or an Area/City")
        if zone and zone not in zoneinfo.available_timezones():
            self.problem(key, "is not an IANA time zone of this machine's tz database (zoneinfo)")
            return ""
        return zone

    def health(self, table: str) -> HealthCheck:
        values = {name: self.integer(f"{table}.{name}") for name in HEALTH_KEYS}
        check = HealthCheck(**values)
        if check.timeout_seconds >= check.period_seconds:
            self.problem(
                f"{table}.timeout_seconds",
                "must be below period_seconds [proposal]: checks overlap",
            )
        return check


def _shape_problems(where: str, document: Mapping[str, object]) -> list[str]:
    """Missing or unknown tables and keys, and a table where a value belongs (or the reverse)."""
    problems = []
    tables = {name for name in KEYS if name}
    for table, keys in KEYS.items():
        node: object = document
        for part in table.split(".") if table else []:
            node = node.get(part) if isinstance(node, Mapping) else None
        if not isinstance(node, Mapping):
            problems.append(f"{where}: [{table}] must be a table")
            continue
        for key in keys:
            if key not in node:
                problems.append(f"{where}: {table + '.' if table else ''}{key} is missing")
        children = {f"{table}.{k}" if table else k for k in node}
        allowed = {f"{table}.{k}" if table else k for k in keys} | tables
        for unknown in sorted(children - allowed):
            problems.append(f"{where}: {unknown} is not a key this file may hold")
    return problems


def parse_facts(data: bytes, *, environment: str) -> Facts:
    """`data` as `environment`'s facts file (module docstring), or `FactsError` with every
    problem."""
    where = str(facts_path(environment))
    if len(data) > MAX_FACTS_BYTES:
        raise FactsError([f"{where} is larger than {MAX_FACTS_BYTES} bytes"])
    try:
        document = tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise FactsError([f"{where} is not UTF-8"]) from None
    except tomllib.TOMLDecodeError:
        raise FactsError([f"{where} is not valid TOML"]) from None
    if problems := _shape_problems(where, document):
        raise FactsError(problems)
    read = _Reader(where, document)
    if read.raw("schema") != SCHEMA:
        read.problem("schema", f"must be {SCHEMA!r}")
    if read.raw("environment") != environment:
        read.problem("environment", "must name this file's environment")
    region = read.text("platform.region", re.compile(r"[a-z]{3}"), "must be a region slug")
    if region and region not in REGIONS:
        read.problem("platform.region", "is not a region of DigitalOcean's AppSpec.region enum")
    elif region and region != DECIDED_REGION:
        read.problem("platform.region", f"must be {DECIDED_REGION!r} (D1 (a): BLR1)")
    size = read.text(
        "platform.instance_size_slug", re.compile(r"[a-z0-9.-]{1,40}"), "must be a size slug"
    )
    if size and size not in INSTANCE_SIZES:
        read.problem("platform.instance_size_slug", "is not a current instance size slug")
    timeout: int | None = None
    if read.raw("platform.request_timeout_seconds") != "":
        timeout = read.integer("platform.request_timeout_seconds")
    forwarded = read.raw(f"process.{FORWARDED_ALLOW_IPS}")
    if forwarded != "":
        forwarded = read.text(
            f"process.{FORWARDED_ALLOW_IPS}",
            PROXY_LIST,
            "must list addresses or networks separated by commas, without spaces (D19 (b))",
        )
        if forwarded:
            for problem in proxy_trust_problems({FORWARDED_ALLOW_IPS: forwarded}):
                read.problem(f"process.{FORWARDED_ALLOW_IPS}", f"is refused by proxy.py: {problem}")
    root = read.text(
        f"process.{PGSSLROOTCERT}",
        ROOT_CERT_PATH,
        "must be an absolute path under /app/ of letters, digits and ._/- (ledger N11)",
    )
    if root and (
        str(PurePosixPath(root)) != root or ".." in PurePosixPath(root).parts or "//" in root
    ):
        read.problem(f"process.{PGSSLROOTCERT}", "must be a normalised path (no '..', '//' or '/')")
    facts = Facts(
        environment=environment,
        region=region,
        instance_size_slug=size,
        request_timeout_seconds=timeout,
        database_backend_connections=read.integer("platform.database_backend_connections"),
        registry=read.text("image.registry", REGISTRY, "must be a lowercase GitHub owner's name"),
        repository=read.text("image.repository", REPOSITORY, "must be a lowercase repository name"),
        instance_count=read.integer("service.instance_count"),
        drain_seconds=read.integer("service.drain_seconds"),
        grace_period_seconds=read.integer("service.grace_period_seconds"),
        health_check=read.health("service.health_check"),
        liveness_health_check=read.health("service.liveness_health_check"),
        forwarded_allow_ips=forwarded if isinstance(forwarded, str) else "",
        pgsslrootcert=root,
        graceful_shutdown_seconds=read.integer(f"process.{GRACEFUL_SHUTDOWN}"),
        release_grace_period_seconds=read.integer("release.grace_period_seconds"),
        purge_cron=read.text(
            "purge.cron", CRON_DAILY, "must be a daily schedule 'M H * * *' [proposal]"
        ),
        purge_time_zone=read.zone("purge.time_zone"),
        purge_grace_period_seconds=read.integer("purge.grace_period_seconds"),
    )
    if match := CRON_DAILY.fullmatch(facts.purge_cron):
        minute, hour = (int(group) for group in match.groups())
        if minute > 59 or hour > 23:
            read.problem("purge.cron", "must name a minute 0-59 and an hour 0-23")
    if read.problems:
        raise FactsError(read.problems)
    return facts
