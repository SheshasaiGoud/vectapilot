"""`uv run python -m vectapilot_api.kb ingest|reindex --business <id> [--max-usd X]` (M10 PR 8;
ADR 0021 D11 (a), D4; ananya M3, M4).

The knowledge-base commands for a stack, since `POST /v1/kb/documents` and `POST /v1/kb/reindex`
are header routes, refused on deployed stacks. Under D11 (a) they run from shesha's machine,
reading the corpus from shesha's working copy:

    ingest  --business <id> [--source <source_id>] [--corpus-dir DIR] [--max-usd X]
    reindex --business <id> [--max-usd X]

- **The app role, under RLS** (like `opsreport`): `VECTAPILOT_DATABASE_URL` (`vectapilot_app`),
  never the owner's URL; `db.Database`'s role check refuses a role that can skip RLS before the
  first statement. The engine checks the URL's transport (`ssl=verify-full` outside local, test
  and ci) and the database's marker for `VECTAPILOT_ENVIRONMENT` first (`db.create_command_engine`).
  The app role cannot write `owner_audit`, so these commands write no audit row; the documents and
  chunks they store are their record.
- **Ingest** uploads every document the business's manifest lists (`data/sample/<id>/manifest.json`,
  or `--corpus-dir`, or `VECTAPILOT_CORPUS_DIR`), or the one `--source`, through `KbService.ingest`
  exactly as the upload route does: the same loader, chunker, embedding runner and store, with the
  manifest's upload parameters. **Approval is the manifest's**: an entry that says `approved` is
  stored approved and retires the source's previously approved version in the same transaction
  (ADR 0010); a stored version's status never changes (a change is a new version). Idempotent: a
  stored version with the same bytes, status, language and audience is skipped at no cost, so a
  re-run after a stop or a failure is safe. It refuses to add chunks when the business already
  holds chunks under another model (search would raise `ReindexRequired`): reindex first.
- **Committed corpus only on a deployed environment** (zara's PR 8 review, S5; kept by
  shesha's decision, 2026-12-16): outside local, test and ci the
  corpus folder must lie inside the repository and every file ingest reads (the manifest and each
  document) must be byte for byte the file at the same path in HEAD (`llm_cli.dataset_at_commit`,
  the measurement CLI's rule). The plan said "from shesha's working copy"; this is tighter so that
  what a deployed stack serves is always a reviewed, committed file, never an unsaved edit or a
  folder outside git.
- **Reindex** re-embeds every chunk of the business whose model is not the template's, and switches
  them all in one transaction (`KbService.reindex`). A model change is: reindex first, then deploy
  the API with the new model; `rag` hands off in between (`require_one_model`; PR 16's runbook).
- **The embedder is the deployed API's** (ananya M4): provider, model and dimension come from the
  environment's committed template, `deploy/env/<environment>.env` read from HEAD
  (`deploy.envtemplate`), never from this machine's `Settings` or `.env`. Staging's names the fake
  embedder (D3: $0); a deployed environment without a committed template is refused (production's
  is PR 14's). In local, test and ci nothing is deployed: always the fake embedder.
- **Paid only with `--max-usd X`** (0 < X <= `MAX_USD_CEILING`), human only: when the template
  names a paid provider, the command needs `--max-usd`, `VECTAPILOT_VOYAGE_API_KEY` (shesha's own
  key under D4, separate from the server's, entered with `read -s` in a terminal without an
  agent), and the cap typed again at a terminal (`llm_cli.confirmed`), asked for last, after every
  other check. Every request is reserved against the cap before it is sent (`kb.spend`). Agents
  never pass `--max-usd`; tests use fakes.

**Refused** (exit 1): before any connection, an environment outside `OWNER_COMMAND_ENVIRONMENTS`
or none, an invalid business id, a template that is missing, invalid or against its environment's
provider rule, `--max-usd` with a fake embedder or none with a paid one, no key, a TLS variable set
for the paid client, no app URL, a manifest or file that cannot be read, an unknown `--source`, on
a deployed environment a corpus outside the repository or different from HEAD, an unconfirmed cap;
then a database of another environment, an unsafe role or a connection that starts with a
business, an unregistered
business (`python -m vectapilot_api.owner business register` first), chunks under another model,
a document the service refuses (its source, version and error code; the documents before it stay
stored), or the cap. A database or provider error prints its type and SQLSTATE only. Exit codes: 0
done · 1 refused or failed · 2 invalid arguments.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Final, Literal, TextIO

from pydantic import PostgresDsn, Secret, SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.config import (
    LOCAL_ENVIRONMENTS,
    OWNER_COMMAND_ENVIRONMENTS,
    PAID_PROVIDER_ENVIRONMENTS,
    TLS_ENV_VARS,
    ZERO_COST_ENVIRONMENTS,
    Environment,
    Settings,
    VectaPilotSettings,
)
from vectapilot_api.db import (
    DEFAULT_BUSINESS_REFUSED,
    Database,
    DeploymentMismatch,
    InvalidBusinessId,
    UnsafeDatabaseRole,
    create_command_engine,
    parse_business_id,
)
from vectapilot_api.deploy.envtemplate import (
    EmbeddingChoice,
    TemplateError,
    committed_template,
    embedding_choice,
    parse_template,
    template_path,
)
from vectapilot_api.embeddings.base import Embedder
from vectapilot_api.embeddings.catalog import EmbeddingCatalog, load_embedding_catalog
from vectapilot_api.embeddings.fake import FakeEmbedder
from vectapilot_api.embeddings.runner import EmbeddingRunner, batch_deadline_s
from vectapilot_api.embeddings.voyage import VoyageEmbedder
from vectapilot_api.evalset.corpus import CorpusError, CorpusSource
from vectapilot_api.gateway.errors import GatewayError
from vectapilot_api.gateway.types import BusinessId, RetryPolicy
from vectapilot_api.kb.router import ERRORS, as_kb_error
from vectapilot_api.kb.service import KbService
from vectapilot_api.kb.spend import CappedEmbedder, SpendCapReached
from vectapilot_api.kb.store import PostgresKbStore
from vectapilot_api.llm_cli import (
    GitError,
    GitInfo,
    confirmed,
    dataset_at_commit,
    read_git,
    read_head_file,
)
from vectapilot_api.measure.budget import MAX_USD_CEILING
from vectapilot_api.owner.audit import error_name
from vectapilot_api.owner.corpus import find_corpus_dir, manifest_path, read_manifest_bytes
from vectapilot_api.transport import variables_set

Action = Literal["ingest", "reindex"]
ENVIRONMENT_REFUSED: Final = "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production"
LOCAL_EMBEDDER: Final = "the fake embedder (local, test and ci: nothing is deployed)"
SERVICE_ERRORS: Final = tuple(cls for cls in ERRORS if cls not in (OSError, SQLAlchemyError))
"""What the upload route maps to a typed error, but the database's own: a document refused."""


def _default(name: str) -> float:
    """A numeric `Settings` default (the API's own value for a setting this command shares)."""
    value = Settings.model_fields[name].default
    if not isinstance(value, int | float):  # pragma: no cover (Settings' own defaults)
        raise TypeError(f"Settings.{name} has no numeric default")
    return float(value)


class KbCliSettings(VectaPilotSettings):
    """The environment (required: no default), the app role's URL, shesha's own Voyage key (paid
    runs only) and the corpus folder. Nothing here chooses the embedder: the template does."""

    environment: Environment
    database_url: Secret[PostgresDsn] | None = None
    voyage_api_key: SecretStr | None = None
    corpus_dir: Path | None = None


@dataclass(frozen=True)
class PaidCap:
    """A paid run's cap and key (module docstring)."""

    cap_usd: Decimal
    api_key: SecretStr = field(repr=False)


@dataclass(frozen=True)
class KbJob:
    action: Action
    business_id: BusinessId
    environment: Environment
    choice: EmbeddingChoice
    documents: tuple[tuple[CorpusSource, bytes], ...] = field(default=(), repr=False)
    paid: PaidCap | None = None


@dataclass(frozen=True)
class KbOutcome:
    documents: int = 0
    created: int = 0
    chunks_written: int = 0
    retired: int = 0
    chunks_reindexed: int = 0
    reserved_usd: Decimal | None = None


class NotRegistered(Exception):
    def __init__(self) -> None:
        super().__init__(
            "the business is not registered on this database: run"
            " `python -m vectapilot_api.owner business register` first (owner)"
        )


class OtherModelStored(Exception):
    def __init__(self) -> None:
        super().__init__(
            "the business holds chunks under another embedding model than the template's: run"
            " `kb reindex` first (search would raise ReindexRequired with both)"
        )


class ReindexRefused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(f"the reindex was refused: {code}; nothing was switched")


class DocumentRefused(Exception):
    """The service refused one document: its source, version and the upload route's code."""

    def __init__(self, source: CorpusSource, code: str) -> None:
        super().__init__(
            f"{source.source_id} version {source.version}: {code}; the documents before it stay"
            " stored, and a re-run skips them"
        )


def build_embedder(job: KbJob, catalog: EmbeddingCatalog) -> Embedder:
    """The fake, or the paid provider wrapped in the cap (`main` refuses a paid choice without
    one, so a missing cap here is a caller bug)."""
    spec = job.choice.spec
    if job.choice.provider == "fake":
        return FakeEmbedder(spec)
    if job.paid is None:
        raise ValueError("a paid embedder needs a cap")
    return CappedEmbedder(
        VoyageEmbedder(
            api_key=job.paid.api_key, spec=spec, timeout_s=_default("embeddings_timeout_seconds")
        ),
        usd_per_million_tokens=catalog.price(spec.model),
        cap_usd=job.paid.cap_usd,
    )


def retry_policy() -> RetryPolicy:
    """`Settings`' own retry defaults (ADR 0006's starting values), as the API's runner uses."""
    return RetryPolicy.model_validate(
        {
            "max_retries": int(_default("llm_max_retries")),
            "base_delay_s": _default("llm_backoff_base_seconds"),
            "max_delay_s": _default("llm_backoff_cap_seconds"),
        }
    )


async def run_job_async(url: str, job: KbJob, catalog: EmbeddingCatalog) -> KbOutcome:
    """`job` on the app role (module docstring): the role check first, then the registry."""
    engine = create_command_engine(url, environment=job.environment)  # transport first
    database = Database(engine)
    try:
        embedder = build_embedder(job, catalog)
    except BaseException:
        await engine.dispose()
        raise
    try:
        if not await database.business_exists(job.business_id):
            raise NotRegistered
        store = PostgresKbStore(database)
        policy = retry_policy()
        timeout = _default("embeddings_timeout_seconds")
        runner = EmbeddingRunner(
            embedder, job.choice.spec, policy, deadline_s=batch_deadline_s(policy, timeout)
        )
        service = KbService(store, runner)
        outcome = (
            await _reindex(service, job)
            if job.action == "reindex"
            else await _ingest(store, service, job)
        )
    finally:
        await embedder.aclose()
        await engine.dispose()
    if isinstance(embedder, CappedEmbedder):
        return replace(outcome, reserved_usd=embedder.reserved_usd)
    return outcome


async def _ingest(store: PostgresKbStore, service: KbService, job: KbJob) -> KbOutcome:
    if await store.stored_models(job.business_id) - {job.choice.spec.model}:
        raise OtherModelStored
    created = chunks = retired = 0
    for source, data in job.documents:
        try:
            result = await service.ingest(
                job.business_id, data, source.format, source.ingest_params()
            )
        except SERVICE_ERRORS as error:
            refused = DocumentRefused(source, as_kb_error(error).code)
        else:
            created += int(result.created)
            chunks += result.chunks_written
            retired += int(result.retired_version is not None)
            continue
        raise refused  # outside the `except`: no document text is chained to it
    return KbOutcome(
        documents=len(job.documents), created=created, chunks_written=chunks, retired=retired
    )


async def _reindex(service: KbService, job: KbJob) -> KbOutcome:
    try:
        result = await service.reindex(job.business_id)
    except SERVICE_ERRORS as error:
        failure = ReindexRefused(as_kb_error(error).code)
    else:
        return KbOutcome(chunks_reindexed=result.chunks_reindexed)
    raise failure


RunJob = Callable[[str, KbJob], KbOutcome]
"""(the app role's URL, the job) -> what it did."""


def run_job(url: str, job: KbJob) -> KbOutcome:
    return asyncio.run(run_job_async(url, job, load_embedding_catalog()))


COMMITTED_ONLY: Final = "a deployed environment ingests only committed corpus files"


def corpus_refusal(
    corpus: Path,
    files: Mapping[Path, bytes],
    *,
    git: Callable[[], GitInfo],
    head_file: Callable[[Path, PurePosixPath], bytes | None],
) -> str | None:
    """Why a deployed environment may not ingest `files` from `corpus` (module docstring), or
    None: the folder lies inside the repository and every file is HEAD's, byte for byte."""
    try:
        root = git().root
    except (GitError, OSError):
        return f"git cannot name a commit here: {COMMITTED_ONLY}"
    if not corpus.resolve().is_relative_to(root.resolve()):
        return f"the corpus folder is outside the repository: {COMMITTED_ONLY}"
    if not dataset_at_commit(root, files, head_file):
        return (
            f"a corpus file differs from HEAD (edited, untracked or uncommitted): {COMMITTED_ONLY};"
            " commit it first"
        )
    return None


def _cap(value: str) -> Decimal:
    """`--max-usd`: plain digits, above 0, at most `MAX_USD_CEILING` (argparse exits 2)."""
    if not value.replace(".", "", 1).isdigit():
        raise argparse.ArgumentTypeError(
            f"--max-usd must be plain digits above 0 and at most {MAX_USD_CEILING}"
        )
    try:
        cap = Decimal(value)
    except InvalidOperation:  # pragma: no cover (plain digits always parse)
        raise argparse.ArgumentTypeError("--max-usd must be plain digits") from None
    if not 0 < cap <= MAX_USD_CEILING:
        raise argparse.ArgumentTypeError(
            f"--max-usd must be above 0 and at most {MAX_USD_CEILING} (the hard ceiling)"
        )
    return cap


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.kb",
        description=(
            "Ingest a business's manifest and reindex its chunks (M10; the app role, under RLS;"
            " the embedder from the environment's committed template)."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="ingest the manifest's documents (idempotent)")
    reindex = commands.add_parser("reindex", help="re-embed chunks under another model")
    for command in (ingest, reindex):
        command.add_argument("--business", required=True, help="the business id")
        command.add_argument(
            "--max-usd",
            type=_cap,
            help=f"a paid embedder's cap in US dollars, 0 < X <= {MAX_USD_CEILING} (human only)",
        )
    ingest.add_argument("--source", help="one source id of the manifest (default: every source)")
    ingest.add_argument("--corpus-dir", type=Path, help="the corpus folder (manifests and files)")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], KbCliSettings] = KbCliSettings,
    run: RunJob = run_job,
    template: Callable[[str], bytes | None] = committed_template,
    catalog: Callable[[], EmbeddingCatalog] = load_embedding_catalog,
    confirm: Callable[[str], bool] | None = None,
    git: Callable[[], GitInfo] = read_git,
    head_file: Callable[[Path, PurePosixPath], bytes | None] = read_head_file,
    cwd: Callable[[], Path] = Path.cwd,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)
    action: Action = arguments.command

    def refuse(message: str) -> int:
        print(f"kb {action} refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError as error:
        if any(e["loc"][:1] == ("environment",) for e in error.errors()):
            return refuse(ENVIRONMENT_REFUSED)
        return refuse(
            "VECTAPILOT_DATABASE_URL, VECTAPILOT_VOYAGE_API_KEY or VECTAPILOT_CORPUS_DIR is not"
            " valid"
        )
    environment = cli_settings.environment
    if environment not in OWNER_COMMAND_ENVIRONMENTS:  # pragma: no cover (Environment's values)
        return refuse(ENVIRONMENT_REFUSED)
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    loaded = catalog()
    try:
        choice, origin = _embedder(environment, template, loaded)
    except TemplateError as error:
        return refuse(str(error))
    cap: Decimal | None = arguments.max_usd
    paid: PaidCap | None = None
    if choice.provider == "fake":
        if cap is not None:
            return refuse(f"--max-usd is for a paid embedder, and {origin} names the fake")
    else:
        if cap is None:
            return refuse(
                f"{origin} names a paid embedder: it needs --max-usd (human only, D11 (a))"
            )
        key = cli_settings.voyage_api_key
        if key is None or not key.get_secret_value().strip():
            return refuse("a paid run needs VECTAPILOT_VOYAGE_API_KEY (shesha's own key, D4)")
        if found := variables_set(os.environ, TLS_ENV_VARS):
            return refuse(f"unset {', '.join(found)}: they replace the trust store of the client")
        paid = PaidCap(cap, key)
    if cli_settings.database_url is None:
        return refuse("set VECTAPILOT_DATABASE_URL (the app role, vectapilot_app)")
    documents: tuple[tuple[CorpusSource, bytes], ...] = ()
    if action == "ingest":
        corpus = arguments.corpus_dir or cli_settings.corpus_dir or find_corpus_dir(cwd())
        if corpus is None:
            return refuse("no --corpus-dir, no VECTAPILOT_CORPUS_DIR and no data/sample found")
        try:
            documents, files = _documents(corpus, business_id, arguments.source)
        except CorpusError as error:
            return refuse(str(error))
        if environment not in LOCAL_ENVIRONMENTS and (
            problem := corpus_refusal(corpus, files, git=git, head_file=head_file)
        ):
            return refuse(problem)
    if paid is not None:  # last (zara's PR 8 review, N7): nothing is asked of a refused run
        ask = confirm or (
            lambda text: confirmed(sys.stdin, text, stdout_is_terminal=sys.stdout.isatty())
        )
        if not ask(str(paid.cap_usd)):
            return refuse("the cap was not confirmed at a terminal; nothing was sent")
    job = KbJob(action, business_id, environment, choice, documents, paid)
    url = cli_settings.database_url.get_secret_value()
    try:
        outcome = run(str(url), job)
    except DeploymentMismatch as mismatch:
        return refuse(str(mismatch))
    except UnsafeDatabaseRole as unsafe:
        if str(unsafe) == DEFAULT_BUSINESS_REFUSED:  # its own cause (zara's PR 8 review, N9)
            return refuse(DEFAULT_BUSINESS_REFUSED)
        return refuse(
            "the database role can skip row-level security: connect as vectapilot_app"
            " (VECTAPILOT_DATABASE_URL), never the owner"
        )
    except (
        NotRegistered,
        OtherModelStored,
        DocumentRefused,
        ReindexRefused,
        SpendCapReached,
    ) as refusal:
        return refuse(str(refusal))
    except (SQLAlchemyError, OSError, GatewayError) as error:
        print(f"kb {action} failed: {error_name(error)}", file=stderr)
        return 1
    _report(action, business_id, choice, origin, outcome, cap, stdout)
    return 0


def _embedder(
    environment: Environment,
    template: Callable[[str], bytes | None],
    catalog: EmbeddingCatalog,
) -> tuple[EmbeddingChoice, str]:
    """What this environment embeds with, and where that came from (module docstring)."""
    if environment in LOCAL_ENVIRONMENTS:
        spec = catalog.resolve("fake", None, int(_default("embeddings_dimension")))
        return EmbeddingChoice("fake", spec), LOCAL_EMBEDDER
    where = str(template_path(environment))
    data = template(environment)
    if data is None:
        raise TemplateError(
            f"no committed {where} at HEAD: a deployed environment's embedder comes from its"
            " template (production's is PR 14's)"
        )
    choice = embedding_choice(parse_template(data, environment=environment), catalog)
    if environment in ZERO_COST_ENVIRONMENTS and choice.provider != "fake":
        raise TemplateError(f"{where} must name the fake embedder (D3: staging is $0)")
    if environment in PAID_PROVIDER_ENVIRONMENTS and choice.provider == "fake":
        raise TemplateError(f"{where} must not name the fake embedder on this environment")
    return choice, where


def _documents(
    corpus: Path, business_id: str, source_id: str | None
) -> tuple[tuple[tuple[CorpusSource, bytes], ...], dict[Path, bytes]]:
    """The manifest's sources (or the one named) with their bytes, and every file read (the
    manifest included) with the bytes read, for the committed-corpus check. `CorpusError` names
    the file or source and the rule."""
    manifest, manifest_bytes = read_manifest_bytes(corpus, business_id)
    files = {manifest_path(corpus, business_id): manifest_bytes}
    sources = [s for s in manifest.sources if source_id is None or s.source_id == source_id]
    if not sources:
        raise CorpusError(f"{business_id}: --source names no source of the manifest")
    documents: list[tuple[CorpusSource, bytes]] = []
    for source in sources:
        path = corpus / business_id / source.file
        try:
            data = path.read_bytes()
        except OSError:
            raise CorpusError(f"{business_id}/{source.file} cannot be read") from None
        documents.append((source, data))
        files[path] = data
    return tuple(documents), files


def _report(
    action: Action,
    business_id: str,
    choice: EmbeddingChoice,
    origin: str,
    outcome: KbOutcome,
    cap: Decimal | None,
    stdout: TextIO,
) -> None:
    embedder = f"embedder {choice.spec.model} ({choice.provider}, from {origin})"
    if action == "ingest":
        print(
            f"kb ingest: {business_id}: {outcome.documents} document(s) from the manifest,"
            f" {outcome.created} stored now ({outcome.chunks_written} chunk(s)),"
            f" {outcome.documents - outcome.created} already stored; {outcome.retired} earlier"
            f" approved version(s) retired; {embedder}",
            file=stdout,
        )
    else:
        print(
            f"kb reindex: {business_id}: {outcome.chunks_reindexed} chunk(s) re-embedded;"
            f" {embedder}",
            file=stdout,
        )
    if outcome.reserved_usd is not None:
        print(
            f"reserved at most ${outcome.reserved_usd} of --max-usd {cap} (a bound, not the bill)",
            file=stdout,
        )
