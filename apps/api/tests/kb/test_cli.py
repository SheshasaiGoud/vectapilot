"""`python -m vectapilot_api.kb ingest|reindex` without a database or a provider (M10 PR 8;
D11 (a), D4; ananya M3, M4).

The job runner is a recorder, the committed template a fixed answer and the cap's confirmation a
fake: nothing here connects or sends a request. What is checked is what reaches the runner: the
embedder each environment gets (always the fake in local, test and ci; the committed template's on
a deployed one, the fake on staging by rule), the paid gate (`--max-usd`, the key, no TLS
variable, the confirmation), the manifest's documents with their bytes, and the refusals, each
with fixed text. Against Postgres with the fake embedder: `test_cli_db.py`.
"""

import io
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Final

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from tests.tools.helpers import REPO_ROOT
from vectapilot_api.db import (
    DEFAULT_BUSINESS_REFUSED,
    DEPLOYMENT_MISMATCH,
    DeploymentMismatch,
    UnsafeDatabaseRole,
)
from vectapilot_api.deploy.envtemplate import EmbeddingChoice, parse_template
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.fake import FakeEmbedder
from vectapilot_api.evalset.corpus import load_corpus_manifest
from vectapilot_api.kb import cli
from vectapilot_api.kb.cli import (
    DocumentRefused,
    KbCliSettings,
    KbJob,
    KbOutcome,
    NotRegistered,
    OtherModelStored,
    PaidCap,
    ReindexRefused,
    build_embedder,
    main,
)
from vectapilot_api.kb.spend import CappedEmbedder, SpendCapReached
from vectapilot_api.llm_cli import GitError, GitInfo

APP: Final = "postgresql+asyncpg://vectapilot_app:not-a-real-secret@127.0.0.1:1/db"
CORPUS: Final = REPO_ROOT / "data" / "sample"
BUSINESS: Final = "paws-and-co"
INGEST: Final = ("ingest", "--business", BUSINESS)
REINDEX: Final = ("reindex", "--business", BUSINESS)
STAGING: Final = (REPO_ROOT / "deploy" / "env" / "staging.env").read_bytes()
VOYAGE_PRODUCTION: Final = (
    b"VECTAPILOT_ENVIRONMENT=production\n"
    b"VECTAPILOT_EMBEDDINGS_PROVIDER=voyage\n"
    b"VECTAPILOT_EMBEDDINGS_MODEL=voyage-4\n"
    b"VECTAPILOT_EMBEDDINGS_DIMENSION=1024\n"
)
MARKER: Final = "zqxmarker"
MANIFEST: Final = load_corpus_manifest(
    (CORPUS / BUSINESS / "manifest.json").read_text("utf-8"), where="m"
)


class Recorder:
    def __init__(
        self, outcome: KbOutcome | None = None, error: BaseException | None = None
    ) -> None:
        self.jobs: list[KbJob] = []
        self.urls: list[str] = []
        self.outcome = outcome or KbOutcome()
        self.error = error

    def __call__(self, url: str, job: KbJob) -> KbOutcome:
        self.urls.append(url)
        self.jobs.append(job)
        if self.error is not None:
            raise self.error
        return self.outcome


def templates(**files: bytes) -> Any:
    return lambda environment: files.get(environment)


def working_copy_is_head(root: Path, relative: PurePosixPath) -> bytes | None:
    """`read_head_file`'s stand-in: HEAD holds exactly what the working copy holds."""
    path = root / relative
    return path.read_bytes() if path.is_file() else None


def run(
    *argv: str,
    environment: str | None = "local",
    url: str | None = APP,
    recorder: Recorder | None = None,
    template: Any = None,
    confirm: Any = None,
    git: Any = None,
    head_file: Any = None,
    cwd: Path = REPO_ROOT,
    **fields: Any,
) -> tuple[int, str, str, Recorder]:
    recording = recorder or Recorder()
    values: dict[str, Any] = {"database_url": url, **fields}
    if environment is not None:
        values["environment"] = environment
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: KbCliSettings.model_validate(values),
        run=recording,
        template=template or templates(staging=STAGING),
        confirm=confirm or (lambda cap: pytest.fail("asked to confirm a cap")),
        git=git or (lambda: GitInfo(root=REPO_ROOT, commit="0" * 40, uncommitted_changes=False)),
        head_file=head_file or working_copy_is_head,
        cwd=lambda: cwd,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recording


def paid(*argv: str, confirm: Any = None, **options: Any) -> tuple[int, str, str, Recorder]:
    """A production run against a template naming Voyage: never sent anywhere (a recorder)."""
    values: dict[str, Any] = {"voyage_api_key": "not-a-real-key", **options}
    return run(
        *argv,
        environment="production",
        template=templates(production=VOYAGE_PRODUCTION),
        confirm=confirm or (lambda cap: True),
        **values,
    )


# ── The embedder per environment ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_environments_always_embed_with_the_fake(environment: str) -> None:
    code, out, err, recorder = run(
        *INGEST, environment=environment, template=lambda env: pytest.fail("read a template")
    )

    assert (code, err) == (0, "")
    [job] = recorder.jobs
    assert (job.choice.provider, job.choice.spec.model, job.paid) == (
        "fake",
        "fake-embedding-1024",
        None,
    )
    assert "from the fake embedder (local, test and ci: nothing is deployed)" in out


def test_staging_embeds_with_its_committed_template_the_fake() -> None:
    code, out, err, recorder = run(*INGEST, environment="staging")

    assert (code, err) == (0, "")
    assert recorder.jobs[0].choice.provider == "fake"
    assert recorder.jobs[0].environment == "staging"
    assert recorder.urls == [APP]  # the app role's URL, never the owner's
    assert "from deploy/env/staging.env" in out


def test_the_committed_staging_template_is_valid_and_names_the_fake() -> None:
    template = parse_template(STAGING, environment="staging")
    assert template.values["VECTAPILOT_EMBEDDINGS_PROVIDER"] == "fake"


def test_staging_refuses_a_template_naming_a_paid_provider() -> None:
    voyage = VOYAGE_PRODUCTION.replace(b"=production", b"=staging")
    code, out, err, recorder = run(
        *INGEST, environment="staging", template=templates(staging=voyage)
    )

    assert (code, out, recorder.jobs) == (1, "", [])
    assert err == (
        "kb ingest refused: deploy/env/staging.env must name the fake embedder"
        " (D3: staging is $0)\n"
    )


def test_production_refuses_a_template_naming_the_fake() -> None:
    fake = STAGING.replace(b"=staging", b"=production")
    code, _, err, recorder = run(
        *INGEST, environment="production", template=templates(production=fake)
    )

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: deploy/env/production.env must not name the fake embedder on this"
        " environment\n"
    )


def test_a_deployed_environment_without_a_committed_template_is_refused() -> None:
    code, _, err, recorder = run(*INGEST, environment="production")

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: no committed deploy/env/production.env at HEAD: a deployed"
        " environment's embedder comes from its template (production's is PR 14's)\n"
    )


def test_an_invalid_template_is_refused_by_line_and_rule() -> None:
    broken = STAGING + b"VECTAPILOT_DATABASE_URL=postgresql://x\n"
    code, _, err, recorder = run(*INGEST, environment="staging", template=templates(staging=broken))

    assert (code, recorder.jobs) == (1, [])
    assert "looks like a secret" in err and "postgresql" not in err


# ── The paid gate (fakes only: nothing is ever sent) ─────────────────────────────────────────


def test_a_paid_template_needs_max_usd() -> None:
    code, _, err, recorder = paid(*INGEST)

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: deploy/env/production.env names a paid embedder: it needs --max-usd"
        " (human only, D11 (a))\n"
    )


def test_a_paid_run_with_cap_key_and_confirmation_reaches_the_runner_capped() -> None:
    asked: list[str] = []

    def confirm(cap: str) -> bool:
        asked.append(cap)
        return True

    outcome = KbOutcome(documents=1, created=1, chunks_written=2, reserved_usd=Decimal("0.0004"))
    code, out, err, _ = paid(
        *INGEST, "--max-usd", "0.25", confirm=confirm, recorder=(recorder := Recorder(outcome))
    )

    assert (code, err, asked) == (0, "", ["0.25"])
    [job] = recorder.jobs
    assert job.choice.provider == "voyage" and job.paid is not None
    assert job.paid.cap_usd == Decimal("0.25")
    assert "not-a-real-key" not in repr(job)  # the key is never in a repr
    assert out.endswith("reserved at most $0.0004 of --max-usd 0.25 (a bound, not the bill)\n")


def test_a_paid_run_without_a_key_is_refused() -> None:
    code, _, err, recorder = paid(*INGEST, "--max-usd", "0.25", voyage_api_key=" ")

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: a paid run needs VECTAPILOT_VOYAGE_API_KEY (shesha's own key, D4)\n"
    )


def test_a_paid_run_with_a_tls_variable_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", "not-a-bundle.pem")
    code, _, err, recorder = paid(*INGEST, "--max-usd", "0.25")

    assert (code, recorder.jobs) == (1, [])
    assert err.startswith("kb ingest refused: unset SSL_CERT_FILE")


def test_an_unconfirmed_cap_sends_nothing() -> None:
    code, _, err, recorder = paid(*REINDEX, "--max-usd", "0.25", confirm=lambda cap: False)

    assert (code, recorder.jobs) == (1, [])
    assert err == "kb reindex refused: the cap was not confirmed at a terminal; nothing was sent\n"


def test_max_usd_with_the_fake_is_refused() -> None:
    code, _, err, recorder = run(*INGEST, "--max-usd", "0.25")

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: --max-usd is for a paid embedder, and the fake embedder (local, test"
        " and ci: nothing is deployed) names the fake\n"
    )


@pytest.mark.parametrize("value", ["0", "1.01", "-1", "1e-3", "abc", "0.5.0", "NaN"])
def test_a_cap_outside_the_ceiling_is_an_argument_error(value: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(*INGEST, "--max-usd", value)

    assert stopped.value.code == 2


# ── Committed corpus only on a deployed environment (zara's PR 8 review, S5) ─────────────────


def test_a_deployed_ingest_refuses_a_corpus_file_that_differs_from_head() -> None:
    edited = CORPUS / BUSINESS / "faq.md"

    def head(root: Path, relative: PurePosixPath) -> bytes | None:
        found = working_copy_is_head(root, relative)
        return b"the committed text" if root / relative == edited and found else found

    code, out, err, recorder = run(*INGEST, environment="staging", head_file=head)

    assert (code, out, recorder.jobs) == (1, "", [])
    assert err == (
        "kb ingest refused: a corpus file differs from HEAD (edited, untracked or uncommitted):"
        " a deployed environment ingests only committed corpus files; commit it first\n"
    )


def test_a_deployed_ingest_refuses_an_untracked_manifest() -> None:
    def head(root: Path, relative: PurePosixPath) -> bytes | None:
        return None if relative.name == "manifest.json" else working_copy_is_head(root, relative)

    code, _, err, recorder = run(*INGEST, environment="staging", head_file=head)

    assert (code, recorder.jobs) == (1, [])
    assert "a corpus file differs from HEAD" in err


def test_a_deployed_ingest_refuses_a_corpus_folder_outside_the_repository(tmp_path: Path) -> None:
    (tmp_path / BUSINESS).mkdir()
    for name in ("manifest.json", *(s.file for s in MANIFEST.sources)):
        (tmp_path / BUSINESS / name).write_bytes((CORPUS / BUSINESS / name).read_bytes())

    code, _, err, recorder = run(
        *INGEST, "--corpus-dir", str(tmp_path), environment="staging", head_file=lambda r, p: None
    )

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: the corpus folder is outside the repository: a deployed environment"
        " ingests only committed corpus files\n"
    )


def test_a_deployed_ingest_without_git_is_refused() -> None:
    def no_git() -> GitInfo:
        raise GitError("no repository")

    code, _, err, recorder = run(*INGEST, environment="staging", git=no_git)

    assert (code, recorder.jobs) == (1, [])
    assert err == (
        "kb ingest refused: git cannot name a commit here: a deployed environment ingests only"
        " committed corpus files\n"
    )


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_ingest_reads_the_working_copy_without_git(environment: str) -> None:
    code, _, err, _ = run(
        *INGEST,
        environment=environment,
        git=lambda: pytest.fail("asked git"),
        head_file=lambda root, relative: pytest.fail("read HEAD"),
    )

    assert (code, err) == (0, "")


def test_a_deployed_reindex_reads_no_corpus() -> None:
    code, _, err, _ = run(*REINDEX, environment="staging", git=lambda: pytest.fail("asked git"))

    assert (code, err) == (0, "")


# ── The cap is asked for last (N7) ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("argv", "options", "message"),
    [
        (INGEST, {"url": None}, "set VECTAPILOT_DATABASE_URL"),
        ((*INGEST, "--source", "nope"), {}, "--source names no source"),
        (INGEST, {"head_file": lambda root, relative: None}, "a corpus file differs from HEAD"),
    ],
    ids=["no database url", "unknown source", "corpus not committed"],
)
def test_a_paid_run_refused_later_never_asks_for_the_cap(
    argv: tuple[str, ...], options: dict[str, Any], message: str
) -> None:
    code, _, err, recorder = paid(
        *argv, "--max-usd", "0.25", confirm=lambda cap: pytest.fail("asked for the cap"), **options
    )

    assert (code, recorder.jobs) == (1, [])
    assert message in err


# ── The documents and the refusals ───────────────────────────────────────────────────────────


def test_ingest_sends_every_manifest_source_with_its_bytes() -> None:
    code, out, _, recorder = run(
        *INGEST, recorder=Recorder(KbOutcome(documents=3, created=1, chunks_written=4, retired=1))
    )

    manifest = load_corpus_manifest(
        (CORPUS / BUSINESS / "manifest.json").read_text("utf-8"), where="m"
    )
    [job] = recorder.jobs
    assert [s.source_id for s, _ in job.documents] == [s.source_id for s in manifest.sources]
    for source, data in job.documents:
        assert data == (CORPUS / BUSINESS / source.file).read_bytes()
    assert code == 0
    assert out.startswith(
        f"kb ingest: {BUSINESS}: 3 document(s) from the manifest, 1 stored now (4 chunk(s)),"
        " 2 already stored; 1 earlier approved version(s) retired; embedder fake-embedding-1024"
    )


def test_one_source_can_be_named() -> None:
    code, _, _, recorder = run(*INGEST, "--source", "faq")

    assert code == 0
    assert [s.source_id for s, _ in recorder.jobs[0].documents] == ["faq"]


def test_an_unknown_source_is_refused() -> None:
    code, _, err, recorder = run(*INGEST, "--source", "nope")

    assert (code, recorder.jobs) == (1, [])
    assert err == f"kb ingest refused: {BUSINESS}: --source names no source of the manifest\n"


def test_a_missing_listed_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / BUSINESS).mkdir()
    (tmp_path / BUSINESS / "manifest.json").write_bytes(
        (CORPUS / BUSINESS / "manifest.json").read_bytes()
    )
    code, _, err, recorder = run(*INGEST, "--corpus-dir", str(tmp_path))

    assert (code, recorder.jobs) == (1, [])
    assert err.startswith(f"kb ingest refused: {BUSINESS}/") and "cannot be read" in err


def test_an_unconfigured_business_is_refused_before_any_connection() -> None:
    code, _, err, recorder = run("ingest", "--business", "paws-and-cp")

    assert (code, recorder.jobs) == (1, [])
    assert "only a configured business" in err


def test_without_a_corpus_folder_ingest_is_refused_but_reindex_needs_none(tmp_path: Path) -> None:
    assert run(*INGEST, cwd=tmp_path)[2] == (
        "kb ingest refused: no --corpus-dir, no VECTAPILOT_CORPUS_DIR and no data/sample found\n"
    )
    code, out, _, recorder = run(
        *REINDEX, cwd=tmp_path, recorder=Recorder(KbOutcome(chunks_reindexed=7))
    )
    assert (code, recorder.jobs[0].documents) == (0, ())
    assert out.startswith(f"kb reindex: {BUSINESS}: 7 chunk(s) re-embedded; embedder")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"environment": None}, cli.ENVIRONMENT_REFUSED),
        ({"environment": "demo"}, cli.ENVIRONMENT_REFUSED),
        (
            {"database_url": f"http://{MARKER}"},
            "VECTAPILOT_DATABASE_URL, VECTAPILOT_VOYAGE_API_KEY or VECTAPILOT_CORPUS_DIR is not"
            " valid",
        ),
        ({"database_url": None}, "set VECTAPILOT_DATABASE_URL (the app role, vectapilot_app)"),
    ],
    ids=["no environment", "unknown environment", "bad url", "no url"],
)
def test_settings_are_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fields: dict[str, Any], message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("VECTAPILOT_DATABASE_URL", raising=False)
    environment = fields.pop("environment", "local")
    url = fields.pop("database_url", APP)
    code, out, err, recorder = run(*INGEST, environment=environment, url=url)

    assert (code, out, recorder.jobs) == (1, "", [])
    assert err == f"kb ingest refused: {message}\n"
    assert MARKER not in err


def test_an_invalid_business_id_is_refused() -> None:
    code, _, err, _ = run("reindex", "--business", "Not Valid")
    assert (code, err) == (1, "kb reindex refused: --business is not a valid business id\n")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DeploymentMismatch(DEPLOYMENT_MISMATCH), f"refused: {DEPLOYMENT_MISMATCH}"),
        (
            UnsafeDatabaseRole("x"),
            "refused: the database role can skip row-level security: connect as vectapilot_app"
            " (VECTAPILOT_DATABASE_URL), never the owner",
        ),
        (UnsafeDatabaseRole(DEFAULT_BUSINESS_REFUSED), f"refused: {DEFAULT_BUSINESS_REFUSED}"),
        (NotRegistered(), f"refused: {NotRegistered()}"),
        (OtherModelStored(), f"refused: {OtherModelStored()}"),
        (ReindexRefused("reindex_failed"), f"refused: {ReindexRefused('reindex_failed')}"),
        (SpendCapReached(Decimal("0.25")), f"refused: {SpendCapReached(Decimal('0.25'))}"),
        (OperationalError("SELECT", {}, OSError(MARKER)), "failed: OperationalError"),
        (OSError(MARKER), "failed: OSError"),
    ],
    ids=[
        "mismatch",
        "role",
        "default business",
        "unregistered",
        "other model",
        "reindex",
        "cap",
        "db",
        "os",
    ],
)
def test_runner_errors_print_fixed_text_and_types_only(error: BaseException, expected: str) -> None:
    code, out, err, _ = run(*INGEST, recorder=Recorder(error=error))

    assert (code, out) == (1, "")
    assert err == f"kb ingest {expected}\n"
    assert MARKER not in err


def test_a_refused_document_names_its_source_version_and_code() -> None:
    manifest = load_corpus_manifest(
        (CORPUS / BUSINESS / "manifest.json").read_text("utf-8"), where="m"
    )
    source = manifest.sources[0]
    code, _, err, _ = run(*INGEST, recorder=Recorder(error=DocumentRefused(source, "empty_text")))

    assert code == 1
    assert err == (
        f"kb ingest refused: {source.source_id} version {source.version}: empty_text; the"
        " documents before it stay stored, and a re-run skips them\n"
    )


# ── build_embedder ───────────────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_build_embedder_gives_the_fake_or_the_paid_one_capped() -> None:
    catalog = load_embedding_catalog()
    fake = catalog.resolve("fake", None, 1024)
    voyage = catalog.resolve("voyage", "voyage-4", 1024)
    job = KbJob("reindex", BUSINESS, "staging", EmbeddingChoice("fake", fake))
    assert isinstance(build_embedder(job, catalog), FakeEmbedder)

    unpaid = KbJob("reindex", BUSINESS, "production", EmbeddingChoice("voyage", voyage))
    with pytest.raises(ValueError, match="a paid embedder needs a cap"):
        build_embedder(unpaid, catalog)

    capped = build_embedder(
        KbJob(
            "reindex",
            BUSINESS,
            "production",
            EmbeddingChoice("voyage", voyage),
            paid=PaidCap(Decimal("0.10"), SecretStr("not-a-real-key")),
        ),
        catalog,
    )
    try:
        assert isinstance(capped, CappedEmbedder)
        assert (capped.model, capped.dimension) == ("voyage-4", 1024)
        assert capped.reserved_usd == Decimal(0)
    finally:
        await capped.aclose()  # constructed only: no request was ever made


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
