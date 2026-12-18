"""Per-business retention from configuration (M10 PR 11; rule 9, M9 D4 (a), M9 close-out item 4).
Unit, no database: the committed folder, every refusal (naming the file, never a value), the one
`RetentionFor` on `app.state` that the trace writer and the metrics route both hold, and the
deployed rules."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings
from tests.retention.helpers import (
    RETENTION_DIR,
    SAMPLE_BUSINESSES,
    corpus_copy,
    retention_copy,
    retention_file,
)
from tests.tools.helpers import CORPUS_DIR
from vectapilot_api import config
from vectapilot_api.main import create_app
from vectapilot_api.retention.config import (
    HELD,
    INCOMPLETE,
    PURGE_NEEDS_CORPUS,
    RetentionConfigError,
    RetentionFile,
    checked_files,
    hold_refusal,
    load_retention,
    read_retention_dir,
    retention_for,
)
from vectapilot_api.staff.metrics import get_retention
from vectapilot_api.trace.rows import (
    DEFAULT_RETENTION,
    RETENTION_DAYS,
    Retention,
    default_retention,
)
from vectapilot_api.trace.writer import TraceWriter

CANARY: Final = "zqxcanary"
"""A value no refusal may echo."""


def write(folder: Path, name: str, content: object) -> Path:
    path = folder / "businesses" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), "utf-8")
    return folder


# ── The committed folder ─────────────────────────────────────────────────────────────────────


def test_the_committed_folder_states_d4s_placeholders_for_every_sample_business() -> None:
    files = read_retention_dir(RETENTION_DIR)

    assert sorted(files) == sorted(SAMPLE_BUSINESSES)
    for business_id, file in files.items():
        assert file == RetentionFile(
            business_id=business_id,
            span_retention_days=14,
            call_retention_days=90,
            m11_window_open=False,
        )
        assert file.retention() == DEFAULT_RETENTION


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
def test_the_committed_folder_is_complete_for_the_committed_corpus(environment: str) -> None:
    files = checked_files(RETENTION_DIR, CORPUS_DIR, environment)

    assert sorted(files) == sorted(SAMPLE_BUSINESSES)


def test_the_days_are_the_trace_rows_bounds() -> None:
    for name in ("span_retention_days", "call_retention_days"):
        bounds = {
            key: getattr(item, key)
            for item in RetentionFile.model_fields[name].metadata
            for key in ("ge", "le")
            if hasattr(item, key)
        }
        assert (bounds["ge"], bounds["le"]) == RETENTION_DAYS


# ── Refusals: the file and the rule, never a value ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("content", "where"),
    [
        (retention_file("paws-and-co", span_retention_days=0), "span_retention_days"),
        (retention_file("paws-and-co", span_retention_days=91), "span_retention_days"),
        (retention_file("paws-and-co", call_retention_days=14.0), "call_retention_days"),
        (retention_file("paws-and-co", call_retention_days="14"), "call_retention_days"),
        (retention_file("paws-and-co", span_retention_days=True), "span_retention_days"),
        (retention_file("paws-and-co", m11_window_open="false"), "m11_window_open"),
        (retention_file("paws-and-co", m11_window_open=0), "m11_window_open"),
        ({k: v for k, v in retention_file("paws-and-co").items() if k != "m11_window_open"}, "m11"),
        (retention_file("paws-and-co", zqxcanary=1), "(unknown key)"),
    ],
    ids=[
        "zero-days",
        "91-days",
        "float-days",
        "string-days",
        "bool-days",
        "string-flag",
        "number-flag",
        "missing-flag",
        "unknown-key",
    ],
)
def test_a_bad_file_is_refused_by_location(
    tmp_path: Path, content: dict[str, Any], where: str
) -> None:
    folder = write(tmp_path, "paws-and-co.json", content)

    with pytest.raises(RetentionConfigError) as refused:
        read_retention_dir(folder)

    message = str(refused.value)
    assert message.startswith("businesses/paws-and-co.json is not a valid retention file: ")
    assert where in message
    assert CANARY not in message


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (
            lambda d: write(d, "Paws.json", retention_file("paws-and-co")),
            "businesses/Paws.json: the file is not named after a business id",
        ),
        (
            lambda d: write(d, "paws-and-co.json", retention_file("sunrise-clinic")),
            "businesses/paws-and-co.json names a different business_id",
        ),
        (
            lambda d: write(d, "paws-and-co.txt", "{}"),
            "unexpected entry 'paws-and-co.txt' in businesses/",
        ),
        (
            lambda d: write(d, "paws-and-co.json", "{" + " " * 5000 + "}"),
            "businesses/paws-and-co.json is larger than 4096 bytes",
        ),
    ],
    ids=["name", "other-business", "suffix", "size"],
)
def test_a_bad_entry_is_refused(tmp_path: Path, build: Any, expected: str) -> None:
    folder = build(tmp_path)

    with pytest.raises(RetentionConfigError) as refused:
        read_retention_dir(folder)

    assert str(refused.value) == expected


def test_the_folder_holds_businesses_and_a_readme_only(tmp_path: Path) -> None:
    retention_copy(tmp_path / "ok", {"paws-and-co": retention_file("paws-and-co")})
    (tmp_path / "ok" / "README.md").write_text("notes", "utf-8")
    (tmp_path / "ok" / ".hidden").write_text("", "utf-8")
    assert sorted(read_retention_dir(tmp_path / "ok")) == ["paws-and-co"]  # positive control

    (tmp_path / "ok" / "extra.json").write_text("{}", "utf-8")
    with pytest.raises(RetentionConfigError, match=r"unexpected entry 'extra\.json'"):
        read_retention_dir(tmp_path / "ok")
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "README.md").write_text("notes", "utf-8")
    with pytest.raises(RetentionConfigError, match="has no businesses folder"):
        read_retention_dir(tmp_path / "bare")
    with pytest.raises(RetentionConfigError, match="is missing"):
        read_retention_dir(tmp_path / "absent")


def test_a_file_outside_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "businesses" / "paws-and-co.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"business_id": "\xff"}')

    with pytest.raises(RetentionConfigError, match="is not UTF-8"):
        read_retention_dir(tmp_path)


def test_a_file_must_name_a_business_of_the_corpus(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus", drop="sunrise-clinic")
    folder = retention_copy(tmp_path / "retention")  # both sample businesses

    with pytest.raises(RetentionConfigError) as refused:
        checked_files(folder, corpus, "local")

    assert str(refused.value) == (
        "businesses/sunrise-clinic.json names a business no corpus manifest configures"
    )


def test_an_unreadable_corpus_is_a_retention_error(tmp_path: Path) -> None:
    with pytest.raises(RetentionConfigError, match="the corpus folder cannot be read"):
        checked_files(retention_copy(tmp_path / "r"), tmp_path / "absent", "local")


# ── Where a file is required ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_allow_defaults(tmp_path: Path, environment: str) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(tmp_path / "r", {"paws-and-co": retention_file("paws-and-co")})

    assert sorted(checked_files(folder, corpus, environment)) == ["paws-and-co"]
    assert dict(checked_files(None, None, environment)) == {}


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_environment_needs_the_folder_and_a_file_per_business(
    tmp_path: Path, environment: str
) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(tmp_path / "r", {"paws-and-co": retention_file("paws-and-co")})

    with pytest.raises(RetentionConfigError) as incomplete:
        checked_files(folder, corpus, environment)
    with pytest.raises(RetentionConfigError, match="is required outside local, test and ci"):
        checked_files(None, corpus, environment)
    with pytest.raises(RetentionConfigError, match="corpus_dir"):
        checked_files(folder, None, environment)

    assert str(incomplete.value) == INCOMPLETE.format(count=1)
    assert "sunrise-clinic" not in str(incomplete.value)  # a count, never which (R7)
    assert {"local", "test", "ci"} == config.RETENTION_DEFAULT_ENVIRONMENTS


# ── One function, from the files ─────────────────────────────────────────────────────────────


def test_retention_for_gives_each_business_its_own_days_and_the_defaults_otherwise() -> None:
    files = {"paws-and-co": RetentionFile.model_validate(retention_file("paws-and-co"))}
    files["paws-and-co"] = files["paws-and-co"].model_copy(
        update={"span_retention_days": 3, "call_retention_days": 30}
    )
    retention = retention_for(files)

    assert retention("paws-and-co") == Retention(spans=3, calls=30)
    assert retention("sunrise-clinic") is DEFAULT_RETENTION


def test_without_a_folder_local_runs_on_the_default_function_itself() -> None:
    assert load_retention(make_settings()) is default_retention


def test_with_a_folder_the_function_reads_the_files(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(
        tmp_path / "r",
        {"paws-and-co": retention_file("paws-and-co", span_retention_days=7)},
    )

    retention = load_retention(make_settings(retention_config_dir=folder, corpus_dir=corpus))

    assert retention("paws-and-co") == Retention(spans=7, calls=90)
    assert retention("sunrise-clinic") == DEFAULT_RETENTION


def as_request(app: Any) -> Any:
    return SimpleNamespace(app=app)


def test_the_app_holds_one_function_for_the_writer_and_the_metrics_route(tmp_path: Path) -> None:
    # M9 close-out item 4 (noah's review, diego Q1): the route's retention and the writer's are one
    # object, so they cannot drift; here with a folder that changes the days.
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(
        tmp_path / "r", {"paws-and-co": retention_file("paws-and-co", span_retention_days=5)}
    )
    app = create_app(
        make_settings(trace_store="on", retention_config_dir=folder, corpus_dir=corpus)
    )
    writer = app.state.trace_writer

    assert isinstance(writer, TraceWriter)
    assert get_retention(as_request(app)) is app.state.retention is writer._retention
    assert app.state.retention("paws-and-co") == Retention(spans=5, calls=90)


def test_a_bad_folder_stops_startup(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = write(tmp_path / "r", "paws-and-co.json", retention_file("paws-and-co", zqx=1))

    with pytest.raises(RetentionConfigError):
        create_app(make_settings(retention_config_dir=folder, corpus_dir=corpus))


# ── Settings ─────────────────────────────────────────────────────────────────────────────────


def test_the_folder_needs_the_corpus(tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(retention_config_dir=tmp_path)

    assert config.RETENTION_NEEDS_CORPUS in str(refused.value)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_api_needs_the_folder(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.deployed import deployed_settings

    settings = deployed_settings(environment, retention_config_dir=None)

    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    assert config.RETENTION_REQUIRED in str(refused.value)


@pytest.mark.parametrize("name", ["VECTAPILOT_PURGE_DATABASE_URL", "vectapilot_purge_database_url"])
def test_a_deployed_api_refuses_the_purge_url_in_its_environment(
    name: str, deployed_process: pytest.MonkeyPatch
) -> None:
    from tests.deployed import deployed_settings

    settings = deployed_settings("staging")
    settings.require_deployed_settings()  # positive control: everything else holds
    deployed_process.setenv(name, "postgresql+asyncpg://vectapilot_purge:x@db/vectapilot")

    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    assert config.PURGE_URL_REFUSED in str(refused.value)
    assert "vectapilot_purge:x" not in str(refused.value)


@pytest.mark.parametrize(
    "name", ["VECTAPILOT_RESTORED_DATABASE_URL", "vectapilot_restored_database_url"]
)
def test_a_deployed_api_refuses_the_restored_owner_url_in_its_environment(
    name: str, deployed_process: pytest.MonkeyPatch
) -> None:
    # Ledger N7, zara S2: the row-count command's second owner URL (after a restore, the live
    # owner URL) is refused as R5 refuses the owner's.
    from tests.deployed import deployed_settings

    settings = deployed_settings("staging")
    settings.require_deployed_settings()  # positive control: everything else holds
    deployed_process.setenv(name, "postgresql+asyncpg://vectapilot:x@db/vectapilot")

    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    assert config.RESTORED_URL_REFUSED in str(refused.value)
    assert "vectapilot:x" not in str(refused.value)


# ── zara N1: no key twice; not JSON ──────────────────────────────────────────────────────────


def test_a_key_twice_is_refused_never_read_as_its_last_value(tmp_path: Path) -> None:
    # `"m11_window_open": true, ..., "m11_window_open": false` would otherwise read as false.
    content = (
        '{"business_id": "paws-and-co", "span_retention_days": 14, "call_retention_days": 90,'
        ' "m11_window_open": true, "m11_window_open": false}'
    )
    folder = write(tmp_path, "paws-and-co.json", content)

    with pytest.raises(RetentionConfigError) as refused:
        read_retention_dir(folder)

    assert str(refused.value) == (
        "businesses/paws-and-co.json is not a valid retention file: a key appears twice"
    )


def test_a_file_that_is_not_json_is_refused_without_quoting_it(tmp_path: Path) -> None:
    folder = write(tmp_path, "paws-and-co.json", '{"business_id": "zqxcanary"')

    with pytest.raises(RetentionConfigError) as refused:
        read_retention_dir(folder)

    assert str(refused.value) == "businesses/paws-and-co.json is not a valid retention file: " + (
        "not valid JSON"
    )
    assert CANARY not in str(refused.value)


# ── zara Q4: the owner's purges read the hold when a folder is set ───────────────────────────


def test_the_hold_refuses_only_a_held_business_and_only_with_a_folder(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(
        tmp_path / "r",
        {
            "paws-and-co": retention_file("paws-and-co", m11_window_open=True),
            "sunrise-clinic": retention_file("sunrise-clinic"),
        },
    )

    assert hold_refusal(folder, corpus, "paws-and-co") == HELD
    assert hold_refusal(folder, corpus, "sunrise-clinic") is None
    assert hold_refusal(folder, corpus, "gone-business") is None  # removed: its rows still expire
    assert hold_refusal(None, None, "paws-and-co") is None  # no folder: as before PR 11


def test_the_hold_fails_closed_on_an_incomplete_folder_or_no_corpus(tmp_path: Path) -> None:
    corpus = corpus_copy(tmp_path / "corpus")
    folder = retention_copy(tmp_path / "r", {"paws-and-co": retention_file("paws-and-co")})

    assert hold_refusal(folder, corpus, "paws-and-co") == INCOMPLETE.format(count=1)
    assert hold_refusal(folder, None, "paws-and-co") == PURGE_NEEDS_CORPUS
