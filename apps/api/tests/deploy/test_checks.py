"""The preflight's decisions without a database (M10 PR 7; D9 (a), D10 (a); ananya M1, M4).

A healthy target first, then each red proof the plan names (pgvector below the floor, a superuser
app role, an owner with BYPASSRLS, a table without FORCE, a normal deploy on a revision the image
does not know, a mutated probe constant, a non-UTF8 database), each as one changed fact.
tests/deploy/test_preflight_db.py repeats the ones a rolled-back transaction can stage on Postgres.
"""

from collections.abc import Sequence
from dataclasses import replace

import pytest

from vectapilot_api.config import DEPLOYED_ENVIRONMENTS, MODEL_STRICT_ENVIRONMENTS
from vectapilot_api.db import marker_comment
from vectapilot_api.deploy import textprobe
from vectapilot_api.deploy.checks import (
    HOLD_CHECK,
    REQUIRED_CONFIGS,
    AppSession,
    DatabaseFacts,
    Finding,
    HoldCount,
    LocaleFacts,
    ModelCount,
    OwnerFacts,
    Relation,
    RoleFacts,
    ServerFacts,
    Status,
    app_revision_finding,
    app_role_finding,
    locale_findings,
    m11_hold_finding,
    marker_finding,
    model_findings,
    owner_findings,
    parse_version,
    probe_findings,
    revision_finding,
    rls_finding,
    server_findings,
    vector_path_finding,
)
from vectapilot_api.deploy.schema import SCHEMA_HEAD, SCHEMA_HISTORY
from vectapilot_api.deploy.textprobe import PROBES
from vectapilot_api.ingestion.language_map import FALLBACK_CONFIG, TEXT_SEARCH_CONFIGS

SERVER = ServerFacts(
    version_num=180006,
    server_encoding="UTF8",
    vector_version="0.8.7",
    vector_schema="public",
    configs=frozenset({"english", "hindi", "simple", "french"}),
)
OWNER = OwnerFacts(
    superuser=False,
    bypassrls=False,
    member_of_privileged=False,
    createrole=True,
    owns_database=True,
    admin_of_app=True,
)
APP = RoleFacts(superuser=False, bypassrls=False, member_of_privileged=False)
SESSION = AppSession(searchable_schemas=("public",), revisions=(SCHEMA_HEAD,))
AT_HEAD = DatabaseFacts(comment=marker_comment("staging"), revisions=(SCHEMA_HEAD,))
FRESH = DatabaseFacts(comment=None, revisions=None)
TABLES = [Relation("chunks", "r", True, True), Relation("documents", "r", True, True)]
OUTPUTS = [(probe.tsvector, probe.tsquery) for probe in PROBES]


def statuses(findings: Sequence[Finding]) -> list[Status]:
    return [finding.status for finding in findings]


def only(findings: Sequence[Finding]) -> Finding:
    [finding] = findings
    return finding


def test_a_healthy_target_has_no_miss() -> None:
    found = [
        *server_findings(SERVER),
        vector_path_finding("public", SESSION, fresh=False, after_migrate=True),
        *probe_findings(OUTPUTS),
        *owner_findings(OWNER, fresh=False, after_migrate=True),
        app_role_finding(APP, fresh=False, after_migrate=True),
        app_revision_finding(SESSION, AT_HEAD, after_migrate=True),
        rls_finding(TABLES, fresh=False, after_migrate=True),
        marker_finding(AT_HEAD, "staging", after_migrate=True),
        revision_finding(AT_HEAD, "deploy", after_migrate=True),
        *model_findings(
            {"b1": ModelCount(total=4, other=0)},
            "production",
            model="m",
            fresh=False,
            after_migrate=True,
        ),
    ]
    assert set(statuses(found)) == {Status.OK}


# ── Server ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("version_num", [170005, 190000, 99999])
def test_another_major_than_18_misses(version_num: int) -> None:
    [version, *_] = server_findings(replace(SERVER, version_num=version_num))
    assert version.status is Status.MISS


@pytest.mark.parametrize("installed", ["0.8.1", "0.7.4", "0.8", "0.5.12"])
def test_red_pgvector_below_the_floor_misses(installed: str) -> None:
    [_, vector, *_] = server_findings(replace(SERVER, vector_version=installed))
    assert (vector.check, vector.status) == ("pgvector", Status.MISS)
    assert "below 0.8.2" in vector.detail


@pytest.mark.parametrize("installed", ["0.8.2", "0.8.10", "0.9.0", "1.0"])
def test_pgvector_at_or_above_the_floor_passes(installed: str) -> None:
    # Compared as numbers: 0.8.10 is above 0.8.2, which a string compare would get wrong.
    [_, vector, *_] = server_findings(replace(SERVER, vector_version=installed))
    assert vector.status is Status.OK


@pytest.mark.parametrize("installed", [None, "0.8.2-dev", "v0.8.2", "", "0..8"])
def test_pgvector_missing_or_unreadable_misses(installed: str | None) -> None:
    [_, vector, *_] = server_findings(replace(SERVER, vector_version=installed))
    assert vector.status is Status.MISS


def test_parse_version_reads_digits_only() -> None:
    assert parse_version("0.8.2") == (0, 8, 2)
    assert parse_version("0.8.2a") is None
    arabic_indic = "\u0660.\u0668.\u0662"  # digits to str.isdigit, but not ASCII
    assert parse_version(arabic_indic) is None


def test_the_required_configs_come_from_the_language_map() -> None:
    assert {*TEXT_SEARCH_CONFIGS.values(), FALLBACK_CONFIG} == REQUIRED_CONFIGS


@pytest.mark.parametrize("missing", sorted(REQUIRED_CONFIGS))
def test_a_missing_text_search_config_misses(missing: str) -> None:
    configs = SERVER.configs - {missing}
    [_, _, found, _] = server_findings(replace(SERVER, configs=configs))
    assert (found.check, found.status) == ("text-search configs", Status.MISS)
    assert repr(missing) in found.detail


@pytest.mark.parametrize("encoding", ["LATIN1", "SQL_ASCII", "utf8", "UTF-8"])
def test_red_a_non_utf8_database_misses(encoding: str) -> None:
    [*_, found] = server_findings(replace(SERVER, server_encoding=encoding))
    assert (found.check, found.status) == ("encoding", Status.MISS)


def test_pgvector_must_be_searchable_by_the_app_role() -> None:
    assert vector_path_finding("public", SESSION, fresh=False, after_migrate=False).status is (
        Status.OK
    )
    assert vector_path_finding("pg_catalog", None, fresh=False, after_migrate=True).status is (
        Status.OK
    )
    elsewhere = vector_path_finding("extensions", SESSION, fresh=False, after_migrate=False)
    assert (elsewhere.status, "lacks USAGE" in elsewhere.detail) == (Status.MISS, True)
    assert vector_path_finding(None, SESSION, fresh=False, after_migrate=False).status is (
        Status.MISS
    )
    no_login = vector_path_finding("public", None, fresh=True, after_migrate=False)
    assert no_login.status is Status.PENDING
    assert vector_path_finding("public", None, fresh=True, after_migrate=True).status is (
        Status.MISS
    )
    assert vector_path_finding("public", None, fresh=False, after_migrate=False).status is (
        Status.MISS
    )


# ── The probe and the locale ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("index", range(len(PROBES)))
@pytest.mark.parametrize("which", [0, 1])
def test_red_one_changed_probe_output_misses_that_probe_only(index: int, which: int) -> None:
    outputs = [list(pair) for pair in OUTPUTS]
    outputs[index][which] += " "
    found = probe_findings([(v, q) for v, q in outputs])

    assert statuses(found) == [Status.MISS if i == index else Status.OK for i in range(len(PROBES))]
    assert ("to_tsvector", "plainto_tsquery")[which] in found[index].detail


def test_red_a_mutated_probe_constant_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    # The constant moves, Postgres' output does not: e.g. कित edited to कितना.
    mutated = replace(PROBES[0], tsvector=PROBES[0].tsvector.replace("'कित'", "'कितना'"))
    monkeypatch.setattr(textprobe, "PROBES", (mutated, *PROBES[1:]))
    monkeypatch.setattr("vectapilot_api.deploy.checks.PROBES", textprobe.PROBES)

    found = probe_findings(OUTPUTS)

    assert statuses(found) == [Status.MISS] + [Status.OK] * (len(PROBES) - 1)


def test_probes_that_did_not_all_run_miss() -> None:
    assert statuses(probe_findings(OUTPUTS[:-1])) == [Status.MISS]


def test_the_probes_cover_the_plans_strings_under_their_configs() -> None:
    assert [(p.config, p.text) for p in PROBES] == [
        ("hindi", textprobe.HINDI_QUESTION),
        ("simple", textprobe.TELUGU_PHRASE),
        ("english", textprobe.CODE_MIXED_PHRASE),
        ("hindi", textprobe.CODE_MIXED_PHRASE),
        ("hindi", textprobe.HINDI_PUNCTUATED),
        ("simple", textprobe.LATIN_CAPITALS),
    ]
    # The bytes ananya measured (U+20B9 rupee, U+0964 danda; precomposed É and é).
    assert textprobe.HINDI_PUNCTUATED.encode("utf-8").hex() == (
        "e0a4b6e0a581e0a4b2e0a58de0a49520e282b935303020e0a4b9e0a588e0a5a420e0a4a0e0a580e0a495"
    )
    assert textprobe.LATIN_CAPITALS.encode("utf-8").hex() == "c38954c38920c3a974c3a9"
    assert len({p.label for p in PROBES}) == len(PROBES)
    # The Hindi probe carries the lexeme test_an_hi_chunk_gets_hindi matches.
    assert "'कित'" in PROBES[0].tsvector


LOCALE = LocaleFacts("c", "en_US.utf8", "en_US.utf8", None, "2.36", "2.36")


@pytest.mark.parametrize(
    "locale",
    [LOCALE, replace(LOCALE, provider="i", ctype="und", locale="und-x-icu", collversion="153.1")],
)
def test_the_locale_is_recorded_never_gated(locale: LocaleFacts) -> None:
    if locale.provider == "i":
        locale = replace(locale, actual_collversion=locale.collversion)
    found = locale_findings(locale)
    assert statuses(found) == [Status.INFO, Status.INFO]
    assert f"provider {locale.provider}" in found[0].detail


def test_a_moved_collation_version_warns_to_rebuild_reindex_and_refresh() -> None:
    found = locale_findings(replace(LOCALE, actual_collversion="2.41"))
    assert statuses(found) == [Status.INFO, Status.WARN]
    assert found[1].detail == (
        "datcollversion 2.36, the library reports 2.41: before serving, rebuild tsv, REINDEX the"
        " text indexes, then ALTER DATABASE … REFRESH COLLATION VERSION (PR 16)"
    )


# What a database with LC_CTYPE 'C' gives (ananya's review, B1, measured 2026-12-11 on a scratch
# database; the integration test tests/deploy/test_preflight_db.py reads them live too).
C_CTYPE_TSVECTORS = {
    "hindi with danda and rupee": "'ठीक':4 'शुल्क':1 'है।':3 '₹500':2",
    "non-ascii capitals": "'ÉtÉ':1 'été':2",
}


def test_red_a_c_ctype_database_fails_the_two_locale_probes() -> None:
    # Only the to_tsvector outputs were measured under C; the tsquery is kept as en_US's, so the
    # miss comes from to_tsvector alone.
    outputs = [
        (C_CTYPE_TSVECTORS[p.label], p.tsquery)
        if p.label in C_CTYPE_TSVECTORS
        else (p.tsvector, p.tsquery)
        for p in PROBES
    ]

    found = probe_findings(outputs)

    assert [(f.status, f.detail) for f in found if f.status is not Status.OK] == [
        (Status.MISS, "to_tsvector differ from the constants"),
        (Status.MISS, "to_tsvector differ from the constants"),
    ]
    assert [f.check for f in found if f.status is Status.MISS] == [
        "text-search probe: hindi with danda and rupee (hindi)",
        "text-search probe: non-ascii capitals (simple)",
    ]


def test_a_probe_whose_config_is_missing_misses_by_name_and_the_rest_still_run() -> None:
    # S2: read_probes runs no probe whose config pg_catalog lacks (None here), so a server
    # without `hindi` reports three named misses, never a 42704.
    outputs = [None if p.config == "hindi" else (p.tsvector, p.tsquery) for p in PROBES]

    found = probe_findings(outputs)

    assert [(f.status, f.detail) for f in found] == [
        (Status.MISS, "not run: pg_catalog has no 'hindi' config")
        if p.config == "hindi"
        else (Status.OK, "byte for byte as the constants")
        for p in PROBES
    ]


# ── Roles and tables ─────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"superuser": True}, "is a superuser"),
        ({"bypassrls": True}, "has BYPASSRLS"),
        ({"member_of_privileged": True}, "is a member of a superuser or BYPASSRLS role"),
        ({"createrole": False}, "lacks CREATEROLE"),
        ({"owns_database": False}, "does not own the database"),
    ],
)
def test_red_each_owner_attribute_misses(change: dict[str, bool], problem: str) -> None:
    [owner, _] = owner_findings(replace(OWNER, **change), fresh=False, after_migrate=False)
    assert (owner.check, owner.status, owner.detail) == ("owner role", Status.MISS, problem)


def test_the_owner_must_administer_the_app_role() -> None:
    def admin(value: bool | None, *, fresh: bool = False, after: bool = False) -> Status:
        owner = replace(OWNER, admin_of_app=value)
        return owner_findings(owner, fresh=fresh, after_migrate=after)[1].status

    assert admin(True) is Status.OK
    assert admin(False) is Status.MISS
    assert admin(None) is Status.MISS
    assert admin(None, fresh=True) is Status.PENDING
    assert admin(None, fresh=True, after=True) is Status.MISS


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"superuser": True}, "is a superuser"),
        ({"bypassrls": True}, "has BYPASSRLS"),
        ({"member_of_privileged": True}, "is a member of a superuser or BYPASSRLS role"),
    ],
)
def test_red_an_unsafe_app_role_misses(change: dict[str, bool], problem: str) -> None:
    found = app_role_finding(replace(APP, **change), fresh=False, after_migrate=False)
    assert (found.status, found.detail) == (Status.MISS, problem)


def test_a_missing_app_role_is_pending_only_on_a_first_deploy() -> None:
    assert app_role_finding(None, fresh=True, after_migrate=False).status is Status.PENDING
    assert app_role_finding(None, fresh=True, after_migrate=True).status is Status.MISS
    assert app_role_finding(None, fresh=False, after_migrate=False).status is Status.MISS


@pytest.mark.parametrize(
    ("relation", "problem"),
    [
        (Relation("chunks", "r", True, False), "chunks: not forced"),
        (Relation("chunks", "r", False, True), "chunks: not enabled"),
        (Relation("parts", "p", True, False), "parts: not forced"),
        (Relation("chunk_view", "v", False, False), "chunk_view is not a table (kind 'v')"),
        (Relation("frozen", "m", False, False), "frozen is not a table (kind 'm')"),
    ],
)
def test_red_a_table_without_force_or_another_kind_misses(relation: Relation, problem: str) -> None:
    found = rls_finding([*TABLES, relation], fresh=False, after_migrate=False)
    assert (found.status, found.detail) == (Status.MISS, problem)


def test_no_business_table_is_pending_only_on_a_first_deploy() -> None:
    assert rls_finding([], fresh=True, after_migrate=False).status is Status.PENDING
    assert rls_finding([], fresh=False, after_migrate=False).status is Status.MISS
    assert rls_finding([], fresh=True, after_migrate=True).status is Status.MISS


# ── Revision and marker ──────────────────────────────────────────────────────────────────────

BEHIND = DatabaseFacts(comment=None, revisions=(SCHEMA_HISTORY[-2],))
AHEAD = DatabaseFacts(comment=None, revisions=("9999",))
BRANCHED = DatabaseFacts(comment=None, revisions=(SCHEMA_HEAD, SCHEMA_HISTORY[-2]))


@pytest.mark.parametrize(
    ("facts", "mode", "after", "status"),
    [
        (AT_HEAD, "deploy", False, Status.OK),
        (AT_HEAD, "deploy", True, Status.OK),
        (AT_HEAD, "rollback", False, Status.OK),
        (BEHIND, "deploy", False, Status.OK),  # the upgrade runs next
        (BEHIND, "deploy", True, Status.MISS),
        (BEHIND, "rollback", False, Status.MISS),  # no upgrade: the API would refuse it
        (AHEAD, "deploy", False, Status.MISS),  # red proof: a revision the image does not know
        (AHEAD, "deploy", True, Status.MISS),
        (AHEAD, "rollback", False, Status.OK),  # R4: the rollback case
        (FRESH, "deploy", False, Status.PENDING),
        (FRESH, "deploy", True, Status.MISS),
        (FRESH, "rollback", False, Status.MISS),
        (BRANCHED, "deploy", False, Status.MISS),
        (BRANCHED, "rollback", False, Status.MISS),
    ],
)
def test_the_revision_against_the_images_history(
    facts: DatabaseFacts, mode: str, after: bool, status: Status
) -> None:
    found = revision_finding(facts, mode, after_migrate=after)  # type: ignore[arg-type]
    assert found.status is status


def test_red_a_normal_deploy_on_an_unknown_revision_says_so() -> None:
    found = revision_finding(AHEAD, "deploy", after_migrate=False)
    assert found.detail == (
        f"a revision this image (head {SCHEMA_HEAD}) does not know: a normal deploy refuses"
    )
    assert "9999" not in found.detail  # never the database's value


@pytest.mark.parametrize(
    ("comment", "environment", "fresh", "after", "status"),
    [
        (None, "local", False, False, Status.OK),
        (None, "ci", True, True, Status.OK),
        (marker_comment("staging"), "local", False, False, Status.MISS),
        (marker_comment("staging"), "staging", False, False, Status.OK),
        (marker_comment("production"), "production", False, True, Status.OK),
        (marker_comment("production"), "staging", False, False, Status.MISS),
        (marker_comment("local"), "staging", False, False, Status.MISS),
        (None, "staging", True, False, Status.PENDING),  # a first deploy: provisioning marks it
        (None, "staging", True, True, Status.MISS),
        (None, "production", False, False, Status.MISS),  # a schema but no marker: not ours
        ("someone else's comment", "staging", False, False, Status.MISS),
        ("someone else's comment", "local", False, False, Status.MISS),
        ("", "local", False, False, Status.OK),
    ],
)
def test_the_marker_equals_the_target_environment(
    comment: str | None, environment: str, fresh: bool, after: bool, status: Status
) -> None:
    facts = DatabaseFacts(comment=comment, revisions=None if fresh else (SCHEMA_HEAD,))
    found = marker_finding(facts, environment, after_migrate=after)
    assert found.status is status
    if comment:
        assert comment not in found.detail or comment == marker_comment(environment)


def test_the_app_role_reads_the_revision_through_0014s_grant() -> None:
    unreadable = AppSession(searchable_schemas=("public",), revisions=None)

    assert app_revision_finding(SESSION, AT_HEAD, after_migrate=True).status is Status.OK
    assert app_revision_finding(unreadable, AT_HEAD, after_migrate=False).status is Status.MISS
    assert app_revision_finding(unreadable, BEHIND, after_migrate=False).status is Status.PENDING
    assert app_revision_finding(unreadable, BEHIND, after_migrate=True).status is Status.MISS
    assert app_revision_finding(None, FRESH, after_migrate=False).status is Status.PENDING
    assert app_revision_finding(None, AT_HEAD, after_migrate=False).status is Status.MISS
    # It must read what the owner reads (one table, not a lookalike on its search_path).
    other = AppSession(searchable_schemas=("public",), revisions=("0001",))
    assert app_revision_finding(other, AT_HEAD, after_migrate=False).status is Status.MISS


# ── The embedding model ──────────────────────────────────────────────────────────────────────


def test_the_strict_model_set_is_production_only() -> None:
    assert MODEL_STRICT_ENVIRONMENTS == {"production"} < DEPLOYED_ENVIRONMENTS


@pytest.mark.parametrize(
    ("environment", "status"),
    [("production", Status.MISS), ("staging", Status.WARN), ("local", Status.WARN)],
)
def test_chunks_under_another_model_fail_production_and_warn_elsewhere(
    environment: str, status: Status
) -> None:
    counts = {"b1": ModelCount(total=5, other=0), "b2": ModelCount(total=7, other=3)}
    found = model_findings(counts, environment, model="voyage-4", fresh=False, after_migrate=False)
    assert [(f.status, f.detail) for f in found] == [
        (Status.OK, "b1: all 5 chunk(s) under voyage-4"),
        (status, "b2: 3 of 7 chunk(s) under another model than voyage-4"),
    ]


@pytest.mark.parametrize("environment", ["production", "staging", "local"])
def test_a_business_without_chunks_warns_and_never_passes(environment: str) -> None:
    # S1: "every chunk under the model" would be vacuously true; every search would hand off.
    found = model_findings(
        {"b1": ModelCount(total=0, other=0)},
        environment,
        model="m",
        fresh=False,
        after_migrate=True,
    )
    assert found == [Finding("embedding model", Status.WARN, "b1: no chunks")]


@pytest.mark.parametrize(
    ("environment", "status"), [("production", Status.MISS), ("staging", Status.WARN)]
)
def test_no_manifests_fail_production_and_warn_elsewhere(environment: str, status: Status) -> None:
    unset = model_findings(None, environment, model="m", fresh=False, after_migrate=False)
    empty = model_findings({}, environment, model="m", fresh=False, after_migrate=False)

    assert only(unset) == Finding(
        "embedding model", status, "no corpus manifests to read (VECTAPILOT_CORPUS_DIR)"
    )
    assert only(empty) == Finding(
        "embedding model", status, "the corpus folder holds no business manifest"
    )


def test_the_model_check_waits_for_a_first_deploys_chunks_table() -> None:
    waiting = model_findings({}, "production", model="m", fresh=True, after_migrate=False)
    after = model_findings({}, "production", model="m", fresh=True, after_migrate=True)

    assert (only(waiting).status, only(after).status) == (Status.PENDING, Status.MISS)


# ── The M11 hold (ledger N10, migration 0020) ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("holds", "columns", "fresh", "detail"),
    [
        (None, False, True, "never migrated: no hold can be open"),
        (HoldCount(1, 2), True, True, "never migrated: no hold can be open"),
        (None, False, False, "no hold columns yet (before 0020): none can be open"),
        (None, True, False, "no corpus manifests to read (VECTAPILOT_CORPUS_DIR)"),
        (
            HoldCount(0, 2),
            True,
            False,
            "0 of 2 configured business(es) have an open M11 hold"
            " (`owner m11-hold status` names it per business)",
        ),
        (
            HoldCount(2, 2),
            True,
            False,
            "2 of 2 configured business(es) have an open M11 hold"
            " (`owner m11-hold status` names it per business)",
        ),
    ],
)
def test_the_hold_finding_is_information_only_and_names_no_business(
    holds: HoldCount | None, columns: bool, fresh: bool, detail: str
) -> None:
    # Never a miss in either mode: the trigger binds the purge whatever the preflight says, and
    # an older image's preflight knows nothing of holds.
    assert m11_hold_finding(holds, columns=columns, fresh=fresh) == Finding(
        HOLD_CHECK, Status.INFO, detail
    )
