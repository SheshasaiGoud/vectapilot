"""M10 PR 9 (D19 (b), zara's review): a deployed API starts only when uvicorn's proxy trust is a
decision (`vectapilot_api.proxy`). Unit: the pure rule over a given environment, then the same
rule through `create_app` on a deployed environment (and never on local, test or ci).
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
    proxy_trust_problems,
)

TRUSTED: Final = {"FORWARDED_ALLOW_IPS": "10.0.0.0/8"}


@pytest.mark.parametrize(
    "environ",
    [
        {"FORWARDED_ALLOW_IPS": "10.0.0.0/8"},
        {"UVICORN_FORWARDED_ALLOW_IPS": "10.0.0.7"},
        {"FORWARDED_ALLOW_IPS": "10.0.0.0/8, 2001:db8::/32"},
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


# ── Through create_app ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("deployed", [STAGING, PRODUCTION], ids=["staging", "production"])
@pytest.mark.parametrize(
    ("variable", "value", "problem"),
    [
        (None, None, PROXY_TRUST_UNSET),
        ("FORWARDED_ALLOW_IPS", "*", PROXY_TRUST_ANY),
        ("FORWARDED_ALLOW_IPS", "127.0.0.1", PROXY_TRUST_LOOPBACK),
        ("UVICORN_UDS", "/run/api.sock", PROXY_SOCKET_REFUSED),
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


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_local_test_and_ci_need_no_proxy(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The local stack and the tests run behind no proxy: uvicorn's loopback default is right.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    monkeypatch.setenv("UVICORN_UDS", "/run/api.sock")
    fields: dict[str, object] = {"environment": environment}
    if environment == "local":
        fields["api_allow_paid_llm"] = False
    create_app(make_settings(**fields))
