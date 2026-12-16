"""`python -m vectapilot_api.owner business register` without a database (M10 PR 8; D11 (a)).

The owner's transaction is replaced by a recorder; `test_business_db.py` runs the real one. The
command runs on every environment (`OWNER_COMMAND_ENVIRONMENTS`), needs an actor on a deployed
one, and registers only a configured, synthetic business (its manifest in the corpus folder).
"""

import io
import json
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy.exc import OperationalError

from tests.tools.helpers import REPO_ROOT
from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch
from vectapilot_api.owner.audit import AuditUnwritten
from vectapilot_api.owner.business import RegisterRefused
from vectapilot_api.owner.cli import OwnerCliSettings, main
from vectapilot_api.owner.corpus import find_corpus_dir

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
CORPUS: Final = REPO_ROOT / "data" / "sample"
BUSINESS: Final = "paws-and-co"
REGISTER: Final = ("business", "register", "--business", BUSINESS)
MARKER: Final = "zqxmarker"


class Recorder:
    def __init__(self, registered: bool = True, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, str, str]] = []
        self.registered = registered
        self.error = error

    def __call__(self, url: str, business: str, environment: str, actor: str) -> bool:
        self.calls.append((url, business, environment, actor))
        if self.error is not None:
            raise self.error
        return self.registered


def run(
    *argv: str,
    environment: str | None = "local",
    url: str | None = OWNER,
    recorder: Recorder | None = None,
    cwd: Path = REPO_ROOT,
    **fields: Any,
) -> tuple[int, str, str, Recorder]:
    recording = recorder or Recorder()
    values: dict[str, Any] = dict(fields)
    if environment is not None:
        values["environment"] = environment
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: OwnerCliSettings.model_validate(values),
        url=lambda: url,
        register=recording,
        cwd=lambda: cwd,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recording


def manifest(root: Path, business: str, **changes: object) -> Path:
    """A copy of Paws & Co's manifest under `root/<business>/`, with `changes` applied."""
    data = json.loads((CORPUS / BUSINESS / "manifest.json").read_text("utf-8"))
    data.update({"business_id": business, **changes})
    (root / business).mkdir(parents=True, exist_ok=True)
    (root / business / "manifest.json").write_text(json.dumps(data), "utf-8")
    return root


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
def test_a_configured_business_is_registered_on_every_environment(environment: str) -> None:
    code, out, err, recorder = run(*REGISTER, environment=environment, owner_actor="shesha")

    assert (code, err) == (0, "")
    assert recorder.calls == [(OWNER, BUSINESS, environment, "shesha")]
    assert out == f"business register: {BUSINESS}: registered (owner_audit row written)\n"


def test_a_second_run_says_nothing_changed() -> None:
    code, out, _, _ = run(*REGISTER, recorder=Recorder(registered=False))

    assert code == 0
    assert out == (
        f"business register: {BUSINESS}: already registered, nothing changed"
        " (owner_audit row written)\n"
    )


def test_local_runs_are_audited_as_local() -> None:
    assert run(*REGISTER)[3].calls[0][3] == "local"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_requires_the_actor(environment: str) -> None:
    code, out, err, recorder = run(*REGISTER, environment=environment)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err.startswith("business register refused: set VECTAPILOT_OWNER_ACTOR")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"environment": None},
            "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production",
        ),
        (
            {"environment": "demo"},
            "set VECTAPILOT_ENVIRONMENT to local, test, ci, staging or production",
        ),
        (
            {"owner_actor": f"{MARKER}@example.com"},
            "VECTAPILOT_OWNER_ACTOR is 2-40 lowercase letters, digits and single hyphens"
            " (never an e-mail)",
        ),
        ({"corpus_dir": 5}, "VECTAPILOT_CORPUS_DIR is not valid"),
    ],
    ids=["no environment", "unknown environment", "an e-mail as actor", "bad corpus dir"],
)
def test_invalid_settings_are_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fields: dict[str, Any], message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    environment = fields.pop("environment", "local")
    code, out, err, recorder = run(*REGISTER, environment=environment, **fields)

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"business register refused: {message}\n"
    assert MARKER not in err


def test_an_invalid_business_id_is_refused() -> None:
    code, _, err, recorder = run("business", "register", "--business", "Not A Business")

    assert (code, recorder.calls) == (1, [])
    assert err == "business register refused: --business is not a valid business id\n"


def test_an_unconfigured_business_is_refused_before_any_connection() -> None:
    # Rule 9: a configured business only; a typo never reaches the registry.
    code, _, err, recorder = run("business", "register", "--business", "paws-and-cp")

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "business register refused: paws-and-cp/manifest.json is missing in the corpus folder:"
        " only a configured business\n"
    )


def test_a_business_that_is_not_synthetic_is_refused(tmp_path: Path) -> None:
    corpus = manifest(tmp_path, "real-clinic", synthetic=False)
    code, _, err, recorder = run(
        "business", "register", "--business", "real-clinic", "--corpus-dir", str(corpus)
    )

    assert (code, recorder.calls) == (1, [])
    assert err.startswith("business register refused: real-clinic/manifest.json")


def test_a_manifest_naming_another_business_is_refused(tmp_path: Path) -> None:
    corpus = manifest(tmp_path, "other-clinic")
    (corpus / "other-clinic" / "manifest.json").rename(corpus / "manifest.json")
    (corpus / "third-clinic").mkdir()
    (corpus / "manifest.json").rename(corpus / "third-clinic" / "manifest.json")
    code, _, err, recorder = run(
        "business", "register", "--business", "third-clinic", "--corpus-dir", str(corpus)
    )

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "business register refused: third-clinic/manifest.json names another business than its"
        " folder\n"
    )


@pytest.mark.parametrize("content", [b"\xff\xfe not utf-8", b"x" * 2_000_000])
def test_an_unreadable_or_oversized_manifest_is_refused(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "big-clinic").mkdir()
    (tmp_path / "big-clinic" / "manifest.json").write_bytes(content)
    code, _, err, recorder = run(
        "business", "register", "--business", "big-clinic", "--corpus-dir", str(tmp_path)
    )

    assert (code, recorder.calls) == (1, [])
    assert err.startswith("business register refused: big-clinic/manifest.json ")


def test_the_corpus_folder_setting_is_read(tmp_path: Path) -> None:
    corpus = manifest(tmp_path, "set-clinic")
    code, _, err, recorder = run(
        "business", "register", "--business", "set-clinic", corpus_dir=corpus
    )

    assert (code, err) == (0, "")
    assert recorder.calls[0][1] == "set-clinic"


def test_without_any_corpus_folder_the_command_is_refused(tmp_path: Path) -> None:
    code, _, err, recorder = run(*REGISTER, cwd=tmp_path)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "business register refused: no --corpus-dir, no VECTAPILOT_CORPUS_DIR and no data/sample"
        " found\n"
    )


def test_the_nearest_data_sample_is_found_from_below() -> None:
    assert find_corpus_dir(REPO_ROOT / "apps" / "api" / "src") == CORPUS.resolve()


def test_without_an_owner_url_the_command_is_refused() -> None:
    code, _, err, recorder = run(*REGISTER, url=None)

    assert (code, recorder.calls) == (1, [])
    assert err == (
        "business register refused: VECTAPILOT_MIGRATION_DATABASE_URL (the owner's URL) is not"
        " set\n"
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            DeploymentMismatch(DEPLOYMENT_MISMATCH),
            f"business register refused: {DEPLOYMENT_MISMATCH}",
        ),
        (
            RegisterRefused("the registration runs inside its own business's transaction"),
            "business register refused: the registration runs inside its own business's"
            " transaction",
        ),
        (
            AuditUnwritten("OSError, and the failed row could not be written to owner_audit"),
            "business register failed, nothing changed: OSError, and the failed row could not be"
            " written to owner_audit",
        ),
        (
            OperationalError("INSERT", {}, OSError(MARKER)),
            "business register failed, nothing changed: OperationalError",
        ),
        (OSError(MARKER), "business register failed, nothing changed: OSError"),
    ],
    ids=["mismatch", "refused", "audit unwritten", "database error", "os error"],
)
def test_failures_print_fixed_text_and_types_only(error: BaseException, expected: str) -> None:
    code, out, err, _ = run(*REGISTER, recorder=Recorder(error=error))

    assert (code, out) == (1, "")
    assert err == f"{expected}\n"
    assert MARKER not in err
