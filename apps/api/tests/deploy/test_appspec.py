"""The DigitalOcean app spec renderer (M10 PR 14b; D-b (a), D-c (a), D-d (a); zara's review and
shesha's decisions of 2026-12-24: Q1 (a), Q3 (a), Q4 (a), D-i (b), S3, S4, N1, N5, N8, N9).

The committed golden must be the rendering of the committed template and facts file; the static
checks of the plan's PR 14 list must refuse each mutant built here; no secret-looking value can
reach the golden. No network, credential or database.
"""

import copy
import importlib
import io
import json
import operator
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final, get_args

import pytest

from tests.deploy.specfixtures import (
    REPO_ROOT,
    STAGING_FACTS,
    STAGING_GOLDEN,
    STAGING_TEMPLATE,
    TEST_PROXY,
    filled_facts_text,
    staging_document,
    staging_facts,
    staging_template,
)
from vectapilot_api.config import (
    DEPLOYED_LIMITS,
    DEPLOYED_SIZING,
    MigrationSettings,
    Settings,
    Surface,
)
from vectapilot_api.deploy import appspec
from vectapilot_api.deploy import envtemplate as t
from vectapilot_api.deploy.cli import main
from vectapilot_api.deploy.envtemplate import TemplateError, parse_template
from vectapilot_api.deploy.facts import FactsError, parse_facts
from vectapilot_api.deploy.settingsprobe import HOME, PLACEHOLDERS

Doc = dict[str, Any]


def component(doc: Doc, name: str, surface: str = "widget", group: str = "specs") -> Doc:
    spec = doc[group][surface]
    found = [c for c in [*spec["services"], *spec.get("jobs", [])] if c["name"] == name]
    assert len(found) == 1
    result: Doc = found[0]
    return result


def env(doc: Doc, name: str, key: str, surface: str = "widget") -> Doc:
    [entry] = [e for e in component(doc, name, surface)["envs"] if e["key"] == key]
    result: Doc = entry
    return result


def problems_of(doc: Doc, filled: bool = True) -> list[str]:
    facts = staging_facts(filled_facts_text() if filled else STAGING_FACTS)
    return appspec.spec_problems(doc, staging_template(), facts)


# ── The golden ──────────────────────────────────────────────────────────────────────────────────


def test_the_committed_golden_is_the_rendering_of_the_committed_inputs() -> None:
    # D-b (a): golden != render fails here (and in `make plan-deploy`, from HEAD's files).
    rendered = appspec.golden_text(appspec.render_document(staging_template(), staging_facts()))
    assert rendered.encode("utf-8") == STAGING_GOLDEN, (
        "deploy/spec/staging.spec.json drifted: cd apps/api && uv run python -m"
        " vectapilot_api.deploy spec --environment staging --write"
    )


def test_the_golden_is_json_holding_both_apps_and_the_on_the_day_list() -> None:
    doc = json.loads(STAGING_GOLDEN)
    assert doc["schema"] == appspec.DOCUMENT_SCHEMA
    assert list(doc["specs"]) == ["widget", "staff"]
    assert list(doc["rollback_specs"]) == ["widget"]
    assert doc["unresolved"] == ["platform.request_timeout_seconds", "process.FORWARDED_ALLOW_IPS"]
    assert doc["placeholders"]["purge_failure_alert"].startswith("D-i (b), decided 2026-12-24")
    assert doc["specs"]["widget"]["name"] == "vectapilot-staging-widget"
    assert doc["specs"]["staff"]["name"] == "vectapilot-staging-staff"
    assert all(spec["region"] == "blr" for spec in doc["specs"].values())


def test_the_committed_rendering_passes_every_static_check() -> None:
    assert (
        appspec.spec_problems(json.loads(STAGING_GOLDEN), staging_template(), staging_facts()) == []
    )
    assert problems_of(staging_document(filled=True)) == []


def test_a_one_byte_change_to_an_input_changes_the_rendering() -> None:
    changed = STAGING_TEMPLATE.replace(b"VECTAPILOT_DB_POOL_SIZE=4", b"VECTAPILOT_DB_POOL_SIZE=3")
    assert changed != STAGING_TEMPLATE
    rendered = appspec.render_document(staging_template(changed), staging_facts())
    assert appspec.golden_text(rendered).encode() != STAGING_GOLDEN


# ── No secret can reach the golden (D-d (a)) ───────────────────────────────────────────────────


def walk(node: object) -> list[object]:
    if isinstance(node, dict):
        return [node, *(item for value in node.values() for item in walk(value))]
    if isinstance(node, list):
        return [node, *(item for value in node for item in walk(value))]
    return [node]


def test_the_golden_holds_secret_slots_without_values_and_only_plain_values() -> None:
    text = STAGING_GOLDEN.decode("utf-8")
    assert "@" not in text
    assert "EV[" not in text
    assert "password" not in text.lower()
    doc = json.loads(text)
    entries = [n for n in walk(doc) if isinstance(n, dict) and "scope" in n and "key" in n]
    assert entries, "no environment variables found"
    slots = [e for e in entries if e["type"] == "SECRET"]
    assert {e["key"] for e in slots} == {
        "VECTAPILOT_DATABASE_URL",
        "VECTAPILOT_REDIS_URL",
        "VECTAPILOT_MIGRATION_DATABASE_URL",
        "VECTAPILOT_PURGE_DATABASE_URL",
    }
    assert all(set(e) == {"key", "scope", "type"} for e in slots)
    for entry in entries:
        if entry["type"] == "GENERAL":
            assert not entry["key"].endswith(t.SECRET_SUFFIXES), entry["key"]
            value = entry["value"]
            assert value == appspec.APP_URL_BINDING or re.fullmatch(
                r"[A-Za-z0-9._:/+,-]*", value
            ), entry["key"]
            assert "://" not in value or value == appspec.APP_URL_BINDING


@pytest.mark.parametrize(
    "line",
    [
        "VECTAPILOT_DB_POOL_SIZE=postgres:hunter2@db.example",
        "VECTAPILOT_STAFF_IDLE_TIMEOUT_SECONDS=a b",
        'VECTAPILOT_GUARD_LIMIT_BUSINESS_PER_MINUTE="x"',
        "VECTAPILOT_DATABASE_URL=postgresql://u:hunter2@h/db",
        "VECTAPILOT_REDIS_PASSWORD=hunter2",
        # zara's S3: a password-shaped plain value under a number or a flag (made up here).
        "VECTAPILOT_DB_POOL_SIZE=Zk3pQ9vR2mX8wL5thunter2",
        "VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED=hunter2-Zk3pQ9vR2mX8wL5t",
        "VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY=hunter2",
    ],
)
def test_no_template_line_can_carry_a_secret_shaped_value_into_the_spec(line: str) -> None:
    lines = [x for x in STAGING_TEMPLATE.decode().splitlines() if not x.startswith(line[:20])]
    with pytest.raises(TemplateError) as refused:
        parse_template(("\n".join([*lines, line]) + "\n").encode(), environment="staging")
    assert "hunter2" not in str(refused.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *[(n, v) for n in t.SIZING_NAMES for v in ("nan", "inf", "4.0", "-1", "1e3", "")],
        (t.WIDGET_TURN_BOUND, "nan"),
        (t.WIDGET_TURN_BOUND, "60.5"),
        (t.APP_CONNECTION_LIMIT, "nan"),
        (t.APP_CONNECTION_LIMIT, "1234567"),
        ("VECTAPILOT_GUARD_LIMIT_BUSINESS_PER_MINUTE", "Infinity"),
        ("VECTAPILOT_STAFF_IDLE_TIMEOUT_SECONDS", "+1800"),
        (t.GUARD_BUDGET, "nan"),
        (t.GUARD_BUDGET, "0.505"),
        (t.GUARD_BUDGET, "12345"),
        (t.GUARD_BUDGET, ".5"),
        (t.HEALTH_ACKNOWLEDGED, "True"),
        (t.HEALTH_ACKNOWLEDGED, "1"),
        (t.HEALTH_ACKNOWLEDGED, "yes"),
    ],
)
def test_each_new_template_name_has_its_value_grammar(name: str, value: str) -> None:
    # zara's S3 (her nan probe): no float, nan, inf, sign, exponent or word under these names.
    lines = [x for x in STAGING_TEMPLATE.decode().splitlines() if not x.startswith(f"{name}=")]
    data = ("\n".join([*lines, f"{name}={value}"]) + "\n").encode()
    with pytest.raises(TemplateError, match=f"{name}'s value must be "):
        parse_template(data, environment="staging")


def test_the_value_grammars_cover_exactly_the_names_pr_14b_added() -> None:
    added = {
        *t.DEPLOYED_LIMIT_NAMES,
        *t.SIZING_NAMES,
        t.APP_CONNECTION_LIMIT,
        t.WIDGET_TURN_BOUND,
        t.HEALTH_ACKNOWLEDGED,
    }
    assert set(t.VALUE_GRAMMARS) == added
    assert t.VALUE_GRAMMARS[t.GUARD_BUDGET] is t.BUDGET
    assert t.VALUE_GRAMMARS[t.HEALTH_ACKNOWLEDGED] is t.FLAG
    assert (t.COUNT.pattern, t.BUDGET.pattern, t.FLAG.pattern) == (
        "[0-9]{1,6}",
        "[0-9]{1,4}(?:\\.[0-9]{1,2})?",
        "true|false",
    )
    for good in ("VECTAPILOT_DB_POOL_SIZE=999999", f"{t.GUARD_BUDGET}=1234.56"):
        name = good.split("=")[0]
        lines = [x for x in STAGING_TEMPLATE.decode().splitlines() if not x.startswith(name)]
        parse_template(("\n".join([*lines, good]) + "\n").encode(), environment="staging")


@pytest.mark.parametrize("key", [t.WIDGET_TURN_BOUND, "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN"])
@pytest.mark.parametrize("value", ["nan", "inf", "65.0", "1e2"])
def test_a_spec_number_that_is_not_whole_is_never_judged_as_one(key: str, value: str) -> None:
    # zara's S3: float('nan') compares false with everything, so every bound check would pass.
    doc = staging_document(filled=True)
    env(doc, "api", key)["value"] = value
    found = [p for p in problems_of(doc) if p.startswith("specs.widget.api: ")]
    assert any(f"{key} must be set" in p or f"and {key} are set" in p for p in found), found


@pytest.mark.parametrize("value", ["nan", "16.0", "inf"])
def test_a_connection_limit_that_is_not_whole_is_refused(value: str) -> None:
    doc = staging_document(filled=True)
    env(doc, "release", "VECTAPILOT_APP_CONNECTION_LIMIT")["value"] = value
    assert (
        "specs.widget.release: VECTAPILOT_APP_CONNECTION_LIMIT and VECTAPILOT_DB_CONNECTION_BUDGET"
        " must be set" in problems_of(doc)
    )


def test_a_secret_slot_given_a_value_or_a_url_as_plain_text_is_refused() -> None:
    doc = staging_document(filled=True)
    env(doc, "api", "VECTAPILOT_DATABASE_URL")["value"] = "EV[1:abc]"
    env(doc, "api", "VECTAPILOT_TRACE_STORE", "staff")["value"] = "EV[1:abc]"
    env(doc, "api", "VECTAPILOT_UI_DIR", "staff")["value"] = "https://u.example/x"
    component(doc, "purge")["envs"].append(
        {
            "key": "VECTAPILOT_X",
            "value": "postgresql://vectapilot_purge:pw@db.example:25060/v",
            "scope": "RUN_TIME",
            "type": "GENERAL",
        }
    )
    component(doc, "release")["envs"].append(
        {"key": "VECTAPILOT_Y_TOKEN", "value": "abc", "scope": "RUN_TIME", "type": "GENERAL"}
    )
    found = problems_of(doc)
    assert (
        "specs.widget.api: VECTAPILOT_DATABASE_URL is a SECRET slot and must carry no value"
        " (D-d (a))" in found
    )
    assert (
        "specs.staff.api: VECTAPILOT_TRACE_STORE's value is not plain text (no '@', space, quote"
        " or binding)" in found
    )
    assert (
        "specs.staff.api: VECTAPILOT_UI_DIR's value is a URL; only ${APP_URL} may name one" in found
    )
    assert (
        "specs.widget.purge: VECTAPILOT_X's value is not plain text (no '@', space, quote or"
        " binding)" in found
    )
    assert (
        "specs.widget.release: VECTAPILOT_Y_TOKEN looks like a secret and must be a SECRET slot"
        " (D-d (a))" in found
    )
    assert not [p for p in found if "pw@" in p or "abc" in p]


# ── Static checks: URLs, flags, images, jobs (the plan's PR 14 list) ───────────────────────────


@pytest.mark.parametrize(
    "key",
    [
        "VECTAPILOT_MIGRATION_DATABASE_URL",
        "VECTAPILOT_PURGE_DATABASE_URL",
        "VECTAPILOT_RESTORED_DATABASE_URL",
        "vectapilot_migration_database_url",
    ],
)
@pytest.mark.parametrize("surface", ["widget", "staff"])
def test_no_service_carries_the_owners_purge_or_restored_url(key: str, surface: str) -> None:
    doc = staging_document(filled=True)
    component(doc, "api", surface)["envs"].append(
        {"key": key, "scope": "RUN_TIME", "type": "SECRET"}
    )
    found = problems_of(doc)
    assert f"specs.{surface}.api: {key} must not be in a service component (R5, ledger N7)" in found


@pytest.mark.parametrize(
    ("job", "key"),
    [
        ("purge", "VECTAPILOT_DATABASE_URL"),
        ("purge", "VECTAPILOT_MIGRATION_DATABASE_URL"),
        ("release", "VECTAPILOT_RESTORED_DATABASE_URL"),
    ],
)
def test_jobs_hold_only_their_own_urls(job: str, key: str) -> None:
    doc = staging_document(filled=True)
    component(doc, job)["envs"].append({"key": key, "scope": "RUN_TIME", "type": "SECRET"})
    found = problems_of(doc)
    assert f"specs.widget.{job}: {key} must not be in a {job} component (R5, ledger N7)" in found


def test_the_slots_are_exactly_each_components_and_the_owner_url_is_the_release_jobs_alone() -> (
    None
):
    doc = staging_document()
    slots = {
        (label, c["name"]): [e["key"] for e in appspec._entries(c) if e["type"] == "SECRET"]
        for label, _s, c, _k in appspec.components(doc)
    }
    assert slots[("specs.widget", "api")] == ["VECTAPILOT_DATABASE_URL", "VECTAPILOT_REDIS_URL"]
    assert slots[("specs.staff", "api")] == ["VECTAPILOT_DATABASE_URL", "VECTAPILOT_REDIS_URL"]
    assert slots[("specs.widget", "release")] == [
        "VECTAPILOT_MIGRATION_DATABASE_URL",
        "VECTAPILOT_DATABASE_URL",
        "VECTAPILOT_PURGE_DATABASE_URL",
    ]
    assert slots[("specs.widget", "purge")] == ["VECTAPILOT_PURGE_DATABASE_URL"]
    # Dropping a slot is refused too (the release job could not provision).
    component(doc, "release")["envs"] = [
        e for e in component(doc, "release")["envs"] if e["key"] != "VECTAPILOT_PURGE_DATABASE_URL"
    ]
    assert any("its SECRET slots must be exactly" in p for p in problems_of(doc))


def test_no_app_is_bound_to_a_database_or_sets_app_level_variables() -> None:
    for key, value in [
        ("databases", [{"name": "db", "engine": "PG", "cluster_name": "c", "production": True}]),
        ("envs", [{"key": "VECTAPILOT_X", "value": "1", "scope": "RUN_TIME", "type": "GENERAL"}]),
        ("domains", [{"domain": "example.com"}]),
    ]:
        doc = staging_document(filled=True)
        doc["specs"]["staff"][key] = value
        assert (
            f"specs.staff: {key} is not a field this app may set (R5: no database binding)"
            in problems_of(doc)
        )


def test_a_database_binding_in_a_value_is_refused() -> None:
    doc = staging_document(filled=True)
    env(doc, "api", "VECTAPILOT_TRACE_STORE")["value"] = "${db.DATABASE_URL}"
    assert any("VECTAPILOT_TRACE_STORE's value is not plain text" in p for p in problems_of(doc))


PLAN_FLAGS: Final = (
    "--forwarded-allow-ips",
    "--uds",
    "--fd",
    "--no-proxy-headers",
    "--timeout-graceful-shutdown",
    "--workers",
)
"""The plan's PR 14 list, written out here (not read from the module), plus one process per
container: a flag dropped from `FORBIDDEN_FLAGS` must fail a test, not lose its case."""


def test_the_forbidden_flags_hold_every_flag_the_plan_names() -> None:
    assert set(PLAN_FLAGS) <= set(appspec.FORBIDDEN_FLAGS)


@pytest.mark.parametrize(
    "flag",
    [*PLAN_FLAGS, "--proxy-headers", "--reload", "--env-file", "--workers=2", "--uds=/tmp/s"],
)
@pytest.mark.parametrize("name", ["release", "purge"])
def test_a_job_command_carrying_a_forbidden_flag_is_refused(flag: str, name: str) -> None:
    doc = staging_document(filled=True)
    target = component(doc, name)
    target["run_command"] = f"{target['run_command']} {flag} 1"
    found = problems_of(doc)
    base = flag.split("=")[0]
    assert any(f"specs.widget.{name}: run_command carries {base}" in p for p in found), found


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("purge", "python -P -m vectapilot_api.retention purge --dry-run"),  # zara's Z1
        ("release", "python -P -m vectapilot_api.deploy release --mode deploy --verbose"),
        ("release", "python -m vectapilot_api.deploy release --mode deploy"),  # no -P (N5)
        ("purge", "python -I -m vectapilot_api.retention purge"),
        ("purge", "sh -c 'python -P -m vectapilot_api.retention purge'"),
        ("release", "python -P -m vectapilot_api.deploy release"),
    ],
)
def test_a_job_command_must_be_exactly_its_own(name: str, command: str) -> None:
    doc = staging_document(filled=True)
    component(doc, name)["run_command"] = command
    found = problems_of(doc)
    assert any(f"specs.widget.{name}: run_command must be exactly" in p for p in found), found


def test_the_jobs_run_python_without_the_working_directory_on_its_path() -> None:
    # zara's N5: -P, so no file in a working directory can shadow a module.
    assert appspec.PURGE_COMMAND == "python -P -m vectapilot_api.retention purge"
    assert appspec.RELEASE_COMMANDS == {
        "deploy": "python -P -m vectapilot_api.deploy release --mode deploy",
        "rollback": "python -P -m vectapilot_api.deploy release --mode rollback",
    }


def test_services_run_the_images_exec_form_cmd_and_carry_no_run_command() -> None:
    # Q3 (a), zara's S5: uvicorn is the container's process and gets SIGTERM itself.
    dockerfile = (REPO_ROOT / "apps/api/Dockerfile.deploy").read_text("utf-8")
    [cmd] = re.findall(r"^CMD (\[.*\])$", dockerfile, re.MULTILINE)
    assert tuple(json.loads(cmd)) == appspec.IMAGE_CMD
    assert appspec.IMAGE_CMD == (
        "uvicorn",
        "--factory",
        "vectapilot_api.main:create_app",
        "--host",
        "0.0.0.0",  # noqa: S104 (the image's CMD, compared)
        "--port",
        "8000",
    )
    assert not re.search(r"^ENTRYPOINT", dockerfile, re.MULTILINE)
    assert f"EXPOSE {appspec.HTTP_PORT}" in dockerfile
    flags = [x for x in appspec.IMAGE_CMD for f in appspec.FORBIDDEN_FLAGS if x.startswith(f)]
    assert flags == []
    doc = staging_document(filled=True)
    services = [c for _l, _s, c, kind in appspec.components(doc) if kind == "service"]
    assert len(services) == 3
    assert not [c for c in services if "run_command" in c]


@pytest.mark.parametrize("surface", ["widget", "staff"])
@pytest.mark.parametrize(
    "command", [" ".join(appspec.IMAGE_CMD), "sh -c 'exec uvicorn --factory x'", ""]
)
def test_a_service_given_a_run_command_is_refused(surface: str, command: str) -> None:
    doc = staging_document(filled=True)
    component(doc, "api", surface)["run_command"] = command
    assert (
        f"specs.{surface}.api: a service must carry no run_command: it runs the image's exec-form"
        " CMD, which gets the platform's SIGTERM itself (Q3 (a), zara's S5)" in problems_of(doc)
    )


@pytest.mark.parametrize(
    "key",
    [
        "HOME",
        "WEB_CONCURRENCY",
        "UVICORN_FORWARDED_ALLOW_IPS",
        "UVICORN_UDS",
        "SSL_CERT_FILE",
        "PGSSLMODE",
        "PYTHONPATH",
    ],
)
def test_a_process_variable_outside_the_allowlist_is_refused(key: str) -> None:
    doc = staging_document(filled=True)
    component(doc, "api", "staff")["envs"].append(
        {"key": key, "value": "1", "scope": "RUN_TIME", "type": "GENERAL"}
    )
    assert (
        f"specs.staff.api: {key} is not a name a service component may hold (D-c (a) allowlist)"
        in problems_of(doc)
    )


def test_jobs_may_not_hold_the_services_process_variables() -> None:
    doc = staging_document(filled=True)
    component(doc, "purge")["envs"].append(
        {"key": "FORWARDED_ALLOW_IPS", "value": TEST_PROXY, "scope": "RUN_TIME", "type": "GENERAL"}
    )
    assert any("FORWARDED_ALLOW_IPS is not a name a purge component" in p for p in problems_of(doc))


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda i: i.update(tag="latest"), "image must name registry_type, registry, repository"),
        (lambda i: (i.pop("digest"), i.update(tag="abc")), "image must name registry_type"),
        (lambda i: i.update(digest="sha256:" + "A" * 64), "image.digest must be sha256:"),
        (lambda i: i.update(digest="latest"), "image.digest must be sha256:"),
        (lambda i: i.update(registry_type="DOCKER_HUB"), "image must be the facts file's GHCR"),
        (lambda i: i.update(repository="other"), "image must be the facts file's GHCR"),
    ],
)
def test_an_image_by_tag_or_from_elsewhere_is_refused(
    change: Callable[[Doc], object], problem: str
) -> None:
    doc = staging_document(filled=True)
    image = dict(component(doc, "release")["image"])
    change(image)
    component(doc, "release")["image"] = image
    found = problems_of(doc)
    assert any(p.startswith("specs.widget.release: ") and problem in p for p in found), found
    assert "every component must run the same image (one digest per deploy)" in found


def test_render_refuses_a_digest_that_is_not_one() -> None:
    with pytest.raises(appspec.RenderError, match="sha256: and 64 lowercase hex"):
        appspec.render_document(staging_template(), staging_facts(), digest="latest")
    real = "sha256:" + "ab" * 32
    doc = appspec.render_document(staging_template(), staging_facts(), digest=real)
    assert {c["image"]["digest"] for _l, _s, c, _k in appspec.components(doc)} == {real}  # type: ignore[index]
    assert appspec.is_placeholder_digest(appspec.PLACEHOLDER_DIGEST)
    assert not appspec.is_placeholder_digest(real)


def test_one_release_job_in_the_widget_app_only() -> None:
    doc = staging_document(filled=True)
    doc["specs"]["staff"]["jobs"] = [component(doc, "release")]
    found = problems_of(doc)
    assert "specs.staff: its jobs must be exactly [] (D7 (a), D13 (a))" in found
    assert "exactly one PRE_DEPLOY job across both apps (two would race, D7 (a))" in found


def test_the_release_and_purge_jobs_have_their_kinds_and_commands() -> None:
    doc = staging_document(filled=True)
    assert component(doc, "release")["kind"] == "PRE_DEPLOY"
    assert component(doc, "release")["run_command"] == appspec.RELEASE_COMMANDS["deploy"]
    assert (
        component(doc, "release", group="rollback_specs")["run_command"]
        == (appspec.RELEASE_COMMANDS["rollback"])
    )
    assert component(doc, "purge")["kind"] == "SCHEDULED"
    assert component(doc, "purge")["schedule"] == {"cron": "0 3 * * *", "time_zone": "Asia/Kolkata"}
    component(doc, "release")["kind"] = "POST_DEPLOY"
    component(doc, "purge")["kind"] = "PRE_DEPLOY"
    found = problems_of(doc)
    assert "specs.widget.release: kind must be PRE_DEPLOY (D-e (a))" in found
    assert "specs.widget.purge: kind must be SCHEDULED with a schedule (D13 (a))" in found


def test_the_rollback_spec_runs_the_rollback_command() -> None:
    doc = staging_document(filled=True)
    component(doc, "release", group="rollback_specs")["run_command"] = appspec.RELEASE_COMMANDS[
        "deploy"
    ]
    assert any(
        p.startswith("rollback_specs.widget.release: run_command must be exactly")
        for p in problems_of(doc)
    )


def test_the_release_job_carries_the_apis_embedding_settings_and_corpus() -> None:
    doc = staging_document()
    release = {e["key"]: e.get("value") for e in component(doc, "release")["envs"]}
    service = {e["key"]: e.get("value") for e in component(doc, "api")["envs"]}
    for key in (*t.EMBEDDING_NAMES, "VECTAPILOT_CORPUS_DIR", "VECTAPILOT_DATABASE_CA_SHA256"):
        assert release[key] == service[key], key
    assert release["VECTAPILOT_APP_CONNECTION_LIMIT"] == "16"
    assert "VECTAPILOT_APP_CONNECTION_LIMIT" not in service
    assert "VECTAPILOT_STAFF_PUBLIC_ORIGIN" not in {**release, **service}


def test_the_purge_job_reads_the_images_folders_and_never_another_url() -> None:
    doc = staging_document()
    purge = {e["key"]: e.get("value") for e in component(doc, "purge")["envs"]}
    assert purge["VECTAPILOT_CORPUS_DIR"] == "/app/data/sample"
    assert purge["VECTAPILOT_RETENTION_CONFIG_DIR"] == "/app/data/retention"
    assert component(doc, "purge")["run_command"] == "python -P -m vectapilot_api.retention purge"
    assert [k for k in purge if k.endswith("_URL")] == ["VECTAPILOT_PURGE_DATABASE_URL"]


# ── Timings, health and connections ─────────────────────────────────────────────────────────────


def test_health_checks_use_healthz_on_the_services_port() -> None:
    doc = staging_document(filled=True)
    api = component(doc, "api")
    assert api["health_check"]["http_path"] == "/healthz"
    assert api["liveness_health_check"]["http_path"] == "/healthz"
    api["health_check"]["http_path"] = "/readyz"
    api["liveness_health_check"]["port"] = 8080
    found = problems_of(doc)
    assert "specs.widget.api: health_check.http_path must be /healthz (D14 (a))" in found
    assert "specs.widget.api: liveness_health_check.port must be 8000" in found


def test_graceful_shutdown_must_fit_under_the_grace_with_the_reserve() -> None:
    doc = staging_document(filled=True)
    env(doc, "api", "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN")["value"] = "81"  # 81 + 10 > 90
    assert any("must fit under termination.grace_period_seconds" in p for p in problems_of(doc))
    env(doc, "api", "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN")["value"] = "80"
    assert not [p for p in problems_of(doc) if "grace" in p]


def test_graceful_shutdown_must_cover_a_turn_in_flight() -> None:
    doc = staging_document(filled=True)
    env(doc, "api", "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN")["value"] = "64"  # < 60 + 5
    assert any(
        "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN must be at least VECTAPILOT_WIDGET_TURN_BOUND_SECONDS"
        in p
        for p in problems_of(doc)
    )


def test_the_request_path_must_stay_below_the_platforms_timeout() -> None:
    doc = staging_document(filled=True)
    facts = staging_facts(
        filled_facts_text().replace("request_timeout_seconds = 100", "request_timeout_seconds = 65")
    )
    found = appspec.spec_problems(doc, staging_template(), facts)
    assert (
        "specs.widget.api: the platform's request timeout must be above"
        " VECTAPILOT_WIDGET_TURN_BOUND_SECONDS + 5 s (D14 (a), ledger A7)" in found
    )


def test_instances_must_add_up_to_the_declared_api_instances() -> None:
    doc = staging_document(filled=True)
    component(doc, "api", "staff")["instance_count"] = 2
    assert (
        "the services' instance counts must add up to VECTAPILOT_DB_API_INSTANCES (D16 (a))"
        in problems_of(doc)
    )


@pytest.mark.parametrize(
    ("limit", "rule"),
    [
        ("15", "at least VECTAPILOT_DB_CONNECTION_BUDGET + 2"),
        ("20", "VECTAPILOT_APP_CONNECTION_LIMIT + 3 (the purge role's limit 2 and one owner"),
    ],
)
def test_the_app_roles_connection_limit_stays_in_its_bounds(limit: str, rule: str) -> None:
    doc = staging_document(filled=True)
    env(doc, "release", "VECTAPILOT_APP_CONNECTION_LIMIT")["value"] = limit
    assert any(rule in p for p in problems_of(doc)), problems_of(doc)


def test_the_limit_plus_the_purge_role_and_the_owner_may_fill_the_node_exactly() -> None:
    # zara's N1: 19 + 2 (the purge role) + 1 (the owner) = 22, the node's backend connections.
    doc = staging_document(filled=True)
    env(doc, "release", "VECTAPILOT_APP_CONNECTION_LIMIT")["value"] = "19"
    assert problems_of(doc) == []
    default = MigrationSettings.model_fields["purge_connection_limit"].default
    assert default == appspec.PURGE_ROLE_CONNECTIONS
    assert appspec.OWNER_CONNECTIONS == 1


def test_ingress_routes_everything_to_the_one_service() -> None:
    doc = staging_document(filled=True)
    doc["specs"]["widget"]["ingress"]["rules"][0]["match"]["path"]["prefix"] = "/v1"
    assert "specs.widget: ingress must route / to 'api' only" in problems_of(doc)


ZARA_FIELDS: Final = {
    "log_destinations": [{"name": "x", "logtail": {"token": "fake-token-123"}}],
    "internal_ports": [9000],
    "cors": {"allow_origins": [{"regex": ".*"}], "allow_credentials": True},
    "routes": [{"path": "/"}],
    "source_dir": "apps/api",
}
"""zara's component_fields probe (made-up values)."""


@pytest.mark.parametrize("field", sorted(ZARA_FIELDS))
@pytest.mark.parametrize(
    ("name", "surface", "kind"),
    [("api", "staff", "service"), ("release", "widget", "release"), ("purge", "widget", "purge")],
)
def test_a_component_field_outside_its_exact_set_is_refused(
    field: str, name: str, surface: str, kind: str
) -> None:
    # zara's S4: a field the renderer never writes could carry anything (a log token, CORS).
    doc = staging_document(filled=True)
    component(doc, name, surface)[field] = ZARA_FIELDS[field]
    found = problems_of(doc)
    assert (
        f"specs.{surface}.{name}: {field} is not a field a {kind} component may set (S4)" in found
    )
    assert "fake-token-123" not in "\n".join(found)


@pytest.mark.parametrize(
    ("name", "field"),
    [("api", "termination"), ("api", "liveness_health_check"), ("purge", "schedule")],
)
def test_a_component_missing_a_field_is_refused(name: str, field: str) -> None:
    doc = staging_document(filled=True)
    del component(doc, name)[field]
    assert f"specs.widget.{name}: {field} must be set" in problems_of(doc)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda d: component(d, "api")["health_check"].update(extra=1),
            "specs.widget.api: health_check must be exactly the facts file's fields and numbers",
        ),
        (
            lambda d: component(d, "api")["liveness_health_check"].update(success_threshold=True),
            "specs.widget.api: liveness_health_check must be exactly the facts file's fields",
        ),
        (
            lambda d: component(d, "api")["termination"].update(drain_seconds=16),
            "specs.widget.api: termination must be exactly the facts file's drain and grace",
        ),
        (
            lambda d: component(d, "api", "staff")["termination"].update(extra=1),
            "specs.staff.api: termination must be exactly the facts file's drain and grace",
        ),
        (
            lambda d: component(d, "api")["termination"].update(grace_period_seconds=90.0),
            "specs.widget.api: termination must be exactly the facts file's drain and grace",
        ),
        (
            lambda d: component(d, "release")["termination"].update(drain_seconds=5),
            "specs.widget.release: termination must be exactly the facts file's grace",
        ),
        (
            lambda d: component(d, "purge")["schedule"].update(cron="0 4 * * *"),
            "specs.widget.purge: schedule must be the facts file's cron and time zone",
        ),
        (
            lambda d: component(d, "purge").update(instance_count=2),
            "specs.widget.purge: instance_count must be 1",
        ),
        (
            lambda d: component(d, "release").update(instance_count=True),
            "specs.widget.release: instance_count must be 1",
        ),
        (
            lambda d: component(d, "api", "staff").update(instance_count=True),
            "specs.staff.api: instance_count must be the facts file's",
        ),
        (
            lambda d: component(d, "api").update(http_port=8000.0),
            "specs.widget.api: http_port must be 8000, the image's --port",
        ),
        (
            lambda d: component(d, "release").update(instance_size_slug="apps-d-8vcpu-32gb"),
            "specs.widget.release: instance_size_slug must be the facts file's",
        ),
        (
            lambda d: d["specs"]["staff"].update(alerts=[]),
            "specs.staff: alerts must be exactly [{'rule': 'DEPLOYMENT_FAILED'}] [proposal]",
        ),
        (
            lambda d: d["specs"]["widget"]["ingress"].update(domains=["x"]),
            "specs.widget: ingress must route / to 'api' only",
        ),
    ],
)
def test_nested_objects_must_be_exactly_the_facts_files(
    change: Callable[[Doc], object], problem: str
) -> None:
    doc = staging_document(filled=True)
    change(doc)
    found = problems_of(doc)
    assert any(p.startswith(problem) for p in found), found


# ── What PR 14d sends (`app_problems(..., sent=True)`, zara's S4 and S7) ─────────────────────────

REAL_DIGEST: Final = "sha256:" + "ab" * 32


def sent_body(surface: str = "widget", *, fill: str = "EV[1:made-up]") -> Doc:
    doc = appspec.render_document(
        staging_template(), staging_facts(filled_facts_text()), digest=REAL_DIGEST
    )
    specs: Doc = doc["specs"]  # type: ignore[assignment]
    body: Doc = copy.deepcopy(specs[surface])
    for c in [*body["services"], *body.get("jobs", [])]:
        for entry in c["envs"]:
            if entry["type"] == "SECRET":
                entry["value"] = fill
    return body


def sent_problems(body: Doc, surface: str = "widget") -> list[str]:
    return appspec.app_problems(
        f"sent.{surface}",
        body,
        surface=surface,
        mode="deploy",
        template=staging_template(),
        facts=staging_facts(filled_facts_text()),
        sent=True,
    )


@pytest.mark.parametrize("surface", ["widget", "staff"])
def test_the_body_pr_14d_sends_passes_with_every_slot_filled(surface: str) -> None:
    assert sent_problems(sent_body(surface), surface) == []
    # The same body is refused as a golden (a slot must carry no value there).
    golden = appspec.app_problems(
        "golden",
        sent_body(surface),
        surface=surface,
        mode="deploy",
        template=staging_template(),
        facts=staging_facts(filled_facts_text()),
    )
    assert any("is a SECRET slot and must carry no value" in p for p in golden)


def test_a_sent_slot_left_empty_or_missing_is_refused() -> None:
    found = sent_problems(sent_body(fill=""))
    assert (
        "sent.widget.api: VECTAPILOT_DATABASE_URL is a SECRET slot and must carry the live spec's"
        " encrypted value (PR 14d, D-d (a))" in found
    )
    body = sent_body()
    [slot] = [e for e in body["jobs"][1]["envs"] if e["type"] == "SECRET"]
    del slot["value"]
    found = sent_problems(body)
    assert any(
        p.startswith("sent.widget.purge: VECTAPILOT_PURGE_DATABASE_URL is a SECRET") for p in found
    )


def test_a_sent_body_with_the_placeholder_digest_is_refused() -> None:
    body = sent_body("staff")
    body["services"][0]["image"]["digest"] = appspec.PLACEHOLDER_DIGEST
    assert sent_problems(body, "staff") == [
        "sent.staff.api: image.digest is the golden's placeholder (PR 14d sets CI's record)"
    ]


def test_a_sent_body_gets_every_other_check_too() -> None:
    body = sent_body()
    body["services"][0]["run_command"] = " ".join(appspec.IMAGE_CMD)
    body["envs"] = [
        {"key": "VECTAPILOT_MIGRATION_DATABASE_URL", "scope": "RUN_TIME", "type": "SECRET"}
    ]
    found = sent_problems(body)
    assert "sent.widget: envs is not a field this app may set (R5: no database binding)" in found
    assert any(p.startswith("sent.widget.api: a service must carry no run_command") for p in found)
    assert "made-up" not in "\n".join(found)


# ── The facts file ──────────────────────────────────────────────────────────────────────────────


def test_the_committed_facts_parse_with_two_values_left_for_the_day() -> None:
    facts = staging_facts()
    assert facts.unresolved == ("platform.request_timeout_seconds", "process.FORWARDED_ALLOW_IPS")
    assert facts.region == "blr"
    assert facts.pgsslrootcert.startswith("/app/")
    filled = staging_facts(filled_facts_text())
    assert filled.unresolved == ()
    assert filled.forwarded_allow_ips == TEST_PROXY


MARKER: Final = "hunter2"


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "*"', "process.FORWARDED_ALLOW_IPS"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "0.0.0.0/0"', "is refused by proxy.py"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "::/0"', "is refused by proxy.py"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "127.0.0.1"', "is refused by proxy.py"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "10.0.0.0/8, ::1"', "without spaces"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "10.0.0.0/33"', "proxy.py"),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "proxy.example"', "process.FORWARDED"),
        ('FORWARDED_ALLOW_IPS = ""', "FORWARDED_ALLOW_IPS = 10", "process.FORWARDED_ALLOW_IPS"),
        # zara's Z2 and S1: every entry of a comma list reaches proxy.py, not the first alone.
        (
            'FORWARDED_ALLOW_IPS = ""',
            'FORWARDED_ALLOW_IPS = "10.244.0.0/16,0.0.0.0/0"',
            "is refused by proxy.py: FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must not",
        ),
        (
            'FORWARDED_ALLOW_IPS = ""',
            'FORWARDED_ALLOW_IPS = "10.244.0.0/16,10.0.0.1/8"',
            "is refused by proxy.py: FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must list",
        ),
        (
            'FORWARDED_ALLOW_IPS = ""',
            'FORWARDED_ALLOW_IPS = "0.0.0.0/1,128.0.0.0/1"',
            "is refused by proxy.py: FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must name"
            " the platform's proxy narrowly",
        ),
        (
            'FORWARDED_ALLOW_IPS = ""',
            'FORWARDED_ALLOW_IPS = "10.244.0.0/16,10.0.0.0/15"',
            "must name the platform's proxy narrowly",
        ),
        ('FORWARDED_ALLOW_IPS = ""', 'FORWARDED_ALLOW_IPS = "fd00::/47"', "proxy narrowly"),
        ('PGSSLROOTCERT = "/app/certs/database-ca.pem"', 'PGSSLROOTCERT = "certs/ca.pem"', "N11"),
        ('PGSSLROOTCERT = "/app/certs/database-ca.pem"', 'PGSSLROOTCERT = "/tmp/ca.pem"', "N11"),
        (
            'PGSSLROOTCERT = "/app/certs/database-ca.pem"',
            'PGSSLROOTCERT = "/app/../etc/ca"',
            "'..'",
        ),
        ('PGSSLROOTCERT = "/app/certs/database-ca.pem"', 'PGSSLROOTCERT = "/app/certs/"', "'/'"),
        ('PGSSLROOTCERT = "/app/certs/database-ca.pem"', 'PGSSLROOTCERT = "/app//ca.pem"', "'//'"),
        (
            "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = 65",
            "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = true",
            "whole number",
        ),
        (
            "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = 65",
            'UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = "65"',
            "whole number",
        ),
        (
            "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = 65",
            "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN = 0",
            "between 1 and 600",
        ),
        ('region = "blr"', 'region = "sgp"', "D1 (a)"),
        ('region = "blr"', 'region = "mum"', "AppSpec.region enum"),
        (
            'instance_size_slug = "apps-s-1vcpu-0.5gb"',
            'instance_size_slug = "basic-xxs"',
            "current instance size",
        ),
        ("drain_seconds = 15", "drain_seconds = 111", "between 1 and 110"),
        ("grace_period_seconds = 90", "grace_period_seconds = 601", "between 1 and 600"),
        ('request_timeout_seconds = ""', "request_timeout_seconds = 0", "between 1 and 3600"),
        ('cron = "0 3 * * *"', 'cron = "*/15 * * * *"', "daily schedule"),
        ('cron = "0 3 * * *"', 'cron = "0 24 * * *"', "an hour 0-23"),
        ('time_zone = "Asia/Kolkata"', 'time_zone = "IST; rm"', "UTC or an Area/City"),
        ('time_zone = "Asia/Kolkata"', 'time_zone = "Asia/Kolkatta"', "IANA time zone"),  # N9
        ('time_zone = "Asia/Kolkata"', 'time_zone = "Mars/Olympus_Mons"', "IANA time zone"),
        ('registry = "sheshasaigoud"', f'registry = "u:{MARKER}@ghcr.io"', "lowercase GitHub"),
        ('registry = "sheshasaigoud"', 'registry = "SheshasaiGoud"', "lowercase GitHub"),
        ('repository = "vectapilot-api"', f'repository = "{MARKER}@x"', "lowercase repository"),
        ('schema = "vectapilot.deploy-facts/1"', 'schema = "other/1"', "schema must be"),
        ('environment = "staging"', 'environment = "production"', "this file's environment"),
        (
            "timeout_seconds = 2\nsuccess_threshold = 1\nfailure_threshold = 6\n\n[service.l",
            "timeout_seconds = 10\nsuccess_threshold = 1\nfailure_threshold = 6\n\n[service.l",
            "below period_seconds",
        ),
        ("[purge]\n", '[purge]\npassword = "x"\n', "purge.password is not a key"),
        ("[release]\n", "", "[release] must be a table"),
        ("database_backend_connections = 22\n", "", "database_backend_connections is missing"),
        ('region = "blr"', 'region = "blr"\nregion = "blr"', "not valid TOML"),
    ],
)
def test_facts_breaking_a_rule_are_refused_without_their_value(
    old: str, new: str, problem: str
) -> None:
    assert old in STAGING_FACTS
    with pytest.raises(FactsError) as refused:
        staging_facts(STAGING_FACTS.replace(old, new, 1))
    text = "\n".join(refused.value.problems)
    assert problem in text, text
    assert MARKER not in text
    assert all(p.startswith("deploy/spec/staging.facts.toml") for p in refused.value.problems)


def test_facts_accept_a_proxy_list_of_addresses_and_networks() -> None:
    value = "10.1.2.3,10.244.0.0/16,fd00::/48"
    facts = staging_facts(
        STAGING_FACTS.replace('FORWARDED_ALLOW_IPS = ""', f'FORWARDED_ALLOW_IPS = "{value}"')
    )
    assert facts.forwarded_allow_ips == value
    doc = appspec.render_document(staging_template(), facts)
    assert {
        e["value"] for e in component(doc, "api")["envs"] if e["key"] == "FORWARDED_ALLOW_IPS"
    } == {value}


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/Argentina/Buenos_Aires"])
def test_facts_accept_an_iana_time_zone(zone: str) -> None:
    facts = staging_facts(STAGING_FACTS.replace('"Asia/Kolkata"', f'"{zone}"'))
    assert facts.purge_time_zone == zone


def test_facts_that_are_not_utf8_or_too_large_are_refused() -> None:
    with pytest.raises(FactsError, match="not UTF-8"):
        parse_facts(b"\xff", environment="staging")
    with pytest.raises(FactsError, match="larger than"):
        parse_facts(b"#" * 70_000, environment="staging")


def test_the_facts_image_is_the_one_ci_pushes() -> None:
    ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text("utf-8")
    [image] = re.findall(r'IMAGE="ghcr\.io/\$\{OWNER,,\}/([a-z0-9._-]+)"', ci)
    assert staging_facts().repository == image


# ── The template's routing and values ───────────────────────────────────────────────────────────


def test_every_name_a_template_may_hold_reaches_a_decided_set_of_components() -> None:
    assert set(appspec.TEMPLATE_ROUTES) == set(t.ALLOWED_NAMES)


def test_the_templates_limit_and_sizing_names_are_the_settings_deployed_lists() -> None:
    def setting(name: str) -> str:
        return name.removeprefix("VECTAPILOT_").lower()

    limits = {setting(n) for n in (*t.SESSION_LIMIT_NAMES, *t.DEPLOYED_LIMIT_NAMES)}
    assert limits == set(DEPLOYED_LIMITS)
    assert set(DEPLOYED_SIZING) <= {setting(n) for n in t.SIZING_NAMES}
    assert all(setting(n) in Settings.model_fields for n in t.SIZING_NAMES)
    assert setting(t.WIDGET_TURN_BOUND) in Settings.model_fields
    assert setting(t.HEALTH_ACKNOWLEDGED) in Settings.model_fields


TIGHTER: Final = {
    **{name: operator.le for name in (*t.SESSION_LIMIT_NAMES, *t.DEPLOYED_LIMIT_NAMES)},
    t.WIDGET_TURN_BOUND: operator.le,
}
"""zara's N8: which way each staging value may differ from its Settings default. Every one is a
ceiling (a rate, a day's budget, an idle window, a turn's bound), so tighter is smaller."""


def test_the_staging_limits_are_never_looser_than_the_settings_defaults() -> None:
    values = staging_template().values
    fields = Settings.model_fields
    assert set(TIGHTER) == {*t.SESSION_LIMIT_NAMES, *t.DEPLOYED_LIMIT_NAMES, t.WIDGET_TURN_BOUND}
    for name, tighter in TIGHTER.items():
        default = fields[name.removeprefix("VECTAPILOT_").lower()].default
        assert tighter(type(default)(values[name]), default), name


def test_a_template_name_without_a_route_cannot_render(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = {k: v for k, v in appspec.TEMPLATE_ROUTES.items() if k != t.WIDGET_TURN_BOUND}
    monkeypatch.setattr(appspec, "TEMPLATE_ROUTES", routes)
    with pytest.raises(appspec.RenderError, match="reaches no component"):
        appspec.render_document(staging_template(), staging_facts())


def test_the_surfaces_are_the_settings_surfaces() -> None:
    assert get_args(Surface) == appspec.SURFACES


def test_the_image_layout_is_the_deploy_images() -> None:
    dockerfile = (REPO_ROOT / "apps/api/Dockerfile.deploy").read_text("utf-8")
    destinations = {
        "/app/" + line.split()[-1].removeprefix("./")
        for line in dockerfile.splitlines()
        if line.startswith("COPY ") and line.split()[-1].startswith("./")
    }
    for _name, path in appspec.IMAGE_LAYOUT:
        assert path in destinations, path


def test_uvicorn_reads_the_graceful_shutdown_and_proxy_trust_from_the_environment() -> None:
    # D-c (a): the variables replace flags only because uvicorn's CLI reads UVICORN_<OPTION>.
    command = importlib.import_module("uvicorn.main").main
    assert command.context_settings["auto_envvar_prefix"] == "UVICORN"
    assert "timeout_graceful_shutdown" in {p.name for p in command.params}


# ── What the settings probe sees ────────────────────────────────────────────────────────────────


ROOT: Final = "/nonexistent/vectapilot-plan-ca/database-ca.pem"


def test_the_probe_sees_each_service_with_placeholders_for_slots_and_the_binding() -> None:
    environments = appspec.probe_environments(
        staging_document(), PLACEHOLDERS, HOME, root_cert=ROOT
    )
    assert list(environments) == ["widget", "staff"]
    for surface, environment in environments.items():
        assert environment["VECTAPILOT_SURFACE"] == surface
        assert environment["VECTAPILOT_DATABASE_URL"] == PLACEHOLDERS["VECTAPILOT_DATABASE_URL"]
        assert environment["VECTAPILOT_REDIS_URL"] == PLACEHOLDERS["VECTAPILOT_REDIS_URL"]
        assert environment["VECTAPILOT_PUBLIC_ORIGIN"] == (
            f"https://vectapilot-staging-{surface}.app-url.invalid"
        )
        assert environment["FORWARDED_ALLOW_IPS"] == ""  # on the day: the API reads it as unset
        assert environment["HOME"] == HOME
        assert environment["PGSSLROOTCERT"] == ROOT  # Q4 (a): the plan's copy, not /app/...
        assert "VECTAPILOT_MIGRATION_DATABASE_URL" not in environment


def test_a_slot_without_a_probe_placeholder_is_a_render_error() -> None:
    with pytest.raises(appspec.RenderError, match="no probe placeholder"):
        appspec.probe_environments(staging_document(), {}, HOME, root_cert=ROOT)


def test_the_ca_source_is_a_pem_beside_the_facts_file() -> None:
    assert str(appspec.ca_source_path("staging")) == "deploy/spec/staging.database-ca.pem"


# ── `python -m vectapilot_api.deploy spec` ─────────────────────────────────────────────────────


def test_spec_prints_the_golden() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert (
        main(["spec", "--environment", "staging", "--repo", str(REPO_ROOT)], out=out, err=err) == 0
    )
    assert out.getvalue().encode() == STAGING_GOLDEN
    assert err.getvalue() == ""


def make_inputs(root: Path, facts: str = STAGING_FACTS) -> Path:
    (root / "deploy/env").mkdir(parents=True)
    (root / "deploy/spec").mkdir(parents=True)
    (root / "deploy/env/staging.env").write_bytes(STAGING_TEMPLATE)
    (root / "deploy/spec/staging.facts.toml").write_text(facts, "utf-8")
    return root


def test_spec_write_replaces_the_golden_from_the_working_tree(tmp_path: Path) -> None:
    repo = make_inputs(tmp_path)
    out = io.StringIO()
    code = main(["spec", "--environment", "staging", "--repo", str(repo), "--write"], out=out)
    assert code == 0
    assert out.getvalue() == "deploy spec: wrote deploy/spec/staging.spec.json\n"
    assert (repo / "deploy/spec/staging.spec.json").read_bytes() == STAGING_GOLDEN


def test_spec_write_prints_each_failed_static_check_as_a_warning(tmp_path: Path) -> None:
    # zara's N7: the golden is still written (the plan refuses it), and the reason is visible now.
    repo = make_inputs(tmp_path)
    template = STAGING_TEMPLATE.replace(
        b"VECTAPILOT_DB_API_INSTANCES=2", b"VECTAPILOT_DB_API_INSTANCES=3"
    )
    (repo / "deploy/env/staging.env").write_bytes(template)
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["spec", "--environment", "staging", "--repo", str(repo), "--write"], out=out, err=err
    )
    assert code == 0
    assert err.getvalue() == (
        "deploy spec: warning: the services' instance counts must add up to"
        " VECTAPILOT_DB_API_INSTANCES (D16 (a))\n"
    )
    assert (repo / "deploy/spec/staging.spec.json").exists()


def test_spec_refuses_bad_inputs_naming_every_problem_and_no_value(tmp_path: Path) -> None:
    bad = STAGING_FACTS.replace('registry = "sheshasaigoud"', f'registry = "a:{MARKER}@b"')
    bad = bad.replace("drain_seconds = 15", "drain_seconds = 0")
    repo = make_inputs(tmp_path, bad)
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["spec", "--environment", "staging", "--repo", str(repo), "--write"], out=out, err=err
    )
    assert code == 1
    lines = err.getvalue().splitlines()
    assert len(lines) == 2
    assert all(
        line.startswith("deploy spec: refused: deploy/spec/staging.facts.toml") for line in lines
    )
    assert MARKER not in err.getvalue()
    assert not (repo / "deploy/spec/staging.spec.json").exists()


@pytest.mark.parametrize("environment", ["local", "ci", "prod"])
def test_spec_refuses_an_environment_that_is_not_deployed(environment: str) -> None:
    err = io.StringIO()
    code = main(
        ["spec", "--environment", environment, "--repo", str(REPO_ROOT)], out=io.StringIO(), err=err
    )
    assert code == 1
    assert "is not a deployed environment" in err.getvalue()
