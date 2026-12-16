"""The business-table catalog query is one query for the canary suite and the preflight (M10
PR 7). It moved from tests/canary/catalog.py verbatim; the pins below make any later edit to it a
deliberate one, reviewed as a change to the canary suite (a hard gate, ADR 0009)."""

import hashlib
from typing import Final

from tests.canary import catalog as canary_catalog
from vectapilot_api.deploy.catalog import BUSINESS_RELATIONS, HAS_BUSINESS_ID, TABLE_KINDS

BUSINESS_RELATIONS_SHA256: Final = (
    "a4ab62d32b561ae47ca1c2ba1aba98171fa73d0e40b4f04d91ce3326b29bc9b9"
)
HAS_BUSINESS_ID_SHA256: Final = "b0c2c3e210e527c7c3fcd50c5fd5430397a23adc4f0d151329b055584bd2be6a"
"""SHA-256 of each text as it stood in tests/canary/catalog.py before the move (2026-12-11)."""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_canary_suite_runs_the_shared_query() -> None:
    assert canary_catalog._RELATIONS.text == BUSINESS_RELATIONS
    assert canary_catalog._HAS_BUSINESS_ID == HAS_BUSINESS_ID
    assert HAS_BUSINESS_ID in canary_catalog._KEY_INDEXES.text  # the canary's key-index query


def test_the_moved_texts_are_the_canarys_own() -> None:
    assert sha256(BUSINESS_RELATIONS) == BUSINESS_RELATIONS_SHA256
    assert sha256(HAS_BUSINESS_ID) == HAS_BUSINESS_ID_SHA256


def test_the_table_kinds_are_the_canarys() -> None:
    from tests.canary.checks import TABLE_KINDS as CANARY_TABLE_KINDS

    assert TABLE_KINDS == CANARY_TABLE_KINDS
