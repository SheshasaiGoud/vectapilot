"""`python -m vectapilot_api.deploy plan` (M10 PR 14a): the deploy's repository-only dry run.

Most tests build a small repository in a temporary folder (git, HEAD's files) and inject the
settings probe; a few run the real child process. No database, network or credential anywhere.
"""

import io
import os
import re
import socket
import stat
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

import pytest

from tests.deploy.specfixtures import STAGING_TEMPLATE, TEST_PROXY, filled_facts_text
from tests.tls_certs import PROVIDER_CA, PROVIDER_CA_SHA256, TEST_CA
from vectapilot_api.config import DEPLOYED_ENVIRONMENTS
from vectapilot_api.deploy import appspec, plan, settingsprobe
from vectapilot_api.deploy.chain import R4, REFUSED_BY_PLAN, Migration, MigrationError
from vectapilot_api.deploy.cli import main
from vectapilot_api.deploy.envtemplate import TemplateError, parse_template
from vectapilot_api.deploy.facts import FactsError, parse_facts
from vectapilot_api.deploy.plan import (
    LATER,
    OK,
    REFUSAL_TABLE,
    REFUSE,
    Refusal,
    environment_problem,
    r4_lines,
    schema_history,
    table_lines,
)
from vectapilot_api.deploy.schema import SCHEMA_HISTORY
from vectapilot_api.deploy.settingsprobe import (
    HOME,
    PLACEHOLDERS,
    SCHEMA,
    ProbeError,
    Problem,
    parse_output,
    probe_environment,
    run_probe,
)
from vectapilot_api.evalgate.release import PROVIDER_KEYS

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
PIN: Final = PROVIDER_CA_SHA256
"""The synthetic provider CA's pin (`tests/tls_certs.py`), so the real child accepts the fixture."""
TEMPLATE: Final = (
    "# A fixture template: the committed staging one with a pin and a staff origin.\n"
    + STAGING_TEMPLATE.decode("utf-8").replace(
        "VECTAPILOT_DATABASE_CA_SHA256=\n", f"VECTAPILOT_DATABASE_CA_SHA256={PIN}\n"
    )
    + "VECTAPILOT_STAFF_PUBLIC_ORIGIN=https://staff.example\n"
)
FACTS: Final = filled_facts_text()
"""The committed staging facts with test-only on-the-day values (PR 14b)."""
CA_PATH: Final = "/app/certs/database-ca.pem"
CA_SOURCE: Final = "deploy/spec/staging.database-ca.pem"
DOCKERFILE: Final = (
    f"FROM x AS build\nRUN true\nFROM x AS runtime\nCOPY --chmod=0444 {CA_SOURCE} {CA_PATH}\n"
)
"""[proposal] The shape of D-h (b)(i)'s line in the last stage; the real Dockerfile gains it on the
day, with the committed PEM."""
VERSIONS: Final = "apps/api/migrations/versions"
SCHEMA_PY: Final = "apps/api/src/vectapilot_api/deploy/schema.py"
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


def migration(revision: str, down: str | None, answer: str | None) -> str:
    line = f"**Safe with the previous release: {answer}** (R4). Why.\n" if answer else ""
    return (
        f'"""Migration {revision}.\n\n{line}"""\n\nrevision: str = "{revision}"\n'
        f"down_revision: str | None = {down!r}\nbranch_labels = None\ndepends_on = None\n"
    )


def default_migrations() -> dict[str, str]:
    files = {}
    down = None
    for n in range(1, 15):
        revision = f"{n:04d}"
        answer = None if n <= 12 else "yes"
        files[f"{revision}_m.py"] = migration(revision, down, answer)
        down = revision
    return files


def history_source(history: Sequence[str]) -> str:
    return f'"""Schema."""\n\nSCHEMA_HISTORY: tuple[str, ...] = {tuple(history)!r}\n'


DEFAULT_HISTORY: Final = tuple(f"{n:04d}" for n in range(1, 15))


def make_repo(
    root: Path,
    *,
    migrations: Mapping[str, str] | None = None,
    history: Sequence[str] = DEFAULT_HISTORY,
    templates: Mapping[str, str] | None = None,
    facts: Mapping[str, str] | None = None,
    golden: bool = True,
    dockerfile: str = DOCKERFILE,
    pem: str | None = PROVIDER_CA,
) -> Path:
    repo = root / "repo"
    versions = repo / VERSIONS
    versions.mkdir(parents=True)
    for name, text in (default_migrations() if migrations is None else migrations).items():
        (versions / name).parent.mkdir(parents=True, exist_ok=True)
        (versions / name).write_text(text, "utf-8")
    schema = repo / SCHEMA_PY
    schema.parent.mkdir(parents=True, exist_ok=True)
    schema.write_text(history_source(history), "utf-8")
    env_dir = repo / "deploy" / "env"
    env_dir.mkdir(parents=True)
    templates = {"staging": TEMPLATE} if templates is None else templates
    for environment, text in templates.items():
        (env_dir / f"{environment}.env").write_text(text, "utf-8")
    spec_dir = repo / "deploy" / "spec"
    spec_dir.mkdir(parents=True)
    for environment, text in ({"staging": FACTS} if facts is None else facts).items():
        (spec_dir / f"{environment}.facts.toml").write_text(text, "utf-8")
        if pem is not None:
            (spec_dir / f"{environment}.database-ca.pem").write_text(pem, "ascii")
        if golden and environment in templates:
            try:
                rendered = appspec.render_document(
                    parse_template(templates[environment].encode(), environment=environment),
                    parse_facts(text.encode(), environment=environment),
                )
            except (TemplateError, FactsError):
                continue
            (spec_dir / f"{environment}.spec.json").write_text(appspec.golden_text(rendered))
    (repo / "apps/api/Dockerfile.deploy").write_text(dockerfile, "utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    return repo


class FakeProbe:
    """Accepts every template but the refusal table's paid fixture, unless given problems. Records
    what `PGSSLROOTCERT` named while it ran: (bytes, mode), or None when nothing was there."""

    def __init__(self, problems: Mapping[str, list[Problem]] | None = None) -> None:
        self.problems = problems or {}
        self.calls: list[tuple[dict[str, str], str]] = []
        self.root_certs: list[tuple[bytes, int] | None] = []

    def __call__(self, environment: Mapping[str, str], surface: str) -> list[Problem]:
        self.calls.append((dict(environment), surface))
        if "PGSSLROOTCERT" in environment:
            root = Path(environment["PGSSLROOTCERT"])
            found = (
                (root.read_bytes(), stat.S_IMODE(root.stat().st_mode)) if root.exists() else None
            )
            self.root_certs.append(found)
        if environment.get("VECTAPILOT_API_ALLOW_PAID_LLM") == "true":
            return [Problem("settings", "llm_provider", "staging is $0 (D3)")]
        return list(self.problems.get(surface, []))


def run_plan(
    repo: Path, environment: str = "staging", probe: settingsprobe.Runner | None = None
) -> tuple[int, list[str]]:
    out = io.StringIO()
    code = main(
        ["plan", "--environment", environment, "--repo", str(repo)],
        probe=probe or FakeProbe(),
        out=out,
        err=out,
    )
    return code, out.getvalue().splitlines()


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROVIDER_KEYS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def release_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """PR 14c builds the release command; until then the fixtures pretend it exists (one test
    below shows the real answer and the refusal it gives)."""
    monkeypatch.setattr(plan, "release_command_built", lambda: True)


# ── A passing plan, and its report ────────────────────────────────────────────────────────────


def test_a_complete_repository_passes_and_says_so_last(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    probe = FakeProbe()
    code, lines = run_plan(repo, probe=probe)
    assert code == 0
    assert lines[0].startswith("deploy plan: staging, HEAD ")
    assert re.fullmatch(r"deploy plan: staging, HEAD [0-9a-f]{40}", lines[0])
    assert lines[-1] == "deploy plan: passed (staging)"
    assert not [line for line in lines if line.startswith(REFUSE)]
    text = "\n".join(lines)
    assert "ok      migration chain: 14 migrations, one linear chain, base 0001, head 0014" in text
    assert "note    r4 0001-0012: 12 migrations before R4 carry no line" in text
    assert lines[1] == "ok      working tree: no tracked file differs from HEAD"
    assert "ok      r4 0013: yes" in text
    assert "ok      r4 0014: yes" in text
    assert "ok      image history: SCHEMA_HISTORY is the chain (head 0014)" in text
    assert "ok      database CA pin: deploy/env/staging.env holds a 64-hex pin" in text
    assert (
        "ok      platform facts: deploy/spec/staging.facts.toml: every key present and within its"
        " checks" in lines
    )
    assert (
        "ok      platform spec: deploy/spec/staging.spec.json is the rendering of HEAD's template"
        " and facts file (apps vectapilot-staging-widget, vectapilot-staging-staff; region blr;"
        " image by digest)" in lines
    )
    assert "ok      platform spec: static checks hold" in text
    assert (
        "note    purge alert: D-i (b), decided 2026-12-24: a weekly runbook check of the purge"
        " job's runs on staging (runbook 8.2); the spec holds a marked placeholder" in lines
    )
    # Both surfaces were probed with the rendered service environment, the placeholders and a
    # home that cannot exist.
    surfaces = [surface for _, surface in probe.calls[:2]]
    assert surfaces == ["widget", "staff"]
    for environment, surface in probe.calls[:2]:
        assert environment["VECTAPILOT_SURFACE"] == surface
        assert environment["VECTAPILOT_DATABASE_CA_SHA256"] == PIN
        assert environment["HOME"] == HOME
        assert environment["VECTAPILOT_DATABASE_URL"] == PLACEHOLDERS["VECTAPILOT_DATABASE_URL"]
        assert environment["VECTAPILOT_TRACE_STORE"] == "on"
        # Q4 (a): a temporary copy of HEAD's committed PEM, read-only, gone afterwards.
        assert environment["PGSSLROOTCERT"] != CA_PATH
        assert environment["PGSSLROOTCERT"].endswith("/database-ca.pem")
        assert not Path(environment["PGSSLROOTCERT"]).exists()
        assert "VECTAPILOT_STAFF_PUBLIC_ORIGIN" not in environment
    assert probe.root_certs == [(PROVIDER_CA.encode(), 0o444)] * 2


def test_a_tracked_change_is_a_reason_while_the_data_stays_heads(tmp_path: Path) -> None:
    # zara's S1: the checks' own code is imported from the working tree, so a verdict with a
    # tracked change would not be HEAD's. The data is still read at HEAD: the broken template
    # and the bad R4 answer below are not seen.
    repo = make_repo(tmp_path)
    (repo / "deploy" / "env" / "staging.env").write_text("broken\n", "utf-8")
    (repo / VERSIONS / "0013_m.py").write_text(migration("0013", "0012", "maybe"), "utf-8")
    code, lines = run_plan(repo)
    assert code == 1
    assert refusals(lines) == [
        "refuse  working tree: 2 tracked file(s) differ from HEAD: the checks' own code runs from"
        " the working tree, so the verdict would not be HEAD's; commit or stash them"
    ]
    assert lines[1] == refusals(lines)[0]
    assert lines[-1] == "deploy plan: REFUSED (1 reasons)"


def test_a_staged_change_counts_and_an_untracked_file_does_not(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("untracked\n", "utf-8")
    assert run_plan(repo)[0] == 0
    (repo / "deploy" / "env" / "staging.env").write_text(TEMPLATE + "# edited\n", "utf-8")
    git(repo, "add", "deploy/env/staging.env")
    code, lines = run_plan(repo)
    assert code == 1
    assert lines[1].startswith("refuse  working tree: 1 tracked file(s) differ from HEAD")


def test_a_migration_marked_no_is_a_reason_on_a_normal_deploy(tmp_path: Path) -> None:
    # shesha 2026-12-23, Q1: refused until a two-step release is designed and recorded.
    files = default_migrations()
    files["0014_m.py"] = migration("0014", "0013", "no")
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 1
    assert refusals(lines) == [
        "refuse  r4 0014: apps/api/migrations/versions/0014_m.py says no: refused on a normal"
        " deploy until a two-step release is designed and recorded (shesha 2026-12-23, Q1), and"
        " a rollback across it is refused"
    ]


def test_no_line_is_printed_before_the_plan_finished(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    def crashing(environment: Mapping[str, str], surface: str) -> list[Problem]:
        raise ProbeError("the settings probe exited 1")

    code, lines = run_plan(repo, probe=crashing)
    assert (code, lines) == (2, ["deploy plan: cannot run: the settings probe exited 1"])


# ── Reasons ───────────────────────────────────────────────────────────────────────────────────


def refusals(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(REFUSE)]


def test_a_migration_after_r4_without_its_line_is_a_reason(tmp_path: Path) -> None:
    files = default_migrations()
    files["0013_m.py"] = migration("0013", "0012", None)
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 1
    assert refusals(lines) == [
        "refuse  r4 0013: apps/api/migrations/versions/0013_m.py has no R4 line (R4 requires yes"
        " or no)"
    ]
    assert lines[-1] == "deploy plan: REFUSED (1 reasons)"


@pytest.mark.parametrize("answer", ["yes, with one intended difference", "yes, probably"])
def test_a_qualified_line_on_another_revision_is_a_reason(tmp_path: Path, answer: str) -> None:
    files = default_migrations()
    files["0013_m.py"] = migration("0013", "0012", answer)
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 1
    assert refusals(lines) == [
        "refuse  r4 0013: apps/api/migrations/versions/0013_m.py's R4 answer is neither yes, no"
        " nor the reviewed table's line for this revision"
    ]


def test_a_branched_chain_is_refused_and_no_r4_line_is_judged(tmp_path: Path) -> None:
    files = default_migrations()
    files["0015_m.py"] = migration("0015", "0013", "yes")
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 1
    assert refusals(lines) == [
        "refuse  migration chain: branched at 0013: 0014, 0015 share it as down_revision",
        "refuse  migration chain: 2 heads: 0014, 0015",
    ]
    assert not [line for line in lines if " r4 " in line]


def test_an_unreadable_migration_is_a_reason_and_the_chain_is_not_judged(tmp_path: Path) -> None:
    files = default_migrations()
    files["0014_m.py"] = "def broken(:\n"
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 1
    assert refusals(lines) == [
        "refuse  migrations: apps/api/migrations/versions/0014_m.py: not valid Python"
    ]
    assert "note    migration chain: not checked: a file is unreadable" in lines


def test_only_python_files_directly_in_versions_are_migrations(tmp_path: Path) -> None:
    files = {**default_migrations(), "README.md": "notes", "old/0099_m.py": "broken("}
    code, lines = run_plan(make_repo(tmp_path, migrations=files))
    assert code == 0, lines


def test_a_chain_that_does_not_begin_with_0001_to_0012_is_a_reason(tmp_path: Path) -> None:
    # Linear, but 0013 comes first: the before-R4 exemption may never reach past 0012.
    files = {"0013_m.py": migration("0013", None, "yes")}
    down = "0013"
    for n in range(1, 13):
        files[f"{n:04d}_m.py"] = migration(f"{n:04d}", down, None)
        down = f"{n:04d}"
    history = ("0013", *(f"{n:04d}" for n in range(1, 13)))
    code, lines = run_plan(make_repo(tmp_path, migrations=files, history=history))
    assert code == 1
    assert refusals(lines) == [
        "refuse  r4: the migrations before R4 (0001-0012) are not the chain's first twelve"
    ]


@pytest.mark.parametrize("state", list(R4))
def test_the_plan_refuses_exactly_the_states_the_chain_module_names(state: R4) -> None:
    if state is R4.BEFORE_R4:
        lines = r4_lines(["0012"], [Migration("v/0012_x.py", "0012", None, state, None)])
        assert [line.status for line in lines] == ["note"]
        return
    [line] = r4_lines(["0013"], [Migration("v/0013_x.py", "0013", None, state, "x")])
    assert (line.status == REFUSE) is (state in REFUSED_BY_PLAN)


def test_an_image_history_other_than_the_chain_is_a_reason(tmp_path: Path) -> None:
    code, lines = run_plan(make_repo(tmp_path, history=DEFAULT_HISTORY[:-1]))
    assert code == 1
    assert refusals(lines) == [
        f"refuse  image history: SCHEMA_HISTORY in {SCHEMA_PY} differs from the migration chain:"
        " the image's startup check would judge the database against another head"
    ]


def test_an_empty_pin_is_a_reason_naming_the_day(tmp_path: Path) -> None:
    template = TEMPLATE.replace(f"={PIN}", "=")
    code, lines = run_plan(make_repo(tmp_path, templates={"staging": template}))
    assert code == 1
    [reason] = refusals(lines)
    assert reason.startswith("refuse  database CA pin: deploy/env/staging.env:")
    assert "[to verify on the day; shesha]" in reason


def test_a_missing_staff_origin_is_a_note_only(tmp_path: Path) -> None:
    template = TEMPLATE.replace("VECTAPILOT_STAFF_PUBLIC_ORIGIN=https://staff.example\n", "")
    code, lines = run_plan(make_repo(tmp_path, templates={"staging": template}))
    assert code == 0
    [line] = [line for line in lines if "staff origin" in line]
    assert line.startswith("note    ")


def test_production_without_a_template_is_refused_and_settings_are_not_probed(
    tmp_path: Path,
) -> None:
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path), "production", probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  template: no committed template deploy/env/production.env at HEAD (M10 commits"
        " staging's only, D5 (a); production's is written with D4's key step)"
    ]
    assert "note    settings: not checked without a valid template" in lines
    assert [surface for _, surface in probe.calls] == ["widget"]  # the table's fixture only
    assert lines[-1] == "deploy plan: REFUSED (1 reasons)"


def test_a_template_breaking_its_grammar_is_refused_without_its_value(tmp_path: Path) -> None:
    template = TEMPLATE + "VECTAPILOT_DATABASE_URL=postgresql://u:hunter2@h/db\n"
    code, lines = run_plan(make_repo(tmp_path, templates={"staging": template}))
    assert code == 1
    [reason] = refusals(lines)
    assert "VECTAPILOT_DATABASE_URL looks like a secret" in reason
    assert "hunter2" not in "\n".join(lines)


def test_settings_problems_are_listed_once_with_their_surfaces(tmp_path: Path) -> None:
    shared = Problem("require_public_origin", "public_origin", "public_origin is required")
    only_staff = Problem("settings", "surface", "staff only")
    probe = FakeProbe({"widget": [shared], "staff": [shared, only_staff]})
    code, lines = run_plan(make_repo(tmp_path), probe=probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  settings (widget, staff): require_public_origin: public_origin: public_origin is"
        " required",
        "refuse  settings (staff): settings: surface: staff only",
    ]
    assert lines[-1] == "deploy plan: REFUSED (2 reasons)"


# ── The rendered platform spec (PR 14b) ───────────────────────────────────────────────────────


def test_a_golden_that_is_not_the_rendering_is_a_reason(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, golden=False)
    stale = FACTS.replace("drain_seconds = 15", "drain_seconds = 16")
    rendered = appspec.render_document(
        parse_template(TEMPLATE.encode(), environment="staging"),
        parse_facts(stale.encode(), environment="staging"),
    )
    (repo / "deploy/spec/staging.spec.json").write_text(appspec.golden_text(rendered))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a stale golden")
    code, lines = run_plan(repo)
    assert code == 1
    assert refusals(lines) == [
        "refuse  platform spec: deploy/spec/staging.spec.json is not the rendering of HEAD's"
        " template and facts file: regenerate it (python -m vectapilot_api.deploy spec"
        " --environment staging --write) and commit it"
    ]


def test_a_missing_golden_is_a_reason_and_settings_are_still_probed(tmp_path: Path) -> None:
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path, golden=False), probe=probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  platform spec: no committed rendering deploy/spec/staging.spec.json"
    ]
    assert [surface for _, surface in probe.calls[:2]] == ["widget", "staff"]


def test_without_a_facts_file_nothing_is_rendered_or_probed(tmp_path: Path) -> None:
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path, facts={}), probe=probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  platform facts: no committed facts file deploy/spec/staging.facts.toml at HEAD"
    ]
    assert "note    settings: not checked without a rendered spec" in lines
    assert [surface for _, surface in probe.calls] == ["widget"]  # the table's fixture only


def test_facts_breaking_their_rules_are_reasons_without_their_values(tmp_path: Path) -> None:
    bad = FACTS.replace('registry = "sheshasaigoud"', 'registry = "u:hunter2@ghcr.io"')
    bad = bad.replace(f'FORWARDED_ALLOW_IPS = "{TEST_PROXY}"', 'FORWARDED_ALLOW_IPS = "*"')
    code, lines = run_plan(make_repo(tmp_path, facts={"staging": bad}))
    assert code == 1
    reasons = refusals(lines)
    assert len(reasons) == 2
    assert all(
        r.startswith("refuse  platform facts: deploy/spec/staging.facts.toml: ") for r in reasons
    )
    assert "hunter2" not in "\n".join(lines)


def test_the_committed_on_the_day_values_are_reasons_until_filled(tmp_path: Path) -> None:
    committed = (REPO_ROOT / "deploy/spec/staging.facts.toml").read_text("utf-8")
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path, facts={"staging": committed}), probe=probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  platform spec: deploy/spec/staging.facts.toml: platform.request_timeout_seconds"
        " is empty [to verify on the day]: the platform's request timeout, checked against the"
        " widget's turn bound + 5 s (D14 (a), ledger A7)",
        "refuse  platform spec: deploy/spec/staging.facts.toml: process.FORWARDED_ALLOW_IPS is"
        " empty [to verify on the day]: the platform proxy's addresses or networks (D19 (b));"
        " empty, every deployed API refuses to start",
    ]
    # The API's own rule sees the empty value as unset (the real child says so: last test).
    assert all(environment["FORWARDED_ALLOW_IPS"] == "" for environment, _ in probe.calls[:2])


def test_a_template_that_breaks_a_spec_check_is_a_reason(tmp_path: Path) -> None:
    template = TEMPLATE.replace("VECTAPILOT_DB_API_INSTANCES=2", "VECTAPILOT_DB_API_INSTANCES=3")
    code, lines = run_plan(make_repo(tmp_path, templates={"staging": template}))
    assert code == 1
    assert refusals(lines) == [
        "refuse  platform spec: the services' instance counts must add up to"
        " VECTAPILOT_DB_API_INSTANCES (D16 (a))"
    ]


def test_the_release_command_is_a_reason_until_pr_14c_builds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()  # the real answer, not the fixture's
    for name in PROVIDER_KEYS:
        monkeypatch.delenv(name, raising=False)
    assert plan.release_command_built() is False  # PR 14c turns this True (and drops this line)
    code, lines = run_plan(make_repo(tmp_path))
    assert code == 1
    assert refusals(lines) == [
        "refuse  release job: its command 'python -P -m vectapilot_api.deploy release --mode"
        " deploy' is not built yet (PR 14c)"
    ]


def test_a_ca_file_the_image_does_not_bake_read_only_is_a_reason(tmp_path: Path) -> None:
    dockerfile = DOCKERFILE.replace("--chmod=0444 ", "")
    code, lines = run_plan(make_repo(tmp_path, dockerfile=dockerfile))
    assert code == 1
    assert refusals(lines) == [
        "refuse  database CA file: apps/api/Dockerfile.deploy's last stage does not copy"
        " deploy/spec/staging.database-ca.pem to PGSSLROOTCERT's path with exactly 'COPY"
        " --chmod=0444 <source> <path>' (read-only, root-owned; D-h (b)(i)) [to verify on the"
        " day; shesha]"
    ]


@pytest.mark.parametrize(
    ("dockerfile", "baked"),
    [
        (f"FROM x\nCOPY --chmod=0444 {CA_SOURCE} {CA_PATH}\n", True),
        (f"FROM x AS a\nFROM y AS b\nCOPY  --chmod=0444  {CA_SOURCE}  {CA_PATH}\n", True),
        (f"FROM x\nCOPY {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0444 --chown=app {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0644 {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0444 --from=build {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0444 --link {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0444 {CA_SOURCE} /app/certs/other.pem\n", False),
        (f"FROM x\nCOPY --chmod=0444 deploy/ca/other.pem {CA_PATH}\n", False),
        (f"FROM x\nCOPY --chmod=0444 {CA_SOURCE} /tmp/ {CA_PATH}\n", False),
        (f"FROM x\n# COPY --chmod=0444 {CA_SOURCE} {CA_PATH}\n", False),
        (f"FROM x\nRUN cp x {CA_PATH}\n", False),
        # zara's N2: only the last stage runs; a copy in an earlier stage never reaches it.
        (f"FROM x AS build\nCOPY --chmod=0444 {CA_SOURCE} {CA_PATH}\nFROM y AS runtime\n", False),
        (f"COPY --chmod=0444 {CA_SOURCE} {CA_PATH}\n", False),  # no stage at all
    ],
)
def test_ca_baked_reads_one_exact_copy_in_the_last_stage(dockerfile: str, baked: bool) -> None:
    assert plan.ca_baked(dockerfile.encode(), CA_SOURCE, CA_PATH) is baked


def test_no_committed_ca_pem_is_a_reason_and_the_probe_sees_no_file(tmp_path: Path) -> None:
    # Q4 (a): while no PEM is committed the plan keeps refusing, naming the missing file, and the
    # API's own rule sees nothing at PGSSLROOTCERT (as the image would without it).
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path, pem=None), probe=probe)
    assert code == 1
    assert refusals(lines) == [
        "refuse  database CA file: no committed deploy/spec/staging.database-ca.pem at HEAD [to"
        " verify on the day; shesha]: the provider's CA PEM, which the image bakes (D-h (b)(i))"
        " and the settings check reads as PGSSLROOTCERT to test the pin against its DER (Q4 (a));"
        " .gitignore and .dockerignore ignore *.pem, so it needs a narrow exception for this path"
    ]
    assert probe.root_certs == [None, None]


# ── zara's Z3: the plan's inputs are HEAD's, never the working tree's ────────────────────────


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (
            "deploy/spec/staging.facts.toml",
            "refuse  platform facts: no committed facts file deploy/spec/staging.facts.toml at"
            " HEAD",
        ),
        (
            "deploy/spec/staging.spec.json",
            "refuse  platform spec: no committed rendering deploy/spec/staging.spec.json",
        ),
        ("apps/api/Dockerfile.deploy", "refuse  database CA file: apps/api/Dockerfile.deploy's"),
        (CA_SOURCE, f"refuse  database CA file: no committed {CA_SOURCE} at HEAD"),
    ],
)
def test_an_input_only_in_the_working_tree_is_not_read(
    tmp_path: Path, path: str, reason: str
) -> None:
    repo = make_repo(tmp_path)
    data = (repo / path).read_bytes()
    git(repo, "rm", "-q", "--cached", path)
    git(repo, "commit", "-q", "-m", f"{path} untracked")
    assert (repo / path).read_bytes() == data  # still there, untracked: no tracked change
    probe = FakeProbe()
    code, lines = run_plan(repo, probe=probe)
    assert code == 1
    assert lines[1] == "ok      working tree: no tracked file differs from HEAD"
    assert any(r.startswith(reason) for r in refusals(lines)), refusals(lines)
    if path == CA_SOURCE:
        assert probe.root_certs == [None, None]


def test_production_needs_the_purge_alert_decided(tmp_path: Path) -> None:
    template = TEMPLATE.replace(
        "VECTAPILOT_ENVIRONMENT=staging", "VECTAPILOT_ENVIRONMENT=production"
    )
    facts = FACTS.replace('environment = "staging"', 'environment = "production"')
    dockerfile = DOCKERFILE.replace(CA_SOURCE, "deploy/spec/production.database-ca.pem")
    repo = make_repo(
        tmp_path,
        templates={"production": template},
        facts={"production": facts},
        dockerfile=dockerfile,
    )
    code, lines = run_plan(repo, "production")
    assert code == 1
    assert refusals(lines) == [
        "refuse  purge alert: D-i (b), decided 2026-12-24: an automatic alert on the purge job's"
        " exit 1 is required before production and is not decided yet"
    ]


# ── Cannot run (exit 2) ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci", "prod", "Staging", ""])
def test_anything_but_a_deployed_environment_cannot_run(tmp_path: Path, environment: str) -> None:
    code, lines = run_plan(tmp_path, environment)
    assert (code, lines) == (
        2,
        [
            f"deploy plan: cannot run: {environment!r} is not a deployed environment: only staging"
            " or production"
        ],
    )


def test_a_provider_key_in_the_environment_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-a-real-key")
    probe = FakeProbe()
    code, lines = run_plan(make_repo(tmp_path), probe=probe)
    assert code == 2
    assert lines == [
        "deploy plan: cannot run: a provider key is in this process's environment"
        " (ANTHROPIC_API_KEY): the plan never needs one (unset it; names only, never a value)"
    ]
    assert probe.calls == []


def test_outside_a_repository_it_cannot_run(tmp_path: Path) -> None:
    code, lines = run_plan(tmp_path)
    assert code == 2
    assert lines == ["deploy plan: cannot run: git rev-parse failed (exit 128)"]


def test_an_unexpected_error_cannot_run_and_prints_its_type_only(tmp_path: Path) -> None:
    def crashing(environment: Mapping[str, str], surface: str) -> list[Problem]:
        raise RuntimeError("a message that is never printed")

    code, lines = run_plan(make_repo(tmp_path), probe=crashing)
    assert (code, lines) == (2, ["deploy plan: cannot run: unexpected RuntimeError"])


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (["plan"], "the following arguments are required: --environment"),
        (["plan", "--environment", "staging", "--live"], "unrecognized arguments: --live"),
        (
            ["plan", "--environment", "staging", "--max-usd", "1"],
            "unrecognized arguments: --max-usd 1",
        ),
        (["plan", "--environment", "staging", "--paid"], "unrecognized arguments: --paid"),
        (["plan", "--environment"], "argument --environment: expected one argument"),
        (["plan", "--environment", "staging", "x" * 300], "unrecognized arguments: " + "x" * 176),
    ],
)
def test_bad_arguments_and_any_paid_flag_cannot_run_in_one_line(
    argv: list[str], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # zara's N1: the one-line contract holds for bad arguments too (stdout, exit 2, nothing on
    # stderr); the text is cut at 200 characters and folded to one line.
    out = io.StringIO()
    probe = FakeProbe()
    assert main(argv, probe=probe, out=out, err=out) == 2
    assert out.getvalue().splitlines() == [f"deploy plan: cannot run: bad arguments: {why}"]
    assert probe.calls == []
    assert capsys.readouterr() == ("", "")


def test_help_prints_help_and_runs_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    probe = FakeProbe()
    with pytest.raises(SystemExit) as stopped:
        main(["plan", "--help"], probe=probe)
    assert stopped.value.code == 0
    assert "--environment" in capsys.readouterr().out
    assert probe.calls == []


def test_preflight_keeps_argparses_own_errors(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["preflight", "--mode", "sideways"])
    assert stopped.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# ── The refusal table ─────────────────────────────────────────────────────────────────────────


def test_every_built_refusal_refuses_its_fixture_and_the_rest_name_their_pr() -> None:
    lines = table_lines(FakeProbe())
    built = [row for row in REFUSAL_TABLE if row.fixture is not None]
    assert len(built) == 7
    assert [line.status for line in lines] == [
        OK if row.fixture else LATER for row in REFUSAL_TABLE
    ]
    assert {row.where for row in REFUSAL_TABLE if row.fixture is None} == {
        "PR 14d (every job's condition)",
        "PR 14d (check job)",
        "PR 14e",
    }


def test_a_refusal_that_stops_refusing_is_a_reason() -> None:
    broken = Refusal("a rule", "deploy plan", lambda runner: False)
    [line] = table_lines(FakeProbe(), (broken,))
    assert (line.status, line.detail) == (
        REFUSE,
        "a rule: did NOT refuse its fixture (deploy plan)",
    )


def test_the_settings_fixture_needs_the_probe_to_refuse_the_paid_opt_in() -> None:
    lines = table_lines(lambda environment, surface: [], REFUSAL_TABLE)
    settings_row = [line for line in lines if "settings the target refuses" in line.detail]
    assert [line.status for line in settings_row] == [REFUSE]


def test_the_refusal_table_names_every_refusal_of_the_plans_pr_14_list() -> None:
    rules = " | ".join(row.rule for row in REFUSAL_TABLE)
    for words in (
        "an environment other than staging or production",
        "a run from any ref but main",
        "a SHA not on main",
        "red, missing or not from ci.yml's push run on main",
        "a release check not passed",
        "production with a digest no staging smoke passed",
        "a normal deploy whose database revision this image does not know",
        "a rollback across a migration not marked safe",
        "settings the target refuses",
        "any --live or paid flag",
        "close an open M11 window",
        "the deploy smoke on production",
        "database CA pin differs from main's",
        "a target older than the release command",
        "a migration marked 'no' on a normal deploy",
    ):
        assert words in rules


def test_the_not_safe_fixture_fails_when_no_is_only_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    # Q1's row: it refuses its fixture only while the plan refuses a `no`.
    from vectapilot_api.deploy import plan as plan_module

    row = next(r for r in REFUSAL_TABLE if "marked 'no'" in r.rule)
    assert row.fixture is not None
    assert row.fixture(FakeProbe())
    real = plan_module._r4_line

    def lenient(migration: Migration) -> plan_module.Line:
        line = real(migration)
        return (
            plan_module.Line(OK, line.check, line.detail) if migration.r4 is R4.NOT_SAFE else line
        )

    monkeypatch.setattr(plan_module, "_r4_line", lenient)
    assert not row.fixture(FakeProbe())


@pytest.mark.parametrize("name", ["staging", "production"])
def test_the_deployed_environments_are_targets(name: str) -> None:
    assert environment_problem(name) is None


# ── schema_history ────────────────────────────────────────────────────────────────────────────


def test_the_images_history_is_read_from_its_source() -> None:
    source = (REPO_ROOT / SCHEMA_PY).read_bytes()
    assert schema_history(SCHEMA_PY, source) == SCHEMA_HISTORY


@pytest.mark.parametrize(
    "text",
    [
        b"OTHER = ('0001',)\n",
        b"SCHEMA_HISTORY = ('0001',)\nSCHEMA_HISTORY = ('0001',)\n",
        b"SCHEMA_HISTORY = tuple(['0001'])\n",
        b"SCHEMA_HISTORY = ['0001']\n",
        b"SCHEMA_HISTORY = ('0001', 2)\n",
        b"SCHEMA_HISTORY: tuple[str, ...]\n",
        b"def broken(:\n",
    ],
)
def test_an_unreadable_history_is_refused(text: bytes) -> None:
    with pytest.raises(MigrationError, match=SCHEMA_PY):
        schema_history(SCHEMA_PY, text)


# ── The settings probe ────────────────────────────────────────────────────────────────────────


def test_the_childs_environment_is_exactly_the_template_the_placeholders_and_two_more() -> None:
    template = {"VECTAPILOT_ENVIRONMENT": "staging", "VECTAPILOT_TRACE_STORE": "on"}
    assert probe_environment(template, "staff") == {
        **template,
        **PLACEHOLDERS,
        "VECTAPILOT_SURFACE": "staff",
        "HOME": "/nonexistent",
    }


def test_the_placeholders_are_of_the_deployed_form_on_hosts_that_cannot_resolve() -> None:
    assert PLACEHOLDERS["VECTAPILOT_DATABASE_URL"].endswith("?ssl=verify-full")
    assert PLACEHOLDERS["VECTAPILOT_REDIS_URL"].startswith("rediss://")
    assert all(".invalid:" in url for url in PLACEHOLDERS.values())


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"\xff",
        b"[]",
        b'{"schema": "other/1", "surface": "widget", "problems": []}',
        b'{"schema": "' + SCHEMA.encode() + b'", "surface": "staff", "problems": []}',
        b'{"schema": "' + SCHEMA.encode() + b'", "surface": "widget", "problems": {}}',
        b'{"schema": "' + SCHEMA.encode() + b'", "surface": "widget", "problems": [{"rule": 1}]}',
    ],
)
def test_anything_but_the_agreed_document_is_a_probe_error(raw: bytes) -> None:
    with pytest.raises(ProbeError):
        parse_output(raw, "widget")


def test_a_childs_long_text_is_cut() -> None:
    raw = (
        b'{"schema": "' + SCHEMA.encode() + b'", "surface": "widget", "problems": '
        b'[{"rule": "settings", "setting": "x", "text": "' + b"a" * 5000 + b'"}]}'
    )
    [problem] = parse_output(raw, "widget")
    assert len(problem.text) == settingsprobe.MAX_TEXT


def test_a_child_that_fails_or_hangs_is_a_probe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settingsprobe, "MODULE", "vectapilot_api.deploy.no_such_module")
    with pytest.raises(ProbeError, match="exited 1"):
        run_probe(probe_environment({}, "widget"), "widget")

    def hangs(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd="python", timeout=1)

    monkeypatch.setattr(subprocess, "run", hangs)
    with pytest.raises(ProbeError, match="took longer than"):
        run_probe(probe_environment({}, "widget"), "widget")


STAGING: Final = {
    "VECTAPILOT_ENVIRONMENT": "staging",
    "VECTAPILOT_EMBEDDINGS_PROVIDER": "fake",
    "VECTAPILOT_EMBEDDINGS_MODEL": "fake-embedding-1024",
    "VECTAPILOT_EMBEDDINGS_DIMENSION": "1024",
}


def test_the_real_child_sees_only_the_environment_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The caller's shell trusts a proxy and names an origin: the child must not see either.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.0/8")
    monkeypatch.setenv("VECTAPILOT_PUBLIC_ORIGIN", "https://widget.example")
    problems = run_probe(probe_environment(STAGING, "widget"), "widget")
    rules = {(p.rule, p.setting) for p in problems}
    assert ("require_public_origin", "public_origin") in rules
    assert ("require_deployed_settings", "environment") in rules  # the proxy trust
    assert ("require_deployed_settings", "trace_store") in rules
    text = "\n".join(p.text for p in problems)
    assert "placeholder@" not in text
    assert ".invalid" not in text
    assert "FORWARDED_ALLOW_IPS or UVICORN_FORWARDED_ALLOW_IPS must be set" in text


def test_the_real_child_passes_a_repository_with_every_on_the_day_value_filled(
    tmp_path: Path,
) -> None:
    # Q4 (a), zara's S2: the pin filled and a PEM committed, so the API's own CA rule checks the
    # pin against the file's DER on this machine; the image's /app path is never needed.
    code, lines = run_plan(make_repo(tmp_path), probe=run_probe)
    assert code == 0, refusals(lines)
    assert (
        "ok      settings: the API's startup rules accept the rendered spec's service environment"
        " for widget, staff (placeholder secrets)" in lines
    )


def test_the_real_child_refuses_a_committed_pem_that_is_not_the_pinned_ca(tmp_path: Path) -> None:
    code, lines = run_plan(make_repo(tmp_path, pem=TEST_CA), probe=run_probe)
    assert code == 1
    [reason] = refusals(lines)
    assert reason.startswith("refuse  settings (widget, staff): require_deployed_settings:")
    assert "every certificate in PGSSLROOTCERT's file must match VECTAPILOT_DATABASE_CA_SHA256" in (
        reason
    )


def test_the_real_child_refuses_staging_with_the_paid_opt_in() -> None:
    environment = {**STAGING, "VECTAPILOT_API_ALLOW_PAID_LLM": "true"}
    problems = run_probe(probe_environment(environment, "widget"), "widget")
    assert [p.rule for p in problems] == ["settings"]
    assert "api_allow_paid_llm" in problems[0].text


def test_the_real_plan_of_this_repository_names_its_reasons_and_never_a_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("deploy plan opened a network connection")

    # In this process no connection is ever opened (the children only build Settings).
    monkeypatch.setattr(socket.socket, "connect", no_network)
    out = io.StringIO()
    code = main(["plan", "--environment", "staging", "--repo", str(REPO_ROOT)], out=out)
    lines = out.getvalue().splitlines()
    assert code == (1 if refusals(lines) else 0)
    assert re.fullmatch(r"deploy plan: (passed \(staging\)|REFUSED \([0-9]+ reasons\))", lines[-1])
    assert (
        f"ok      image history: SCHEMA_HISTORY is the chain (head {SCHEMA_HISTORY[-1]})" in lines
    )
    assert "ok      r4 0020: yes, with one intended difference" in "\n".join(lines)
    assert (
        "ok      platform spec: deploy/spec/staging.spec.json is the rendering of HEAD's template"
        " and facts file (apps vectapilot-staging-widget, vectapilot-staging-staff; region blr;"
        " image by digest)" in lines
    )
    for line in lines:  # neither placeholder URL, nor any part of one
        assert "placeholder@" not in line
        assert ".invalid" not in line
        assert "postgresql+asyncpg" not in line
        assert "rediss:" not in line
    assert not [line for line in lines if "refusal table" in line and line.startswith(REFUSE)]


# ── make plan-deploy ──────────────────────────────────────────────────────────────────────────


def test_the_make_target_is_plan_deploy_which_d35s_deny_rules_never_match() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text("utf-8")
    assert re.search(r"^plan-deploy: ## ", makefile, re.MULTILINE)
    assert "uv run python -m vectapilot_api.deploy plan --environment" in makefile
    assert " plan-deploy" in makefile.split(".PHONY:", 1)[1].splitlines()[0]
    targets = re.findall(r"^([a-z][a-z-]*):", makefile, re.MULTILINE)
    # D35 (a): `make deploy*` and `make rollback*` are denied to agents; the dry run is theirs.
    assert not [t for t in targets if t.startswith(("deploy", "rollback"))]


HOSTILE_ENV: Final = (
    "$$(touch {marker})",
    "$(touch {marker})",
    "`touch {marker}`",
    'staging"; touch {marker}; echo "',
    "staging;touch {marker}",
    "$(shell touch {marker})",
    "staging $(shell touch {marker})",
    "$(eval $(shell touch {marker}))",
    "",
    "staging production",
    "Staging",
    "local",
)


def make_run(args: Sequence[str], extra: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    # The parent's make flags and ENV never leak in (a `make check ENV=…` would pass them).
    # --no-print-directory: GNU Make 4.x (CI's Ubuntu) turns on -w with -C and would end the
    # output with "make: Leaving directory …"; Apple's 3.81 does not (#144's first CI run).
    dropped = ("ENV", "MAKEFLAGS", "MFLAGS", "MAKELEVEL")
    keep = {k: v for k, v in os.environ.items() if k not in dropped}
    return subprocess.run(  # noqa: S603
        ["make", "--no-print-directory", "-C", str(REPO_ROOT), *args],  # noqa: S607
        env={**keep, **extra},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("via", ["argument", "environment"])
@pytest.mark.parametrize("value", HOSTILE_ENV)
def test_a_hostile_env_value_runs_nothing(tmp_path: Path, value: str, via: str) -> None:
    # zara's S2: make checks ENV before any shell runs; nothing is executed, not even by make.
    marker = tmp_path / "ran"
    text = value.format(marker=marker)
    if via == "argument":
        done = make_run(["plan-deploy", f"ENV={text}"], {})
    else:
        done = make_run(["plan-deploy"], {"ENV": text})
    assert done.returncode == 2
    assert "usage: make plan-deploy ENV=staging|production" in done.stderr
    assert "deploy plan" not in done.stdout
    assert "uv run" not in done.stdout
    assert not marker.exists()


@pytest.mark.parametrize("name", sorted(DEPLOYED_ENVIRONMENTS))
def test_a_deployed_environment_reaches_the_module_as_one_checked_word(name: str) -> None:
    done = make_run(["-n", "plan-deploy", f"ENV={name}"], {})  # -n: printed, never run
    assert done.returncode == 0
    assert done.stdout.splitlines()[-1].endswith(
        f"uv run python -m vectapilot_api.deploy plan --environment {name}"
    )
