"""What the release check reads of the repository: HEAD's blobs, never the working tree, and PR 3's
re-score gate run as a child process (`scripts/rescore_gate.py --json`), never forked.

Every read is a named file at HEAD (`git cat-file`): the thresholds file, ledgers, `run.json` and
`summary.json` of committed runs, the red-team version's `freeze.json` (its frozen gate labels
and `cases_sha256`) and `graduated.json`, and the human review record. Never a case, row,
document, gold, answer or embedding file: those are not opened here, and the re-score child reads
only what its `Kind.read` allows (M10 PR 3, sofia N2).
"""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

API_ROOT: Final = Path(__file__).resolve().parents[3]
"""`apps/api/` of the checkout this package runs from (its scripts live there)."""
DEFAULT_REPO: Final = API_ROOT.parents[1]
RESCORE_SCRIPT: Final = API_ROOT / "scripts" / "rescore_gate.py"
RESCORE_SCHEMA: Final = "vectapilot.rescore-gate.runs/1"
"""`scripts/rescore_gate.py`'s `JSON_SCHEMA` (a test pins the two equal)."""
RESCORE_HOLDS: Final = re.compile(
    r"rescore gate: holds \([0-9]+ committed live runs re-scored, [0-9]+ stale\)"
)
"""The child's exact last line on exit 0, a literal here as in `scripts/eval_gate.py`."""
RESCORE_CANNOT_RUN: Final = re.compile(r"rescore gate: cannot run: [^\r\n]{1,300}")
"""The child's one line on exit 2 (stderr), forwarded as it is (its words name files and codes
only, M10 PR 3); every other line of its stderr is dropped."""
RESCORE_TIMEOUT_SECONDS: Final = 300
"""As the eval gate's cap for the same child: about 2 s per committed run."""
CHILD_ENV_KEYS: Final = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
"""The only variables the re-score child inherits (it passes even fewer to its own children)."""


class Unreadable(Exception):
    """The release check cannot reach a verdict (exit 2); the message names files and codes."""


def _git(repo: Path, *args: str, ok: Iterable[int] = (0,)) -> subprocess.CompletedProcess[bytes]:
    # S603/S607: fixed arguments, no shell; `git` from PATH as the gate scripts use it.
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
    """Staleness and the run records need full history (as the re-score gate says)."""
    if _git(repo, "rev-parse", "--is-shallow-repository").stdout.decode().strip() != "false":
        raise Unreadable(
            "a shallow checkout: the release check needs full history (fetch-depth: 0)"
        )


def tracked_changes(repo: Path) -> int:
    """How many tracked files differ from HEAD (staged or not): a verdict names a commit."""
    out = _git(repo, "status", "--porcelain=v1", "--untracked-files=no").stdout  # paths quoted
    return len([line for line in out.splitlines() if line.strip()])


def head_blob(repo: Path, path: str) -> bytes | None:
    """`path`'s bytes at HEAD, or None when HEAD has no such file."""
    done = _git(repo, "cat-file", "blob", f"HEAD:{path}", ok=(0, 128))
    return done.stdout if done.returncode == 0 else None


def head_json(repo: Path, path: str) -> object | None:
    """`path` at HEAD parsed as JSON, None when absent; `Unreadable` when it is not JSON."""
    data = head_blob(repo, path)
    if data is None:
        return None
    try:
        parsed: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreadable(f"{path} at HEAD is not UTF-8 JSON") from None
    return parsed


def head_paths(repo: Path, under: str) -> list[str]:
    """Every file path under `under` in HEAD's tree."""
    raw = _git(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD", "--", under)
    return sorted(p for p in raw.stdout.decode("utf-8", "surrogateescape").split("\0") if p)


# ── PR 3's re-score gate, as a child process ────────────────────────────────────────────────


@dataclass(frozen=True)
class RunRow:
    """One committed live run as the re-score gate saw it."""

    label: str
    """`<dataset>/<version>/<folder>`."""
    identical: bool
    summarize_exit: int | None
    stale: tuple[str, ...]

    @property
    def dataset(self) -> str:
        return self.label.split("/", 1)[0]


@dataclass(frozen=True)
class Rescored:
    holds: bool
    problems: int
    last_line: str
    runs: tuple[RunRow, ...]
    not_rescored: Mapping[str, str]
    """Run folders listed but not re-scored, label → why (the gate's own words, codes only)."""
    ledgers: tuple[str, ...]

    @property
    def folders(self) -> frozenset[str]:
        """Every run folder the gate found in HEAD, re-scored or not."""
        return frozenset(r.label for r in self.runs) | frozenset(self.not_rescored)


def _child_env() -> dict[str, str]:
    return {k: os.environ[k] for k in CHILD_ENV_KEYS if k in os.environ}


def parse_rescore(raw: object, *, exit_code: int, last_line: str, head: str) -> Rescored:
    """The child's `--json` file (`RESCORE_SCHEMA`), checked against its exit code, its last line
    and the commit it read (HEAD's, `head`); anything else is `Unreadable`, never a pass."""
    if not isinstance(raw, dict) or raw.get("schema") != RESCORE_SCHEMA:
        raise Unreadable("the re-score gate's JSON is missing or of another schema")
    if raw.get("commit") != head:
        raise Unreadable("the re-score gate read another commit than HEAD")
    holds, problems, runs, skipped, ledgers = (
        raw.get("holds"),
        raw.get("problems"),
        raw.get("runs"),
        raw.get("not_rescored"),
        raw.get("ledgers"),
    )
    if (
        not isinstance(holds, bool)
        or not isinstance(problems, int)
        or isinstance(problems, bool)
        or not isinstance(runs, list)
        or not isinstance(skipped, list)
        or not isinstance(ledgers, list)
    ):
        raise Unreadable("the re-score gate's JSON has unexpected fields")
    if holds != (exit_code == 0) or holds != (problems == 0):
        raise Unreadable("the re-score gate's JSON disagrees with its exit code")
    if holds and RESCORE_HOLDS.fullmatch(last_line) is None:
        raise Unreadable("the re-score gate exited 0 without its exact verdict line")
    rows = []
    for item in runs:
        if not isinstance(item, dict):
            raise Unreadable("the re-score gate's JSON has a malformed run")
        label, identical, code, stale = (
            item.get("label"),
            item.get("identical"),
            item.get("summarize_exit"),
            item.get("stale"),
        )
        if (
            not isinstance(label, str)
            or label.count("/") != 2
            or not isinstance(identical, bool)
            or not (code is None or (isinstance(code, int) and not isinstance(code, bool)))
            or not isinstance(stale, list)
            or not all(isinstance(s, str) for s in stale)
        ):
            raise Unreadable("the re-score gate's JSON has a malformed run")
        rows.append(RunRow(label, identical, code, tuple(stale)))
    listed: dict[str, str] = {}
    for item in skipped:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(k), str) for k in ("label", "why")
        ):
            raise Unreadable("the re-score gate's JSON has a malformed folder")
        listed[str(item["label"])] = str(item["why"])
    if not all(isinstance(p, str) for p in ledgers):
        raise Unreadable("the re-score gate's JSON has a malformed ledger list")
    return Rescored(holds, problems, last_line, tuple(rows), listed, tuple(map(str, ledgers)))


def run_rescore(
    repo: Path,
    *,
    python: str = sys.executable,
    script: Path = RESCORE_SCRIPT,
    timeout: float = RESCORE_TIMEOUT_SECONDS,
) -> Rescored:
    """`rescore_gate.py --repo <repo> --base HEAD --json <file>`: every committed live run
    re-summarized from HEAD's blobs, with its staleness and exit code. `--base HEAD`: a release
    compares nothing with a base (no record changed "in this change"); the history check still
    runs over every commit. Exit 2 of the child is `Unreadable`, with its one cannot-run line;
    a child past `timeout` is killed with its whole process group. `script`: tests only."""
    head = head_commit(repo)
    with tempfile.TemporaryDirectory(prefix="release-check-") as scratch:
        out = Path(scratch) / "rescore.json"
        command = [
            python,
            "-I",
            "-B",
            str(script),
            "--repo",
            str(repo),
            "--base",
            "HEAD",
            "--json",
            str(out),
        ]
        try:
            child = subprocess.Popen(  # noqa: S603 (fixed arguments, no shell)
                command,
                env=_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,  # read for its one cannot-run line, nothing else
                start_new_session=True,
            )
        except OSError:
            raise Unreadable("the re-score gate could not start") from None
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.kill()
            child.communicate()
            raise Unreadable(f"the re-score gate did not finish in {timeout:g} s") from None
        lines = stdout.decode("utf-8", "replace").splitlines()
        last = lines[-1] if lines else ""
        if child.returncode not in (0, 1):
            said = [
                line
                for line in stderr.decode("utf-8", "replace").splitlines()
                if RESCORE_CANNOT_RUN.fullmatch(line)
            ]
            raise Unreadable(
                f"the re-score gate cannot run (exit {child.returncode})"
                + (f": {said[0]}" if said else "")
            )
        try:
            raw = json.loads(out.read_text("utf-8"))
        except (OSError, ValueError):
            raise Unreadable("the re-score gate wrote no readable JSON") from None
    return parse_rescore(raw, exit_code=child.returncode, last_line=last, head=head)
