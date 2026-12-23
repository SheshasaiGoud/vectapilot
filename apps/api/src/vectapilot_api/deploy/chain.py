"""The migration chain and each migration's R4 line, read from source with `ast` (M10 PR 14a).

`deploy plan` (`plan.py`) reads HEAD's `apps/api/migrations/versions/*.py` as text and parses each
file with `ast`: no migration is imported or run, so the plan needs no database, no Alembic
environment and no settings. Pure functions on bytes and plain values.

**The chain.** Each file sets `revision`, `down_revision`, `branch_labels` and `depends_on` at
module level, as literals (Alembic's template), and binds none of them anywhere else (in a
function, a loop, by `global`, an import or a tuple assignment: refused, since `ast` reads only the
module-level literal). The plan requires one linear chain: exactly one base, every parent known,
no parent with two children (a branch), exactly one head, no merge (a tuple `down_revision`), no
`branch_labels` or `depends_on`, every migration reachable from the base, each revision once and
each file named `<revision>_…py`. Every problem is listed, never only the first (`linear_chain`).
What Alembic itself makes of the files is CI's check, not this one:
`tests/deploy/test_schema.py::test_the_history_is_alembics_chain_oldest_first` compares
Alembic's own walk with `SCHEMA_HISTORY`, which the plan compares with this chain.

**R4** (M10 plan, R4): every migration states in its docstring whether it is safe with the
previous release, on one line of exactly this form, and the phrase "safe with the previous
release" appears exactly once in the whole docstring (any case, whitespace folded, so a second
answer on the same line or a wrapped mention in prose is refused; zara's B1 on PR 14a):

    **Safe with the previous release: <answer>** (R4)
    **Safe with the previous release: <answer>** (R4). <prose>

What the prose after `(R4). ` says is the reviewer's to judge: the check reads the answer only.

The answer is decided strictly (`classify`), against a reviewed table (shesha 2026-12-23, D-f (a);
zara's N7 on ledger N10):

- `yes`, for any migration: safe;
- `no`: not safe. A rollback across it is refused, and so is a normal deploy (shesha
  2026-12-23, Q1): the release job migrates before traffic moves, while old instances still
  serve, and no two-step release is designed or recorded yet (0013-0020 all say `yes`);
- a qualified answer listed in `QUALIFIED_SAFE` for exactly that revision, character for
  character: safe. Today one entry, 0020's `yes, with one intended difference` (an older image's
  purge fails for a business whose M11 hold is open: the point of ledger N10);
- anything else, another qualifier included: unrecognized, a refusal;
- no line: before R4 for the migrations written before it (`BEFORE_R4`, 0001-0012, frozen), a
  refusal for every other one;
- the phrase more than once, or one line not of the form above: a refusal.

**Why 0001-0012 do not fail the plan.** R4 was decided on 2026-12-09 with the M10 plan; 0013 is the
first migration written after it, and merged migrations are frozen. A rollback range is the
migrations after the target's head up to the database's revision; no deployed database exists
below the first deploy's head (0020 or later), and PR 14e refuses targets older than the release
command, so no range reaches them. Still, `rollback_problems` counts a before-R4 migration inside
a range as not safe (fails closed), so the note in the plan never becomes a pass by mistake.

Every message names files, revisions and rules, never a file's other text (R7).
"""

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

VERSIONS_DIR: Final = "apps/api/migrations/versions"
"""Relative to the repository root, as git names it."""

REVISION: Final = re.compile(r"[0-9]{4}")
"""Our revision ids: four digits, taken in merge order (the M10 plan)."""

R4_PHRASE: Final = "safe with the previous release"
"""Compared case-insensitively: any line holding it is an R4 line, well-formed or not."""
R4_LINE: Final = re.compile(
    r"\*\*Safe with the previous release: (?P<answer>[^*\n]+)\*\* \(R4\)(?:\. .*)?"
)
"""The one accepted form of an R4 line (module docstring), matched against the whole line: the
line ends at `(R4)`, or goes on with `. ` and prose, as all eight real lines (0013-0020) do."""

SAFE: Final = "yes"
NOT_SAFE: Final = "no"
QUALIFIED_SAFE: Final[Mapping[str, str]] = {
    "0020": "yes, with one intended difference",
}
"""Reviewed table (shesha 2026-12-23, D-f (a); zara's N7 on ledger N10): a qualified "yes" is safe
only for the revision listed, and only character for character. Adding an entry is a reviewed
change like a threshold (shesha 2026-12-23, Q2): `scripts/thresholds_gate.py` refuses a row
added or changed here, against the base, without a dated decision by shesha added in the same
change that names `constant:chain.QUALIFIED_SAFE` (in `evals/thresholds.json`'s `decisions`),
and a test pins the table."""

BEFORE_R4: Final = frozenset(f"{n:04d}" for n in range(1, 13))
"""0001-0012: written before R4 existed (2026-12-09), frozen, with no R4 line (module
docstring). A test pins the set; the plan also requires it to be the chain's beginning."""


class R4(StrEnum):
    SAFE = "safe"
    QUALIFIED = "safe, qualified"
    NOT_SAFE = "not safe"
    BEFORE_R4 = "before R4"
    MISSING = "missing"
    UNRECOGNIZED = "unrecognized"
    MALFORMED = "malformed"
    TWICE = "more than once"


ROLLBACK_SAFE: Final = frozenset({R4.SAFE, R4.QUALIFIED})
"""The only states a rollback may cross."""
REFUSED_BY_PLAN: Final = frozenset(
    {R4.NOT_SAFE, R4.MISSING, R4.UNRECOGNIZED, R4.MALFORMED, R4.TWICE}
)
"""States the plan refuses outright. `NOT_SAFE` among them until a two-step release is designed
and recorded (shesha 2026-12-23, Q1). `BEFORE_R4` is a frozen fact, a note in the plan
[proposal], and may never be crossed by a rollback."""


class MigrationError(ValueError):
    """A migration file the plan cannot read (fixed text: the file and the rule)."""


@dataclass(frozen=True)
class Migration:
    path: str
    revision: str
    down_revision: str | None
    r4: R4
    answer: str | None
    """The R4 line's answer as written, for the report (None without a well-formed line)."""


_FIELDS: Final = ("revision", "down_revision", "branch_labels", "depends_on")


NAMED: Final = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.ExceptHandler,
    ast.MatchAs,
    ast.MatchStar,
)
"""Nodes that bind their `name` (a string, not an `ast.Name`)."""


def _bound_elsewhere(tree: ast.Module) -> list[str]:
    """The fields bound anywhere but by a plain module-level assignment: a store or `del` of the
    name below module level or in a tuple target, a `global` or `nonlocal`, an import alias, a
    function, class or exception name."""
    top: set[int] = set()
    for statement in tree.body:
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            top.add(id(statement.target))
        elif (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
        ):
            top.add(id(statement.targets[0]))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            if node.id in _FIELDS and id(node) not in top:
                found.add(node.id)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            found |= set(node.names) & set(_FIELDS)
        elif isinstance(node, ast.alias) and (node.asname or node.name) in _FIELDS:
            found.add(node.asname or node.name)
        elif isinstance(node, NAMED) and node.name in _FIELDS:
            found.add(node.name)
    return sorted(found)


def _module_values(tree: ast.Module, path: str) -> dict[str, object]:
    """The four fields, each a module-level literal assigned once and bound nowhere else
    (`MigrationError` otherwise)."""
    if elsewhere := _bound_elsewhere(tree):
        raise MigrationError(
            f"{path}: {', '.join(elsewhere)} bound below module level or other than by a plain"
            " assignment: the plan reads module-level literals only"
        )
    values: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name, value = node.targets[0].id, node.value
        else:
            continue
        if name not in _FIELDS:
            continue
        if name in values:
            raise MigrationError(f"{path}: {name} is set twice")
        if value is None:
            raise MigrationError(f"{path}: {name} has no value")
        try:
            values[name] = ast.literal_eval(value)
        except ValueError:
            raise MigrationError(f"{path}: {name} is not a literal") from None
    return values


def r4_line(docstring: str | None) -> tuple[R4, str | None]:
    """The docstring's R4 state before the table: `MISSING`, `TWICE`, `MALFORMED`, or `SAFE` as a
    placeholder with the answer (`classify` decides the answer). The phrase is counted as
    occurrences in the whole docstring, case and whitespace folded, never as lines holding it."""
    text = docstring or ""
    occurrences = " ".join(text.casefold().split()).count(R4_PHRASE)
    if occurrences == 0:
        return R4.MISSING, None
    if occurrences > 1:
        return R4.TWICE, None
    lines = [line for line in text.splitlines() if R4_PHRASE in line.casefold()]
    if len(lines) != 1:  # the one occurrence wraps across lines or spaces
        return R4.MALFORMED, None
    match = R4_LINE.fullmatch(lines[0])
    if match is None:
        return R4.MALFORMED, None
    return R4.SAFE, match.group("answer")


def classify(revision: str, docstring: str | None) -> tuple[R4, str | None]:
    """The migration's R4 state and its answer as written (module docstring)."""
    state, answer = r4_line(docstring)
    if state is R4.MISSING:
        return (R4.BEFORE_R4 if revision in BEFORE_R4 else R4.MISSING), None
    if answer is None:
        return state, None
    if answer == SAFE:
        return R4.SAFE, answer
    if answer == NOT_SAFE:
        return R4.NOT_SAFE, answer
    if QUALIFIED_SAFE.get(revision) == answer:
        return R4.QUALIFIED, answer
    return R4.UNRECOGNIZED, answer


def parse_migration(path: str, source: bytes) -> Migration:
    """One migration file's chain fields and R4 state, from its source (never imported)."""
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError):
        raise MigrationError(f"{path}: not valid Python") from None
    values = _module_values(tree, path)
    revision = values.get("revision")
    if not isinstance(revision, str) or REVISION.fullmatch(revision) is None:
        raise MigrationError(f"{path}: revision is not four digits")
    name = path.rsplit("/", 1)[-1]
    if not name.startswith(f"{revision}_"):
        raise MigrationError(f"{path}: the file name does not start with its revision {revision}")
    down = values.get("down_revision")
    if down is not None and not isinstance(down, str):
        raise MigrationError(
            f"{path}: down_revision is not one revision (a merge or a list): the chain is linear"
        )
    for field in ("branch_labels", "depends_on"):
        if values.get(field) is not None:
            raise MigrationError(f"{path}: {field} is set: a linear chain has neither")
    state, answer = classify(revision, ast.get_docstring(tree, clean=False))
    return Migration(path, revision, down, state, answer)


@dataclass(frozen=True)
class Chain:
    revisions: tuple[str, ...]
    """Oldest first; empty when `problems` is not."""
    problems: tuple[str, ...]

    @property
    def head(self) -> str | None:
        return self.revisions[-1] if self.revisions else None


def linear_chain(migrations: Sequence[Migration]) -> Chain:
    """The one linear chain through `migrations`, or every problem that prevents it."""
    problems: list[str] = []
    by_revision: dict[str, Migration] = {}
    for migration in migrations:
        if migration.revision in by_revision:
            problems.append(
                f"revision {migration.revision} is set by two files:"
                f" {by_revision[migration.revision].path}, {migration.path}"
            )
        else:
            by_revision[migration.revision] = migration
    if not by_revision:
        return Chain((), ("no migration found",))
    bases = sorted(r for r, m in by_revision.items() if m.down_revision is None)
    if len(bases) != 1:
        problems.append(f"{len(bases)} bases (down_revision None): {', '.join(bases) or 'none'}")
    children: dict[str, list[str]] = {}
    for revision, migration in sorted(by_revision.items()):
        if migration.down_revision is None:
            continue
        if migration.down_revision not in by_revision:
            problems.append(f"{revision}'s down_revision {migration.down_revision} is no migration")
        children.setdefault(migration.down_revision, []).append(revision)
    for parent, kids in sorted(children.items()):
        if len(kids) > 1:
            problems.append(f"branched at {parent}: {', '.join(kids)} share it as down_revision")
    heads = sorted(r for r in by_revision if r not in children)
    if len(heads) != 1:
        problems.append(f"{len(heads)} heads: {', '.join(heads) or 'none'}")
    if problems:
        return Chain((), tuple(problems))
    chain = [bases[0]]
    while chain[-1] in children:
        chain.append(children[chain[-1]][0])
    if len(chain) != len(by_revision):
        unreached = sorted(set(by_revision) - set(chain))
        return Chain((), (f"not reachable from the base {bases[0]}: {', '.join(unreached)}",))
    return Chain(tuple(chain), ())


def before_r4_problem(chain: Sequence[str]) -> str | None:
    """`BEFORE_R4` must be exactly the chain's beginning: a later migration can never be exempt."""
    if set(chain[: len(BEFORE_R4)]) != BEFORE_R4:
        return "the migrations before R4 (0001-0012) are not the chain's first twelve"
    return None


def rollback_problems(
    states: Mapping[str, R4], chain: Sequence[str], target_head: str, database_revision: str
) -> list[str]:
    """Why a rollback from a database at `database_revision` to an image whose head is
    `target_head` is refused (empty: allowed). Every migration after the target's head up to the
    database's revision must be safe (`ROLLBACK_SAFE`); a migration before R4 or with no state
    counts as not safe. Built here for the refusal table; PR 14e's check job calls it."""
    unknown = [r for r in (target_head, database_revision) if r not in chain]
    if unknown:
        return [f"revision {r} is not on the chain" for r in unknown]
    start, end = chain.index(target_head), chain.index(database_revision)
    if end < start:
        return [
            f"the database ({database_revision}) is behind the target's head ({target_head}):"
            " that is a deploy, not a rollback"
        ]
    problems = []
    for revision in chain[start + 1 : end + 1]:
        state = states.get(revision)
        if state not in ROLLBACK_SAFE:
            what = state.value if state is not None else "no R4 state"
            problems.append(f"{revision} is not safe with the previous release ({what})")
    return problems
