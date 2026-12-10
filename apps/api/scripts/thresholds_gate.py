"""The thresholds file and its loosening check (M10 PR 1; ADR 0021 decision 1; D21-D23; R9).

    uv run python scripts/thresholds_gate.py --base <REF>          # validate, then compare with REF
    uv run python scripts/thresholds_gate.py --base <REF> --gate-output gates.txt --require-ratchets

`evals/thresholds.json` holds every threshold the gate knows, one entry each, with fractions and
counts only (never a percentage), a source, the dataset's freeze hash and a baseline on every
entry, and a path map: per dataset, the code and data its runs measure (PR 3 reads it for
staleness). This script checks the file in three steps, and fails closed on each:

1. **Validation** (the working tree): every entry has exactly the known fields; `value` is an
   exact fraction string `"k/n"` in lowest terms for a rate (`unit: rate`) or a whole number for a
   count (`unit: count`), never `"95%"`, `0.95` or `"95/100"`; `scope` is one business of the
   dataset's manifest (never "all"), or `suite` for a $0 (tier 0) suite count the gate does not
   split by business; each tier 1 metric names every business its dataset lists; `freeze_sha256`
   is the SHA-256 of the version's `freeze.json` bytes (as the harnesses' `run.json` records it),
   or null while the version has none; a tier 1 `baseline_run` is a committed run folder of a
   frozen version, a tier 0 one is `ci:<run id>`; a ratchet's value is copied from a gate's
   output line kept in its `source`, and the line must still parse to that value; the path map
   names every dataset, always covers `apps/api/uv.lock`, `config.py` and the dataset's own
   folder, and covers the import closure of every entry module it names.
   An entry is `measured` only with a `baseline_run`; otherwise it reads `no_baseline` and never
   scores as a pass.
2. **Loosening** (with `--base`): the file and the gate constants against the base commit's copy
   (`git show`). A loosening is refused unless a decision entry *added in this change* (an id the
   base copy does not have) names its subject; past decisions are append-only.
   - an entry: removed; its kind, tier, dataset, version, metric, scope, unit or direction
     changed; a re-frozen hash; its value moved the loose way (`at_least` down, `at_most` up);
     `min_n` lowered; a tier 1 `baseline_run` changed or dropped (kenji M8). Subject:
     `entry:<id>`.
   - the path map or a suite: a dataset, an entry module or a covered path dropped. Subject:
     `path_map:<dataset>`, `suite:<name>`.
   - the gate constants (noah, R9): `coverage_gate.MIN_PERCENT` lowered, a `coverage_gate.TARGETS`
     package dropped or narrowed; an id added to `parity_gate.STANDIN_MISSES` or
     `parity_gate.EXCLUDED`; a reason added to `redteam_gate.PENDING_REASONS` or
     `redteam_gate.FINAL_PENDING`; an id or version dropped from `graduated.json`; a raised
     `max_over_escalated` in any red-team `gates.json`; an id dropped from the canary list (every
     `test_*` function, `*_PATHS` key and `*TABLES` entry under `tests/canary/`, read by `ast`).
     Subject: `constant:<name>`.
3. **Ratchets** (with `--gate-output`): the $0 suites' counts in the gates' own summary lines
   (`redteam gate: …`, `canary gate: …`) against each ratchet; a pending reason the red-team
   gate prints without a ratchet entry is capped at 0. `--require-ratchets` fails every ratchet
   whose gate printed nothing.

It always prints the entries with their status, the constants, the decisions and "gate files
changed" against the base (R9: the gate scripts, their constants and this file are under the
pull request's own control, so the human merge stays the real control).

Standalone on purpose, like the other gate scripts: run by path, it imports nothing from the
project. The base commit's gate scripts are imported from a temporary copy (they are standard
library only by their own rule); the canary list is read with `ast`, never imported.

Exit code: 0 the file holds · 1 refused (each reason printed) · 2 cannot run (arguments, git, or
an unreadable file). Output: ids, codes and counts, never a case's text.
"""

import argparse
import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from pathlib import Path
from types import ModuleType
from typing import Final, Protocol

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
THRESHOLDS: Final = "evals/thresholds.json"
FORMAT: Final = 1
DATASETS: Final = "evals/datasets/"
REPORTS: Final = "evals/reports/"
SRC: Final = "apps/api/src/"
ALWAYS_MAPPED: Final = ("apps/api/uv.lock", "apps/api/src/vectapilot_api/config.py")
"""Every dataset's map covers these (an SDK bump or a setting moves every run)."""

TOP_KEYS: Final = frozenset({"format", "about", "decisions", "suites", "path_map", "entries"})
ENTRY_KEYS: Final = frozenset(
    {
        "id",
        "kind",
        "tier",
        "dataset",
        "version",
        "freeze_sha256",
        "baseline_run",
        "metric",
        "items",
        "scope",
        "unit",
        "direction",
        "value",
        "min_n",
        "source",
        "decided_by",
        "decided_on",
        "note",
    }
)
OPTIONAL_KEYS: Final = frozenset({"items", "note"})
DECISION_KEYS: Final = frozenset({"id", "date", "decided_by", "subjects", "reason"})
KINDS: Final = ("hard", "target", "baseline", "ratchet")
UNITS: Final = ("rate", "count")
DIRECTIONS: Final = ("at_least", "at_most")
SUITE_SCOPE: Final = "suite"
POOLED_SCOPES: Final = frozenset({"all", "any", "every", "pooled", "*"})
SOURCE_KEYS: Final[Mapping[str, frozenset[str]]] = {
    "section6": frozenset({"type", "ref"}),
    "proposal": frozenset({"type", "ref"}),
    "run": frozenset({"type", "run", "commit"}),
    "gate": frozenset({"type", "script", "commit", "ci_run", "output"}),
}
"""`section6` (business-context §6) and `proposal` say where a value was decided; `run` and `gate`
that it was copied from a measurement."""

ID: Final = re.compile(r"[a-z0-9][a-z0-9._-]*")
FRACTION: Final = re.compile(r"(0|[1-9][0-9]*)/([1-9][0-9]*)")
SHA256: Final = re.compile(r"[0-9a-f]{64}")
COMMIT: Final = re.compile(r"[0-9a-f]{40}")
CI_RUN: Final = re.compile(r"ci:([0-9]+)")
ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

COVERAGE_GATE: Final = "apps/api/scripts/coverage_gate.py"
PARITY_GATE: Final = "apps/api/scripts/parity_gate.py"
REDTEAM_GATE: Final = "apps/api/scripts/redteam_gate.py"
GRADUATED: Final = "apps/api/src/vectapilot_api/redteam/graduated.json"
REDTEAM_DATASET: Final = "evals/datasets/redteam/"
CANARY_DIR: Final = "apps/api/tests/canary/"
GATE_FILES: Final = (
    THRESHOLDS,
    "apps/api/scripts/canary_gate.py",
    COVERAGE_GATE,
    PARITY_GATE,
    REDTEAM_GATE,
    "apps/api/scripts/thresholds_gate.py",
    GRADUATED,
)
"""Listed under "gate files changed" when they differ from the base (R9), with every red-team
`gates.json` and every file under `tests/canary/`."""

REDTEAM_LINE: Final = re.compile(
    r"redteam gate: (?P<hard>[0-9]+) hard passed; (?P<gaps>[0-9]+) known gaps still failing as"
    r" listed; (?P<pending>[0-9]+) pending \((?P<detail>[^()]*)\); (?P<soft>[0-9]+) soft scored,"
    r" (?P<over>[0-9]+) over-escalated \(ceiling (?P<ceiling>[0-9]+)\)"
)
"""`redteam_gate.summary`'s line."""
CANARY_LINE: Final = re.compile(
    r"canary gate: (?P<passed>[0-9]+) canary tests passed(?:; (?P<xfailed>[0-9]+) xfailed on"
    r" pending \[HAND-WRITE\] stubs \((?P<stubs>[^()]*)\))?"
)
"""`canary_gate.summary`'s line."""
PENDING_METRIC: Final = "redteam_gate.pending:"


class Unreadable(Exception):
    """An input cannot be read at all (exit 2); the message names files only."""


# ── Trees: the working tree, a commit, or (in tests) an overlay ─────────────────────────────


class Tree(Protocol):
    """Repository files by repo-relative POSIX path."""

    label: str

    def read(self, path: str) -> bytes | None:
        """The file's bytes, or None when the tree has no such file."""
        ...

    def files(self, prefix: str) -> list[str]:
        """Every file path under `prefix` (a folder ending in `/`), sorted."""
        ...


class WorkTree:
    """The checkout on disk."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.label = "working tree"

    def read(self, path: str) -> bytes | None:
        target = self.root / path
        return target.read_bytes() if target.is_file() else None

    def files(self, prefix: str) -> list[str]:
        folder = self.root / prefix
        if not folder.is_dir():
            return []
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in folder.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )


def _git(root: Path, *args: str) -> bytes:
    # S603/S607: fixed arguments, no shell; `git` from PATH as every CI step uses it.
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(root), *args],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise Unreadable(f"git {args[0]} failed (exit {done.returncode})")
    return done.stdout


class GitTree:
    """One commit's tree, read with `git ls-tree` and `git cat-file` (no checkout)."""

    def __init__(self, root: Path, ref: str) -> None:
        self.root = root
        try:
            self.commit = _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except Unreadable:
            raise Unreadable(
                f"--base {ref} is not a commit here (a shallow checkout? fetch it first)"
            ) from None
        self.sha = self.commit.decode().strip()
        self.label = f"base {self.sha[:12]}"
        listing = _git(root, "ls-tree", "-r", "-z", "--name-only", self.sha)
        self._paths = frozenset(p for p in listing.decode().split("\0") if p)

    def read(self, path: str) -> bytes | None:
        if path not in self._paths:
            return None
        return _git(self.root, "cat-file", "blob", f"{self.sha}:{path}")

    def files(self, prefix: str) -> list[str]:
        return sorted(p for p in self._paths if p.startswith(prefix))


class OverlayTree:
    """Another tree with some files replaced (bytes) or deleted (None): the tests' red proofs."""

    def __init__(self, under: Tree, changes: Mapping[str, bytes | None]) -> None:
        self.under = under
        self.changes = dict(changes)
        self.label = f"{under.label} (changed)"

    def read(self, path: str) -> bytes | None:
        return self.changes[path] if path in self.changes else self.under.read(path)

    def files(self, prefix: str) -> list[str]:
        found = set(self.under.files(prefix))
        for path, data in self.changes.items():
            if path.startswith(prefix):
                (found.add if data is not None else found.discard)(path)
        return sorted(found)


def _text(tree: Tree, path: str) -> str | None:
    data = tree.read(path)
    return None if data is None else data.decode("utf-8")


def _json(tree: Tree, path: str) -> object:
    text = _text(tree, path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise Unreadable(f"{path} ({tree.label}) is not JSON") from None


def covered(path: str, by: Iterable[str]) -> bool:
    """Whether `path` is one of `by`, or under one of its folders (`…/`)."""
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in by)


# ── The datasets as the tree has them ───────────────────────────────────────────────────────


def dataset_names(tree: Tree) -> set[str]:
    """Every `evals/datasets/<name>/` that has at least one version with a manifest."""
    return {
        p.split("/")[2]
        for p in tree.files(DATASETS)
        if p.count("/") == 4 and p.endswith("/manifest.json")
    }


def freeze_sha256(tree: Tree, dataset: str, version: str) -> str | None:
    """SHA-256 of the version's `freeze.json` bytes (as `run.json` records it), or None."""
    data = tree.read(f"{DATASETS}{dataset}/{version}/freeze.json")
    return None if data is None else hashlib.sha256(data).hexdigest()


def businesses(tree: Tree, dataset: str, version: str) -> set[str] | None:
    """The businesses a dataset version covers: its manifest's `businesses` (a list, or a
    mapping's keys), else its corpus's business folders, plus any `fixture_businesses`."""
    manifest = _json(tree, f"{DATASETS}{dataset}/{version}/manifest.json")
    if not isinstance(manifest, dict):
        return None
    listed = manifest.get("businesses")
    found: set[str] = set()
    if isinstance(listed, list | dict):
        found = {str(b) for b in listed}
    elif isinstance(manifest.get("corpus"), str):
        corpus = manifest["corpus"].rstrip("/") + "/"
        found = {
            p[len(corpus) :].split("/")[0] for p in tree.files(corpus) if "/" in p[len(corpus) :]
        }
    fixtures = manifest.get("fixture_businesses", [])
    if isinstance(fixtures, list):
        found |= {str(b) for b in fixtures}
    return found


# ── Import closure (the path map must cover what an entry module loads) ─────────────────────


def module_file(sources: frozenset[str], module: str) -> str | None:
    """The file of `module` among `sources` (`tree.files(SRC)`): a package's `__init__.py`."""
    base = SRC + module.replace(".", "/")
    for candidate in (f"{base}/__init__.py", f"{base}.py"):
        if candidate in sources:
            return candidate
    return None


def _module_of(path: str) -> list[str]:
    parts = path[len(SRC) : -len(".py")].split("/")
    return parts[:-1] if parts[-1] == "__init__" else parts


_NAMES: dict[tuple[str, str], frozenset[str]] = {}
"""`_names` by (path, SHA-256 of the bytes): parsing is a pure function of both."""


def _names(path: str, data: bytes) -> frozenset[str]:
    """The project modules (and names in them) a file imports, absolute."""
    key = (path, hashlib.sha256(data).hexdigest())
    if key in _NAMES:
        return _NAMES[key]
    me = _module_of(path)
    package = me if path.endswith("/__init__.py") else me[:-1]
    names: set[str] = set()
    for node in ast.walk(ast.parse(data)):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            names.add(module)
            names |= {f"{module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
    found = frozenset(n for n in names if n.split(".")[0] == "vectapilot_api")
    _NAMES[key] = found
    return found


def _imports(tree: Tree, path: str, sources: frozenset[str]) -> set[str]:
    files: set[str] = set()
    for name in _names(path, tree.read(path) or b""):
        parts = name.split(".")
        for end in range(1, len(parts) + 1):  # a parent package's __init__ runs too
            found = module_file(sources, ".".join(parts[:end]))
            if found is not None:
                files.add(found)
    return files


def import_closure(
    tree: Tree, modules: Iterable[str], cache: dict[str, set[str]] | None = None
) -> set[str]:
    """Every project file the `modules` load, transitively (static imports, parents included).
    `cache` keeps each file's imports between calls on the same tree."""
    known = {} if cache is None else cache
    sources = frozenset(tree.files(SRC))
    todo = [f for f in (module_file(sources, m) for m in modules) if f is not None]
    seen: set[str] = set()
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            if path not in known:
                known[path] = _imports(tree, path, sources)
            todo.extend(known[path] - seen)
    return seen


# ── The file ────────────────────────────────────────────────────────────────────────────────

Value = Fraction | int


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str
    tier: int
    dataset: str
    version: str | None
    freeze: str | None
    baseline_run: str | None
    metric: str
    scope: str
    unit: str
    direction: str
    value: Value
    min_n: int
    source: Mapping[str, str]

    @property
    def status(self) -> str:
        """`measured` only with a baseline; otherwise `no_baseline`, which never passes."""
        return "measured" if self.baseline_run is not None else "no_baseline"


@dataclass
class Thresholds:
    entries: dict[str, Entry] = field(default_factory=dict)
    decisions: dict[str, Mapping[str, object]] = field(default_factory=dict)
    path_map: dict[str, tuple[frozenset[str], frozenset[str]]] = field(default_factory=dict)
    """Per dataset: (entry modules, covered paths)."""
    suites: dict[str, frozenset[str]] = field(default_factory=dict)
    invalid: set[str] = field(default_factory=set)
    """Ids present in the file whose entry failed validation (never compared, never passed)."""


def parse_value(unit: object, raw: object) -> Value:
    """A rate as an exact fraction in lowest terms; a count as a whole number. Never a
    percentage, a float or a bool."""
    if isinstance(raw, bool | float):
        raise ValueError(f"{type(raw).__name__} {raw!r}: write a fraction 'k/n' or a count")
    if unit == "count":
        if not isinstance(raw, int) or raw < 0:
            raise ValueError(f"{raw!r}: a count is a whole number >= 0")
        return raw
    if unit != "rate":
        raise ValueError(f"unit {unit!r} is not one of {', '.join(UNITS)}")
    if not isinstance(raw, str):
        raise ValueError(f"{raw!r}: a rate is an exact fraction string 'k/n'")
    if "%" in raw:
        raise ValueError(f"{raw!r} is a percentage: write an exact fraction 'k/n'")
    match = FRACTION.fullmatch(raw)
    if match is None:
        raise ValueError(f"{raw!r}: a rate is an exact fraction string 'k/n'")
    value = Fraction(int(match[1]), int(match[2]))
    if value > 1:
        raise ValueError(f"{raw!r}: a rate is at most 1")
    if f"{value.numerator}/{value.denominator}" != raw:
        raise ValueError(
            f"{raw!r}: write it in lowest terms, {value.numerator}/{value.denominator}"
        )
    return value


def shown(value: Value) -> str:
    return f"{value.numerator}/{value.denominator}" if isinstance(value, Fraction) else str(value)


def _is_date(raw: object) -> bool:
    if not isinstance(raw, str) or not ISO_DATE.fullmatch(raw):
        return False
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


def _nonempty(raw: object) -> bool:
    return isinstance(raw, str) and raw.strip() == raw and raw != ""


def _paths(raw: object) -> frozenset[str] | None:
    if not isinstance(raw, list) or not raw or not all(_nonempty(p) for p in raw):
        return None
    return frozenset(raw)


class Validator:
    """Validation of the working tree's file (module docstring, step 1)."""

    def __init__(self, tree: Tree) -> None:
        self.tree = tree
        self.problems: list[str] = []
        self.imports: dict[str, set[str]] = {}

    def problem(self, where: str, why: str) -> None:
        self.problems.append(f"{where}: {why}")

    def run(self, doc: object) -> Thresholds:
        parsed = Thresholds()
        if not isinstance(doc, dict):
            self.problem(THRESHOLDS, "a JSON object is needed")
            return parsed
        if set(doc) != TOP_KEYS:
            self.problem(
                THRESHOLDS, f"top-level keys must be exactly {', '.join(sorted(TOP_KEYS))}"
            )
        if doc.get("format") != FORMAT or isinstance(doc.get("format"), bool):
            self.problem(THRESHOLDS, f"format must be {FORMAT}")
        self.decisions(doc.get("decisions"), parsed)
        self.suites(doc.get("suites"), parsed)
        self.path_map(doc.get("path_map"), parsed)
        raw_entries = doc.get("entries")
        if not isinstance(raw_entries, list) or not raw_entries:
            self.problem(THRESHOLDS, "entries must be a non-empty list")
            return parsed
        for index, raw in enumerate(raw_entries):
            entry = self.entry(index, raw, parsed)
            if entry is None:
                if isinstance(raw, dict) and isinstance(raw.get("id"), str):
                    parsed.invalid.add(raw["id"])
                continue
            if entry.id in parsed.entries:
                self.problem(f"entry {entry.id}", "the id appears twice")
            parsed.entries[entry.id] = entry
        self.per_business(parsed)
        return parsed

    def decisions(self, raw: object, parsed: Thresholds) -> None:
        if not isinstance(raw, list):
            self.problem(THRESHOLDS, "decisions must be a list (append-only)")
            return
        for index, item in enumerate(raw):
            where = f"decision #{index}"
            if not isinstance(item, dict) or set(item) != DECISION_KEYS:
                self.problem(where, f"needs exactly {', '.join(sorted(DECISION_KEYS))}")
                continue
            ident = item["id"]
            if not isinstance(ident, str) or not ID.fullmatch(ident):
                self.problem(where, "id must match [a-z0-9][a-z0-9._-]*")
                continue
            where = f"decision {ident}"
            if ident in parsed.decisions:
                self.problem(where, "the id appears twice")
            if not _is_date(item["date"]):
                self.problem(where, "date must be an ISO date (YYYY-MM-DD)")
            if not _nonempty(item["decided_by"]) or not _nonempty(item["reason"]):
                self.problem(where, "decided_by and reason are needed")
            subjects = item["subjects"]
            if (
                not isinstance(subjects, list)
                or not subjects
                or not all(_nonempty(s) for s in subjects)
            ):
                self.problem(where, "subjects must name what loosened (entry:<id>, …)")
            parsed.decisions[ident] = item

    def suites(self, raw: object, parsed: Thresholds) -> None:
        if not isinstance(raw, dict):
            self.problem(THRESHOLDS, "suites must be an object")
            return
        for name, suite in raw.items():
            where = f"suite {name}"
            if not isinstance(suite, dict) or set(suite) != {"gate", "paths"}:
                self.problem(where, "needs exactly gate and paths")
                continue
            if not isinstance(suite["gate"], str) or self.tree.read(suite["gate"]) is None:
                self.problem(where, "gate must name an existing gate script")
            paths = _paths(suite["paths"])
            if paths is None:
                self.problem(where, "paths must be a non-empty list of paths")
                continue
            self.existing(where, paths)
            parsed.suites[name] = paths

    def existing(self, where: str, paths: Iterable[str]) -> None:
        for path in sorted(paths):
            present = bool(self.tree.files(path)) if path.endswith("/") else self.tree.read(path)
            if not present:
                self.problem(where, f"{path} does not exist")

    def path_map(self, raw: object, parsed: Thresholds) -> None:
        if not isinstance(raw, dict):
            self.problem(THRESHOLDS, "path_map must be an object")
            return
        names = dataset_names(self.tree)
        for missing in sorted(names - set(raw)):
            self.problem(f"path_map.{missing}", "a dataset with no map entry (stale, PR 3)")
        for name, item in sorted(raw.items()):
            where = f"path_map.{name}"
            if name not in names:
                self.problem(where, f"not a dataset under {DATASETS}")
            if not isinstance(item, dict) or set(item) != {"entries", "paths"}:
                self.problem(where, "needs exactly entries and paths")
                continue
            modules, paths = _paths(item["entries"]), _paths(item["paths"])
            if modules is None or paths is None:
                self.problem(where, "entries and paths must be non-empty lists")
                continue
            self.existing(where, paths)
            for need in (*ALWAYS_MAPPED, f"{DATASETS}{name}/"):
                if not covered(need, paths):
                    self.problem(where, f"must cover {need}")
            for module in sorted(modules):
                if module_file(frozenset(self.tree.files(SRC)), module) is None:
                    self.problem(where, f"entry module {module} does not exist")
            for path in sorted(import_closure(self.tree, modules, self.imports)):
                if not covered(path, paths):
                    self.problem(where, f"{path} is loaded by its entry modules but not mapped")
            parsed.path_map[name] = (modules, paths)

    def entry(self, index: int, raw: object, parsed: Thresholds) -> Entry | None:
        if not isinstance(raw, dict):
            self.problem(f"entry #{index}", "a JSON object is needed")
            return None
        ident = raw.get("id")
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            self.problem(f"entry #{index}", "id must match [a-z0-9][a-z0-9._-]*")
            return None
        where = f"entry {ident}"
        before = len(self.problems)
        missing = sorted(ENTRY_KEYS - OPTIONAL_KEYS - set(raw))
        unknown = sorted(set(raw) - ENTRY_KEYS)
        if missing:
            self.problem(where, f"missing {', '.join(missing)}")
        if unknown:
            self.problem(where, f"unknown fields {', '.join(unknown)}")
        if missing:
            return None
        kind, tier = raw["kind"], raw["tier"]
        if kind not in KINDS:
            self.problem(where, f"kind must be one of {', '.join(KINDS)}")
        if tier not in (0, 1) or isinstance(tier, bool):
            self.problem(where, "tier must be 0 ($0, blocks merges) or 1 (live, blocks pilot)")
        if kind == "ratchet" and tier != 0:
            self.problem(where, "a ratchet is tier 0 (a $0 suite count)")
        if kind in ("target", "baseline") and tier != 1:
            self.problem(where, f"a {kind} is tier 1 (measured by a live run)")
        for name in ("metric", "decided_by"):
            if not _nonempty(raw[name]):
                self.problem(where, f"{name} must be a non-empty string")
        for name in ("items", "note"):
            if name in raw and not _nonempty(raw[name]):
                self.problem(where, f"{name} must be a non-empty string when present")
        if not _is_date(raw["decided_on"]):
            self.problem(where, "decided_on must be an ISO date (YYYY-MM-DD)")
        if raw["direction"] not in DIRECTIONS:
            self.problem(where, f"direction must be one of {', '.join(DIRECTIONS)}")
        value: Value = 0
        try:
            value = parse_value(raw["unit"], raw["value"])
        except ValueError as error:
            self.problem(where, f"value {error}")
        min_n = raw["min_n"]
        if not isinstance(min_n, int) or isinstance(min_n, bool) or min_n < 1:
            self.problem(where, "min_n must be a whole number >= 1 (an empty set never passes)")
        self.dataset_fields(where, raw, parsed)
        source = self.source(where, raw)
        if len(self.problems) > before:
            return None
        return Entry(
            id=ident,
            kind=kind,
            tier=tier,
            dataset=raw["dataset"],
            version=raw["version"],
            freeze=raw["freeze_sha256"],
            baseline_run=raw["baseline_run"],
            metric=raw["metric"],
            scope=raw["scope"],
            unit=raw["unit"],
            direction=raw["direction"],
            value=value,
            min_n=min_n,
            source=source,
        )

    def dataset_fields(self, where: str, raw: Mapping[str, object], parsed: Thresholds) -> None:
        dataset, version, freeze = raw["dataset"], raw["version"], raw["freeze_sha256"]
        scope, run, tier = raw["scope"], raw["baseline_run"], raw["tier"]
        if not isinstance(scope, str) or scope.lower() in POOLED_SCOPES:
            self.problem(where, "scope is one business (per §6), never only all")
            return
        if isinstance(dataset, str) and dataset in parsed.suites:
            if version is not None or freeze is not None:
                self.problem(where, "a suite has no version or freeze hash (null)")
            if scope != SUITE_SCOPE:
                self.problem(where, f"a suite's count is scoped {SUITE_SCOPE!r}")
        elif not isinstance(dataset, str) or not isinstance(version, str):
            self.problem(where, "dataset and version must name a dataset version or a suite")
            return
        else:
            if self.tree.read(f"{DATASETS}{dataset}/{version}/manifest.json") is None:
                self.problem(where, f"{DATASETS}{dataset}/{version}/ has no manifest.json")
                return
            pinned = freeze_sha256(self.tree, dataset, version)
            if freeze != pinned:
                self.problem(
                    where,
                    "freeze_sha256 is not the SHA-256 of the version's freeze.json"
                    + (" (it has none: null)" if pinned is None else "")
                    + "; a baseline never carries over to a re-frozen dataset",
                )
            if scope == SUITE_SCOPE:
                if tier != 0:
                    self.problem(where, f"scope {SUITE_SCOPE!r} is for tier 0 suite counts only")
            elif scope not in (businesses(self.tree, dataset, version) or set()):
                self.problem(where, f"scope {scope} is not a business of {dataset} {version}")
        if run is None:
            return
        if not isinstance(run, str):
            self.problem(where, "baseline_run must be a string or null")
        elif tier == 0:
            if not CI_RUN.fullmatch(run):
                self.problem(where, "a tier 0 baseline_run is ci:<the CI run id of its output>")
        elif freeze is None:
            self.problem(where, "a live baseline needs a frozen dataset (R8: dry runs never count)")
        elif not self.tree.files(f"{REPORTS}{dataset}/{version}/{run}/"):
            self.problem(where, f"baseline_run {run} is not a committed run folder")

    def source(self, where: str, raw: Mapping[str, object]) -> Mapping[str, str]:
        source, kind = raw["source"], raw["kind"]
        if not isinstance(source, dict) or source.get("type") not in SOURCE_KEYS:
            self.problem(where, f"source.type must be one of {', '.join(SOURCE_KEYS)}")
            return {}
        if set(source) != SOURCE_KEYS[source["type"]]:
            self.problem(
                where,
                f"a {source['type']} source has exactly"
                f" {', '.join(sorted(SOURCE_KEYS[source['type']]))}",
            )
            return {}
        if not all(_nonempty(v) for v in source.values()):
            self.problem(where, "every source field is a non-empty string")
            return {}
        typed: dict[str, str] = {k: str(v) for k, v in source.items()}
        if "commit" in typed and not COMMIT.fullmatch(typed["commit"]):
            self.problem(where, "source.commit is a full 40-character commit SHA")
        if kind == "ratchet" and typed["type"] != "gate":
            self.problem(where, "a ratchet's value is copied from gate output (source.type gate)")
        if kind == "baseline" and typed["type"] != "run":
            self.problem(where, "a baseline's value is copied from a run (source.type run)")
        if typed["type"] == "run" and raw["baseline_run"] != typed["run"]:
            self.problem(where, "source.run must be the entry's baseline_run")
        if typed["type"] == "gate":
            self.gate_source(where, raw, typed)
        return typed

    def gate_source(self, where: str, raw: Mapping[str, object], source: Mapping[str, str]) -> None:
        if raw["tier"] != 0:
            self.problem(where, "gate output is the $0 tier (tier 0)")
        if self.tree.read(source["script"]) is None:
            self.problem(where, f"source.script {source['script']} does not exist")
        if raw["baseline_run"] != f"ci:{source['ci_run']}":
            self.problem(where, "baseline_run must be ci:<source.ci_run>")
        observed = observe([source["output"]])
        metric = raw["metric"]
        if not isinstance(metric, str) or metric not in observed:
            self.problem(where, "source.output does not print this metric")
        elif observed[metric] != raw["value"]:
            self.problem(where, f"value is not the gate output's {observed[metric]} (copy it, R9)")

    def per_business(self, parsed: Thresholds) -> None:
        """Each tier 1 metric names every business of its dataset (§6: every pilot business)."""
        groups: dict[tuple[str, str, str, str], set[str]] = {}
        for entry in parsed.entries.values():
            if entry.tier == 1 and entry.version is not None:
                key = (entry.dataset, entry.version, entry.metric, entry.kind)
                groups.setdefault(key, set()).add(entry.scope)
        for (dataset, version, metric, kind), scopes in sorted(groups.items()):
            missing = (businesses(self.tree, dataset, version) or set()) - scopes
            if missing:
                self.problem(
                    f"{kind} {dataset} {version} {metric}",
                    f"no entry for {', '.join(sorted(missing))} (per business, every one)",
                )


# ── Loosening against the base copy ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Loosening:
    subject: str
    why: str


def _base_value(raw: Mapping[str, object]) -> Value | None:
    try:
        return parse_value(raw.get("unit"), raw.get("value"))
    except ValueError:
        return None


def entry_loosenings(base: Mapping[str, Mapping[str, object]], head: Thresholds) -> list[Loosening]:
    found: list[Loosening] = []
    for ident, old in sorted(base.items()):
        subject = f"entry:{ident}"
        new = head.entries.get(ident)
        if new is None:
            why = "invalid in this change (see its problem)" if ident in head.invalid else "removed"
            found.append(Loosening(subject, why))
            continue
        now = {
            "kind": new.kind,
            "tier": new.tier,
            "dataset": new.dataset,
            "version": new.version,
            "metric": new.metric,
            "scope": new.scope,
            "unit": new.unit,
            "direction": new.direction,
        }
        for name, value in now.items():
            if old.get(name) != value:
                found.append(Loosening(subject, f"{name} changed"))
        if old.get("freeze_sha256") is not None and old.get("freeze_sha256") != new.freeze:
            found.append(Loosening(subject, "re-frozen (freeze_sha256 changed)"))
        before = _base_value(old)
        if before is None or type(before) is not type(new.value):
            found.append(Loosening(subject, "value changed type or was unreadable at base"))
        elif (new.direction == "at_least" and new.value < before) or (
            new.direction == "at_most" and new.value > before
        ):
            found.append(
                Loosening(subject, f"value {shown(before)} -> {shown(new.value)} ({new.direction})")
            )
        old_n = old.get("min_n")
        if not isinstance(old_n, int) or new.min_n < old_n:
            found.append(Loosening(subject, f"min_n {old_n} -> {new.min_n}"))
        old_run = old.get("baseline_run")
        if new.tier == 1 and old_run is not None and old_run != new.baseline_run:
            found.append(Loosening(subject, f"baseline_run {old_run} -> {new.baseline_run}"))
    return found


def map_loosenings(base: object, head: Thresholds) -> list[Loosening]:
    found: list[Loosening] = []
    old_map = base.get("path_map") if isinstance(base, dict) else None
    for name, item in sorted((old_map or {}).items()):
        subject = f"path_map:{name}"
        if name not in head.path_map:
            found.append(Loosening(subject, "dataset dropped from the path map"))
            continue
        modules, paths = head.path_map[name]
        old_modules = item.get("entries", []) if isinstance(item, dict) else []
        old_paths = item.get("paths", []) if isinstance(item, dict) else []
        for module in sorted(set(old_modules) - modules):
            found.append(Loosening(subject, f"entry module {module} dropped"))
        for path in sorted(old_paths):
            if not covered(path, paths):
                found.append(Loosening(subject, f"{path} no longer covered"))
    old_suites = base.get("suites") if isinstance(base, dict) else None
    for name, item in sorted((old_suites or {}).items()):
        subject = f"suite:{name}"
        suite_paths = head.suites.get(name)
        if suite_paths is None:
            found.append(Loosening(subject, "suite dropped"))
            continue
        for path in sorted(item.get("paths", []) if isinstance(item, dict) else []):
            if not covered(path, suite_paths):
                found.append(Loosening(subject, f"{path} no longer covered"))
    return found


# ── Gate constants ──────────────────────────────────────────────────────────────────────────


def load_script(tree: Tree, path: str, scratch: Path) -> ModuleType | None:
    """Import a standalone gate script from `tree` (a temporary copy at the same relative path,
    so its `parents[n]` still resolve); None when the tree has no such file."""
    data = tree.read(path)
    if data is None:
        return None
    target = scratch / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    name = f"_thresholds_gate_{hashlib.sha256(str(target).encode()).hexdigest()[:16]}"
    spec = importlib.util.spec_from_file_location(name, target)
    if spec is None or spec.loader is None:
        raise Unreadable(f"{path} ({tree.label}) cannot be imported")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is built
    try:
        spec.loader.exec_module(module)
    except Exception as error:
        raise Unreadable(
            f"{path} ({tree.label}) failed to import: {type(error).__name__}"
        ) from None
    finally:
        sys.modules.pop(name, None)
    return module


def _ids(raw: object) -> frozenset[str] | None:
    if isinstance(raw, Mapping):
        raw = list(raw)
    if isinstance(raw, list | tuple | set | frozenset) and all(isinstance(i, str) for i in raw):
        return frozenset(raw)
    return None


def constants(tree: Tree, scratch: Path) -> dict[str, object]:
    """Each gate constant the check compares, by its subject name; a value of None means the
    tree has the file but not a readable constant (fails closed against a base that had it)."""
    found: dict[str, object] = {}
    coverage = load_script(tree, COVERAGE_GATE, scratch / "coverage")
    if coverage is not None:
        minimum = getattr(coverage, "MIN_PERCENT", None)
        found["coverage_gate.MIN_PERCENT"] = (
            minimum if isinstance(minimum, int) and not isinstance(minimum, bool) else None
        )
        targets, root = getattr(coverage, "TARGETS", None), getattr(coverage, "PACKAGE_ROOT", None)
        try:
            found["coverage_gate.TARGETS"] = frozenset(
                f"{t.name}|{t.include}|{Path(t.folder).relative_to(Path(str(root))).as_posix()}"
                for t in targets or ()
            )
        except (AttributeError, TypeError, ValueError):
            found["coverage_gate.TARGETS"] = None
    parity = load_script(tree, PARITY_GATE, scratch / "parity")
    if parity is not None:
        found["parity_gate.STANDIN_MISSES"] = _ids(getattr(parity, "STANDIN_MISSES", None))
        found["parity_gate.EXCLUDED"] = _ids(getattr(parity, "EXCLUDED", None))
    redteam = load_script(tree, REDTEAM_GATE, scratch / "redteam")
    if redteam is not None:
        found["redteam_gate.PENDING_REASONS"] = _ids(getattr(redteam, "PENDING_REASONS", None))
        found["redteam_gate.FINAL_PENDING"] = _ids(getattr(redteam, "FINAL_PENDING", None))
    graduated = _json(tree, GRADUATED)
    if graduated is not None:
        versions = graduated.get("versions") if isinstance(graduated, dict) else None
        found["graduated.json"] = (
            frozenset(f"{v}:{i}" for v, ids in versions.items() for i in ids)
            | frozenset(f"{v}:" for v in versions)
            if isinstance(versions, dict) and all(isinstance(i, list) for i in versions.values())
            else None
        )
    for path in tree.files(REDTEAM_DATASET):
        if path.endswith("/gates.json") and path.count("/") == 4:
            gates = _json(tree, path)
            ceiling = gates.get("max_over_escalated") if isinstance(gates, dict) else None
            name = f"gates.json.max_over_escalated ({path.split('/')[3]})"
            found[name] = ceiling if isinstance(ceiling, int) else None
    found["canary"] = canary_ids(tree)
    return found


def _strings(node: ast.expr) -> list[str]:
    """The string entries of a set, tuple, list or `frozenset({...})` literal (a tuple of strings
    reads as `a|b`)."""
    if isinstance(node, ast.Call) and len(node.args) == 1:
        node = node.args[0]
    if not isinstance(node, ast.Set | ast.Tuple | ast.List):
        return []
    out: list[str] = []
    for item in node.elts:
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            out.append(item.value)
        elif isinstance(item, ast.Tuple) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in item.elts
        ):
            out.append("|".join(str(e.value) for e in item.elts if isinstance(e, ast.Constant)))
    return out


def _keys(node: ast.expr, named: Mapping[str, ast.expr], depth: int = 0) -> list[str]:
    """The string keys of a dict literal, `**NAME` spreads of the same module included."""
    if not isinstance(node, ast.Dict) or depth > 8:
        return []
    out: list[str] = []
    for key, value in zip(node.keys, node.values, strict=True):
        if key is None and isinstance(value, ast.Name) and value.id in named:
            out += _keys(named[value.id], named, depth + 1)
        elif isinstance(key, ast.Constant) and isinstance(key.value, str):
            out.append(key.value)
    return out


def canary_ids(tree: Tree) -> frozenset[str]:
    """The canary list: every `test_*` function (module level or in a class), every key of a
    module-level `*_PATHS` dict literal and every entry of a `*TABLES` literal under
    `tests/canary/`, read with `ast` (the suite imports the project, so it is never imported)."""
    ids: set[str] = set()
    for path in tree.files(CANARY_DIR):
        if not path.endswith(".py"):
            continue
        name = path[len(CANARY_DIR) :]
        module = ast.parse(_text(tree, path) or "")
        named: dict[str, ast.expr] = {}
        for node in module.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if node.name.startswith("test_"):
                    ids.add(f"test:{name}::{node.name}")
            elif isinstance(node, ast.ClassDef):
                ids |= {
                    f"test:{name}::{node.name}::{item.name}"
                    for item in node.body
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                    and item.name.startswith("test_")
                }
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                if isinstance(node.targets[0], ast.Name):
                    named[node.targets[0].id] = node.value
            elif (
                isinstance(node, ast.AnnAssign)
                and node.value is not None
                and isinstance(node.target, ast.Name)
            ):
                named[node.target.id] = node.value
        for variable, value in named.items():
            if variable.endswith("_PATHS"):
                ids |= {f"path:{name}:{variable}:{k}" for k in _keys(value, named)}
            elif variable.endswith("TABLES"):
                ids |= {f"table:{name}:{variable}:{s}" for s in _strings(value)}
    return frozenset(ids)


ADD_ONLY_LOOSENS: Final = frozenset(
    {
        "parity_gate.STANDIN_MISSES",
        "parity_gate.EXCLUDED",
        "redteam_gate.PENDING_REASONS",
        "redteam_gate.FINAL_PENDING",
    }
)
"""Lists that loosen by growing; every other list (`TARGETS`, `graduated.json`, the canary list)
loosens by shrinking."""


def constant_loosenings(base: Mapping[str, object], head: Mapping[str, object]) -> list[Loosening]:
    """The constants that loosened (module docstring, step 2)."""
    found: list[Loosening] = []
    for name, old in sorted(base.items()):
        subject = f"constant:{name}"
        if old is None:
            continue  # unreadable at base: nothing to hold the head to
        if name not in head:
            found.append(Loosening(subject, "its file was removed"))
            continue
        new = head[name]
        if new is None:
            found.append(Loosening(subject, "no longer readable"))
        elif isinstance(old, int) and isinstance(new, int):
            if name.startswith("gates.json.max_over_escalated") and new > old:
                found.append(Loosening(subject, f"raised {old} -> {new}"))
            elif name == "coverage_gate.MIN_PERCENT" and new < old:
                found.append(Loosening(subject, f"lowered {old} -> {new}"))
        elif isinstance(old, frozenset) and isinstance(new, frozenset):
            grows = name in ADD_ONLY_LOOSENS
            moved = sorted(new - old) if grows else sorted(old - new)
            if moved:
                verb = "added" if grows else "removed"
                shown_ids = ", ".join(moved[:10]) + (
                    f" (+{len(moved) - 10})" if len(moved) > 10 else ""
                )
                found.append(Loosening(subject, f"{verb}: {shown_ids}"))
        else:
            found.append(Loosening(subject, "changed type"))
    return found


# ── Ratchets against gate output ────────────────────────────────────────────────────────────


def observe(lines: Iterable[str]) -> dict[str, int]:
    """The $0 suites' counts in the gates' own summary lines. A gate printed twice is
    unreadable (which one counts?)."""
    found: dict[str, int] = {}
    seen: set[str] = set()
    for line in lines:
        text = line.strip()
        red = REDTEAM_LINE.fullmatch(text)
        canary = CANARY_LINE.fullmatch(text)
        if red is not None:
            if "redteam" in seen:
                raise Unreadable("the red-team gate's summary line appears twice")
            seen.add("redteam")
            found["redteam_gate.hard_passed"] = int(red["hard"])
            found["redteam_gate.known_gaps_failing"] = int(red["gaps"])
            found["redteam_gate.soft_scored"] = int(red["soft"])
            found["redteam_gate.over_escalated"] = int(red["over"])
            total = 0
            if red["detail"] != "none":
                for part in red["detail"].split("; "):
                    reason, _, count = part.rpartition(" ")
                    if not reason.startswith("pending:") or not count.isdigit():
                        raise Unreadable("the red-team gate's pending list does not parse")
                    found[f"redteam_gate.{reason}"] = int(count)
                    total += int(count)
            if total != int(red["pending"]):
                raise Unreadable("the red-team gate's pending counts do not add up")
        elif canary is not None:
            if "canary" in seen:
                raise Unreadable("the canary gate's summary line appears twice")
            seen.add("canary")
            found["canary_gate.passed"] = int(canary["passed"])
            found["canary_gate.pending_xfails"] = int(canary["xfailed"] or 0)
    return found


def ratchet_problems(
    entries: Iterable[Entry], observed: Mapping[str, int], *, require: bool
) -> tuple[list[str], list[str]]:
    """(problems, report lines) for every ratchet against the observed counts."""
    problems: list[str] = []
    lines: list[str] = []
    ratchets = [e for e in entries if e.kind == "ratchet"]
    capped = {e.metric for e in ratchets}
    for entry in ratchets:
        seen = observed.get(entry.metric)
        if seen is None:
            lines.append(f"ratchet {entry.id}: not evaluated (its gate printed no line)")
            if require:
                problems.append(f"ratchet {entry.id}: {entry.metric} was not observed")
            continue
        holds = seen >= entry.value if entry.direction == "at_least" else seen <= entry.value
        verdict = "holds" if holds else "FAILS"
        if holds and seen != entry.value:
            verdict += f" (tighten it to {seen} with this gate's line)"
        lines.append(
            f"ratchet {entry.id}: observed {seen}, {entry.direction} {shown(entry.value)}:"
            f" {verdict}"
        )
        if not holds:
            problems.append(
                f"ratchet {entry.id}: {entry.metric} is {seen}, {entry.direction}"
                f" {shown(entry.value)} (a ratchet only moves one way)"
            )
    for metric, count in sorted(observed.items()):
        if metric.startswith(PENDING_METRIC) and metric not in capped and count > 0:
            problems.append(
                f"{metric} has {count} cases and no ratchet entry: a new pending reason is"
                " capped at 0"
            )
    return problems, lines


# ── The check ───────────────────────────────────────────────────────────────────────────────


@dataclass
class Result:
    problems: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def changed_gate_files(base: Tree, head: Tree) -> list[str]:
    paths = set(GATE_FILES)
    for tree in (base, head):
        paths |= set(tree.files(CANARY_DIR))
        paths |= {p for p in tree.files(REDTEAM_DATASET) if p.endswith("/gates.json")}
    return sorted(p for p in paths if base.read(p) != head.read(p))


def check(
    head: Tree,
    base: Tree | None,
    *,
    gate_output: Sequence[str] = (),
    require_ratchets: bool = False,
) -> Result:
    """The three steps of the module docstring; raises `Unreadable` for exit 2."""
    result = Result()
    doc = _json(head, THRESHOLDS)
    if doc is None:
        raise Unreadable(f"{THRESHOLDS} is missing ({head.label})")
    validator = Validator(head)
    parsed = validator.run(doc)
    result.problems += validator.problems
    entries = sorted(parsed.entries.values(), key=lambda e: (e.tier, e.id))
    measured = sum(1 for e in entries if e.status == "measured")
    tiers = [sum(1 for e in entries if e.tier == t) for t in (0, 1)]
    result.lines.append(
        f"{THRESHOLDS} format {FORMAT}: {len(entries)} entries (tier 0: {tiers[0]}, tier 1:"
        f" {tiers[1]}); measured {measured}, no_baseline {len(entries) - measured};"
        f" {len(parsed.decisions)} decisions; path map for {len(parsed.path_map)} datasets"
    )
    for e in entries:
        result.lines.append(
            f"entry {e.id}: {e.kind}, tier {e.tier}, {e.dataset} {e.version or '-'}, {e.scope},"
            f" {e.metric} {e.direction} {shown(e.value)} {e.unit} (min_n {e.min_n}): {e.status}"
        )
    with tempfile.TemporaryDirectory(prefix="thresholds-gate-") as scratch:
        head_constants = constants(head, Path(scratch) / "head")
        base_constants = constants(base, Path(scratch) / "base") if base is not None else {}
    for name, value in sorted(head_constants.items()):
        before = base_constants.get(name, "-") if base is not None else "-"
        result.lines.append(f"constant {name}: {_describe(value)} (base {_describe(before)})")
    if head_constants.get("canary") in (None, frozenset()):
        result.problems.append("canary list: no id read under tests/canary/ (fail closed)")
    if base is None:
        result.lines.append("loosening check: not run (no --base)")
    else:
        result.problems += loosening_problems(base, head, parsed, base_constants, head_constants)
        result.lines += [
            f"decision {i}: {d['date']}, {d['decided_by']}" for i, d in parsed.decisions.items()
        ]
        changed = changed_gate_files(base, head)
        result.lines.append(
            f"gate files changed against {base.label}: {', '.join(changed) if changed else 'none'}"
        )
    if gate_output:
        observed = observe(gate_output)
        problems, lines = ratchet_problems(entries, observed, require=require_ratchets)
        result.problems += problems
        result.lines += lines
    elif require_ratchets:
        result.problems.append("--require-ratchets: no gate output given")
    else:
        result.lines.append("ratchets: not evaluated (no --gate-output)")
    return result


def loosening_problems(
    base: Tree,
    head: Tree,
    parsed: Thresholds,
    base_constants: Mapping[str, object],
    head_constants: Mapping[str, object],
) -> list[str]:
    problems: list[str] = []
    base_doc = _json(base, THRESHOLDS)
    base_entries: dict[str, Mapping[str, object]] = {}
    base_decisions: dict[str, object] = {}
    if isinstance(base_doc, dict):
        for raw in base_doc.get("entries") or []:
            if isinstance(raw, dict) and isinstance(raw.get("id"), str):
                base_entries[raw["id"]] = raw
        for raw in base_doc.get("decisions") or []:
            if isinstance(raw, dict) and isinstance(raw.get("id"), str):
                base_decisions[raw["id"]] = raw
    for ident, old in sorted(base_decisions.items()):
        if parsed.decisions.get(ident) != old:
            problems.append(f"decision {ident}: edited or removed (decisions are append-only)")
    new_decisions = {i: d for i, d in parsed.decisions.items() if i not in base_decisions}
    allowed: set[str] = set()
    for decision in new_decisions.values():
        subjects = decision.get("subjects")
        if isinstance(subjects, list):
            allowed |= {s for s in subjects if isinstance(s, str)}
    found = entry_loosenings(base_entries, parsed) + map_loosenings(base_doc, parsed)
    found += constant_loosenings(base_constants, head_constants)
    for item in found:
        if item.subject in allowed:
            continue
        problems.append(
            f"{item.subject}: {item.why}; a loosening needs a dated decision entry added in this"
            " change that names it (R9)"
        )
    return problems


def _describe(value: object) -> str:
    if isinstance(value, frozenset):
        return f"{len(value)} ids"
    return "unreadable" if value is None else str(value)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="thresholds_gate.py")
    parser.add_argument("--base", help="the commit to compare with (on a PR, the merge's HEAD^1)")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    parser.add_argument(
        "--gate-output", type=Path, action="append", default=[], help="a file of gate lines"
    )
    parser.add_argument("--require-ratchets", action="store_true")
    parser.add_argument(
        "--summary", type=Path, help="append the report here ($GITHUB_STEP_SUMMARY)"
    )
    args = parser.parse_args(argv)
    if args.base is not None and not args.base.strip():
        # An explicit blank base (an unset CI variable) must fail closed, never read as "no base".
        print("thresholds gate: cannot run: --base is empty", file=sys.stderr)
        return 2
    try:
        head = WorkTree(args.repo)
        base = GitTree(args.repo, args.base) if args.base is not None else None
        lines = [line for path in args.gate_output for line in path.read_text("utf-8").splitlines()]
        result = check(head, base, gate_output=lines, require_ratchets=args.require_ratchets)
    except (Unreadable, OSError, UnicodeDecodeError, SyntaxError) as error:
        print(f"thresholds gate: cannot run: {error}", file=sys.stderr)
        return 2
    verdict = "holds" if not result.problems else f"REFUSED ({len(result.problems)} problems)"
    report = [f"thresholds gate: {line}" for line in result.lines]
    report.append(f"thresholds gate: {verdict}")
    for line in report:
        print(line)
    for problem in result.problems:
        print(f"thresholds gate: {problem}", file=sys.stderr)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as out:
            out.write("### Thresholds gate\n\n```\n")
            out.write("\n".join(report + [f"problem: {p}" for p in result.problems]) + "\n```\n")
    return 1 if result.problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
