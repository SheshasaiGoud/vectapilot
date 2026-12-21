"""M10 PR 15: what the deploy smoke refuses, before it sends anything (R2, R6, R7). Unit: no
network; every refusal is exit 2 with one `deploy smoke: refused: ...` line that names rules and
arguments, never the value given."""

import functools
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Final

import pytest

from tests.smoke.stack import (
    BUSINESS_LIMIT,
    CLIENT_LIMIT,
    LOCAL_STAFF,
    LOCAL_WIDGET,
    STAFF_ORIGIN,
    WIDGET_ORIGIN,
    HostRouter,
    argv,
    no_provider_keys,
    template,
)
from tests.tools.helpers import REPO_ROOT
from vectapilot_api.config import SMOKE_ENVIRONMENTS, Settings
from vectapilot_api.deploy.envtemplate import (
    SESSION_LIMIT_BUSINESS,
    SESSION_LIMIT_CLIENT,
    committed_template,
    parse_template,
    template_path,
)
from vectapilot_api.llm_cli import GitInfo
from vectapilot_api.smoke.cli import main
from vectapilot_api.smoke.target import (
    ENVIRONMENTS,
    Refused,
    Target,
    paid_flags,
    target,
)

DEPLOYED_ORIGIN_RULE: Final = (
    "must be an https origin on a public DNS name (letters, digits and hyphens in two or more"
    " labels; never an IP address, localhost, .local or .internal) when --environment is staging"
    " or production"
)
LOCAL_ARGS: Final = argv("test", LOCAL_WIDGET, LOCAL_STAFF)
BUSINESSES: Final = ["paws-and-co", "sunrise-clinic"]
Templates = Callable[[str], bytes | None]


def committed(environment: str) -> bytes | None:
    return template()


def staging(
    templates: Templates, client_limit: int | None = None, business_limit: int | None = None
) -> Target:
    return target(
        environment="staging",
        widget_origin=WIDGET_ORIGIN,
        staff_origin=STAFF_ORIGIN,
        businesses=BUSINESSES,
        client_limit=client_limit,
        business_limit=business_limit,
        templates=templates,
    )


LOCAL_ORIGIN_RULE: Final = (
    "must be a loopback host (127.0.0.1, localhost or ::1) when --environment is local, test or"
    " ci: the smoke never labels a deployed host as local"
)


def refused(
    args: list[str],
    capsys: pytest.CaptureFixture[str],
    templates: Templates = committed,
    environ: dict[str, str] | None = None,
) -> list[str]:
    transport = HostRouter({})
    code = main(
        args, transport=transport, environ=no_provider_keys() | (environ or {}), templates=templates
    )
    assert code == 2
    assert transport.hosts == []  # refused before any request
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("widget", "staff", "which"),
    [
        ("http://widget.vectapilot.example", STAFF_ORIGIN, "--widget-origin"),
        (WIDGET_ORIGIN, "https://127.0.0.1:8443", "--staff-origin"),
        ("https://localhost", STAFF_ORIGIN, "--widget-origin"),
    ],
    ids=["http", "loopback-ip", "localhost"],
)
def test_a_deployed_environment_needs_https_origins_off_loopback(
    capsys: pytest.CaptureFixture[str], widget: str, staff: str, which: str
) -> None:
    # Staging only: production is refused before any origin is checked (ledger N9, below).
    lines = refused(argv("staging", widget, staff), capsys)

    assert lines == [f"deploy smoke: refused: {which} {DEPLOYED_ORIGIN_RULE}"]


@pytest.mark.parametrize(
    "host",
    [
        "127.1",  # inet_aton's short forms
        "0x7f.1",
        "0177.0.0.1",
        "2130706433",  # one number
        "10.0.0.1",
        "169.254.169.254",
        "1.2.3.4.5",  # all digits, not an address
        "[::1]",
        "[fd00::1]",
        "[::ffff:127.0.0.1]",
        "localhost",
        "app.localhost",
        "printer.local",
        "db.internal",
        "widget",  # one label
        "widget.vectapilot.example.",  # trailing dot
        "widget_x.vectapilot.example",  # not LDH
    ],
)
def test_a_deployed_origin_is_a_public_dns_name(
    capsys: pytest.CaptureFixture[str], host: str
) -> None:
    # zara's review, S4: each of these was accepted before as a "deployed" host.
    lines = refused(argv(widget=f"https://{host}"), capsys)

    assert lines == [f"deploy smoke: refused: --widget-origin {DEPLOYED_ORIGIN_RULE}"]


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("https://widget.vectapilot.example:0", "must not name port 0"),
        ("https://widget.vectapilot.example ", "must not contain whitespace or a backtick"),
        ("https://widget .vectapilot.example", "must not contain whitespace or a backtick"),
        ("https://widget.vectapilot.example\t", "must not contain whitespace or a backtick"),
        ("https://`widget`.vectapilot.example", "must not contain whitespace or a backtick"),
    ],
    ids=["port-0", "trailing-space", "inner-space", "tab", "backtick"],
)
def test_port_0_whitespace_and_backticks_are_refused(
    capsys: pytest.CaptureFixture[str], value: str, why: str
) -> None:
    lines = refused(argv(widget=value), capsys)

    assert lines == [f"deploy smoke: refused: --widget-origin {why}"]


def test_a_deployed_dns_name_with_a_port_and_capitals_is_accepted_and_normalised() -> None:
    checked = target(
        environment="staging",
        widget_origin="https://Widget.VectaPilot.example:8443",
        staff_origin="https://staff-1.vectapilot.example",
        businesses=BUSINESSES,
        client_limit=None,
        business_limit=None,
        templates=committed,
    )

    assert checked.widget_origin == "https://widget.vectapilot.example:8443"
    assert checked.staff_origin == "https://staff-1.vectapilot.example"


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_need_loopback_origins(
    capsys: pytest.CaptureFixture[str], environment: str
) -> None:
    lines = refused(argv(environment, WIDGET_ORIGIN, LOCAL_STAFF), capsys)

    assert lines == [f"deploy smoke: refused: --widget-origin {LOCAL_ORIGIN_RULE}"]
    assert "vectapilot.example" not in lines[0]  # R7: the rule, never the value


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("https://user:pw@widget.vectapilot.example", "must not carry user info"),
        (
            "https://widget.vectapilot.example/widget",
            "must be an origin: no path, query or fragment",
        ),
        ("https://widget.vectapilot.example/?a=1", "must be an origin: no path, query or fragment"),
        ("https://widget.vectapilot.example#x", "must be an origin: no path, query or fragment"),
        ("ftp://widget.vectapilot.example", "must be an http or https URL with a host"),
        ("https://", "must be an http or https URL with a host"),
        ("https://widget.vectapilot.example:99999", "is not a valid URL"),
    ],
    ids=["userinfo", "path", "query", "fragment", "scheme", "no-host", "port"],
)
def test_an_origin_is_scheme_host_and_port_only(
    capsys: pytest.CaptureFixture[str], value: str, why: str
) -> None:
    lines = refused(argv(widget=value), capsys)

    assert lines == [f"deploy smoke: refused: --widget-origin {why}"]
    assert "pw" not in lines[0]


@pytest.mark.parametrize(
    "businesses",
    [("paws-and-co",), ("paws-and-co", "paws-and-co")],
    ids=["one", "duplicate"],
)
def test_two_distinct_businesses_are_needed(
    capsys: pytest.CaptureFixture[str], businesses: tuple[str, ...]
) -> None:
    lines = refused(argv(businesses=businesses), capsys)

    assert lines == [
        "deploy smoke: refused: --business must name at least 2 distinct businesses: the"
        " cross-business probe reads across two"
    ]


def test_a_business_is_a_business_id(capsys: pytest.CaptureFixture[str]) -> None:
    lines = refused(argv(businesses=("paws-and-co", "Bad_Id")), capsys)

    assert lines == [
        "deploy smoke: refused: --business must be a business id (lowercase letters, digits,"
        " hyphens)"
    ]


@pytest.mark.parametrize("limit", [0, 101])
def test_the_client_window_probed_is_between_1_and_100(
    capsys: pytest.CaptureFixture[str], limit: int
) -> None:
    local = argv("test", LOCAL_WIDGET, LOCAL_STAFF, client_limit=limit, business_limit=1_000)

    assert refused(local, capsys) == [
        "deploy smoke: refused: the client window must be between 1 and 100 (the arguments)"
    ]
    assert refused(argv(), capsys, templates=lambda e: template(limit, 1_000)) == [
        "deploy smoke: refused: --session-client-limit does not match deploy/env/staging.env's"
        " VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE"
    ]
    with pytest.raises(Refused) as from_template:
        staging(lambda e: template(limit, 1_000))
    assert str(from_template.value) == (
        "the client window must be between 1 and 100 (deploy/env/staging.env)"
    )


@pytest.mark.parametrize("business_limit", [3, 2])
def test_a_business_window_not_above_the_client_window_proves_nothing(
    capsys: pytest.CaptureFixture[str], business_limit: int
) -> None:
    local = argv("test", LOCAL_WIDGET, LOCAL_STAFF, client_limit=3, business_limit=business_limit)

    assert refused(local, capsys) == [
        "deploy smoke: refused: the business window must be larger than the client window (the"
        " arguments): otherwise a 429 at N + 1 could come from the business's window, not the"
        " client's"
    ]
    with pytest.raises(Refused, match=r"larger than the client window \(deploy/env/staging.env\)"):
        staging(lambda e: template(3, business_limit))


# ── The client window from the committed template (zara's review, S2 (i)) ───────────────────


def test_on_a_deployed_environment_the_window_comes_from_the_committed_template() -> None:
    checked = staging(lambda e: template(7, 70) if e == "staging" else None)

    assert (checked.client_limit, checked.business_limit) == (7, 70)
    assert checked.limits_from == "deploy/env/staging.env"
    # The flags, when given, are only an assertion.
    assert staging(lambda e: template(7, 70), 7, 70).client_limit == 7


def test_the_committed_staging_template_holds_the_settings_defaults() -> None:
    data = (REPO_ROOT / "deploy" / "env" / "staging.env").read_bytes()
    values = parse_template(data, environment="staging").values
    fields = Settings.model_fields

    assert int(values[SESSION_LIMIT_CLIENT]) == fields["session_limit_client_per_minute"].default
    assert int(values[SESSION_LIMIT_BUSINESS]) == (
        fields["session_limit_business_per_minute"].default
    )
    assert (int(values[SESSION_LIMIT_CLIENT]), int(values[SESSION_LIMIT_BUSINESS])) == (10, 60)


# ── Ledger N11: the template's database CA pin ──────────────────────────────────────────────

EMPTY_PIN: Final = (
    "deploy smoke: refused: deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 is empty [to"
    " verify on the day; shesha]: every database connection on this environment is refused until"
    " it holds the provider's CA fingerprint (M10 ledger N11)"
)


def test_the_committed_staging_template_is_refused_until_its_pin_is_filled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Today's committed file: its pin is empty until shesha fills it on the day, so the smoke
    refuses (exit 2) rather than report the failed checks of a stack that cannot have started."""
    data = (REPO_ROOT / "deploy" / "env" / "staging.env").read_bytes()
    assert refused(argv(), capsys, templates=lambda e: data) == [EMPTY_PIN]


def without_pin(data: bytes) -> bytes:
    return b"".join(
        line for line in data.splitlines(keepends=True) if b"DATABASE_CA_SHA256" not in line
    )


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            lambda data: without_pin(data) + b"VECTAPILOT_DATABASE_CA_SHA256=\n",
            EMPTY_PIN.removeprefix("deploy smoke: refused: "),
        ),
        (
            without_pin,
            "deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 must be present, the"
            " provider's CA fingerprint (M10 ledger N11)",
        ),
        (
            lambda data: without_pin(data) + b"VECTAPILOT_DATABASE_CA_SHA256=" + b"AB" * 32 + b"\n",
            "deploy/env/staging.env:7: VECTAPILOT_DATABASE_CA_SHA256 must be 64 lowercase hex"
            " digits (a SHA-256 fingerprint), or empty until it is filled on the day",
        ),
    ],
    ids=["empty", "missing", "not-lowercase-hex"],
)
def test_a_deployed_smoke_needs_the_templates_pin(
    capsys: pytest.CaptureFixture[str], change: Callable[[bytes], bytes], why: str
) -> None:
    data = change(template())
    assert refused(argv(), capsys, templates=lambda e: data) == [f"deploy smoke: refused: {why}"]
    assert "AB" * 32 not in why


def test_a_local_smoke_reads_no_template_and_needs_no_pin() -> None:
    def no_template(environment: str) -> bytes | None:
        raise AssertionError("a local smoke read a template")

    checked = target(
        environment="test",
        widget_origin=LOCAL_WIDGET,
        staff_origin=LOCAL_STAFF,
        businesses=BUSINESSES,
        client_limit=CLIENT_LIMIT,
        business_limit=BUSINESS_LIMIT,
        templates=no_template,
    )
    assert checked.limits_from == "the arguments"


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (
            argv(client_limit=CLIENT_LIMIT + 1),
            "--session-client-limit does not match deploy/env/staging.env's"
            " VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE",
        ),
        (
            argv(business_limit=BUSINESS_LIMIT - 1),
            "--session-business-limit does not match deploy/env/staging.env's"
            " VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE",
        ),
    ],
    ids=["client", "business"],
)
def test_a_flag_that_disagrees_with_the_template_is_refused(
    capsys: pytest.CaptureFixture[str], args: list[str], why: str
) -> None:
    assert refused(args, capsys) == [f"deploy smoke: refused: {why}"]


@pytest.mark.parametrize(
    ("templates", "why"),
    [
        (
            lambda e: None,
            "no committed deploy/env/staging.env at HEAD: on a deployed environment the client"
            " window comes from its template",
        ),
        (
            lambda e: template().replace(b"VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE=3\n", b""),
            "deploy/env/staging.env must set VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE to a whole"
            " number",
        ),
        (
            lambda e: template().replace(b"_BUSINESS_PER_MINUTE=50", b"_BUSINESS_PER_MINUTE=5x"),
            "deploy/env/staging.env must set VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE to a"
            " whole number",
        ),
        (
            lambda e: template().replace(b"=staging", b"=production"),
            "deploy/env/staging.env: VECTAPILOT_ENVIRONMENT must name this file's",
        ),
    ],
    ids=["no-template", "no-client-limit", "business-not-a-number", "invalid-template"],
)
def test_a_missing_or_incomplete_template_is_refused(
    capsys: pytest.CaptureFixture[str], templates: Templates, why: str
) -> None:
    [line] = refused(argv(), capsys, templates=templates)

    assert line.startswith(f"deploy smoke: refused: {why}")


# ── Where the smoke may run (ledger N9; zara S7 on the runbook draft) ──────────────────────

PRODUCTION_REFUSED: Final = (
    "deploy smoke: refused: --environment must be local, test, ci or staging: production is"
    " refused by decision (the M10 plan's ledger N9: the smoke queues urgent hand-offs for staff"
    " and opens session windows), with or without a committed template, until that ledger row"
    " changes"
)


class Recorder:
    """A template reader that records every environment it is asked for."""

    def __init__(self, read: Templates) -> None:
        self.read = read
        self.asked: list[str] = []

    def __call__(self, environment: str) -> bytes | None:
        self.asked.append(environment)
        return self.read(environment)


def production_repo(root: Path) -> Templates:
    """`committed_template` over a temporary repository whose HEAD holds a valid
    `deploy/env/production.env` (never the real `deploy/env/`)."""
    path = root / str(template_path("production"))
    path.parent.mkdir(parents=True)
    path.write_bytes(template(environment="production"))
    info = GitInfo(root=root, commit="0" * 40, uncommitted_changes=False)

    def head_file(base: Path, relative: PurePosixPath) -> bytes | None:
        found = base / str(relative)
        return found.read_bytes() if found.is_file() else None

    return functools.partial(committed_template, git=lambda: info, head_file=head_file)


def test_production_is_refused_with_no_template(capsys: pytest.CaptureFixture[str]) -> None:
    templates = Recorder(lambda e: None)

    assert refused(argv("production"), capsys, templates=templates) == [PRODUCTION_REFUSED]
    assert templates.asked == []  # refused before any template is read


def test_production_is_refused_even_with_a_valid_production_template(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    templates = Recorder(production_repo(tmp_path))
    # Not vacuous: the template is there, valid, and holds a window the smoke would accept.
    data = templates.read("production")  # the reader itself, not the recorder
    assert data is not None
    values = parse_template(data, environment="production").values
    assert (values[SESSION_LIMIT_CLIENT], values[SESSION_LIMIT_BUSINESS]) == (
        str(CLIENT_LIMIT),
        str(BUSINESS_LIMIT),
    )

    assert refused(argv("production"), capsys, templates=templates) == [PRODUCTION_REFUSED]
    assert templates.asked == []
    with pytest.raises(Refused) as direct:  # and the function itself, not only the command
        target(
            environment="production",
            widget_origin=WIDGET_ORIGIN,
            staff_origin=STAFF_ORIGIN,
            businesses=BUSINESSES,
            client_limit=None,
            business_limit=None,
            templates=templates,
        )
    assert f"deploy smoke: refused: {direct.value}" == PRODUCTION_REFUSED
    assert templates.asked == []


def test_production_is_refused_before_its_origins_are_checked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = refused(argv("production", "http://127.0.0.1", "ftp://x"), capsys)

    assert lines == [PRODUCTION_REFUSED]


def test_the_allowlist_is_written_out_and_leaves_out_production_only() -> None:
    assert {"local", "test", "ci", "staging"} == SMOKE_ENVIRONMENTS
    assert set(ENVIRONMENTS) - SMOKE_ENVIRONMENTS == {"production"}


def test_staging_still_runs_from_its_template_with_the_allowlist_in_place() -> None:
    templates = Recorder(lambda e: template(7, 70) if e == "staging" else None)

    checked = staging(templates)

    assert (checked.environment, checked.client_limit, checked.business_limit) == (
        "staging",
        7,
        70,
    )
    assert templates.asked == ["staging"]


def test_local_test_and_ci_need_both_limits_as_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    without = [a for a in LOCAL_ARGS if a not in ("--session-client-limit", str(CLIENT_LIMIT))]

    assert refused(without, capsys) == [
        "deploy smoke: refused: --session-client-limit and --session-business-limit are required"
        " when --environment is local, test or ci (no committed template)"
    ]


@pytest.mark.parametrize(
    "flag", ["--live", "--live=1", "--max-usd", "--max-usd=0.50", "--allow-paid", "--paid"]
)
def test_a_live_or_paid_flag_is_refused_by_name(
    capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    lines = refused([*argv(), flag], capsys)
    name = flag.split("=")[0]

    assert lines == [
        f"deploy smoke: refused: {name}: the smoke is $0 and takes no live or paid flag (--live,"
        " --max-usd, --allow-paid, --paid)"
    ]
    assert paid_flags(["--lively", "--max-usdx"]) == []  # whole flags only


@pytest.mark.parametrize(
    "name", ["ANTHROPIC_API_KEY", "voyage_api_key", "VECTAPILOT_VOYAGE_API_KEY"]
)
def test_a_provider_key_in_the_environment_is_refused_by_name_never_value(
    capsys: pytest.CaptureFixture[str], name: str
) -> None:
    lines = refused(argv(), capsys, environ={name: "sk-not-a-real-key"})

    assert lines == [
        f"deploy smoke: refused: a provider key is in this process's environment ({name}): the"
        " smoke never needs one (unset it; names only, never a value)"
    ]
    assert "sk-not" not in lines[0]


def test_bad_arguments_are_argparse_s_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    transport = HostRouter({})

    assert main(["run", "--environment", "staging"], transport=transport, environ={}) == 2
    assert main([*argv()[:2], "qa", *argv()[3:]], transport=transport, environ={}) == 2
    assert main(["run", "--env", "staging"], transport=transport, environ={}) == 2  # no abbrev
    assert transport.hosts == []


def test_a_checked_target_normalises_its_origins() -> None:
    checked = target(
        environment="local",
        widget_origin="http://[::1]:8001/",
        staff_origin=LOCAL_WIDGET,
        businesses=BUSINESSES,
        client_limit=1,
        business_limit=2,
        templates=committed,
    )

    assert (checked.widget_origin, checked.staff_origin) == ("http://[::1]:8001", LOCAL_WIDGET)
    assert checked.limits_from == "the arguments"
    assert (checked.host("widget"), checked.host("staff"), checked.deployed) == (
        "::1",
        "127.0.0.1",
        False,
    )
    with pytest.raises(Refused, match="--environment is not a known environment"):
        target(
            environment="qa",
            widget_origin=LOCAL_WIDGET,
            staff_origin=LOCAL_STAFF,
            businesses=["a", "b"],
            client_limit=1,
            business_limit=2,
            templates=committed,
        )
