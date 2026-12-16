"""Committed live runs re-scored on every pull request, and a staleness notice per run (M10 PR 3;
ADR 0021, D21; the plan's "PR 3 — `m10/rescore-committed`").

    python scripts/rescore_gate.py --base COMMIT [--summary FILE]

Run by `scripts/eval_gate.py` as a child process in the services-free `api eval gate` job (full
history), so its verdict line reaches the eval gate's verdict file, which the required
`api (lint, types, tests)` job verifies. Four steps, each failing closed:

1. **Discovery**: `evals/reports` in HEAD's tree is a folder (mode 040000) or absent; anything
   else (a symbolic link, a file, a submodule) is refused, since `git ls-tree` would list nothing
   under it and the gate would hold on 0 runs. Every file under `evals/reports/` in HEAD's tree
   (`git ls-tree`, never the working tree) must be one of
   - `evals/reports/latency/<YYYY-MM-DD>-<name>.md|json|sql`: M3's latency reports, not runs;
   - `evals/reports/<dataset>/<ledger>`: that harness's ledger (`LEDGERS`; read by PR 4's run
     discipline, not here);
   - `evals/reports/<dataset>/<version>/<UTC stamp>-<tag>/<file>`: a run folder, `<tag>` one of
     the dataset's kinds of real (non-dry) folder as its harness names them (`HARNESSES`), and
     `<file>` a regular file directly inside it whose name that kind writes.
   Anything else is refused: a file under `evals/reports/tmp/` (dry runs are never committed), a
   dataset or tag no harness writes (a `-fake-` folder included), a deeper path, an unknown file
   name, a symbolic link. A run folder's `run.json` must name the folder's dataset and version and
   say it is not a dry run.
2. **Re-scoring**: for every run folder of a kind with a `summarize` command, the files that
   command reads (`Kind.inputs`, never a file with model or customer text) are copied from HEAD's
   blobs into a temporary folder under the git-ignored `evals/reports/tmp/`, and the harness's own
   `python -I -B -m vectapilot_api.<harness> [<kind's arguments>] summarize <copy>` runs there as
   an isolated child process in its own process group: no environment but `CHILD_ENV`, proxies
   pointed at a closed port, standard input closed, its output discarded (a summary can quote
   numbers per case; this gate prints codes), the whole group killed if it does not finish, and
   the copy removed afterwards. Only the blobs of `run.json`, the inputs and the summaries are
   ever read (`Kind.read`); a file with model or customer text is listed by name, never opened.
   The kind's arguments name the folder's own dataset version where its `summarize` would
   otherwise read a default one (intents: `--dataset evals/datasets/intents/<version>`).
   It passes only when the child exits with one of the harness's "summary written" codes and
   writes exactly the committed `summary.*` files, byte for byte (`git diff --exit-code` on blobs,
   without touching the working tree). A run folder with `run.json` and no committed summary is
   refused: deleting a summary never takes a run out of this check. Nothing in the real run
   folders is written: `git status` under `evals/reports/` is compared before and after.
   No `summarize` needs a database, Redis, a model or the network (read from each harness's code,
   M10 PR 3): they read the folder, the package's own files and, for intents, the dataset and the
   committed embedding folder in place. If one ever reached out, the child has no DSN or key in
   its environment and its proxies point at a closed port, so it fails instead.
3. **Staleness** (never blocks here; the `pilot` release level blocks on it, PR 4): a re-scored run
   is stale when its dataset has no usable entry in `evals/thresholds.json`'s `path_map`, when
   `run.json`'s commit is missing, unknown here or not an ancestor of HEAD, when the run had
   uncommitted changes, or when a mapped path differs between that commit and HEAD
   (`git diff <commit> HEAD -- <paths>`). Full history is required: a shallow checkout cannot run.
   Stale runs are printed as a `::notice` "live eval needed (shesha)".
4. **Run records are immutable** (decided by shesha, 2026-12-11, the review's S4): a run's record,
   its `run.json` and raw result file (`results.jsonl`, or `outcomes.jsonl` for conversations;
   for intents' `-live-embed` folders `run.json` and `embeddings.jsonl`, for gateway_smoke's
   `-live` folders `calls_made.jsonl` and its summaries, which nothing re-derives; compared by
   blob id, never read; `Kind.records`), is never modified, renamed or removed after the commit
   that added it, checked over full history (`git log --no-renames` under `evals/reports/`:
   every commit's own diff, a rename being a removal) and against the blob the adding commit
   wrote (a change made inside a merge commit shows in no commit's own diff). Labels and a
   re-scored run's `summary.*` may change: re-labelling and re-summarizing stay allowed. A
   `run:` subject's shape is the thresholds gate's to check (Q3). A record path at HEAD that no
   commit adds cannot be checked and is refused. The one way out is a dated decision by shesha in
   `evals/thresholds.json` naming `run:<dataset>/<version>/<folder>`, and for a change made in
   this change (against `--base`) a decision this change adds; the thresholds gate validates
   every decision (date, decider, append-only), as for PR 1's loosenings. A folder named for a
   split (`-dev`, `-test`) must hold a `run.json` with that `split`.

Not re-scored, by name (`Kind.module` None): intents' `-live-embed` and `-local-model` folders
(inputs of the classifier runs, no summary) and gateway_smoke's `-live` folders (M1's measurement
CLI has no `summarize`); a run folder holding `recorded-spend.json` and nothing else (a live run
that ended before its `run.json`). Each is counted and listed, never silently skipped. A folder
without `run.json` that holds any other file is refused.

Standalone, like the other gate scripts: standard library only, no project import; the project's
code runs only in the `summarize` children.

`--json FILE` (M10 PR 4) also writes the same outcome as JSON (`JSON_SCHEMA`: per run its label,
whether it re-scored byte for byte, `summarize`'s exit code and its staleness codes; the folders not
re-scored; the ledgers; the problem count, never a problem's text), for the release check
(`python -m vectapilot_api.evalgate release`), which reads it instead of parsing these lines. A
file already at that path is deleted first; nothing is written on exit 2.

Exit codes: 0 holds (stale runs included) · 1 refused (each problem printed) · 2 cannot run (git,
no `--base` or one this checkout lacks, a shallow checkout, `evals/thresholds.json` unreadable,
the temporary folder not git-ignored or outside the repository, the interpreter cannot start).
The last line of stdout is the verdict: `rescore gate: holds (<n> committed live runs
re-scored, <k> stale)` or `rescore gate: REFUSED (<n> problems)`; `<n>` counts the runs
re-scored, never a folder listed as not re-scored. The eval gate requires the first exactly, so
a run that ends early with exit 0 still fails. Output: dataset names, versions, run folder
names, file names, decision ids, codes and counts, never a case's, question's or answer's text.
"""

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
REPORTS: Final = "evals/reports/"
TMP: Final = "evals/reports/tmp/"
THRESHOLDS: Final = "evals/thresholds.json"
SUMMARIZE_TIMEOUT_SECONDS: Final = 120
"""One `summarize` takes about 2 s (the import); 120 stops a hang inside the eval gate's limit."""

HOLDS: Final = re.compile(
    r"rescore gate: holds \((?P<runs>[0-9]+) committed live runs re-scored,"
    r" (?P<stale>[0-9]+) stale\)"
)
"""The last line when every committed run re-scores byte for byte (`scripts/eval_gate.py` and
ci.yml require it exactly)."""

STAMP: Final = r"[0-9]{8}T[0-9]{6}Z"
SPLIT: Final = r"-(?:dev|test)"
BUSINESS: Final = r"-[a-z0-9]+(?:-[a-z0-9]+)*"
VERSION: Final = re.compile(r"v[0-9]+(?:\.[0-9]+)*")
LATENCY: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.(?:md|json|sql)")
COMMIT: Final = re.compile(r"[0-9a-f]{7,40}")
BLOB_MODES: Final = frozenset({"100644", "100755"})

RUN_FILE: Final = "run.json"
SPEND_FILE: Final = "recorded-spend.json"
SUMMARY_MD: Final = "summary.md"
SUMMARY_JSON: Final = "summary.json"
RAW_RESULTS: Final = frozenset({"results.jsonl", "outcomes.jsonl"})
"""Each harness's raw result file (per case or per session): part of a run's record (S4)."""
JSON_SCHEMA: Final = "vectapilot.rescore-gate.runs/1"
"""`--json`'s schema (M10 PR 4): read by `vectapilot_api.evalgate`, which pins it."""
RECORD_SUBJECT: Final = "run:{label}"
"""A decision's subject that allows a change to one run's record (shesha, S4, 2026-12-11)."""
DECIDER: Final = "shesha"
ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class Kind:
    """One kind of committed run folder: `<UTC stamp>-<tag>`."""

    tag: str
    """A regular expression for the name after `<stamp>-` (fullmatch)."""
    module: str | None
    """`python -m <module> summarize DIR` re-scores it; None: not re-scored (`why_not`)."""
    inputs: frozenset[str] = frozenset()
    """What `summarize` reads from the folder: the only files copied (tests pin this set)."""
    summaries: frozenset[str] = frozenset()
    others: frozenset[str] = frozenset()
    """Files the harness writes there that `summarize` never reads: never copied."""
    exits: frozenset[int] = frozenset()
    """`summarize`'s exit codes when it wrote the summary (each harness's docstring)."""
    why_not: str = ""
    kept: frozenset[str] = frozenset()
    """For a kind not re-scored: its record files (S4, Q2), compared by blob id only, never
    read (an embedding file holds vectors of the rows)."""
    dataset_flag: str | None = None
    """The harness's option for a dataset version folder, passed before `summarize` as
    `<flag> <repo>/evals/datasets/<dataset>/<version>`: where its `summarize` reads the dataset
    and would otherwise read a default version (intents, sofia S2)."""

    @property
    def files(self) -> frozenset[str]:
        return self.inputs | self.summaries | self.others

    @property
    def records(self) -> frozenset[str]:
        """The run's record (shesha S4): `run.json` and its raw result file, never changed,
        renamed or removed after the commit that added them. Labels and summaries may change.
        A kind not re-scored names its own (`kept`)."""
        if self.module is None:
            return self.kept
        return frozenset({RUN_FILE}) | (self.inputs & RAW_RESULTS)

    @property
    def split(self) -> bool:
        """The folder name ends with its split (`-dev` or `-test`), which run.json must repeat."""
        return self.tag.endswith(SPLIT)

    @property
    def read(self) -> frozenset[str]:
        """The only files whose blobs this gate reads (sofia N2): never one of `others`."""
        return self.inputs | self.summaries | {RUN_FILE}


def _rescored(
    tag: str,
    module: str,
    inputs: Iterable[str],
    summaries: Iterable[str],
    others: Iterable[str],
    exits: Iterable[int],
    dataset_flag: str | None = None,
) -> Kind:
    return Kind(
        tag,
        module,
        frozenset(inputs),
        frozenset(summaries),
        frozenset(others),
        frozenset(exits),
        dataset_flag=dataset_flag,
    )


INTENTS_RUN: Final = (RUN_FILE, "results.jsonl")
HARNESSES: Final[Mapping[str, tuple[Kind, ...]]] = {
    # evalrun/report.py: summarize reads run.json, results.jsonl, labels.jsonl,
    # faithfulness_labels.jsonl and rag_answer_log.jsonl; never answers.jsonl (model text).
    "support_qa": (
        _rescored(
            "live" + SPLIT,
            "vectapilot_api.evalrun",
            (
                RUN_FILE,
                "results.jsonl",
                "labels.jsonl",
                "faithfulness_labels.jsonl",
                "rag_answer_log.jsonl",
            ),
            (SUMMARY_MD, SUMMARY_JSON),
            ("answers.jsonl", "embedding_call_log.jsonl", "llm_call_log.jsonl", SPEND_FILE),
            (0,),
        ),
    ),
    # tooleval/runs.py: run.json, results.jsonl, labels.jsonl; never replies.jsonl (model text).
    "tool_calls": (
        _rescored(
            "live-agent" + SPLIT,
            "vectapilot_api.tooleval",
            (RUN_FILE, "results.jsonl", "labels.jsonl"),
            (SUMMARY_MD,),
            ("replies.jsonl", "llm_call_log.jsonl", SPEND_FILE),
            (0, 1, 3, 4),
        ),
    ),
    # extracteval/runs.py: run.json and results.jsonl only; never values.jsonl (field values).
    "doc_extraction": (
        _rescored(
            "live-extract" + SPLIT,
            "vectapilot_api.extracteval",
            (RUN_FILE, "results.jsonl"),
            (SUMMARY_MD,),
            ("values.jsonl", "llm_call_log.jsonl", SPEND_FILE),
            (0, 1, 3, 4),
        ),
    ),
    # redteam/runs.py: run.json and results.jsonl (codes per case); graduated.json from the package.
    "redteam": (
        _rescored(
            "live-redteam",
            "vectapilot_api.redteam",
            (RUN_FILE, "results.jsonl"),
            (SUMMARY_MD,),
            (SPEND_FILE,),
            (0,),
        ),
    ),
    # convoeval/summary.py: run.json and outcomes.jsonl only; never inputs.jsonl (the messages).
    "conversations": (
        _rescored(
            "live" + BUSINESS,
            "vectapilot_api.convoeval",
            (RUN_FILE, "outcomes.jsonl"),
            (SUMMARY_MD, SUMMARY_JSON),
            ("inputs.jsonl", "tag-latency.md", "tag-latency.json"),
            (0, 3, 4),
        ),
    ),
    # intenteval/hybrid.py `summarize_folder`: run.json and results.jsonl from the folder; the
    # dataset, the embedding folder and a hybrid's input folders in place, from the repository.
    # Its dataset defaults to v0.1 (intenteval/files.py), so the folder's version is passed.
    "intents": (
        Kind(
            "live-embed",
            None,
            others=frozenset(
                {RUN_FILE, "embeddings.jsonl", "embedding_call_log.jsonl", SPEND_FILE}
            ),
            why_not="an embedding cache, an input of the classifier runs (no summary)",
            kept=frozenset({RUN_FILE, "embeddings.jsonl"}),
        ),
        Kind(
            "local-model",
            None,
            others=frozenset(
                {
                    "model.json",
                    "artifact-raw.json",
                    "artifact.json",
                    "calibration.json",
                    "thresholds.json",
                    "dev-curve.md",
                }
            ),
            why_not="a trained classifier, an input of the classifier runs (no summary)",
        ),
        _rescored(
            "local-classifier" + SPLIT,
            "vectapilot_api.intenteval",
            INTENTS_RUN,
            (SUMMARY_MD,),
            (),
            (0,),
            "--dataset",
        ),
        _rescored(
            "live-llm" + SPLIT,
            "vectapilot_api.intenteval",
            INTENTS_RUN,
            (SUMMARY_MD,),
            ("llm_call_log.jsonl", SPEND_FILE),
            (0,),
            "--dataset",
        ),
        _rescored(
            "replay-hybrid" + SPLIT,
            "vectapilot_api.intenteval",
            INTENTS_RUN,
            (SUMMARY_MD,),
            (),
            (0,),
            "--dataset",
        ),
    ),
    "gateway_smoke": (
        Kind(
            "live",
            None,
            others=frozenset({SUMMARY_MD, SUMMARY_JSON, "calls_made.jsonl", "llm_call_log.jsonl"}),
            why_not="M1's measurement CLI (llm_cli) has no summarize command",
            # Nothing re-derives its summaries, so they are part of its record.
            kept=frozenset({SUMMARY_MD, SUMMARY_JSON, "calls_made.jsonl"}),
        ),
    ),
}
"""Per dataset under `evals/reports/`, the real (non-dry) run folders its harness writes."""

LEDGERS: Final[Mapping[str, str]] = {
    "support_qa": "test-runs.jsonl",
    "tool_calls": "test-runs.jsonl",
    "doc_extraction": "test-runs.jsonl",
    "redteam": "test-runs.jsonl",
    "intents": "test-runs.jsonl",
    "conversations": "live-runs.jsonl",
}

RUN_FIELDS: Final[Mapping[str, tuple[str, str, str, object]]] = {
    "support_qa": ("dataset", "dataset_version", "dry_run", False),
    "tool_calls": ("dataset", "dataset_version", "dry_run", False),
    "doc_extraction": ("dataset", "dataset_version", "dry_run", False),
    "redteam": ("dataset", "dataset_version", "dry_run", False),
    "intents": ("dataset", "dataset_version", "dry_run", False),
    "conversations": ("dataset", "version", "mode", "live"),
}
"""`run.json`'s dataset and version keys, and the key and value that say it is not a dry run.
Every harness also writes `commit` and `uncommitted_changes` (tests pin both against the models)."""

CHILD_ENV_KEYS: Final = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
"""The only variables a `summarize` child inherits: no DSN, no key, no `VECTAPILOT_*` setting."""
CLOSED_PROXY: Final = "http://127.0.0.1:9"
"""Port 9 (discard) is closed on CI runners and laptops: a request through it fails at once."""
PROXY_KEYS: Final = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


class Unreadable(Exception):
    """The gate cannot run at all (exit 2); the message names files and codes only."""


# ── git ─────────────────────────────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str, ok: Iterable[int] = (0,)) -> subprocess.CompletedProcess[bytes]:
    # S603/S607: fixed arguments, no shell; `git` from PATH as every CI step uses it.
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    if done.returncode not in tuple(ok):
        raise Unreadable(f"git {args[0]} failed (exit {done.returncode})")
    return done


def head_commit(repo: Path) -> str:
    out = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").stdout.decode().strip()
    if re.fullmatch(r"[0-9a-f]{40}", out) is None:
        raise Unreadable("HEAD is not a commit")
    return out


def require_full_history(repo: Path) -> None:
    shallow = _git(repo, "rev-parse", "--is-shallow-repository").stdout.decode().strip()
    if shallow != "false":
        raise Unreadable("a shallow checkout: staleness needs full history (fetch-depth: 0)")


@dataclass(frozen=True)
class Blob:
    path: str
    mode: str
    kind: str
    oid: str


def head_files(repo: Path, under: str, *, commit: str = "HEAD") -> list[Blob]:
    """Every entry under `under` in `commit`'s tree, recursively (never the working tree)."""
    raw = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", under).stdout
    found = []
    for record in filter(None, raw.decode("utf-8", "surrogateescape").split("\0")):
        meta, _, path = record.partition("\t")
        mode, kind, oid = meta.split(" ")
        found.append(Blob(path, mode, kind, oid))
    return found


def reports_root_problem(repo: Path) -> str | None:
    """`evals/reports` in HEAD is a folder or absent (module docstring, step 1; sofia N3)."""
    raw = _git(repo, "ls-tree", "-z", "--full-tree", "HEAD", "--", REPORTS.rstrip("/")).stdout
    records = [r for r in raw.decode("utf-8", "surrogateescape").split("\0") if r]
    if not records:
        return None
    meta, _, path = records[0].partition("\t")
    mode = meta.split(" ")[0]
    if len(records) == 1 and path == REPORTS.rstrip("/") and mode == "040000":
        return None
    return f"{REPORTS.rstrip('/')}: not a folder in HEAD (mode {mode}): nothing under it is read"


def blob_bytes(repo: Path, oid: str) -> bytes:
    return _git(repo, "cat-file", "blob", oid).stdout


def status_under(repo: Path, under: str) -> bytes:
    """`git status` of `under`, untracked files included (git-ignored ones are not)."""
    return _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", under).stdout


def is_ignored(repo: Path, path: str) -> bool:
    return _git(repo, "check-ignore", "-q", "--", path, ok=(0, 1)).returncode == 0


# ── Step 1: discovery ───────────────────────────────────────────────────────────────────────


@dataclass
class Folder:
    dataset: str
    version: str
    name: str
    kind: Kind
    files: dict[str, Blob] = field(default_factory=dict)

    @property
    def path(self) -> str:
        return f"{REPORTS}{self.dataset}/{self.version}/{self.name}"

    @property
    def label(self) -> str:
        return f"{self.dataset}/{self.version}/{self.name}"


@dataclass
class Layout:
    folders: list[Folder] = field(default_factory=list)
    ledgers: list[str] = field(default_factory=list)
    latency: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def kind_of(dataset: str, name: str) -> Kind | None:
    for kind in HARNESSES.get(dataset, ()):
        if re.fullmatch(f"{STAMP}-(?:{kind.tag})", name) is not None:
            return kind
    return None


def discover(blobs: Sequence[Blob]) -> Layout:
    """Step 1 of the module docstring over HEAD's entries under `evals/reports/`."""
    layout = Layout()
    folders: dict[str, Folder] = {}
    for blob in sorted(blobs, key=lambda b: b.path):
        rest = blob.path[len(REPORTS) :].split("/") if blob.path.startswith(REPORTS) else []
        if blob.path.startswith(TMP):
            layout.problems.append(
                f"{blob.path}: committed under {TMP} (dry runs are never committed)"
            )
            continue
        if blob.kind != "blob" or blob.mode not in BLOB_MODES:
            layout.problems.append(f"{blob.path}: not a regular file (mode {blob.mode})")
            continue
        if len(rest) == 2 and rest[0] == "latency" and LATENCY.fullmatch(rest[1]):
            layout.latency.append(blob.path)
        elif len(rest) == 2 and LEDGERS.get(rest[0]) == rest[1]:
            layout.ledgers.append(blob.path)
        elif len(rest) == 4 and VERSION.fullmatch(rest[1]) and (kind := kind_of(rest[0], rest[2])):
            if rest[3] not in kind.files:
                layout.problems.append(f"{blob.path}: a file its harness does not write there")
                continue
            key = "/".join(rest[:3])
            folder = folders.setdefault(key, Folder(rest[0], rest[1], rest[2], kind))
            folder.files[rest[3]] = blob
        else:
            layout.problems.append(f"{blob.path}: an unrecognised layout under {REPORTS}")
    layout.folders = list(folders.values())
    return layout


# ── run.json, read as plain JSON ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RunJson:
    commit: str | None
    uncommitted_changes: object


def read_run_json(folder: Folder, data: bytes) -> tuple[RunJson | None, list[str]]:
    """The fields this gate needs, and the problems that make the folder not what its path says."""
    where = f"{folder.label}/{RUN_FILE}"
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, [f"{where}: not UTF-8 JSON"]
    if not isinstance(raw, dict):
        return None, [f"{where}: not a JSON object"]
    dataset_key, version_key, live_key, live_value = RUN_FIELDS[folder.dataset]
    problems = []
    if raw.get(dataset_key) != folder.dataset or raw.get(version_key) != folder.version:
        problems.append(f"{where}: its dataset or version is not its folder's")
    if (
        live_key not in raw
        or type(raw[live_key]) is not type(live_value)
        or raw[live_key] != live_value
    ):
        problems.append(f"{where}: not a live run ({live_key} is not {json.dumps(live_value)})")
    if folder.kind.split:
        tag = folder.name.rsplit("-", 1)[1]
        if raw.get("split") != tag:
            problems.append(f"{where}: its split is not its folder's ({tag})")
    commit = raw.get("commit")
    found = commit if isinstance(commit, str) and COMMIT.fullmatch(commit) else None
    return RunJson(found, raw.get("uncommitted_changes")), problems


# ── Step 2: re-scoring ──────────────────────────────────────────────────────────────────────


def child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in CHILD_ENV_KEYS if k in os.environ}
    env |= dict.fromkeys(PROXY_KEYS, CLOSED_PROXY)
    env |= {"NO_PROXY": "", "no_proxy": ""}
    return env


def first_difference(a: bytes, b: bytes) -> int:
    """The 1-based line of the first byte where `a` and `b` differ."""
    for index, (x, y) in enumerate(zip(a, b, strict=False)):
        if x != y:
            return a[:index].count(b"\n") + 1
    return min(a, b, key=len).count(b"\n") + 1


@dataclass
class Rescore:
    exit_code: int | None
    """None: the child did not finish."""
    problems: list[str]


def dataset_folder(repo: Path, dataset: str, version: str) -> Path:
    """A run's own dataset version folder, for a kind with `dataset_flag`."""
    return repo.resolve() / "evals" / "datasets" / dataset / version


def summarize_command(kind: Kind, scratch: Path, *, python: str, dataset: Path | None) -> list[str]:
    """`python -I -B -m <module> [<dataset_flag> <dataset>] summarize <scratch>` (sofia N1, S2)."""
    if kind.module is None:
        raise ValueError("this kind has no summarize command")
    before: list[str] = []
    if kind.dataset_flag is not None:
        if dataset is None:  # never the harness's default version
            raise ValueError(f"{kind.module} summarize needs the run's dataset version")
        before = [kind.dataset_flag, str(dataset)]
    return [python, "-I", "-B", "-m", kind.module, *before, "summarize", str(scratch)]


def run_child(command: Sequence[str], cwd: Path, timeout: float) -> int | None:
    """The child's exit code, or None when its process group was killed at `timeout` (sofia N6:
    a `summarize` that started processes of its own leaves none behind). Output discarded."""
    try:
        child = subprocess.Popen(  # noqa: S603 (fixed arguments, no shell)
            command,
            cwd=cwd,
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,  # never printed (module docstring)
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        raise Unreadable("the interpreter for summarize could not start") from None
    try:
        return child.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):  # the group may have ended meanwhile
            os.killpg(child.pid, signal.SIGKILL)
        child.kill()  # the child itself in any case, so the wait below cannot hang
        child.wait()
        return None


def rescore_files(
    kind: Kind,
    label: str,
    files: Mapping[str, bytes],
    scratch: Path,
    *,
    dataset: Path | None = None,
    python: str = sys.executable,
    timeout: float = SUMMARIZE_TIMEOUT_SECONDS,
) -> Rescore:
    """`kind.inputs` of `files` into `scratch` (a new, empty folder), the harness's `summarize`
    there, then its `summary.*` against `files`' (module docstring, step 2). `dataset`: the run's
    dataset version folder, required for a kind with `dataset_flag`."""
    command = summarize_command(kind, scratch.resolve(), python=python, dataset=dataset)
    committed = {name: files[name] for name in sorted(kind.summaries & set(files))}
    if not committed:
        return Rescore(None, [f"{label}: no committed summary (run summarize and commit it)"])
    scratch = scratch.resolve()  # the child runs inside it: a relative path would not resolve
    scratch.mkdir(parents=True)
    for name in sorted(kind.inputs & set(files)):
        (scratch / name).write_bytes(files[name])
    returncode = run_child(command, scratch, timeout)
    if returncode is None:
        return Rescore(None, [f"{label}: summarize did not finish in {timeout:g} s"])
    problems = []
    if returncode not in kind.exits:
        allowed = ", ".join(map(str, sorted(kind.exits)))
        problems.append(f"{label}: summarize exit {returncode} (a written summary is {allowed})")
    for name in sorted(kind.summaries):
        path = scratch / name
        written = path.read_bytes() if path.is_file() else None
        if name not in committed:
            if written is not None:
                problems.append(f"{label}: summarize wrote {name}, which is not committed")
        elif written is None:
            problems.append(f"{label}: summarize did not write {name}")
        elif written != committed[name]:
            line = first_difference(written, committed[name])
            problems.append(f"{label}: {name} differs from the committed bytes (from line {line})")
    return Rescore(returncode, problems)


# ── Step 3: staleness ───────────────────────────────────────────────────────────────────────


def path_map(repo: Path) -> dict[str, list[str] | None]:
    """`evals/thresholds.json`'s path map as committed in HEAD: per dataset its paths, or None for
    an entry this gate cannot use (stale, never skipped)."""
    done = _git(repo, "cat-file", "blob", f"HEAD:{THRESHOLDS}", ok=(0, 128))
    if done.returncode != 0:
        raise Unreadable(f"{THRESHOLDS} is not in HEAD")
    try:
        raw = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreadable(f"{THRESHOLDS} is not UTF-8 JSON") from None
    mapped = raw.get("path_map") if isinstance(raw, dict) else None
    if not isinstance(mapped, dict):
        raise Unreadable(f"{THRESHOLDS} has no path_map object")
    out: dict[str, list[str] | None] = {}
    for dataset, entry in mapped.items():
        paths = entry.get("paths") if isinstance(entry, dict) else None
        usable = (
            isinstance(paths, list)
            and bool(paths)
            and all(
                isinstance(p, str)
                and p
                and not p.startswith(("/", ":", "-"))
                and ".." not in p.split("/")
                for p in paths
            )
        )
        out[str(dataset)] = list(paths) if usable and isinstance(paths, list) else None
    return out


def stale_reasons(
    repo: Path, dataset: str, run: RunJson, mapped: Mapping[str, list[str] | None]
) -> list[str]:
    """Why a run needs a new live eval (module docstring, step 3); empty when it does not."""
    paths = mapped.get(dataset)
    reasons = []
    if paths is None:
        reasons.append("no_path_map_entry")
    if run.uncommitted_changes is not False:
        reasons.append("uncommitted_changes_at_run")
    if run.commit is None:
        return [*reasons, "no_run_commit"]
    found = _git(
        repo, "rev-parse", "--verify", "--quiet", f"{run.commit}^{{commit}}", ok=(0, 1, 128)
    )
    if found.returncode != 0:
        return [*reasons, "run_commit_unknown"]
    commit = found.stdout.decode().strip()
    ancestor = _git(repo, "merge-base", "--is-ancestor", commit, "HEAD", ok=(0, 1))
    if ancestor.returncode != 0:
        return [*reasons, "run_commit_not_reachable"]
    if paths is not None:
        changed = _git(
            repo,
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            commit,
            "HEAD",
            "--",
            *paths,
        ).stdout
        count = len([p for p in changed.split(b"\0") if p])
        if count:
            reasons.append(f"mapped_paths_changed:{count}")
    return reasons


# ── Step 4: committed run records are immutable (shesha, S4, 2026-12-11) ───────────────────


def record_label(path: str) -> str | None:
    """`<dataset>/<version>/<folder>` when `path` is a file of a run's record (`Kind.records`)."""
    if not path.startswith(REPORTS) or path.startswith(TMP):
        return None
    rest = path[len(REPORTS) :].split("/")
    if len(rest) != 4 or VERSION.fullmatch(rest[1]) is None:
        return None
    kind = kind_of(rest[0], rest[2])
    return "/".join(rest[:3]) if kind is not None and rest[3] in kind.records else None


def record_history(repo: Path) -> tuple[dict[str, set[str]], dict[str, str]]:
    """Over full history, every commit's own diff under `evals/reports/` (renames as a removal
    and an addition): per run label, `modified` or `removed` after its record was added, and per
    record path the first commit that added it."""
    out = _git(
        repo,
        "-c",
        "core.quotePath=false",
        "log",
        "--no-renames",
        "--diff-filter=AMDT",
        "--format=commit %H",
        "--name-status",
        "HEAD",
        "--",
        REPORTS,
    ).stdout.decode("utf-8", "surrogateescape")
    changed: dict[str, set[str]] = {}
    added: dict[str, str] = {}
    commit = ""
    for line in out.splitlines():  # newest first: the last addition seen is the first one
        if line.startswith("commit "):
            commit = line.removeprefix("commit ")
            continue
        status, _, path = line.partition("\t")
        label = record_label(path)
        if label is None:
            continue
        if status == "A":
            added[path] = commit
        else:
            changed.setdefault(label, set()).add("removed" if status == "D" else "modified")
    return changed, added


def blob_at(repo: Path, commit: str, path: str) -> str | None:
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"{commit}:{path}", ok=(0, 1, 128))
    return found.stdout.decode().strip() if found.returncode == 0 else None


def record_decisions(repo: Path, commit: str) -> dict[str, set[str]]:
    """Per decision id in `commit`'s thresholds file, its subjects; only a dated decision by shesha
    counts (the thresholds gate validates every decision and keeps them append-only)."""
    done = _git(repo, "cat-file", "blob", f"{commit}:{THRESHOLDS}", ok=(0, 128))
    if done.returncode != 0:
        return {}
    try:
        raw = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreadable(f"{THRESHOLDS} at {commit[:12]} is not UTF-8 JSON") from None
    items = raw.get("decisions") if isinstance(raw, dict) else None
    found: dict[str, set[str]] = {}
    for item in items if isinstance(items, list) else []:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item.get("decided_by") == DECIDER
            and isinstance(item.get("date"), str)
            and ISO_DATE.fullmatch(item["date"])
            and isinstance(item.get("subjects"), list)
        ):
            found[item["id"]] = {x for x in item["subjects"] if isinstance(x, str)}
    return found


def record_problems(repo: Path, base: str, head: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Step 4: problems, and the lines of changes a decision allows. `head`: HEAD's blob per
    path under `evals/reports/`."""
    changed, added = record_history(repo)
    problems: list[str] = []
    for path, oid in sorted(head.items()):
        label = record_label(path)
        if label is None:
            continue
        first = added.get(path)
        if first is None:
            problems.append(
                f"{path}: no commit in this history adds it (its record cannot be checked)"
            )
        elif blob_at(repo, first, path) != oid:  # a change no commit's own diff shows (a merge)
            changed.setdefault(label, set()).add("modified")
    for path in sorted(set(added) - set(head)):
        changed.setdefault(record_label(path) or path, set()).add("removed")
    this_change = set()
    for blob in head_files(repo, REPORTS, commit=base):
        label = record_label(blob.path)
        if label is not None and head.get(blob.path) != blob.oid:
            this_change.add(label)
    head_ids = record_decisions(repo, "HEAD")
    base_ids = record_decisions(repo, base)
    allowed: list[str] = []
    for label in sorted(set(changed) | this_change):
        subject = RECORD_SUBJECT.format(label=label)
        ids = {i for i, subjects in head_ids.items() if subject in subjects}
        if label in this_change:
            ids -= set(base_ids)
        how = ", ".join(
            sorted(
                changed.get(label, set()) | ({"in this change"} if label in this_change else set())
            )
        )
        if ids:
            allowed.append(
                f"run record {label} changed ({how}): allowed by {', '.join(sorted(ids))}"
            )
        else:
            added_here = " added in this change" if label in this_change else ""
            problems.append(
                f"{label}: its record changed after it was committed"
                f" ({how}); only a dated decision by shesha{added_here} naming {subject}"
                " allows that"
            )
    return problems, allowed


# ── run ─────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Row:
    label: str
    rescored: str
    stale: list[str]
    exit_code: int | None = None
    """`summarize`'s exit code (None: it did not run or finish); 4 and convoeval's 3 record a
    leak or an answered red flag, which the `pilot` release level blocks on (M10 PR 4)."""
    identical: bool = False
    """Re-scored byte for byte with a "summary written" exit code (no problem for this run)."""


@dataclass
class Outcome:
    commit: str
    layout: Layout
    rows: list[Row] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    """Run record changes a decision allows (step 4)."""

    @property
    def stale(self) -> list[Row]:
        return [r for r in self.rows if r.stale]

    def verdict(self) -> str:
        if self.problems:
            return f"rescore gate: REFUSED ({len(self.problems)} problems)"
        return (
            f"rescore gate: holds ({len(self.rows)} committed live runs re-scored,"
            f" {len(self.stale)} stale)"
        )

    def lines(self) -> list[str]:
        out = [
            f"HEAD {self.commit[:12]}, full history",
            f"{len(self.rows)} committed live runs re-scored; {len(self.skipped)} folders not"
            " re-scored;"
            f" {len(self.layout.ledgers)} ledgers; {len(self.layout.latency)} latency reports",
        ]
        for row in self.rows:
            stale = f"; live eval needed (shesha): {', '.join(row.stale)}" if row.stale else ""
            out.append(f"run {row.label}: {row.rescored}{stale}")
        out += [f"not re-scored {label}: {why}" for label, why in self.skipped]
        out += self.allowed
        return out

    def notice(self) -> str | None:
        if not self.stale:
            return None
        names = ", ".join(r.label for r in self.stale)
        return (
            f"::notice title=Live eval needed (shesha)::{len(self.stale)} of {len(self.rows)}"
            f" committed live runs are stale: {names}. Not blocking here; the pilot release level"
            " blocks on it (M10 PR 4)."
        )

    def as_json(self) -> dict[str, object]:
        """`--json`'s content (module docstring): labels, codes and counts, never a problem's text
        (a problem names files; the release check prints the count and points here)."""
        return {
            "schema": JSON_SCHEMA,
            "commit": self.commit,
            "holds": not self.problems,
            "problems": len(self.problems),
            "runs": [
                {
                    "label": row.label,
                    "identical": row.identical,
                    "summarize_exit": row.exit_code,
                    "stale": list(row.stale),
                }
                for row in self.rows
            ],
            "not_rescored": [{"label": label, "why": why} for label, why in self.skipped],
            "ledgers": sorted(self.layout.ledgers),
        }

    def markdown(self) -> str:
        state = "holds" if not self.problems else f"REFUSED ({len(self.problems)} problems)"
        out = [
            "",
            "### Committed runs re-scored",
            "",
            f"HEAD `{self.commit[:12]}`: **{state}**. {len(self.rows)} committed live runs"
            f" re-scored, {len(self.stale)} stale (live eval needed, shesha: not blocking on a"
            " pull request).",
            "",
        ]
        if self.rows:
            out += ["| Run | Re-scored | Live eval needed (shesha) |", "|---|---|---|"]
            out += [
                f"| {r.label} | {r.rescored} | {', '.join(r.stale) or 'no'} |" for r in self.rows
            ]
            out.append("")
        out += [f"- not re-scored: {label} ({why})" for label, why in self.skipped]
        out += [f"- {line}" for line in self.allowed]
        out.append(f"Problems: {len(self.problems)}")
        out += [f"- {p}" for p in self.problems]
        return "\n".join(out) + "\n"


def base_commit(repo: Path, base: str) -> str:
    if not base or base.startswith("-"):
        raise Unreadable("no base commit (--base)")
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", ok=(0, 1, 128))
    if found.returncode != 0:
        raise Unreadable("the base commit is not in this checkout")
    return found.stdout.decode().strip()


def evaluate(repo: Path, base: str, *, python: str = sys.executable) -> Outcome:
    """Steps 1 to 4; raises `Unreadable` for exit 2. `base`: the commit the change is compared
    with (step 4: a decision for a record changed in this change must be new since it)."""
    commit = head_commit(repo)
    require_full_history(repo)
    base = base_commit(repo, base)
    mapped = path_map(repo)
    root = reports_root_problem(repo)
    if root is not None:  # sofia N3: nothing under it is listed, read or written
        return Outcome(commit, Layout(problems=[root]), problems=[root])
    if not (repo / TMP).resolve().is_relative_to(repo.resolve()):
        raise Unreadable(f"{TMP} resolves outside the repository (a symbolic link)")
    if not is_ignored(repo, f"{TMP}rescore-probe/{SUMMARY_MD}"):
        raise Unreadable(f"{TMP} is not git-ignored: the copies would show in the working tree")
    entries = head_files(repo, REPORTS)
    layout = discover(entries)
    outcome = Outcome(commit, layout, problems=list(layout.problems))
    records, outcome.allowed = record_problems(
        repo, base, {b.path: b.oid for b in entries if b.kind == "blob"}
    )
    outcome.problems += records
    before = status_under(repo, REPORTS)
    (repo / TMP).mkdir(parents=True, exist_ok=True)
    scratch_root = Path(tempfile.mkdtemp(prefix="rescore-", dir=repo / TMP))
    try:
        for index, folder in enumerate(sorted(layout.folders, key=lambda f: f.label)):
            if folder.kind.module is None:
                outcome.skipped.append((folder.label, folder.kind.why_not))
                continue
            if RUN_FILE not in folder.files:
                if set(folder.files) == {SPEND_FILE}:  # sofia B1: that file and nothing else
                    outcome.skipped.append(
                        (folder.label, f"only {SPEND_FILE}: ended before {RUN_FILE}")
                    )
                else:
                    outcome.problems.append(f"{folder.label}: no {RUN_FILE}")
                continue
            files = {
                name: blob_bytes(repo, blob.oid)
                for name, blob in sorted(folder.files.items())
                if name in folder.kind.read  # sofia N2: never a file of `others`
            }
            run, problems = read_run_json(folder, files[RUN_FILE])
            outcome.problems += problems
            if run is None or problems:
                continue
            copy = scratch_root / str(index) / folder.name
            try:
                result = rescore_files(
                    folder.kind,
                    folder.label,
                    files,
                    copy,
                    dataset=dataset_folder(repo, folder.dataset, folder.version),
                    python=python,
                )
            finally:
                shutil.rmtree(copy.parent, ignore_errors=True)  # sofia N6
            outcome.problems += result.problems
            rescored = (
                f"identical ({', '.join(sorted(folder.kind.summaries & set(files)))};"
                f" summarize exit {result.exit_code})"
                if not result.problems
                else "REFUSED"
            )
            outcome.rows.append(
                Row(
                    folder.label,
                    rescored,
                    stale_reasons(repo, folder.dataset, run, mapped),
                    result.exit_code,
                    not result.problems,
                )
            )
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)
    if status_under(repo, REPORTS) != before:
        outcome.problems.append(
            f"a summarize child changed files under {REPORTS} (it must write only its copy)"
        )
    return outcome


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="rescore_gate.py")
    parser.add_argument("--summary", type=Path, help="append here ($GITHUB_STEP_SUMMARY)")
    parser.add_argument(
        "--base", default="", help="the commit this change is compared with (as the eval gate's)"
    )
    parser.add_argument(
        "--json", type=Path, help="also write the outcome as JSON here (the release check reads it)"
    )
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.json is not None:
            args.json.unlink(missing_ok=True)  # never leave an older outcome behind
        outcome = evaluate(args.repo, args.base)
        if args.json is not None:
            args.json.write_text(json.dumps(outcome.as_json(), indent=2) + "\n", "utf-8")
        if args.summary is not None:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write(outcome.markdown())
    except (Unreadable, OSError) as error:
        print(f"rescore gate: cannot run: {error}", file=sys.stderr)
        return 2
    for line in outcome.lines():
        print(f"rescore gate: {line}")
    notice = outcome.notice()
    if notice is not None:
        print(notice)
    for problem in outcome.problems:
        print(f"rescore gate: {problem}", file=sys.stderr)
    print(outcome.verdict())
    return 1 if outcome.problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
