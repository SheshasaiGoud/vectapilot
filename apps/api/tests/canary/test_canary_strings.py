"""A planted canary is never rewritten by M7's masking (M9 PR 7's run, 2026-12-07).

A hex canary (`canary-455661137720e2d8`) once held twelve digits in a row, and masking at rest
read them as an ID number, so a staff test that expects the canary verbatim failed about once in
fifty runs. `new_canary` draws from letters only; these tests hold that to the masking the staff
summaries use (`handoffs.at_rest.mask_at_rest`).
"""

import re

from tests.canary.checks import CANARY_ALPHABET, new_canary
from vectapilot_api.handoffs.at_rest import mask_at_rest

SAMPLES = 2_000


def test_a_new_canary_is_letters_only_and_never_masked() -> None:
    for _ in range(SAMPLES):
        canary = new_canary()
        assert re.fullmatch(rf"canary-[{CANARY_ALPHABET}]{{16}}", canary), canary
        assert mask_at_rest(f"{canary} call later") == f"{canary} call later", canary


def test_the_old_hex_canary_that_failed_is_masked() -> None:
    # The positive control: the masking really does rewrite a digit run inside a hex canary, so
    # the test above proves the alphabet, not a masker that no longer masks.
    old = "canary-455661137720e2d8"

    assert mask_at_rest(old) != old
