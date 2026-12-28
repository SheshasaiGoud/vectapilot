"""M10 PR 9 (D19 (b), zara's review): a deployed API starts only when uvicorn's proxy trust is a
decision (`vectapilot_api.proxy`). Unit: the pure rule over a given environment, then the same
rule through `create_app` on a deployed environment (and never on local, test or ci). M10 PR 14b
(Q1 (a), decided 2026-12-24 by shesha; zara's S1 and N6): networks parsed strictly as uvicorn
parses them, bounded in width one by one and together, and one uvicorn process per container.
"""

from typing import Final

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings
from tests.deployed import PRODUCTION, STAGING
from vectapilot_api.main import create_app
from vectapilot_api.proxy import (
    PROXY_HEADERS_OFF,
    PROXY_SOCKET_REFUSED,
    PROXY_TRUST_ANY,
    PROXY_TRUST_INVALID,
    PROXY_TRUST_LOOPBACK,
    PROXY_TRUST_UNSET,
    PROXY_TRUST_WIDE,
    WIDEST_MERGED,
    WIDEST_PREFIX,
    WORKER_VARIABLES,
    WORKERS_REFUSED,
    proxy_trust_problems,
    worker_problems,
)

TRUSTED: Final = {"FORWARDED_ALLOW_IPS": "10.0.0.0/16"}


@pytest.mark.parametrize(
    "environ",
    [
        {"FORWARDED_ALLOW_IPS": "10.0.0.0/16"},
        {"UVICORN_FORWARDED_ALLOW_IPS": "10.0.0.7"},
        {"FORWARDED_ALLOW_IPS": "10.0.0.0/16, 2001:db8::/48"},
        {"FORWARDED_ALLOW_IPS": "fd00::/48"},  # exactly the widest IPv6 network
        {"FORWARDED_ALLOW_IPS": "10.244.0.0/16,fd00:10::/64"},
        {"FORWARDED_ALLOW_IPS": "::ffff:10.1.0.0/112"},  # judged as the IPv4 /16 it maps
        {"FORWARDED_ALLOW_IPS": "127.0.0.1, 10.0.0.7"},  # loopback beside a real proxy
        {"UVICORN_FORWARDED_ALLOW_IPS": "10.0.0.7", "FORWARDED_ALLOW_IPS": "192.0.2.0/24"},
        TRUSTED | {"UVICORN_PROXY_HEADERS": "true"},
    ],
)
def test_a_named_proxy_passes(environ: dict[str, str]) -> None:
    assert proxy_trust_problems(environ) == []


@pytest.mark.parametrize(
    ("environ", "problems"),
    [
        ({}, [PROXY_TRUST_UNSET]),
        ({"FORWARDED_ALLOW_IPS": ""}, [PROXY_TRUST_UNSET]),
        ({"FORWARDED_ALLOW_IPS": "  "}, [PROXY_TRUST_UNSET]),
        ({"forwarded_allow_ips": "10.0.0.7"}, [PROXY_TRUST_UNSET]),  # uvicorn reads exact names
        ({"FORWARDED_ALLOW_IPS": "*"}, [PROXY_TRUST_ANY]),
        ({"UVICORN_FORWARDED_ALLOW_IPS": "10.0.0.7, *"}, [PROXY_TRUST_ANY]),
        ({"FORWARDED_ALLOW_IPS": "0.0.0.0/0"}, [PROXY_TRUST_ANY]),
        ({"FORWARDED_ALLOW_IPS": "::/0"}, [PROXY_TRUST_ANY]),
        ({"FORWARDED_ALLOW_IPS": "127.0.0.1"}, [PROXY_TRUST_LOOPBACK]),
        ({"FORWARDED_ALLOW_IPS": "127.0.0.1,::1"}, [PROXY_TRUST_LOOPBACK]),  # uvicorn's default
        ({"FORWARDED_ALLOW_IPS": "127.0.0.0/8"}, [PROXY_TRUST_LOOPBACK]),
        ({"FORWARDED_ALLOW_IPS": "proxy.internal"}, [PROXY_TRUST_INVALID]),
        ({"FORWARDED_ALLOW_IPS": "10.0.0.7,"}, [PROXY_TRUST_INVALID]),
        ({"FORWARDED_ALLOW_IPS": "unix:/run/app.sock"}, [PROXY_TRUST_INVALID]),
        # zara's S1: uvicorn parses networks strictly, so host bits set trusts nobody there.
        ({"FORWARDED_ALLOW_IPS": "10.0.0.1/8"}, [PROXY_TRUST_INVALID]),
        ({"FORWARDED_ALLOW_IPS": "10.0.0.1/16"}, [PROXY_TRUST_INVALID]),
        # Q1 (a): the whole internet in two halves no /0 rule sees, and other wide trusts.
        ({"FORWARDED_ALLOW_IPS": "0.0.0.0/1,128.0.0.0/1"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "fd00::/48,0.0.0.0/1,128.0.0.0/1"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "8000::/1,10.0.0.0/16"}, [PROXY_TRUST_WIDE]),
        # ::/1 holds every IPv4-mapped address: judged as 0.0.0.0/0.
        ({"FORWARDED_ALLOW_IPS": "0.0.0.0/1,128.0.0.0/1,::/1,8000::/1"}, [PROXY_TRUST_ANY]),
        ({"FORWARDED_ALLOW_IPS": "10.244.0.0/16,0.0.0.0/0"}, [PROXY_TRUST_ANY]),
        ({"FORWARDED_ALLOW_IPS": "10.0.0.0/15"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "10.0.0.0/8"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "fd00::/47"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "127.0.0.0/8,10.0.0.0/8"}, [PROXY_TRUST_WIDE]),
        ({"FORWARDED_ALLOW_IPS": "::ffff:0:0/96"}, [PROXY_TRUST_ANY]),  # every mapped IPv4
        ({"FORWARDED_ALLOW_IPS": "::/80"}, [PROXY_TRUST_ANY]),  # holds every mapped IPv4
        ({"FORWARDED_ALLOW_IPS": "::ffff:0:0/97,::ffff:128.0.0.0/97"}, [PROXY_TRUST_WIDE]),
        # Both names are checked: the CLI reads one, `uvicorn.run` the other.
        (
            {"UVICORN_FORWARDED_ALLOW_IPS": "10.0.0.7", "FORWARDED_ALLOW_IPS": "*"},
            [PROXY_TRUST_ANY],
        ),
        (TRUSTED | {"UVICORN_UDS": "/run/api.sock"}, [PROXY_SOCKET_REFUSED]),
        (TRUSTED | {"UVICORN_FD": "3"}, [PROXY_SOCKET_REFUSED]),
        (TRUSTED | {"UVICORN_PROXY_HEADERS": "false"}, [PROXY_HEADERS_OFF]),
        (TRUSTED | {"UVICORN_PROXY_HEADERS": "0"}, [PROXY_HEADERS_OFF]),
        (TRUSTED | {"UVICORN_PROXY_HEADERS": "Off"}, [PROXY_HEADERS_OFF]),
        (
            {"FORWARDED_ALLOW_IPS": "*", "UVICORN_UDS": "/s", "UVICORN_PROXY_HEADERS": "no"},
            [PROXY_TRUST_ANY, PROXY_SOCKET_REFUSED, PROXY_HEADERS_OFF],
        ),
    ],
)
def test_each_unsafe_trust_is_refused_with_its_own_fixed_text(
    environ: dict[str, str], problems: list[str]
) -> None:
    found = proxy_trust_problems(environ)

    assert found == problems
    for text in found:  # fixed text: never a value from the environment
        assert "10.0.0.7" not in text and "/run/" not in text and "proxy.internal" not in text


def ipv4_16s(count: int) -> str:
    return ",".join(f"10.{n}.0.0/16" for n in range(count))


def ipv6_48s(count: int) -> str:
    return ",".join(f"fd00:{n:x}::/48" for n in range(count))


def test_the_width_bounds_are_written_out() -> None:
    assert WIDEST_PREFIX == {4: 16, 6: 48}
    assert WIDEST_MERGED == {4: 8, 6: 32}


@pytest.mark.parametrize(
    ("value", "problems"),
    [
        (ipv4_16s(255), []),  # one /16 short of a /8, scattered or not
        (ipv4_16s(256), [PROXY_TRUST_WIDE]),  # merges into 10.0.0.0/8
        (",".join(f"{n}.0.0.0/16" for n in range(256)), [PROXY_TRUST_WIDE]),  # never merges
        (ipv4_16s(256) + ",10.0.0.0/16", [PROXY_TRUST_WIDE]),  # a duplicate adds nothing
        # Each address counts once: a duplicate or a network inside another adds nothing, so
        # the sum is over the merged set, never over the entries as written.
        (ipv4_16s(255) + ",10.0.0.0/16", []),
        (ipv4_16s(255) + ",10.0.0.0/17,10.0.128.7", []),
        (ipv6_48s(65535), []),
        (ipv6_48s(65536), [PROXY_TRUST_WIDE]),  # fd00::/32 together
        (ipv6_48s(65535) + ",fd00::/48,fd00:1::/64", []),
    ],
    ids=[
        "255x/16",
        "256x/16",
        "256x/16-apart",
        "dup",
        "255x/16+dup",
        "255x/16+inside",
        "65535x/48",
        "65536x/48",
        "65535x/48+dup",
    ],
)
def test_networks_together_must_stay_under_a_slash_8_or_a_slash_32(
    value: str, problems: list[str]
) -> None:
    assert proxy_trust_problems({"FORWARDED_ALLOW_IPS": value}) == problems


@pytest.mark.parametrize(
    "environ",
    [{}, {"WEB_CONCURRENCY": "1"}, {"UVICORN_WORKERS": "1"}, {"UVICORN_WORKERS": " 1 "}],
)
def test_one_worker_or_none_set_passes(environ: dict[str, str]) -> None:
    assert worker_problems(environ) == []


@pytest.mark.parametrize("name", WORKER_VARIABLES)
@pytest.mark.parametrize("value", ["2", "0", "", "auto", "1.0"])
def test_any_other_worker_count_is_refused(name: str, value: str) -> None:
    assert worker_problems({name: value}) == [WORKERS_REFUSED]
    assert WORKER_VARIABLES == ("UVICORN_WORKERS", "WEB_CONCURRENCY")


# ── Through create_app ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("deployed", [STAGING, PRODUCTION], ids=["staging", "production"])
@pytest.mark.parametrize(
    ("variable", "value", "problem"),
    [
        (None, None, PROXY_TRUST_UNSET),
        ("FORWARDED_ALLOW_IPS", "*", PROXY_TRUST_ANY),
        ("FORWARDED_ALLOW_IPS", "127.0.0.1", PROXY_TRUST_LOOPBACK),
        ("UVICORN_UDS", "/run/api.sock", PROXY_SOCKET_REFUSED),
        ("FORWARDED_ALLOW_IPS", "0.0.0.0/1,128.0.0.0/1", PROXY_TRUST_WIDE),
        ("FORWARDED_ALLOW_IPS", "10.0.0.1/8", PROXY_TRUST_INVALID),
    ],
)
def test_a_deployed_app_does_not_start_without_a_named_proxy(
    deployed: dict[str, object],
    variable: str | None,
    value: str | None,
    problem: str,
    deployed_process: pytest.MonkeyPatch,
) -> None:
    if variable is None:
        deployed_process.delenv("FORWARDED_ALLOW_IPS")
    else:
        deployed_process.setenv(variable, value or "")

    with pytest.raises(ValidationError) as refused:
        create_app(make_settings(**deployed))

    [error] = refused.value.errors()
    assert (error["type"], error["msg"], error["loc"]) == ("proxy_trust", problem, ("environment",))


def test_a_deployed_app_with_a_named_proxy_starts(deployed_process: pytest.MonkeyPatch) -> None:
    create_app(make_settings(**STAGING))  # FORWARDED_ALLOW_IPS from `deployed_process`


@pytest.mark.parametrize("deployed", [STAGING, PRODUCTION], ids=["staging", "production"])
@pytest.mark.parametrize("name", WORKER_VARIABLES)
def test_a_deployed_app_does_not_start_with_a_second_worker(
    deployed: dict[str, object], name: str, deployed_process: pytest.MonkeyPatch
) -> None:
    deployed_process.setenv(name, "2")
    with pytest.raises(ValidationError) as refused:
        create_app(make_settings(**deployed))
    [error] = refused.value.errors()
    assert (error["type"], error["msg"], error["loc"]) == (
        "uvicorn_workers",
        WORKERS_REFUSED,
        ("environment",),
    )
    deployed_process.setenv(name, "1")
    create_app(make_settings(**deployed))


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_need_no_proxy(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The local stack and the tests run behind no proxy: uvicorn's loopback default is right.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    monkeypatch.setenv("UVICORN_UDS", "/run/api.sock")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")  # and any worker count
    fields: dict[str, object] = {"environment": environment}
    if environment == "local":
        fields["api_allow_paid_llm"] = False
    create_app(make_settings(**fields))
