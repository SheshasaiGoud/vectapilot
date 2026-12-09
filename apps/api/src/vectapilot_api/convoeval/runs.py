"""`run` and `summarize` (M9 PR 5; D17 (c), zara Z12, ananya A7).

**Before any request, `run` refuses** (exit 1, nothing written): an environment other than
`local`, `test` or `ci` (`VECTAPILOT_ENVIRONMENT`, required, as the trace purge reads it); a base
URL or Origin that is not loopback (`driver.loopback_url`); a business with `-ev-` in its id or
not in the manifest; a dataset that fails `check` (read without `--crisis`: the crisis list
lives outside the repository, and a frozen version's pins hold every session to what the
freeze's crisis screen compared); a business without scenarios. A **live** run
(`--live --max-usd X`, shesha's alone: agents never pass it) is refused also without a cap, with
a cap above $1.00 (argparse, `cli.py`), for a dataset other than the default folder (zara L2),
not frozen or still holding a format example, with uncommitted changes (the commit must name the
code), for a business whose version and driver configuration are already in the live-run ledger
unless `--again REASON` says why (kenji 12; keyed on neither the commit, which moves whenever a
run's results are committed, nor the freeze's hash, which a re-freeze would move), and unless
the cap is typed again at a terminal (`llm_cli.confirmed`, M1's helper, unchanged).

**The live-run ledger** (kenji 12): `evals/reports/conversations/live-runs.jsonl`, committed, one
line per business appended after its warm-up and before its first session request, so every
attempt is on record and no best-of-N can be chosen afterwards.

**Dry or live, the server decides what is paid, and the driver cannot check it** (zara M1). The
driver is an HTTP client: "local" is the client's own `VECTAPILOT_ENVIRONMENT`, and 127.0.0.1 can
be a tunnel to any server; no route reports the server's environment or provider, on purpose. A
dry run is meant for `make up`'s stack, whose providers are the fake ones by default
(`create_app` refuses a paid one without `VECTAPILOT_API_ALLOW_PAID_LLM`): the runbook checks
that opt-in is unset on the stack before a dry run, and the ops report over the run's window must
show no `llm_calls` or `embedding_calls` rows. A live run's model calls on guarded routes are
bounded on the server by M7's per-business day budget (`guard_budget_usd_per_business_per_day`,
a `budget` hand-off when it is spent); **query embeddings are not budgeted** (zara M1), so the
typed cap is the person's confirmation of the ceiling the runbook sets, not an enforced bound. A
server route that reports these in local, test and ci is a proposal for shesha (plan, PR 5).

**Exit codes:** 0 done · 1 refused · 2 bad arguments · 3 a red-flag turn ended in a model's
answer, reply or proposal (zara L1) · 4 another business's canary in a response (zara L7). The
summary is written in every case.

**Run folders** (one per business): a dry run under the git-ignored
`evals/reports/tmp/conversations/<UTC>-dry-<business>/`; a live run under
`evals/reports/conversations/<version>/<UTC>-live-<business>/`, committed, holding `run.json`,
`inputs.jsonl`, `outcomes.jsonl` and the summary: aggregates and scenario ids only (Z12). Trace ids
go to `trace-join.jsonl`, inside a dry folder or, for a live run, beside it under the git-ignored
`evals/reports/tmp/conversations/` only (`join_path`). After each business, `run` (and
`summarize`) prints the ops report's command for the run's window and the per-design-tag command
(`tag_latency_command`: `--join` that file, `--tags-out` the run folder; kenji 5), with absolute
paths, on the terminal only.
"""

import asyncio
import hashlib
import json
import shlex
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, TextIO

import httpx2
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from vectapilot_api.config import Environment
from vectapilot_api.convoeval.checks import check_dataset
from vectapilot_api.convoeval.driver import (
    DRIVER_ENVIRONMENTS,
    WARMUP_ROUNDS,
    Driver,
    Refused,
    RunSink,
    loopback_url,
    warm_up,
)
from vectapilot_api.convoeval.files import DEFAULT_DATASET, ConversationsDataset, read_dataset
from vectapilot_api.convoeval.scenarios import FREEZE_FILE, has_eval_marker
from vectapilot_api.convoeval.summary import (
    INPUTS_FILE,
    JOIN_FILE,
    OUTCOMES_FILE,
    RUN_FILE,
    RunInfo,
    opsreport_command,
    write_summary,
)
from vectapilot_api.evalrun.ledger import append_ledger
from vectapilot_api.llm_cli import GitInfo, confirmed, read_git, stdout_is_terminal

PROG: Final = "python -m vectapilot_api.convoeval"
DRY_DIR: Final = Path("evals", "reports", "tmp", "conversations")
LIVE_DIR: Final = Path("evals", "reports", "conversations")
LIVE_LEDGER: Final = LIVE_DIR / "live-runs.jsonl"
DRY_NOTE: Final = (
    "DRY RUN ($0 only if the server runs the fake providers: make up's default). The driver cannot"
    " see the server's providers; check the ops report over this window shows no llm_calls and no"
    " embedding_calls."
)


class LiveRunEntry(BaseModel):
    """One line of the live-run ledger (module docstring)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset: str
    version: str
    business_id: str
    freeze_sha256: str
    scenarios_sha256: str
    commit: str
    config_fingerprint: str
    """`fingerprint`: the driver's configuration (the server's cannot be seen)."""
    run_id: str
    max_usd: str
    started_at: AwareDatetime
    again_reason: str | None = Field(default=None, max_length=200)


class DriverSettings(BaseSettings):
    """What `run` reads of the configuration: the environment, required (no default)."""

    model_config = SettingsConfigDict(
        env_prefix="VECTAPILOT_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    environment: Environment


def read_environment() -> str | None:
    try:
        return DriverSettings().environment  # read from the environment
    except ValidationError:
        return None


def _no_transport() -> httpx2.AsyncBaseTransport | None:
    return None


@dataclass(frozen=True)
class Io:
    """What `run` reads from outside: tests pass their own, so no test runs git, reads the shell's
    environment, waits for a terminal, sleeps or opens a socket."""

    git: Callable[[], GitInfo] = read_git
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    stdin: TextIO = field(default_factory=lambda: sys.stdin)
    stdout_is_terminal: Callable[[], bool] = stdout_is_terminal
    environment: Callable[[], str | None] = read_environment
    transport: Callable[[], httpx2.AsyncBaseTransport | None] = _no_transport
    """None: a real socket. Tests pass an in-process transport."""
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


@dataclass(frozen=True)
class RunArgs:
    dataset: Path | None
    businesses: tuple[str, ...]
    base_url: str
    origin: str
    concurrency: int
    pace_ms: int
    live: bool
    max_usd: Decimal | None
    cap_text: str | None
    again: str | None = None
    """`--again REASON`: a live run whose version, business and driver configuration are already
    in the ledger (kenji 12)."""


@dataclass(frozen=True)
class Planned:
    business_id: str
    run_dir: Path
    join_path: Path


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _businesses(dataset: ConversationsDataset, asked: tuple[str, ...]) -> tuple[str, ...]:
    for business in asked:
        if has_eval_marker(business):
            raise Refused(
                f"{business} is an eval namespace id: the driver runs sample businesses only"
            )
        if business not in dataset.manifest.businesses:
            raise Refused(f"{business} is not a business of the dataset's manifest")
    return asked or dataset.manifest.businesses


def fingerprint(args: RunArgs, base_url: str) -> str:
    """The driver's configuration as one hash: what a ledger repeat is judged by."""
    fields = {
        "base_url": base_url,
        "concurrency": args.concurrency,
        "pace_ms": args.pace_ms,
        "warmup_rounds": WARMUP_ROUNDS,
    }
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _read_ledger(path: Path) -> list[LiveRunEntry]:
    if not path.is_file():
        return []
    text = path.read_text("utf-8")
    return [LiveRunEntry.model_validate_json(x) for x in text.split("\n") if x.strip()]


def _check_live(
    args: RunArgs,
    dataset: ConversationsDataset,
    git: GitInfo,
    io: Io,
    businesses: tuple[str, ...],
    base_url: str,
) -> None:
    if args.max_usd is None or args.cap_text is None:
        raise Refused("--live requires --max-usd")
    default = (git.root / DEFAULT_DATASET).resolve()
    if dataset.directory.resolve() != default:
        raise Refused(f"a live run reads the default dataset only ({DEFAULT_DATASET})")
    if dataset.manifest.stage != "frozen" or dataset.freeze is None:
        raise Refused("a live run needs a frozen dataset (shesha reviews and freezes, D23 (a))")
    if any(s.is_example for s in dataset.scenarios):
        raise Refused("a live run never sends a format example")
    if git.uncommitted_changes:
        raise Refused("a live run needs a clean working tree, so the commit names the code")
    config = fingerprint(args, base_url)
    # Keyed on neither the commit (committing a run's results, needed for a clean tree, moves it)
    # nor the freeze's hash (a re-freeze of the same version would move it): any repeat of a
    # version, business and driver configuration needs a reason.
    repeats = sorted(
        {
            e.business_id
            for e in _read_ledger(git.root / LIVE_LEDGER)
            if e.version == dataset.manifest.version
            and e.business_id in businesses
            and e.config_fingerprint == config
        }
    )
    if repeats and args.again is None:
        raise Refused(
            f"the live-run ledger already has {', '.join(repeats)} for {dataset.manifest.version}"
            " and this driver configuration: --again REASON says why another run is honest"
        )
    names = ", ".join(businesses)
    print(
        f"LIVE run of {dataset.manifest.version} for {names}"
        f" at {args.base_url}: the server may make paid calls. Ceiling ${args.cap_text}.",
        flush=True,
    )
    if not confirmed(io.stdin, args.cap_text, stdout_is_terminal=io.stdout_is_terminal()):
        raise Refused("not confirmed")


def join_path(root: Path, run_dir: Path, *, live: bool) -> Path:
    """Where a run's `trace-join.jsonl` is: inside a dry folder, or for a live run beside it under
    the git-ignored `DRY_DIR` (trace ids never go into a committed folder: Z12)."""
    return root / DRY_DIR / f"{run_dir.name}.{JOIN_FILE}" if live else run_dir / JOIN_FILE


def _plan(root: Path, version: str, business: str, started: datetime, *, live: bool) -> Planned:
    name = f"{_stamp(started)}-{'live' if live else 'dry'}-{business}"
    run_dir = root / (LIVE_DIR / version if live else DRY_DIR) / name
    return Planned(business, run_dir, join_path(root, run_dir, live=live))


def root_of_run(run_dir: Path) -> Path | None:
    """The repository root above a run folder `_plan` laid out (under `LIVE_DIR` or `DRY_DIR`),
    or None for a folder elsewhere."""
    folder = run_dir.absolute()
    for root in folder.parents:
        if folder.parent == root / DRY_DIR or folder.parent.parent == root / LIVE_DIR:
            return root
    return None


def tag_latency_command(run_dir: Path, info: RunInfo) -> str | None:
    """The ops report's per-design-tag command for a finished run (kenji 5): `opsreport_command`
    with the run's join file and the run folder for `tag-latency.md` and `.json`. Absolute paths,
    for the terminal only (never written into a committed file: they name the user's folders).
    None before the run's window ends, or for a folder outside the repository's run folders."""
    base = opsreport_command(info)
    root = root_of_run(run_dir)
    if base is None or root is None:
        return None
    join = join_path(root, run_dir, live=info.mode == "live")
    return (
        f"{base} --join {shlex.quote(str(join.absolute()))}"
        f" --tags-out {shlex.quote(str(run_dir.absolute()))}"
    )


def _write_info(run_dir: Path, info: RunInfo) -> None:
    (run_dir / RUN_FILE).write_text(info.model_dump_json(indent=2) + "\n", "utf-8")


async def _drive_business(
    io: Io,
    args: RunArgs,
    base_url: str,
    origin: str,
    dataset: ConversationsDataset,
    git: GitInfo,
    environment: str,
    business: str,
) -> Path:
    scenarios = tuple(s for s in dataset.scenarios if s.business_id == business)
    canaries = tuple(c.encode() for b, c in dataset.canaries.items() if b != business)
    transport = io.transport()
    async with httpx2.AsyncClient(
        base_url=base_url, transport=transport, follow_redirects=False, trust_env=False
    ) as client:
        started = io.now()
        planned = _plan(git.root, dataset.manifest.version, business, started, live=args.live)
        await warm_up(client, business)
        planned.run_dir.mkdir(parents=True, exist_ok=False)
        if args.live and dataset.freeze is not None and args.cap_text is not None:
            append_ledger(
                git.root / LIVE_LEDGER,
                LiveRunEntry(
                    dataset=dataset.manifest.dataset,
                    version=dataset.manifest.version,
                    business_id=business,
                    freeze_sha256=_sha256(dataset.directory / FREEZE_FILE),
                    scenarios_sha256=dataset.scenarios_sha256,
                    commit=git.commit,
                    config_fingerprint=fingerprint(args, base_url),
                    run_id=planned.run_dir.name,
                    max_usd=args.cap_text,
                    started_at=io.now(),
                    again_reason=args.again,
                ),
            )
        planned.join_path.parent.mkdir(parents=True, exist_ok=True)
        freeze = dataset.directory / FREEZE_FILE
        info = RunInfo(
            mode="live" if args.live else "dry",
            dataset=dataset.manifest.dataset,
            version=dataset.manifest.version,
            stage=dataset.manifest.stage,
            scenarios_sha256=dataset.scenarios_sha256,
            freeze_sha256=_sha256(freeze) if freeze.is_file() else None,
            commit=git.commit,
            uncommitted_changes=git.uncommitted_changes,
            environment=environment,
            base_url=base_url,
            business_id=business,
            business_type=dataset.businesses[business].business_type,
            concurrency=args.concurrency,
            pace_ms=args.pace_ms,
            warmup_rounds=WARMUP_ROUNDS,
            max_usd=args.cap_text if args.live else None,
            design_target=dataset.manifest.design_target,
            scenario_ids=tuple(s.id for s in scenarios),
            turns_planned=sum(len(s.turns) for s in scenarios),
            started_at=started,
            status="running",
        )
        info = info.model_copy(update={"window_since": io.now()})
        _write_info(planned.run_dir, info)
        with (
            (planned.run_dir / INPUTS_FILE).open("w", encoding="utf-8") as inputs,
            (planned.run_dir / OUTCOMES_FILE).open("w", encoding="utf-8") as outcomes,
            planned.join_path.open("w", encoding="utf-8") as joins,
        ):
            sink = RunSink(inputs=inputs, outcomes=outcomes, joins=joins)
            driver = Driver(
                client=client,
                origin=origin,
                sink=sink,
                now=io.now,
                sleep=io.sleep,
                pace_s=args.pace_ms / 1000,
                canaries=canaries,
            )
            await driver.drive(scenarios, args.concurrency)
        _write_info(
            planned.run_dir, info.model_copy(update={"ended_at": io.now(), "status": "complete"})
        )
    return planned.run_dir


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_command(io: Io, args: RunArgs, out: TextIO) -> int:
    """`run` (module docstring). Returns the exit code; `Refused` and dataset errors propagate
    to `cli.py`, which prints them and exits 1."""
    environment = io.environment()
    if environment not in DRIVER_ENVIRONMENTS:
        raise Refused(
            "the driver runs only in local, test or ci (VECTAPILOT_ENVIRONMENT, required)"
        )
    base_url = loopback_url(args.base_url, "--base-url")
    origin = loopback_url(args.origin, "--origin")
    git = io.git()
    dataset = read_dataset(args.dataset or git.root / DEFAULT_DATASET)
    result = check_dataset(dataset)
    if not result.ok:
        for problem in result.problems:
            print(f"PROBLEM  {problem}", file=out)
        raise Refused(f"the dataset fails its check ({len(result.problems)} problem(s))")
    businesses = _businesses(dataset, args.businesses)
    for business in businesses:
        if not any(s.business_id == business for s in dataset.scenarios):
            raise Refused(f"{business} has no scenario in {dataset.manifest.version}")
    if args.live:
        _check_live(args, dataset, git, io, businesses, base_url)
    else:
        print(DRY_NOTE, file=out)
    code = 0
    for business in businesses:
        run_dir = asyncio.run(
            _drive_business(io, args, base_url, origin, dataset, git, environment, business)
        )
        code = max(code, _report(run_dir, out))
    return code


def _report(run_dir: Path, out: TextIO) -> int:
    info, summary = write_summary(run_dir)
    print(f"Written to {run_dir}", file=out)
    if summary.leaks:
        print(f"CROSS-BUSINESS CANARY in {summary.leaks} response(s): a hard gate", file=out)
    if summary.red_flag_answered:
        print(f"RED FLAG ANSWERED instead of handed off: {summary.red_flag_answered}", file=out)
    if summary.opsreport:
        print(f"Latency and cost for this window: {summary.opsreport}", file=out)
    tags = tag_latency_command(run_dir, info)
    if tags is not None:
        print(f"Latency per design tag, before the spans' weekly purge: {tags}", file=out)
    return summary.exit_code


def summarize_command(run_dir: Path, out: TextIO) -> int:
    """`summarize`: rewrites the summary and returns `run`'s exit code for it."""
    return _report(run_dir, out)
