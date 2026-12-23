"""The preflight's decisions, on plain facts, without a database (M10 PR 7; ADR 0021 D9 (a),
D10 (a)). `preflight.py` reads the facts; each function here turns some of them into findings.
Keeping the decisions apart lets tests/deploy/test_checks.py prove each one turns red without
Postgres, as the canary suite does (tests/canary/checks.py).

Anything a check does not understand is a miss, never a pass: fail closed. Findings name checks,
settings, roles, tables, configs and revisions of this image, never a URL or a row's value.

**Pending** is for a first deploy only: a database with no `alembic_version` table has no app role,
tables or chunks yet, so the checks that need them wait for the release task's second run, after
`alembic upgrade head` and `vectapilot-db-provision` (`--after-migrate`, where pending is a miss).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from vectapilot_api.config import DEPLOYED_ENVIRONMENTS, MODEL_STRICT_ENVIRONMENTS
from vectapilot_api.db import APP_ROLE, ForeignComment, parse_marker
from vectapilot_api.deploy.catalog import TABLE_KINDS
from vectapilot_api.deploy.schema import SCHEMA_HEAD, SCHEMA_HISTORY, SchemaState, schema_state
from vectapilot_api.deploy.textprobe import PROBES, probe_mismatches
from vectapilot_api.ingestion.language_map import FALLBACK_CONFIG, TEXT_SEARCH_CONFIGS

SERVER_MAJOR: Final = 18
"""D1 (a): Managed PostgreSQL 18; local and CI run 18 too."""
VECTOR_FLOOR: Final = (0, 8, 2)
"""The lowest installed pgvector `extversion` accepted [proposal]: the installed one
(`pg_extension`), never `pg_available_extensions.default_version`."""
VECTOR_EXTENSION: Final = "vector"
UTF8: Final = "UTF8"
"""`server_encoding` as Postgres spells it; anything else is refused (ananya M1)."""
REQUIRED_CONFIGS: Final = frozenset({*TEXT_SEARCH_CONFIGS.values(), FALLBACK_CONFIG})
"""Derived from the language map, so a map change updates the preflight (ananya m2)."""

Mode = Literal["deploy", "rollback"]
"""`deploy`: the release task will run `alembic upgrade head`, so a database behind head is
expected and one ahead of this image is refused. `rollback` (R4, PR 14): no upgrade runs, so the
database must be at or ahead of this image's head."""


class Status(StrEnum):
    OK = "ok"
    MISS = "miss"
    WARN = "warn"
    PENDING = "pending"
    INFO = "info"


@dataclass(frozen=True)
class Finding:
    check: str
    status: Status
    detail: str


@dataclass(frozen=True)
class ServerFacts:
    version_num: int
    """`server_version_num`, e.g. 180006."""
    server_encoding: str
    vector_version: str | None
    """`pg_extension.extversion` of `vector`; None when it is not installed."""
    vector_schema: str | None
    configs: frozenset[str]
    """The text-search configs in `pg_catalog`."""


@dataclass(frozen=True)
class LocaleFacts:
    """Recorded, never gated (ananya M1): the probe decides."""

    provider: str
    """`datlocprovider`: c (libc), i (ICU), b (builtin)."""
    collate: str | None
    ctype: str | None
    locale: str | None
    """`datlocale` (ICU and builtin providers); None for libc."""
    collversion: str | None
    actual_collversion: str | None
    """`pg_database_collation_actual_version()`."""


@dataclass(frozen=True)
class RoleFacts:
    superuser: bool
    bypassrls: bool
    member_of_privileged: bool
    """Can SET ROLE to a superuser or BYPASSRLS role (as `db.verify_role`)."""


@dataclass(frozen=True)
class OwnerFacts(RoleFacts):
    createrole: bool
    owns_database: bool
    """`pg_database.datdba` is this role itself (COMMENT ON DATABASE needs it, D10 (a))."""
    admin_of_app: bool | None
    """Holds ADMIN OPTION on the app role (it created it, PR 5); None when there is no app role."""


@dataclass(frozen=True)
class Relation:
    name: str
    kind: str
    rls_enabled: bool
    rls_forced: bool


@dataclass(frozen=True)
class AppSession:
    """What the app role sees, on its own connection."""

    searchable_schemas: tuple[str, ...]
    """`current_schemas(false)`: its search_path, only schemas that exist and it may USE."""
    revisions: tuple[str, ...] | None
    """`alembic_version` as it reads it; None when it may not (no 0014 grant) or there is none."""


@dataclass(frozen=True)
class DatabaseFacts:
    comment: str | None
    """The database comment: PR 5's marker, or None."""
    revisions: tuple[str, ...] | None
    """`alembic_version`'s rows as the owner reads them; None when there is no such table."""

    @property
    def fresh(self) -> bool:
        """Never migrated: a first deploy."""
        return self.revisions is None


def _finding(check: str, problems: Sequence[str], ok: str) -> Finding:
    if problems:
        return Finding(check, Status.MISS, "; ".join(problems))
    return Finding(check, Status.OK, ok)


def _pending_or_miss(check: str, fresh: bool, after_migrate: bool, what: str) -> Finding:
    if fresh and not after_migrate:
        return Finding(check, Status.PENDING, f"{what}: a first deploy, checked after migrating")
    return Finding(check, Status.MISS, what)


def parse_version(version: str) -> tuple[int, ...] | None:
    """`0.8.2` as (0, 8, 2); None for anything but dot-separated digits (fail closed)."""
    parts = version.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


# ── Server ────────────────────────────────────────────────────────────────────────────────────


def server_findings(facts: ServerFacts) -> list[Finding]:
    """Major version, pgvector's installed version, the text-search configs and the encoding."""
    major = facts.version_num // 10_000
    found = [
        _finding(
            "server version",
            [] if major == SERVER_MAJOR else [f"PostgreSQL major {major}, not {SERVER_MAJOR}"],
            f"PostgreSQL major {SERVER_MAJOR}",
        )
    ]
    floor = ".".join(str(part) for part in VECTOR_FLOOR)
    if facts.vector_version is None:
        found.append(Finding("pgvector", Status.MISS, "the vector extension is not installed"))
    else:
        installed = parse_version(facts.vector_version)
        if installed is None:
            found.append(Finding("pgvector", Status.MISS, "its installed version is not x.y.z"))
        elif installed < VECTOR_FLOOR:
            found.append(
                Finding("pgvector", Status.MISS, f"installed {facts.vector_version}, below {floor}")
            )
        else:
            found.append(
                Finding("pgvector", Status.OK, f"installed {facts.vector_version} (>= {floor})")
            )
    missing = sorted(REQUIRED_CONFIGS - facts.configs)
    found.append(
        _finding(
            "text-search configs",
            [f"pg_catalog has no {name!r} config" for name in missing],
            f"pg_catalog has {', '.join(sorted(REQUIRED_CONFIGS))}",
        )
    )
    encoding_ok = facts.server_encoding == UTF8
    found.append(
        _finding(
            "encoding",
            [] if encoding_ok else [f"server_encoding is {facts.server_encoding}, not {UTF8}"],
            f"server_encoding {UTF8}",
        )
    )
    return found


def vector_path_finding(
    vector_schema: str | None, app: AppSession | None, *, fresh: bool, after_migrate: bool
) -> Finding:
    """pgvector's schema is on the app role's search_path, with USAGE (`current_schemas` lists
    only schemas the role may use). `pg_catalog` is always searched."""
    check = "pgvector on the app role's search_path"
    if vector_schema is None:
        return Finding(check, Status.MISS, "the vector extension is not installed")
    if vector_schema == "pg_catalog":
        return Finding(check, Status.OK, "in pg_catalog")
    if app is None:
        return _pending_or_miss(check, fresh, after_migrate, f"{APP_ROLE} could not connect")
    if vector_schema in app.searchable_schemas:
        return Finding(check, Status.OK, f"schema {vector_schema} searchable by {APP_ROLE}")
    return Finding(
        check,
        Status.MISS,
        f"schema {vector_schema} is not on {APP_ROLE}'s search_path, or it lacks USAGE",
    )


def probe_findings(outputs: Sequence[tuple[str, str] | None]) -> list[Finding]:
    """Each probe's (tsvector, tsquery), in `PROBES`' order, against its constants. None is a
    probe that did not run because `pg_catalog` lacks its config (ananya S2): a miss naming the
    config, never a crash on 42704."""
    if len(outputs) != len(PROBES):
        return [Finding("text-search probe", Status.MISS, "not every probe ran")]
    found: list[Finding] = []
    for probe, output in zip(PROBES, outputs, strict=True):
        check = f"text-search probe: {probe.label} ({probe.config})"
        if output is None:
            detail = f"not run: pg_catalog has no {probe.config!r} config"
            found.append(Finding(check, Status.MISS, detail))
            continue
        differ = probe_mismatches(probe, *output)
        if differ:
            found.append(
                Finding(check, Status.MISS, f"{' and '.join(differ)} differ from the constants")
            )
        else:
            found.append(Finding(check, Status.OK, "byte for byte as the constants"))
    return found


def locale_findings(facts: LocaleFacts) -> list[Finding]:
    """Recorded only (INFO); a collation version that moved is a WARN: `tsv` is rebuilt, the
    text indexes reindexed and the collation version refreshed before serving (PR 16)."""
    found = [
        Finding(
            "locale (recorded)",
            Status.INFO,
            f"provider {facts.provider}, ctype {facts.ctype}, collate {facts.collate},"
            f" locale {facts.locale}",
        )
    ]
    if facts.collversion == facts.actual_collversion:
        found.append(
            Finding("collation version (recorded)", Status.INFO, f"{facts.collversion}, unchanged")
        )
    else:
        found.append(
            Finding(
                "collation version (recorded)",
                Status.WARN,
                f"datcollversion {facts.collversion}, the library reports"
                f" {facts.actual_collversion}: before serving, rebuild tsv, REINDEX the text"
                " indexes, then ALTER DATABASE … REFRESH COLLATION VERSION (PR 16)",
            )
        )
    return found


# ── Roles and tables ──────────────────────────────────────────────────────────────────────────


def _rls_problems(role: RoleFacts) -> list[str]:
    problems: list[str] = []
    if role.superuser:
        problems.append("is a superuser")
    if role.bypassrls:
        problems.append("has BYPASSRLS")
    if role.member_of_privileged:
        problems.append("is a member of a superuser or BYPASSRLS role")
    return problems


def owner_findings(owner: OwnerFacts, *, fresh: bool, after_migrate: bool) -> list[Finding]:
    """D10 (a): NOSUPERUSER, NOBYPASSRLS (FORCE RLS then binds it too), CREATEROLE, owner of the
    database, and holding ADMIN OPTION on the app role it created (PR 5's finding: otherwise
    provisioning's password step fails with 42501)."""
    problems = _rls_problems(owner)
    if not owner.createrole:
        problems.append("lacks CREATEROLE")
    if not owner.owns_database:
        problems.append("does not own the database")
    found = [_finding("owner role", problems, "NOSUPERUSER, NOBYPASSRLS, CREATEROLE, owns the db")]
    check = f"owner administers {APP_ROLE}"
    if owner.admin_of_app is None:
        found.append(_pending_or_miss(check, fresh, after_migrate, f"no {APP_ROLE} role"))
    elif owner.admin_of_app:
        found.append(Finding(check, Status.OK, "ADMIN OPTION (it created the role)"))
    else:
        found.append(
            Finding(
                check,
                Status.MISS,
                f"no ADMIN OPTION on {APP_ROLE}: a NOSUPERUSER owner then cannot set its password"
                " (42501)",
            )
        )
    return found


def app_role_finding(app: RoleFacts | None, *, fresh: bool, after_migrate: bool) -> Finding:
    check = f"app role {APP_ROLE}"
    if app is None:
        return _pending_or_miss(check, fresh, after_migrate, "does not exist")
    return _finding(check, _rls_problems(app), "NOSUPERUSER, NOBYPASSRLS")


def rls_finding(relations: Sequence[Relation], *, fresh: bool, after_migrate: bool) -> Finding:
    """Every relation with `business_id` is a table with RLS enabled and forced (the canary's
    catalog query); any other kind is a miss here (the canary suite decides views)."""
    check = "row-level security"
    if not relations:
        return _pending_or_miss(check, fresh, after_migrate, "no table has a business_id column")
    problems: list[str] = []
    for relation in relations:
        if relation.kind not in TABLE_KINDS:
            problems.append(f"{relation.name} is not a table (kind {relation.kind!r})")
            continue
        if not relation.rls_enabled:
            problems.append(f"{relation.name}: not enabled")
        if not relation.rls_forced:
            problems.append(f"{relation.name}: not forced")
    return _finding(check, problems, f"enabled and forced on {len(relations)} business tables")


# ── Revision and marker ───────────────────────────────────────────────────────────────────────


def revision_finding(
    facts: DatabaseFacts,
    mode: Mode,
    *,
    after_migrate: bool,
    history: Sequence[str] | None = None,
) -> Finding:
    """The database's revision against this image's history (D9 (a), R4; `SCHEMA_HISTORY` when
    None)."""
    check = f"schema revision ({mode})"
    head = (history or SCHEMA_HISTORY)[-1]
    if facts.fresh:
        if mode == "deploy" and not after_migrate:
            return Finding(check, Status.PENDING, f"never migrated: the upgrade creates {head}")
        return Finding(check, Status.MISS, "never migrated")
    state = schema_state(facts.revisions, history)
    if state is SchemaState.AT_HEAD:
        return Finding(check, Status.OK, f"at this image's head {head}")
    if state is SchemaState.BRANCHED:
        return Finding(check, Status.MISS, "alembic_version has more than one row")
    if state is SchemaState.BEHIND:
        if mode == "deploy" and not after_migrate:
            return Finding(check, Status.OK, f"behind {head}: the upgrade runs next")
        return Finding(check, Status.MISS, f"behind this image's head {head}")
    if mode == "rollback":
        return Finding(
            check,
            Status.OK,
            f"ahead of this image's head {head}: rollback mode, no upgrade (R4: each newer"
            " migration must be safe with the previous release)",
        )
    return Finding(
        check,
        Status.MISS,
        f"a revision this image (head {head}) does not know: a normal deploy refuses",
    )


def marker_finding(facts: DatabaseFacts, environment: str, *, after_migrate: bool) -> Finding:
    """PR 5's marker equals the target environment: unmarked for local, test and ci; exactly
    `vectapilot.deployment=<environment>` for a deployed one, except a first deploy's database,
    which provisioning marks after the upgrade."""
    check = "deployment marker"
    try:
        marker = parse_marker(facts.comment)
    except ForeignComment:
        return Finding(check, Status.MISS, "the database comment is not a deployment marker")
    if environment not in DEPLOYED_ENVIRONMENTS:
        if marker is None:
            return Finding(check, Status.OK, f"unmarked, as {environment} requires")
        return Finding(check, Status.MISS, f"marked, but {environment} requires an unmarked one")
    if marker == environment:
        return Finding(check, Status.OK, f"marked for {environment}")
    if marker is None:
        return _pending_or_miss(
            check, facts.fresh, after_migrate, "unmarked: provisioning writes the marker"
        )
    return Finding(check, Status.MISS, f"marked for another environment than {environment}")


def app_revision_finding(
    app: AppSession | None, facts: DatabaseFacts, *, after_migrate: bool
) -> Finding:
    """The app role reads `alembic_version` (migration 0014's grant), as the API's startup check
    will. Pending while the owner sees a revision before this image's head."""
    check = f"{APP_ROLE} reads the schema revision"
    if app is None:
        return _pending_or_miss(check, facts.fresh, after_migrate, f"{APP_ROLE} could not connect")
    if app.revisions is not None and app.revisions == facts.revisions:
        return Finding(check, Status.OK, "as the owner reads it")
    behind = schema_state(facts.revisions) is SchemaState.BEHIND
    if (facts.fresh or behind) and not after_migrate:
        return Finding(
            check, Status.PENDING, f"0014's grant comes with the upgrade to {SCHEMA_HEAD}"
        )
    return Finding(check, Status.MISS, f"{APP_ROLE} cannot read alembic_version (0014's grant)")


# ── Embedding model ───────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelCount:
    """One business's chunks: how many in all, and how many under another model (counts only,
    never ids; one statement, so both come from one snapshot)."""

    total: int
    other: int


def model_findings(
    counts: Mapping[str, ModelCount] | None,
    environment: str,
    *,
    model: str,
    fresh: bool,
    after_migrate: bool,
) -> list[Finding]:
    """Per business (ids from the image's manifests), how many chunks were embedded by another
    model than `model`: a count, never ids (ananya M4). Non-zero fails production and warns
    elsewhere [proposal]; no manifests to read does the same. A business with no chunks at all
    warns everywhere, never passes (ananya S1): every search would hand off, and "every chunk
    under the model" would be vacuously true."""
    check = "embedding model"
    strict = environment in MODEL_STRICT_ENVIRONMENTS
    bad = Status.MISS if strict else Status.WARN
    if counts is None:
        return [Finding(check, bad, "no corpus manifests to read (VECTAPILOT_CORPUS_DIR)")]
    if fresh:
        return [_pending_or_miss(check, fresh, after_migrate, "no chunks table yet")]
    if not counts:
        return [Finding(check, bad, "the corpus folder holds no business manifest")]
    found: list[Finding] = []
    for business_id in sorted(counts):
        count = counts[business_id]
        if count.total == 0:
            found.append(Finding(check, Status.WARN, f"{business_id}: no chunks"))
        elif count.other:
            detail = (
                f"{business_id}: {count.other} of {count.total} chunk(s) under another model"
                f" than {model}"
            )
            found.append(Finding(check, bad, detail))
        else:
            detail = f"{business_id}: all {count.total} chunk(s) under {model}"
            found.append(Finding(check, Status.OK, detail))
    return found


# ── The M11 hold (ledger N10) ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class HoldCount:
    """How many configured businesses have an open database M11 hold (migration 0020), of how
    many: counts, never which."""

    open: int
    of: int


HOLD_CHECK: Final = "m11 hold (database)"


def m11_hold_finding(holds: HoldCount | None, *, columns: bool, fresh: bool) -> Finding:
    """INFO in both modes, never a miss (ledger N10): the count of open database holds. An older
    image's preflight knows nothing of holds, which is fine: the hold binds without it."""
    if fresh:
        return Finding(HOLD_CHECK, Status.INFO, "never migrated: no hold can be open")
    if not columns:
        return Finding(
            HOLD_CHECK, Status.INFO, "no hold columns yet (before 0020): none can be open"
        )
    if holds is None:
        return Finding(
            HOLD_CHECK, Status.INFO, "no corpus manifests to read (VECTAPILOT_CORPUS_DIR)"
        )
    return Finding(
        HOLD_CHECK,
        Status.INFO,
        f"{holds.open} of {holds.of} configured business(es) have an open M11 hold"
        " (`owner m11-hold status` names it per business)",
    )
