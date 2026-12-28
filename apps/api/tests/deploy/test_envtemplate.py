"""`deploy.envtemplate`: the committed per-environment env template (M10 PR 8; ananya M4).

The minimal format [proposal, PR 8] that the knowledge-base commands read their embedder from:
`NAME=value` lines, non-secret settings only, the file's own environment named in it, and the
three embedding settings required and resolved by the catalog. Errors name the file, the line
and the rule, never a value.
"""

import subprocess
from pathlib import Path
from typing import Final

import pytest

from tests.tools.helpers import REPO_ROOT
from vectapilot_api.deploy.envtemplate import (
    ALLOWED_NAMES,
    MAX_TEMPLATE_BYTES,
    SECRET_SUFFIXES,
    TemplateError,
    committed_template,
    database_ca_pin,
    embedding_choice,
    parse_template,
    template_path,
)
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.llm_cli import GitInfo

MARKER: Final = "zqxmarker"
BASE: Final = (
    "VECTAPILOT_ENVIRONMENT=staging\n"
    "VECTAPILOT_EMBEDDINGS_PROVIDER=fake\n"
    "VECTAPILOT_EMBEDDINGS_MODEL=fake-embedding-1024\n"
    "VECTAPILOT_EMBEDDINGS_DIMENSION=1024\n"
)


def parse(text: str, environment: str = "staging") -> dict[str, str]:
    return dict(parse_template(text.encode(), environment=environment).values)


def test_the_committed_staging_template_parses_and_resolves_the_fake() -> None:
    data = (REPO_ROOT / str(template_path("staging"))).read_bytes()
    choice = embedding_choice(parse_template(data, environment="staging"), load_embedding_catalog())

    assert (choice.provider, choice.spec.model, choice.spec.dimension) == (
        "fake",
        "fake-embedding-1024",
        1024,
    )


CA_PIN_EMPTY: Final = (
    "deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 is empty [to verify on the day;"
    " shesha]: every database connection on this environment is refused until it holds the"
    " provider's CA fingerprint (M10 ledger N11)"
)
CA_PIN_MISSING: Final = (
    "deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 must be present, the provider's CA"
    " fingerprint (M10 ledger N11)"
)
PIN: Final = "0123456789abcdef" * 4


def test_the_committed_staging_template_names_the_pin_and_leaves_it_empty() -> None:
    """Ledger N11: the provider's CA is known only once shesha creates the database, so the value
    is never invented; the file still parses (the embedder and the windows are read from it)."""
    data = (REPO_ROOT / str(template_path("staging"))).read_bytes()
    template = parse_template(data, environment="staging")
    assert template.values["VECTAPILOT_DATABASE_CA_SHA256"] == ""
    assert "[to verify on the day; shesha]" in data.decode()
    with pytest.raises(TemplateError) as refused:
        database_ca_pin(template)
    assert str(refused.value) == CA_PIN_EMPTY


@pytest.mark.parametrize(
    ("line", "result"),
    [
        (f"VECTAPILOT_DATABASE_CA_SHA256={PIN}\n", PIN),
        ("VECTAPILOT_DATABASE_CA_SHA256=\n", CA_PIN_EMPTY),
        ("", CA_PIN_MISSING),
    ],
    ids=["filled", "empty", "missing"],
)
def test_database_ca_pin_returns_a_filled_pin_and_refuses_otherwise(line: str, result: str) -> None:
    template = parse_template(f"{BASE}{line}".encode(), environment="staging")
    if result == PIN:
        assert database_ca_pin(template) == PIN
        return
    with pytest.raises(TemplateError) as refused:
        database_ca_pin(template)
    assert str(refused.value) == result


def test_staging_is_the_only_committed_template_until_pr_14() -> None:
    assert sorted(p.name for p in (REPO_ROOT / "deploy" / "env").iterdir()) == ["staging.env"]


def test_the_allowed_names_are_the_ones_widened_on_purpose_name_by_name() -> None:
    assert {
        "VECTAPILOT_ENVIRONMENT",
        "VECTAPILOT_EMBEDDINGS_PROVIDER",
        "VECTAPILOT_EMBEDDINGS_MODEL",
        "VECTAPILOT_EMBEDDINGS_DIMENSION",
        "VECTAPILOT_STAFF_PUBLIC_ORIGIN",
        # M10 PR 15 (zara S2): the deploy smoke's client window, from the committed template.
        "VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE",
        "VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE",
        # Ledger N11: the database CA's pin (not a secret: a CA certificate is public).
        "VECTAPILOT_DATABASE_CA_SHA256",
        # M10 PR 14b: D18's other limits, D16's sizing and pools, the app role's connection
        # limit, the turn bound and D18's acknowledgement (each routed by appspec.TEMPLATE_ROUTES).
        "VECTAPILOT_GUARD_LIMIT_BUSINESS_PER_MINUTE",
        "VECTAPILOT_GUARD_LIMIT_CUSTOMER_PER_MINUTE",
        "VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY",
        "VECTAPILOT_HANDOFF_POLL_LIMIT_SESSION_PER_MINUTE",
        "VECTAPILOT_HANDOFF_POLL_LIMIT_BUSINESS_PER_MINUTE",
        "VECTAPILOT_STAFF_LOGIN_LIMIT_CLIENT_PER_MINUTE",
        "VECTAPILOT_STAFF_IDLE_TIMEOUT_SECONDS",
        "VECTAPILOT_DB_POOL_SIZE",
        "VECTAPILOT_DB_MAX_OVERFLOW",
        "VECTAPILOT_DB_API_INSTANCES",
        "VECTAPILOT_DB_CONNECTION_BUDGET",
        "VECTAPILOT_APP_CONNECTION_LIMIT",
        "VECTAPILOT_WIDGET_TURN_BOUND_SECONDS",
        "VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED",
    } == ALLOWED_NAMES
    assert not [name for name in ALLOWED_NAMES if name.endswith(SECRET_SUFFIXES)]
    assert parse(f"{BASE}VECTAPILOT_STAFF_PUBLIC_ORIGIN=https://staff.example\n")[
        "VECTAPILOT_STAFF_PUBLIC_ORIGIN"
    ] == ("https://staff.example")


def test_comments_and_blank_lines_are_ignored() -> None:
    assert parse(f"# a comment\n\n{BASE}   \n") == {
        "VECTAPILOT_ENVIRONMENT": "staging",
        "VECTAPILOT_EMBEDDINGS_PROVIDER": "fake",
        "VECTAPILOT_EMBEDDINGS_MODEL": "fake-embedding-1024",
        "VECTAPILOT_EMBEDDINGS_DIMENSION": "1024",
    }


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        (f"VECTAPILOT_DATABASE_URL=postgresql://{MARKER}", "looks like a secret"),
        (f"VECTAPILOT_VOYAGE_API_KEY={MARKER}", "looks like a secret"),
        (f"VECTAPILOT_ADMIN_PASSWORD={MARKER}", "looks like a secret"),
        (f"VECTAPILOT_X_SECRET={MARKER}", "looks like a secret"),
        (f"VECTAPILOT_X_TOKEN={MARKER}", "looks like a secret"),
        (f"export VECTAPILOT_X={MARKER}", "not a NAME=value line"),
        (f"OTHER_X={MARKER}", "not a NAME=value line"),
        (f"VECTAPILOT_X = {MARKER}", "not a NAME=value line"),
        (MARKER, "not a NAME=value line"),
        (f'VECTAPILOT_STAFF_PUBLIC_ORIGIN="{MARKER}"', "value is not plain text"),
        (f"VECTAPILOT_STAFF_PUBLIC_ORIGIN=${MARKER}", "value is not plain text"),
        (f"VECTAPILOT_STAFF_PUBLIC_ORIGIN=a@{MARKER}", "value is not plain text"),
        (f"VECTAPILOT_STAFF_PUBLIC_ORIGIN={MARKER} two", "value is not plain text"),
        ("VECTAPILOT_STAFF_PUBLIC_ORIGIN=" + "a" * 201, "value is not plain text"),
        ("VECTAPILOT_EMBEDDINGS_MODEL=fake-embedding-1024", "is set twice"),
        # zara's PR 8 review, S1: names her probe let past the suffix rule; the list stops them.
        (f"VECTAPILOT_VOYAGE_APIKEY={MARKER}", "is not a name a template may hold yet"),
        (f"VECTAPILOT_VOYAGE_CREDENTIAL={MARKER}", "is not a name a template may hold yet"),
        (f"VECTAPILOT_DATABASE_DSN=postgresql://{MARKER}", "is not a name a template may hold"),
        (f"VECTAPILOT_DATABASE_URLS=postgresql://{MARKER}", "is not a name a template may hold"),
        (
            f"VECTAPILOT_ALERT_HOOK=https://hooks.example/{MARKER}Path",
            "is not a name a template may hold yet",
        ),
        ("VECTAPILOT_LOG_LEVEL=info", "is not a name a template may hold yet (PR 14 widens"),
        # Ledger N11: the pin is 64 lowercase hex digits or empty, nothing else.
        (f"VECTAPILOT_DATABASE_CA_SHA256={MARKER}", "must be 64 lowercase hex digits"),
        ("VECTAPILOT_DATABASE_CA_SHA256=" + "AB" * 32, "must be 64 lowercase hex digits"),
        ("VECTAPILOT_DATABASE_CA_SHA256=" + "a" * 63, "must be 64 lowercase hex digits"),
        ("VECTAPILOT_DATABASE_CA_SHA256=" + "a" * 65, "must be 64 lowercase hex digits"),
        ("VECTAPILOT_DATABASE_CA_SHA256=" + "ab:" * 31 + "ab", "must be 64 lowercase hex"),
        ("VECTAPILOT_DATABASE_CA_SHA256=" + "g" * 64, "must be 64 lowercase hex digits"),
    ],
)
def test_lines_breaking_a_rule_are_refused_by_line_number_without_the_value(
    line: str, rule: str
) -> None:
    with pytest.raises(TemplateError) as refused:
        parse(f"{BASE}{line}\n")

    assert str(refused.value).startswith("deploy/env/staging.env:5: ")
    assert rule in str(refused.value)
    assert MARKER not in str(refused.value)


@pytest.mark.parametrize(
    "text",
    [BASE.replace("=staging", "=production"), BASE.replace("VECTAPILOT_ENVIRONMENT=staging\n", "")],
    ids=["another environment", "none"],
)
def test_the_template_must_name_its_own_environment(text: str) -> None:
    with pytest.raises(TemplateError, match="VECTAPILOT_ENVIRONMENT must name this file's"):
        parse(text)


def test_bytes_that_are_not_utf_8_or_too_many_are_refused() -> None:
    with pytest.raises(TemplateError, match="is not UTF-8"):
        parse_template(b"\xff\xfe", environment="staging")
    with pytest.raises(TemplateError, match=f"larger than {MAX_TEMPLATE_BYTES} bytes"):
        parse_template(b"#" * (MAX_TEMPLATE_BYTES + 1), environment="staging")


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        (("VECTAPILOT_EMBEDDINGS_DIMENSION=1024\n", ""), "must be set (no default is assumed)"),
        (("=fake\n", "=openai\n"), "is not a provider of the catalog"),
        (("=1024\n", "=10x4\n"), "is not a whole number"),
        (("=1024\n", "=999\n"), "deploy/env/staging.env: "),
        (("=fake-embedding-1024\n", "=voyage-4\n"), "deploy/env/staging.env: "),
    ],
    ids=["missing", "provider", "dimension text", "dimension refused", "model of another provider"],
)
def test_the_embedding_settings_are_required_and_resolved_by_the_catalog(
    change: tuple[str, str], rule: str
) -> None:
    template = parse_template(BASE.replace(*change).encode(), environment="staging")

    with pytest.raises(TemplateError) as refused:
        embedding_choice(template, load_embedding_catalog())

    assert rule in str(refused.value)


# ── committed_template: HEAD's bytes, never the working copy's (zara's PR 8 review, S3) ──────

GIT: Final = (
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@t.invalid",
    "-c",
    "commit.gpgsign=false",
)


def git(repo: Path, *args: str) -> None:
    subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603


def test_the_committed_bytes_come_back_not_the_edited_working_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    (repo / "deploy" / "env").mkdir(parents=True)
    template = repo / "deploy" / "env" / "staging.env"
    template.write_text(BASE, "utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "deploy/env/staging.env")
    git(repo, "commit", "-q", "-m", "staging template")
    template.write_text(BASE.replace("=fake\n", "=voyage\n"), "utf-8")  # an uncommitted edit
    monkeypatch.chdir(repo)

    committed = committed_template("staging")

    assert committed == BASE.encode()
    assert b"voyage" not in (committed or b"")
    assert committed_template("production") is None  # not in HEAD


def test_without_a_repository_or_git_there_is_no_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # no repository here (the scratch folder is outside any)
    assert committed_template("staging") is None

    def no_git() -> GitInfo:
        raise OSError("git was not found")

    assert committed_template("staging", git=no_git) is None
