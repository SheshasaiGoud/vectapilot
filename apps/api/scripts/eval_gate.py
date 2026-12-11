"""The eval gate (M10 PR 2; ADR 0021 decision 1; D24 (a); R9): the $0 checks that need neither
the services nor the tests, in their own CI job beside the 4 shards, with a JSON verdict that the
required `api (lint, types, tests)` job checks.

    python scripts/eval_gate.py run --base <REF> --verdict <FILE> [--summary FILE]
    python scripts/eval_gate.py verify --verdict <FILE> --commit <SHA>

`run` (the `api eval gate` job, full history), three steps:

1. **The loosening check**: `scripts/thresholds_gate.py --base <REF>` (M10 PR 1) as a child
   process, never imported. It passes only when the child exits 0 *and* its last stdout line is
   exactly `thresholds gate: holds`; a child that exits 0 without that line (zara B1: an early
   `SystemExit(0)`, `os._exit(0)` or a patched `__main__`) is refused, so code from the pull
   request's head never gets to end this check green on its own. The child also prints "gate
   files changed" against the base (R9), which this gate repeats: one list, one owner.
2. **The dataset-state table**: per `evals/datasets/<name>/<version>/`, the manifest's `stage` and
   the SHA-256 of `freeze.json` (the bytes, as every harness's `run.json` records it), and how
   each moved against the base. Refused: a manifest whose `dataset` or `version` is not its
   folder's, a stage outside `collecting`, `draft`, `frozen`, `frozen` without `freeze.json`, or
   `freeze.json` without `frozen` (each harness's own invariant). A version frozen at the base
   that this change re-freezes, un-freezes or removes is refused by the thresholds gate (subject
   `dataset:<name>/<version>`, a dated decision by shesha the only way out; shesha, 2026-12-11),
   so it reaches this gate through the child's verdict; the table's "against base" column names
   the move.
   Read: the manifests' `dataset`, `version` and `stage` fields and `freeze.json`'s bytes (for
   the hash) only, never a case, row, document or gold file.
3. **Committed live runs re-scored** (M10 PR 3): `scripts/rescore_gate.py` as a second child
   process, the same way as step 1: it passes only on exit 0 with its last line exactly
   `rescore gate: holds (<n> committed live runs re-scored, <k> stale)` (`RESCORE_HOLDS`, a
   literal here).
   It runs each harness's own `summarize` on a copy of every committed live run folder and
   requires the committed `summary.*` byte for byte; stale runs (a mapped path changed since the
   run) are a notice, "live eval needed (shesha)", never a refusal here (D21: the `pilot` release
   level blocks on them, PR 4). It gets the same `--base`: a run's record (run.json and raw
   results) never changes after its commit unless a decision by shesha added in this change
   names `run:<dataset>/<version>/<folder>` (shesha, S4, 2026-12-11); the decision itself is
   validated here by step 1's child, as every decision is. Its exit 2 (cannot run) is this
   gate's exit 2.

It writes the verdict (`SCHEMA`: the commit, the base, `holds` or `refused`, each child's exit
code and last line, the table, the gate files changed, the problems) and appends counts and codes
to `--summary` ($GITHUB_STEP_SUMMARY), never a case's text. A verdict file already at `--verdict`
is deleted first, so a failed run never leaves an older pass behind.

The ratchets are not here: they read the canary and red-team gates' summary lines, which exist
only after the shards' JUnit reports are merged, so they stay in the required job (moving them
here would put this job back on the shards' critical path, D24 (d)). Shard completeness stays with
`scripts/shard_gate.py` (one owner, PR A).

`verify` (the required job, depth-1 checkout): the verdict file exists, is readable JSON with
exactly the verdict's fields and `SCHEMA`, names this commit, and says `holds` with no problem
and each child's exit 0 and exact verdict line. Anything else fails closed.

Standalone, like the other gate scripts: standard library only, no project import (the re-score
gate's `summarize` children import the project, two process boundaries away). The one
constant it shares with the thresholds gate, the datasets folder (`DATASETS`), is read from that
script with `ast`, as PR 1 reads gate constants, never by import.

Exit codes. `run`: 0 holds · 1 refused (each problem printed) · 2 cannot run (arguments, git, an
unreadable file, the child could not run or timed out; no verdict is written). `verify`: 0 the
verdict holds for this commit · 1 a readable verdict that does not (refused, another commit) · 2 no
usable verdict (missing, unreadable, malformed, another schema) or bad arguments. The last line of
stdout is the verdict: `eval gate: holds`, `eval gate: REFUSED (n problems)` or `eval gate: verdict
holds for <commit>`. CI requires the first and the last exactly, so a run that ends early with
exit 0 still fails.
"""

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
THRESHOLDS_SCRIPT: Final = Path(__file__).resolve().with_name("thresholds_gate.py")
"""The loosening check, run by path as a child process (module docstring, step 1)."""
CHILD_TIMEOUT_SECONDS: Final = 120
"""The child takes about 3 s on this repository; 120 stops a hang. With `RESCORE_TIMEOUT_SECONDS`
and the job's setup it fits ci.yml's `timeout-minutes` (a test pins the sum; sofia S3)."""
RESCORE_SCRIPT: Final = Path(__file__).resolve().with_name("rescore_gate.py")
"""The committed live runs re-scored (M10 PR 3), run by path as a child process (step 3)."""
RESCORE_TIMEOUT_SECONDS: Final = 300
"""About 0.1 s with no committed live run, then about 2 s per run (one `summarize` each): 300
stops a hang inside the job's 10 minutes and allows about 140 committed runs. Past that, this
cap and the job's limit move together (the test that reads ci.yml fails first)."""

SCHEMA: Final = "vectapilot.eval-gate.verdict/2"
"""/2 (M10 PR 3): `rescore_gate` added. A /1 verdict is refused (another schema)."""
VERDICT_KEYS: Final = frozenset(
    {
        "schema",
        "commit",
        "base",
        "verdict",
        "thresholds_gate",
        "rescore_gate",
        "datasets",
        "gate_files_changed",
        "problems",
    }
)
CHILD_KEYS: Final = frozenset({"exit_code", "last_line"})
DATASET_KEYS: Final = frozenset({"dataset", "version", "stage", "freeze_sha256", "against_base"})

HOLDS: Final = "eval gate: holds"
VERIFIED: Final = "eval gate: verdict holds for {commit}"
THRESHOLDS_HOLDS: Final = "thresholds gate: holds"
"""The child's exact last line when the thresholds file holds. A literal here, never read from
the child's own file: a head change to that script alone cannot redefine what a pass looks like."""
THRESHOLDS_REFUSED: Final = re.compile(r"thresholds gate: REFUSED \([0-9]+ problems\)")
RESCORE_HOLDS: Final = re.compile(
    r"rescore gate: holds \([0-9]+ committed live runs re-scored, [0-9]+ stale\)"
)
"""The re-score gate's exact last line when every committed live run re-scores byte for byte
(stale runs included: a notice, not a refusal). A literal here, as `THRESHOLDS_HOLDS` is."""
RESCORE_REFUSED: Final = re.compile(r"rescore gate: REFUSED \([0-9]+ problems\)")
CHANGED_LINE: Final = re.compile(
    r"thresholds gate: gate files changed against base [0-9a-f]{12}: (?P<files>.+)"
)
"""The child's "gate files changed" line (R9); `none` when nothing changed."""

STAGES: Final = ("collecting", "draft", "frozen")
"""Every harness's manifest stages (`draft` is conversations' word for collecting)."""
NO_STAGE: Final = "-"
"""A manifest without a `stage` (gateway_smoke: reviewed, never frozen)."""
FREEZE_FILE: Final = "freeze.json"
MANIFEST_FILE: Final = "manifest.json"
COMMIT: Final = re.compile(r"[0-9a-f]{40}")
DYNAMIC: Final = frozenset(
    {"globals", "locals", "vars", "setattr", "delattr", "exec", "eval", "compile", "__import__"}
)


class Unreadable(Exception):
    """An input cannot be read at all (exit 2); the message names files only."""


# ── git and the one shared constant ─────────────────────────────────────────────────────────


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


def commit_of(root: Path, ref: str) -> str:
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()
    except Unreadable:
        raise Unreadable(
            f"{ref} is not a commit here (a shallow checkout? fetch it first)"
        ) from None


def _rebinds(node: ast.AST, name: str) -> bool:
    """Whether `node` binds `name` other than by assignment (`global`, an import, a def)."""
    if isinstance(node, ast.Global | ast.Nonlocal):
        return name in node.names
    if isinstance(node, ast.alias):
        return (node.asname or node.name) == name
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return node.name == name
    return False


def string_constant(path: Path, name: str) -> str:
    """A module-level string literal of a gate script, read with `ast` and never imported (zara
    B1): bound exactly once, by a plain assignment, in a script that calls nothing that could
    rebind it out of sight. Anything else is `Unreadable`."""
    try:
        module = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        raise Unreadable(f"{path.name} cannot be read or parsed") from None
    value: object = None
    binds = 0
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in DYNAMIC
        ):
            raise Unreadable(f"{path.name} calls {node.func.id}(): its constants are unreadable")
        if isinstance(node, ast.Name) and node.id == name:
            binds += not isinstance(node.ctx, ast.Load)
        elif _rebinds(node, name):
            binds += 2  # bound some other way than by one plain assignment
    for node in module.body:
        target: ast.expr
        assigned: ast.expr | None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, assigned = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, assigned = node.target, node.value
        else:
            continue
        named = isinstance(target, ast.Name) and target.id == name
        if named and isinstance(assigned, ast.Constant):
            value = assigned.value
    if binds != 1 or not isinstance(value, str) or not value:
        raise Unreadable(f"{path.name}: {name} is not a string literal bound once")
    return value


# ── Step 1: the loosening check, as a child process ─────────────────────────────────────────


@dataclass
class Child:
    exit_code: int
    last_line: str
    changed: list[str] | None
    """The gate files changed against the base, None when the child printed no such line."""


def run_thresholds_gate(
    script: Path, repo: Path, base: str, summary: Path | None, timeout: float
) -> Child:
    """The thresholds gate with `--base`, by path, in an isolated interpreter (`-I`: no PYTHON*
    variables, no user site, no script folder on `sys.path`). Its stdout and stderr go to this
    process's own, before this gate's lines."""
    command = [sys.executable, "-I", str(script), "--base", base, "--repo", str(repo)]
    if summary is not None:
        command += ["--summary", str(summary)]
    try:
        done = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
            command, capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise Unreadable(f"the thresholds gate did not finish in {timeout:g} s") from None
    except OSError:
        raise Unreadable("the thresholds gate could not start") from None
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    lines = done.stdout.splitlines()
    found = [m["files"] for m in map(CHANGED_LINE.fullmatch, lines) if m is not None]
    changed = None
    if len(found) == 1:
        changed = [] if found[0] == "none" else found[0].split(", ")
    return Child(done.returncode, lines[-1] if lines else "", changed)


def child_problems(child: Child) -> list[str]:
    """Pass only on exit 0 with the exact verdict last, and with exactly one changed-files line."""
    if child.exit_code == 0 and child.last_line == THRESHOLDS_HOLDS:
        if child.changed is None:
            return ["thresholds gate: no single `gate files changed` line (R9 list unreadable)"]
        return []
    if child.exit_code == 1 and THRESHOLDS_REFUSED.fullmatch(child.last_line):
        return ["thresholds gate: refused (exit 1; its problems are printed above)"]
    if child.exit_code == 0:
        return [
            "thresholds gate: exit 0 without its verdict `thresholds gate: holds` last"
            " (an early exit is never a pass)"
        ]
    return [f"thresholds gate: exit {child.exit_code} without its verdict line"]


# ── Step 3: the committed live runs re-scored, as a second child process ────────────────────


@dataclass(frozen=True)
class Rescore:
    exit_code: int
    last_line: str


def run_rescore_gate(
    script: Path, repo: Path, base: str, summary: Path | None, timeout: float
) -> Rescore:
    """The re-score gate, by path, in an isolated interpreter (`-I`), as step 1's child, with the
    same base (a change to a run's record needs a decision added since it; shesha S4). Its stdout
    (run names, codes, counts and the "live eval needed" notice) and stderr go to this
    process's own."""
    command = [sys.executable, "-I", str(script), "--repo", str(repo), "--base", base]
    if summary is not None:
        command += ["--summary", str(summary)]
    try:
        done = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
            command, capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise Unreadable(f"the rescore gate did not finish in {timeout:g} s") from None
    except OSError:
        raise Unreadable("the rescore gate could not start") from None
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    lines = done.stdout.splitlines()
    return Rescore(done.returncode, lines[-1] if lines else "")


def rescore_problems(child: Rescore) -> list[str]:
    """Pass only on exit 0 with the exact verdict last."""
    if child.exit_code == 0 and RESCORE_HOLDS.fullmatch(child.last_line):
        return []
    if child.exit_code == 1 and RESCORE_REFUSED.fullmatch(child.last_line):
        return ["rescore gate: refused (exit 1; its problems are printed above)"]
    if child.exit_code == 0:
        return [
            "rescore gate: exit 0 without its verdict `rescore gate: holds (...)` last"
            " (an early exit is never a pass)"
        ]
    return [f"rescore gate: exit {child.exit_code} without its verdict line"]


# ── Step 2: the dataset-state table ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Version:
    stage: str
    """One of `STAGES`, `NO_STAGE`, or `invalid` (never the raw text: it is not ours to print)."""
    freeze_sha256: str | None


@dataclass(frozen=True)
class Row:
    dataset: str
    version: str
    stage: str
    freeze_sha256: str | None
    against_base: str


def _manifest_paths(paths: Sequence[str], datasets: str) -> list[tuple[str, str]]:
    found = []
    for path in paths:
        rest = path[len(datasets) :].split("/") if path.startswith(datasets) else []
        if len(rest) == 3 and rest[2] == MANIFEST_FILE:
            found.append((rest[0], rest[1]))
    return sorted(found)


def _stage(manifest: object) -> str:
    if not isinstance(manifest, dict) or "stage" not in manifest:
        return NO_STAGE
    stage = manifest["stage"]
    return stage if isinstance(stage, str) and stage in STAGES else "invalid"


def _load(data: bytes, where: str) -> object:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreadable(f"{where} is not UTF-8 JSON") from None


def head_versions(repo: Path, datasets: str) -> tuple[dict[tuple[str, str], Version], list[str]]:
    """Each version on disk, and the problems of the module docstring's step 2."""
    root = repo / datasets
    paths = (
        [p.relative_to(repo).as_posix() for p in root.glob(f"*/*/{MANIFEST_FILE}")]
        if root.is_dir()
        else []
    )
    versions: dict[tuple[str, str], Version] = {}
    problems: list[str] = []
    for name, version in _manifest_paths(paths, datasets):
        folder = repo / datasets / name / version
        where = f"dataset {name}/{version}"
        try:
            manifest = _load((folder / MANIFEST_FILE).read_bytes(), f"{where} {MANIFEST_FILE}")
            freeze = folder / FREEZE_FILE
            digest = hashlib.sha256(freeze.read_bytes()).hexdigest() if freeze.is_file() else None
        except OSError:
            raise Unreadable(f"{where} cannot be read") from None
        stage = _stage(manifest)
        versions[(name, version)] = Version(stage, digest)
        if not isinstance(manifest, dict):
            problems.append(f"{where}: {MANIFEST_FILE} is not a JSON object")
            continue
        if manifest.get("dataset") != name or manifest.get("version") != version:
            problems.append(f"{where}: the manifest's dataset or version is not its folder's")
        if stage == "invalid":
            problems.append(f"{where}: stage is not one of {', '.join(STAGES)}")
        elif stage == "frozen" and digest is None:
            problems.append(f"{where}: stage frozen without {FREEZE_FILE}")
        elif stage != "frozen" and digest is not None:
            problems.append(f"{where}: {FREEZE_FILE} without stage frozen")
    return versions, problems


def base_versions(repo: Path, base: str, datasets: str) -> dict[tuple[str, str], Version]:
    """Each version at the base commit, read with git (no checkout). A base manifest that does
    not parse reads as stage `invalid` (only the head's files are refused)."""
    listing = _git(repo, "ls-tree", "-r", "-z", "--name-only", base, "--", datasets)
    paths = [p for p in listing.decode("utf-8").split("\0") if p]
    present = set(paths)
    versions: dict[tuple[str, str], Version] = {}
    for name, version in _manifest_paths(paths, datasets):
        folder = f"{datasets}{name}/{version}/"
        raw = _git(repo, "cat-file", "blob", f"{base}:{folder}{MANIFEST_FILE}")
        try:
            stage = _stage(_load(raw, folder))
        except Unreadable:
            stage = "invalid"
        digest = None
        if f"{folder}{FREEZE_FILE}" in present:
            blob = _git(repo, "cat-file", "blob", f"{base}:{folder}{FREEZE_FILE}")
            digest = hashlib.sha256(blob).hexdigest()
        versions[(name, version)] = Version(stage, digest)
    return versions


def against(old: Version | None, new: Version | None) -> str:
    """How a version moved against the base; upper case where a frozen version changed."""
    if new is None:
        return "REMOVED" if old is not None and old.freeze_sha256 is not None else "removed"
    if old is None:
        return "new"
    if old.freeze_sha256 is not None and new.freeze_sha256 is None:
        return "UNFROZEN"
    if old.freeze_sha256 is not None and new.freeze_sha256 != old.freeze_sha256:
        return "RE-FROZEN"
    if old.freeze_sha256 is None and new.freeze_sha256 is not None:
        return "frozen in this change"
    return "unchanged" if old.stage == new.stage else f"stage {old.stage} -> {new.stage}"


def dataset_rows(
    head: Mapping[tuple[str, str], Version], base: Mapping[tuple[str, str], Version]
) -> list[Row]:
    rows = []
    for key in sorted(set(head) | set(base)):
        new, old = head.get(key), base.get(key)
        shown = new or old or Version(NO_STAGE, None)  # never the default: a key of one of them
        rows.append(Row(key[0], key[1], shown.stage, shown.freeze_sha256, against(old, new)))
    return rows


# ── run ─────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Outcome:
    commit: str
    base: str
    child: Child
    rows: list[Row]
    rescore: Rescore
    problems: list[str] = field(default_factory=list)

    def verdict(self) -> dict[str, object]:
        return {
            "schema": SCHEMA,
            "commit": self.commit,
            "base": self.base,
            "verdict": "holds" if not self.problems else "refused",
            "thresholds_gate": {
                "exit_code": self.child.exit_code,
                "last_line": self.child.last_line,
            },
            "rescore_gate": {
                "exit_code": self.rescore.exit_code,
                "last_line": self.rescore.last_line,
            },
            "datasets": [
                {
                    "dataset": r.dataset,
                    "version": r.version,
                    "stage": r.stage,
                    "freeze_sha256": r.freeze_sha256,
                    "against_base": r.against_base,
                }
                for r in self.rows
            ],
            "gate_files_changed": self.child.changed or [],
            "problems": list(self.problems),
        }

    def lines(self) -> list[str]:
        removed = sum(1 for r in self.rows if r.against_base.lower() == "removed")
        frozen = sum(1 for r in self.rows if r.stage == "frozen" and r.against_base != "REMOVED")
        out = [
            f"commit {self.commit} against base {self.base}",
            f"thresholds gate: exit {self.child.exit_code}",
            f"rescore gate: exit {self.rescore.exit_code}",
            f"datasets: {len(self.rows) - removed} versions ({frozen} frozen), {removed} removed",
        ]
        for r in self.rows:
            digest = r.freeze_sha256[:12] if r.freeze_sha256 else "none"
            out.append(
                f"dataset {r.dataset} {r.version}: stage {r.stage}, {FREEZE_FILE} {digest},"
                f" base {r.against_base}"
            )
        changed = self.child.changed or []
        out.append(f"gate files changed: {', '.join(changed) if changed else 'none'}")
        return out

    def markdown(self) -> str:
        state = "holds" if not self.problems else f"REFUSED ({len(self.problems)} problems)"
        out = [
            "",
            "### Eval gate",
            "",
            f"Commit `{self.commit[:12]}` against base `{self.base[:12]}`: **{state}**."
            f" Thresholds gate (loosening check): exit {self.child.exit_code}."
            f" Rescore gate (committed live runs): exit {self.rescore.exit_code}.",
            "",
            f"| Dataset | Version | Stage | {FREEZE_FILE} SHA-256 | Against base |",
            "|---|---|---|---|---|",
        ]
        for r in self.rows:
            digest = f"`{r.freeze_sha256[:12]}`" if r.freeze_sha256 else "none"
            out.append(f"| {r.dataset} | {r.version} | {r.stage} | {digest} | {r.against_base} |")
        changed = self.child.changed or []
        out += ["", f"Gate files changed (R9): {', '.join(changed) if changed else 'none'}"]
        out.append(f"Problems: {len(self.problems)}")
        out += [f"- {p}" for p in self.problems]
        return "\n".join(out) + "\n"


def evaluate(
    repo: Path, base_ref: str, summary: Path | None, script: Path, rescore: Path | None = None
) -> Outcome:
    """Steps 1 to 3; raises `Unreadable` for exit 2. `rescore` None: `RESCORE_SCRIPT`, read at
    call time."""
    commit = commit_of(repo, "HEAD")
    base = commit_of(repo, base_ref)
    datasets = string_constant(script, "DATASETS")
    if not datasets.endswith("/") or datasets.startswith("/") or ".." in datasets.split("/"):
        raise Unreadable(f"{script.name}: DATASETS is not a repository folder")
    child = run_thresholds_gate(script, repo, base, summary, CHILD_TIMEOUT_SECONDS)
    if child.exit_code not in (0, 1):
        raise Unreadable(f"the thresholds gate could not run (exit {child.exit_code})")
    rescored = run_rescore_gate(
        rescore or RESCORE_SCRIPT, repo, base, summary, RESCORE_TIMEOUT_SECONDS
    )
    if rescored.exit_code not in (0, 1):
        raise Unreadable(f"the rescore gate could not run (exit {rescored.exit_code})")
    head, problems = head_versions(repo, datasets)
    rows = dataset_rows(head, base_versions(repo, base, datasets))
    found = child_problems(child) + rescore_problems(rescored) + problems
    return Outcome(commit, base, child, rows, rescored, found)


def write_verdict(path: Path, verdict: Mapping[str, object]) -> None:
    """Whole or not at all: written beside the target, then renamed over it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(partial, path)


def run(args: argparse.Namespace) -> int:
    if not args.base.strip():
        # An explicit blank base (an unset CI variable) fails closed; it never skips the check.
        print("eval gate: cannot run: --base is empty", file=sys.stderr)
        return 2
    try:
        args.verdict.unlink(missing_ok=True)
        outcome = evaluate(args.repo, args.base, args.summary, THRESHOLDS_SCRIPT)
        if args.summary is not None:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write(outcome.markdown())
        write_verdict(args.verdict, outcome.verdict())  # the last write: no verdict on a failure
    except (Unreadable, OSError) as error:
        print(f"eval gate: cannot run: {error}", file=sys.stderr)
        return 2
    for line in outcome.lines():
        print(f"eval gate: {line}")
    for problem in outcome.problems:
        print(f"eval gate: {problem}", file=sys.stderr)
    problems = len(outcome.problems)
    print(HOLDS if not problems else f"eval gate: REFUSED ({problems} problems)")
    return 1 if problems else 0


# ── verify ──────────────────────────────────────────────────────────────────────────────────


def verdict_problems(raw: object, commit: str) -> tuple[int, list[str]]:
    """(exit code, problems) for a verdict file's parsed content (module docstring, `verify`)."""
    if not isinstance(raw, dict) or set(raw) != VERDICT_KEYS:
        return 2, ["the verdict is not an object with exactly the verdict's fields"]
    if raw["schema"] != SCHEMA:
        return 2, [f"the verdict's schema is not {SCHEMA}"]
    child = raw["thresholds_gate"]
    rescore = raw["rescore_gate"]
    datasets = raw["datasets"]
    shaped = (
        isinstance(child, dict)
        and set(child) == CHILD_KEYS
        and isinstance(rescore, dict)
        and set(rescore) == CHILD_KEYS
        and isinstance(raw["base"], str)
        and COMMIT.fullmatch(raw["base"]) is not None
        and isinstance(datasets, list)
        and all(isinstance(d, dict) and set(d) == DATASET_KEYS for d in datasets)
        and all(
            isinstance(raw[k], list) and all(isinstance(i, str) for i in raw[k])
            for k in ("gate_files_changed", "problems")
        )
    )
    if not shaped:
        return 2, ["the verdict's fields do not have the verdict's shape"]
    problems = []
    if raw["commit"] != commit:
        problems.append("the verdict is another commit's (a stale or mixed-up artifact)")
    if raw["verdict"] != "holds":
        problems.append("the verdict is not `holds`")
    if raw["problems"]:
        problems.append(f"the verdict lists {len(raw['problems'])} problems")
    code = child["exit_code"]
    if not isinstance(code, int) or isinstance(code, bool) or code != 0:
        problems.append("the thresholds gate did not exit 0")
    if child["last_line"] != THRESHOLDS_HOLDS:
        problems.append(f"the thresholds gate's last line is not `{THRESHOLDS_HOLDS}`")
    code = rescore["exit_code"]
    if not isinstance(code, int) or isinstance(code, bool) or code != 0:
        problems.append("the rescore gate did not exit 0")
    line = rescore["last_line"]
    if not isinstance(line, str) or RESCORE_HOLDS.fullmatch(line) is None:
        problems.append("the rescore gate's last line is not its exact `holds` line")
    return (1 if problems else 0), problems


def verify(args: argparse.Namespace) -> int:
    if not COMMIT.fullmatch(args.commit):
        print("eval gate: cannot verify: --commit is not a full 40-character SHA", file=sys.stderr)
        return 2
    try:
        data = args.verdict.read_bytes()
    except FileNotFoundError:
        code, problems = 2, ["no verdict file (the eval gate job did not write or upload one)"]
    except OSError:
        code, problems = 2, ["the verdict file cannot be read"]
    else:
        try:
            raw = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            code, problems = 2, ["the verdict file is not UTF-8 JSON"]
        else:
            code, problems = verdict_problems(raw, args.commit)
            if code == 0 and isinstance(raw, dict):  # a dict whenever the code is 0
                print(
                    f"eval gate: verdict for base {raw['base'][:12]}: {len(raw['datasets'])}"
                    f" dataset versions, {len(raw['gate_files_changed'])} gate files changed"
                )
    for problem in problems:
        print(f"eval gate: {problem}", file=sys.stderr)
    if code == 0:
        print(VERIFIED.format(commit=args.commit))
    else:
        print(f"eval gate: verdict REFUSED ({len(problems)} problems)")
    return code


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="eval_gate.py")
    commands = parser.add_subparsers(dest="command", required=True)
    running = commands.add_parser("run", help="the checks, then the verdict file")
    running.add_argument("--base", required=True, help="the commit to compare with")
    running.add_argument("--verdict", type=Path, required=True, help="the verdict file to write")
    running.add_argument("--summary", type=Path, help="append here ($GITHUB_STEP_SUMMARY)")
    running.add_argument("--repo", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    checking = commands.add_parser("verify", help="the required job's check of the verdict")
    checking.add_argument("--verdict", type=Path, required=True)
    checking.add_argument("--commit", required=True, help="this checkout's HEAD")
    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else verify(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
