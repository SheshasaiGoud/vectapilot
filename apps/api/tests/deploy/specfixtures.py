"""Shared fixtures for the platform spec's tests (M10 PR 14b): the committed staging inputs, and a
filled-in copy of the facts file whose on-the-day values hold test-only values (never committed
anywhere but these tests)."""

import copy
from pathlib import Path
from typing import Any, Final

from vectapilot_api.deploy import appspec
from vectapilot_api.deploy.envtemplate import EnvTemplate, parse_template, template_path
from vectapilot_api.deploy.facts import Facts, facts_path, parse_facts

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
STAGING_TEMPLATE: Final = (REPO_ROOT / template_path("staging")).read_bytes()
STAGING_FACTS: Final = (REPO_ROOT / facts_path("staging")).read_text("utf-8")
STAGING_GOLDEN: Final = (REPO_ROOT / appspec.spec_path("staging")).read_bytes()
TEST_PROXY: Final = "10.244.0.0/16,fd00:10::/64"
"""A test-only proxy list (private networks); the real one is read on the day."""
TEST_TIMEOUT: Final = 100
"""A test-only request timeout; the real one is read on the day."""


def filled_facts_text(text: str = STAGING_FACTS) -> str:
    """The facts with both on-the-day values filled by test-only values."""
    filled = text.replace('FORWARDED_ALLOW_IPS = ""', f'FORWARDED_ALLOW_IPS = "{TEST_PROXY}"')
    filled = filled.replace(
        'request_timeout_seconds = ""', f"request_timeout_seconds = {TEST_TIMEOUT}"
    )
    assert filled.count(TEST_PROXY) == 1
    assert f"request_timeout_seconds = {TEST_TIMEOUT}" in filled
    return filled


def staging_template(data: bytes = STAGING_TEMPLATE) -> EnvTemplate:
    return parse_template(data, environment="staging")


def staging_facts(text: str = STAGING_FACTS) -> Facts:
    return parse_facts(text.encode("utf-8"), environment="staging")


def staging_document(filled: bool = False) -> dict[str, Any]:
    facts = staging_facts(filled_facts_text() if filled else STAGING_FACTS)
    return copy.deepcopy(appspec.render_document(staging_template(), facts))
