"""`python -m vectapilot_api.deploy plan --environment staging|production` (`make plan-deploy
ENV=…`; M10 PR 14a): the deploy's repository-only dry run.

**Repository only.** No network, no credentials, no database, no image build, no model: agents may
run it (R2; the target is `plan-deploy`, not `deploy-plan`, because D35's deny rule `make deploy*`
would match the latter, shesha 2026-12-23, D-a (a)). It reads the data it judges (migrations,
`deploy/schema.py`, the template) as HEAD's committed files through git (`evalgate.repo`). Its
own code (this module, `chain`, `settingsprobe`, the reviewed tables, `config` and the startup
rules the child runs) is imported from the working tree, so a tracked file that differs from HEAD
is a reason (zara's S1 on PR 14a, as `evalgate release` refuses): the verdict then names HEAD's
code as well as HEAD's data. Commit or stash first.

**What it checks** (the M10 plan's PR 14 section):

1. The migration chain, from HEAD's `apps/api/migrations/versions/*.py` parsed with `ast`
   (`chain.py`; never imported): one linear chain, its head, and that the image's written-out
   `SCHEMA_HISTORY` (HEAD's `deploy/schema.py`, also read with `ast`) is the same chain.
2. Each migration's R4 line against the reviewed table (`chain.classify`; D-f (a)): `yes`,
   0020's exact qualified line, or before R4 (0001-0012, a note [proposal]); `no` is a reason
   until a two-step release is recorded (shesha 2026-12-23, Q1), and so is anything else.
3. The environment's committed template (`deploy/env/<environment>.env`): its grammar, its
   embedder (the catalog) and its database CA pin (ledger N11: empty is "to verify on the day",
   and a deploy is refused until it is filled).
4. The API's own startup rules for each surface against that template, with placeholder secrets,
   in a clean child process (`settingsprobe`).
5. The refusal table: each refusal built so far shown refusing a fixture (and accepting its good
   twin); the ones PR 14d and 14e build are listed as later.

**Exit codes:** 0 passed · 1 refused (every reason printed; a tracked change among them) · 2
cannot run (bad arguments, a provider key in the environment, git or HEAD unreadable, the
settings probe failed, any unexpected error: its type name only). Nothing is printed before
every step has finished. The last line of stdout is the verdict: `deploy plan: passed
(<environment>)` or `deploy plan: REFUSED (<n> reasons)`; on exit 2 the only line is `deploy
plan: cannot run: <why>` (bad arguments included; `--help` prints help and exits 0). Lines name
files, revisions, settings and rules, never a secret (R7): the plan holds none.
"""

import ast
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    LOCAL_ENVIRONMENTS,
    PAID_PROVIDER_ENVIRONMENTS,
    SMOKE_ENVIRONMENTS,
    ZERO_COST_ENVIRONMENTS,
)
from vectapilot_api.deploy import chain as r4
from vectapilot_api.deploy.chain import (
    QUALIFIED_SAFE,
    R4,
    VERSIONS_DIR,
    Chain,
    Migration,
    MigrationError,
    linear_chain,
    parse_migration,
    rollback_problems,
)
from vectapilot_api.deploy.checks import DatabaseFacts, Status, revision_finding
from vectapilot_api.deploy.envtemplate import (
    STAFF_PUBLIC_ORIGIN,
    EnvTemplate,
    TemplateError,
    database_ca_pin,
    embedding_choice,
    parse_template,
    template_path,
)
from vectapilot_api.deploy.settingsprobe import (
    SURFACES,
    Problem,
    Runner,
    probe_environment,
)
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.evalgate.release import provider_keys_present
from vectapilot_api.evalgate.repo import head_blob, head_commit, head_paths, tracked_changes

SCHEMA_PY: Final = "apps/api/src/vectapilot_api/deploy/schema.py"
SCHEMA_NAME: Final = "SCHEMA_HISTORY"
PASSED: Final = "deploy plan: passed ({environment})"
REFUSED: Final = "deploy plan: REFUSED ({n} reasons)"
CANNOT_RUN: Final = "deploy plan: cannot run: {why}"

OK: Final = "ok"
NOTE: Final = "note"
LATER: Final = "later"
REFUSE: Final = "refuse"


@dataclass(frozen=True)
class Line:
    status: str
    check: str
    detail: str

    def text(self) -> str:
        return f"{self.status:<8}{self.check}: {self.detail}"


@dataclass
class Plan:
    environment: str
    commit: str
    changed: int
    lines: list[Line] = field(default_factory=list)

    @property
    def reasons(self) -> int:
        return sum(line.status == REFUSE for line in self.lines)

    def working_tree(self) -> None:
        """The first line after the header: S1's refusal, or that the code is HEAD's."""
        if self.changed:
            self.lines.insert(
                0,
                Line(
                    REFUSE,
                    "working tree",
                    f"{self.changed} tracked file(s) differ from HEAD: the checks' own code runs"
                    " from the working tree, so the verdict would not be HEAD's; commit or stash"
                    " them",
                ),
            )
        else:
            self.lines.insert(0, Line(OK, "working tree", "no tracked file differs from HEAD"))

    def output(self) -> list[str]:
        head = f"deploy plan: {self.environment}, HEAD {self.commit}"
        out = [head, *(line.text() for line in self.lines)]
        verdict = (
            REFUSED.format(n=self.reasons)
            if self.reasons
            else PASSED.format(environment=self.environment)
        )
        return [*out, verdict]


def environment_problem(name: str) -> str | None:
    """Why `name` is no deploy target (None: staging or production). local, test and ci are
    never deployed (R6)."""
    if name in DEPLOYED_ENVIRONMENTS:
        return None
    return f"{name!r} is not a deployed environment: only staging or production"


# ── 1-2. The chain and the R4 lines ────────────────────────────────────────────────────────────


def _assigned(node: ast.stmt) -> tuple[str, ast.expr | None] | None:
    """A module-level `name = value` or `name: T = value`, else None."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id, node.value
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        [target] = node.targets
        if isinstance(target, ast.Name):
            return target.id, node.value
    return None


def schema_history(path: str, source: bytes) -> tuple[str, ...]:
    """`SCHEMA_HISTORY`'s literal value in `source` (assigned once, a tuple of strings), or
    `MigrationError`."""
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError):
        raise MigrationError(f"{path}: not valid Python") from None
    found = [a for node in tree.body if (a := _assigned(node)) and a[0] == SCHEMA_NAME]
    history: object = None
    if len(found) == 1 and (value := found[0][1]) is not None:
        try:
            history = ast.literal_eval(value)
        except ValueError:
            history = None
    if isinstance(history, tuple) and all(isinstance(item, str) for item in history):
        return history
    raise MigrationError(f"{path}: {SCHEMA_NAME} is not one tuple of revisions")


def read_migrations(repo: Path) -> tuple[list[Migration], list[str]]:
    """HEAD's migration files (direct children of `VERSIONS_DIR` ending `.py`) and the problems
    of the ones that could not be read."""
    migrations, problems = [], []
    for path in head_paths(repo, VERSIONS_DIR):
        if PurePosixPath(path).parent != PurePosixPath(VERSIONS_DIR) or not path.endswith(".py"):
            continue
        source = head_blob(repo, path)
        try:
            if source is None:
                raise MigrationError(f"{path}: not readable at HEAD")
            migrations.append(parse_migration(path, source))
        except MigrationError as error:
            problems.append(str(error))
    return migrations, problems


def _r4_line(migration: Migration) -> Line:
    check = f"r4 {migration.revision}"
    match migration.r4:
        case R4.SAFE:
            return Line(OK, check, "yes")
        case R4.QUALIFIED:
            return Line(
                OK,
                check,
                f"{migration.answer} (the reviewed table's qualified line for"
                f" {migration.revision}, D-f (a))",
            )
        case R4.NOT_SAFE:
            return Line(
                REFUSE,
                check,
                f"{migration.path} says no: refused on a normal deploy until a two-step release"
                " is designed and recorded (shesha 2026-12-23, Q1), and a rollback across it is"
                " refused",
            )
        case R4.MISSING:
            return Line(REFUSE, check, f"{migration.path} has no R4 line (R4 requires yes or no)")
        case R4.UNRECOGNIZED:
            return Line(
                REFUSE,
                check,
                f"{migration.path}'s R4 answer is neither yes, no nor the reviewed table's line"
                " for this revision",
            )
        case R4.MALFORMED:
            return Line(
                REFUSE,
                check,
                f"{migration.path}'s R4 line is not '**Safe with the previous release: <answer>**"
                " (R4)', alone or followed by '. ' and prose",
            )
        case R4.TWICE:
            return Line(
                REFUSE,
                check,
                f"{migration.path} names 'safe with the previous release' more than once",
            )
        case _:  # R4.BEFORE_R4: grouped by the caller
            return Line(NOTE, check, "before R4")


def r4_lines(chain: Sequence[str], migrations: Sequence[Migration]) -> list[Line]:
    """One line per migration in chain order, the ones before R4 grouped into one note."""
    by_revision = {m.revision: m for m in migrations}
    ordered = [by_revision[revision] for revision in chain]
    before = [m.revision for m in ordered if m.r4 is R4.BEFORE_R4]
    lines = []
    if before:
        lines.append(
            Line(
                NOTE,
                f"r4 {before[0]}-{before[-1]}",
                f"{len(before)} migrations before R4 carry no line (frozen; no rollback range"
                " reaches them, and the rollback check counts them as not safe)",
            )
        )
    lines += [_r4_line(m) for m in ordered if m.r4 is not R4.BEFORE_R4]
    return lines


def chain_lines(repo: Path) -> tuple[list[Line], Chain | None]:
    migrations, unreadable = read_migrations(repo)
    if unreadable:
        lines = [Line(REFUSE, "migrations", problem) for problem in unreadable]
        return [*lines, Line(NOTE, "migration chain", "not checked: a file is unreadable")], None
    found = linear_chain(migrations)
    if found.problems:
        return [Line(REFUSE, "migration chain", problem) for problem in found.problems], None
    lines = [
        Line(
            OK,
            "migration chain",
            f"{len(found.revisions)} migrations, one linear chain, base {found.revisions[0]},"
            f" head {found.head}",
        )
    ]
    if problem := r4.before_r4_problem(found.revisions):
        lines.append(Line(REFUSE, "r4", problem))
    lines += r4_lines(found.revisions, migrations)
    source = head_blob(repo, SCHEMA_PY)
    try:
        if source is None:
            raise MigrationError(f"{SCHEMA_PY}: not at HEAD")
        history = schema_history(SCHEMA_PY, source)
    except MigrationError as error:
        lines.append(Line(REFUSE, "image history", str(error)))
        return lines, found
    if history != found.revisions:
        lines.append(
            Line(
                REFUSE,
                "image history",
                f"{SCHEMA_NAME} in {SCHEMA_PY} differs from the migration chain: the image's"
                " startup check would judge the database against another head",
            )
        )
    else:
        lines.append(Line(OK, "image history", f"{SCHEMA_NAME} is the chain (head {found.head})"))
    return lines, found


# ── 3-4. The template and the settings ──────────────────────────────────────────────────────────


def template_lines(repo: Path, environment: str) -> tuple[list[Line], EnvTemplate | None]:
    where = str(template_path(environment))
    data = head_blob(repo, where)
    if data is None:
        why = (
            f"no committed template {where} at HEAD (M10 commits staging's only, D5 (a);"
            " production's is written with D4's key step)"
        )
        return [Line(REFUSE, "template", why)], None
    try:
        template = parse_template(data, environment=environment)
        choice = embedding_choice(template, load_embedding_catalog())
    except TemplateError as error:
        return [Line(REFUSE, "template", str(error))], None
    lines = [
        Line(
            OK,
            "template",
            f"{where}: {len(template.values)} names; embedder {choice.provider}"
            f" {choice.spec.model} ({choice.spec.dimension}) resolved by the catalog",
        )
    ]
    try:
        database_ca_pin(template)
        lines.append(Line(OK, "database CA pin", f"{where} holds a 64-hex pin (ledger N11)"))
    except TemplateError as error:
        lines.append(Line(REFUSE, "database CA pin", str(error)))
    if STAFF_PUBLIC_ORIGIN not in template.values:
        lines.append(
            Line(
                NOTE,
                "staff origin",
                f"{STAFF_PUBLIC_ORIGIN} is not in {where}: `staff issue-link` stays refused on"
                " this environment until the staff app's hostname is committed (on the day)",
            )
        )
    return lines, template


def settings_lines(template: EnvTemplate, runner: Runner) -> list[Line]:
    """Each distinct refusal of the API's startup rules, with the surfaces it applies to."""
    found: dict[Problem, list[str]] = {}
    for surface in SURFACES:
        for problem in runner(probe_environment(template.values, surface), surface):
            found.setdefault(problem, []).append(surface)
    if not found:
        return [
            Line(
                OK,
                "settings",
                f"the API's startup rules accept the template for {', '.join(SURFACES)}"
                " (placeholder secrets)",
            )
        ]
    return [
        Line(REFUSE, f"settings ({', '.join(surfaces)})", f"{p.rule}: {p.setting}: {p.text}")
        for p, surfaces in found.items()
    ]


# ── 5. The refusal table ────────────────────────────────────────────────────────────────────────


def _r4_doc(answer: str) -> str:
    return f"A fixture.\n\n**Safe with the previous release: {answer}** (R4). More text.\n"


FIXTURE_HISTORY: Final = ("0001", "0002", "0003")
FIXTURE_CHAIN: Final = ("0011", "0012", "0019", "0020", "0021")
FIXTURE_PAID: Final[Mapping[str, str]] = {
    "VECTAPILOT_ENVIRONMENT": min(ZERO_COST_ENVIRONMENTS),  # staging: $0 by construction (D3)
    "VECTAPILOT_API_ALLOW_PAID_LLM": "true",
}


def _environment_fixture(runner: Runner) -> bool:
    refused = [*sorted(LOCAL_ENVIRONMENTS), "prod", "Staging", ""]
    return all(environment_problem(name) for name in refused) and not any(
        environment_problem(name) for name in sorted(DEPLOYED_ENVIRONMENTS)
    )


def _unknown_revision_fixture(runner: Runner) -> bool:
    def status(revisions: tuple[str, ...]) -> Status:
        facts = DatabaseFacts(comment=None, revisions=revisions)
        return revision_finding(
            facts, "deploy", after_migrate=False, history=FIXTURE_HISTORY
        ).status

    return status(("0004",)) is Status.MISS and status(("0003",)) is Status.OK


def _rollback_fixture(runner: Runner) -> bool:
    qualified = QUALIFIED_SAFE["0020"]
    states = {
        "0011": r4.classify("0011", None)[0],  # before R4
        "0012": r4.classify("0012", None)[0],  # before R4
        "0019": r4.classify("0019", _r4_doc("yes"))[0],
        "0020": r4.classify("0020", _r4_doc(qualified))[0],
        "0021": r4.classify("0021", _r4_doc("no"))[0],
    }
    looser = r4.classify("0020", _r4_doc("yes, with two intended differences"))[0]
    elsewhere = r4.classify("0021", _r4_doc(qualified))[0]
    missing = r4.classify("0021", "A docstring without the line.")[0]
    return (
        not rollback_problems(states, FIXTURE_CHAIN, "0019", "0020")  # crosses 0020's line
        and not rollback_problems(states, FIXTURE_CHAIN, "0012", "0019")  # crosses a "yes"
        and bool(rollback_problems(states, FIXTURE_CHAIN, "0019", "0021"))  # crosses a "no"
        and bool(rollback_problems(states, FIXTURE_CHAIN, "0011", "0019"))  # crosses 0012
        and bool(rollback_problems({**states, "0020": looser}, FIXTURE_CHAIN, "0019", "0020"))
        and bool(rollback_problems({**states, "0021": elsewhere}, FIXTURE_CHAIN, "0020", "0021"))
        and bool(rollback_problems({**states, "0021": missing}, FIXTURE_CHAIN, "0020", "0021"))
    )


def _not_safe_fixture(runner: Runner) -> bool:
    """Q1 (shesha 2026-12-23): a migration marked `no` is a reason on a normal deploy; `yes` is
    not."""
    no = Migration("v/0021_x.py", "0021", "0020", r4.classify("0021", _r4_doc("no"))[0], "no")
    yes = Migration("v/0021_x.py", "0021", "0020", r4.classify("0021", _r4_doc("yes"))[0], "yes")
    return _r4_line(no).status == REFUSE and _r4_line(yes).status == OK


def _settings_fixture(runner: Runner) -> bool:
    problems = runner(probe_environment(FIXTURE_PAID, SURFACES[0]), SURFACES[0])
    return any(problem.rule == "settings" for problem in problems)


def _provider_key_fixture(runner: Runner) -> bool:
    return provider_keys_present({"ANTHROPIC_API_KEY": ""}) == ["ANTHROPIC_API_KEY"] and not (
        provider_keys_present({"VECTAPILOT_TRACE_STORE": "on"})
    )


def _smoke_fixture(runner: Runner) -> bool:
    """Ledger N9: the paid environment (production) is outside the smoke's allowlist, the $0 one
    (staging) inside it (R6: named by their sets, never by literal)."""
    return PAID_PROVIDER_ENVIRONMENTS.isdisjoint(SMOKE_ENVIRONMENTS) and (
        ZERO_COST_ENVIRONMENTS <= SMOKE_ENVIRONMENTS
    )


Fixture = Callable[[Runner], bool]


@dataclass(frozen=True)
class Refusal:
    rule: str
    where: str
    fixture: Fixture | None
    """None: built by a later PR (`where`)."""


REFUSAL_TABLE: Final[tuple[Refusal, ...]] = (
    Refusal(
        "an environment other than staging or production (local, test and ci included)",
        "deploy plan",
        _environment_fixture,
    ),
    Refusal(
        "a normal deploy whose database revision this image does not know",
        "release task preflight (PR 7)",
        _unknown_revision_fixture,
    ),
    Refusal(
        "a rollback across a migration not marked safe (0020's qualified line accepted for 0020"
        " only, D-f (a))",
        "deploy plan; check job (PR 14e)",
        _rollback_fixture,
    ),
    Refusal(
        "a migration marked 'no' on a normal deploy, until a two-step release is recorded"
        " (shesha 2026-12-23, Q1)",
        "deploy plan; check job (PR 14d)",
        _not_safe_fixture,
    ),
    Refusal("settings the target refuses", "deploy plan; the API's startup", _settings_fixture),
    Refusal(
        "a provider key in the environment; any --live or paid flag (none exists)",
        "deploy plan, release check",
        _provider_key_fixture,
    ),
    Refusal("the deploy smoke on production (ledger N9)", "deploy smoke", _smoke_fixture),
    Refusal("a run from any ref but main", "PR 14d (every job's condition)", None),
    Refusal("a SHA not on main", "PR 14d (check job)", None),
    Refusal(
        "a required check red, missing or not from ci.yml's push run on main",
        "PR 14d (check job)",
        None,
    ),
    Refusal(
        "a release check not passed (evalgate release --level demo --environment <env>)",
        "PR 14d (check job)",
        None,
    ),
    Refusal("production with a digest no staging smoke passed", "PR 14e", None),
    Refusal("a target older than the release command", "PR 14e", None),
    Refusal(
        "a rollback whose retention files close an open M11 window, unless the purge schedule is"
        " suspended (ledger N10, Q-N10-6 (a))",
        "PR 14e",
        None,
    ),
    Refusal(
        "a rollback whose target's database CA pin differs from main's (N17 (b)(i))",
        "PR 14e",
        None,
    ),
)


def table_lines(runner: Runner, table: Sequence[Refusal] = REFUSAL_TABLE) -> list[Line]:
    lines = []
    for row in table:
        if row.fixture is None:
            lines.append(Line(LATER, "refusal table", f"{row.rule} ({row.where})"))
        elif row.fixture(runner):
            lines.append(Line(OK, "refusal table", f"{row.rule}: refuses its fixture"))
        else:
            lines.append(
                Line(
                    REFUSE, "refusal table", f"{row.rule}: did NOT refuse its fixture ({row.where})"
                )
            )
    return lines


# ── The plan ────────────────────────────────────────────────────────────────────────────────────


def make_plan(repo: Path, environment: str, runner: Runner) -> Plan:
    """Every step above for a deployed `environment` (the caller refuses any other first);
    `Unreadable` (git) and `ProbeError` (the child) propagate."""
    plan = Plan(environment, head_commit(repo), tracked_changes(repo))
    lines, _ = chain_lines(repo)
    plan.lines += lines
    lines, template = template_lines(repo, environment)
    plan.lines += lines
    if template is None:
        plan.lines.append(Line(NOTE, "settings", "not checked without a valid template"))
    else:
        plan.lines += settings_lines(template, runner)
    plan.lines += table_lines(runner)
    plan.working_tree()
    return plan


def cannot_run(why: str) -> str:
    return CANNOT_RUN.format(why=why)


def key_refusal(keys: Sequence[str]) -> str:
    return cannot_run(
        f"a provider key is in this process's environment ({', '.join(keys)}): the plan never"
        " needs one (unset it; names only, never a value)"
    )
