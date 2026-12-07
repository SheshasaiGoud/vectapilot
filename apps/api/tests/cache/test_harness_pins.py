"""No eval or measurement gateway can take a cache, and the fingerprint knows nothing of one (M9
PR 7; noah 1 and 4 of PR 7's review; O4 to O6, O14).

The harnesses build `CappedGateway` (evalrun, intenteval, tooleval, extracteval) and the red-team
suite builds `BudgetedGateway` outside `create_app`, so `create_app`'s startup assertion never
sees those instances. Besides `test_wiring.py`'s static scan, these pins hold:

- the only gateway classes outside `gateway/` are those two (a new one is classified on purpose);
- neither constructor takes a `cache` parameter or `**kwargs`, so nothing can be forwarded to
  `LLMGateway`'s `cache` (their `_cache` is None by construction);
- **a tripwire for 8b**: `fingerprint_payload` and `ConfigInfo` name no cache. A change that lets
  a harness gateway take a cache turns the signature pin red on purpose, and this test sits beside
  it so the same change has to answer the fingerprint question (plan 8b: `response_cache` joins
  the fingerprint before any harness runs with the cache on).
"""

import ast
import inspect
from typing import Any, Final

import pytest

from tests.actions.test_write_boundary import SRC, python_files
from vectapilot_api.evalrun.budget import CappedGateway
from vectapilot_api.evalrun.report import ConfigInfo, fingerprint_payload
from vectapilot_api.gateway.gateway import LLMGateway
from vectapilot_api.guards.budget import BudgetedGateway

GATEWAY_CLASSES: Final = frozenset({"LLMGateway", "CappedGateway", "BudgetedGateway"})


def gateway_subclasses(source: str) -> set[str]:
    """The classes in `source` with a gateway class as a direct base (by name)."""
    return {
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef)
        and any(
            (isinstance(base, ast.Name) and base.id in GATEWAY_CLASSES)
            or (isinstance(base, ast.Attribute) and base.attr in GATEWAY_CLASSES)
            for base in node.bases
        )
    }


def test_the_only_gateway_classes_outside_the_gateway_are_the_capped_and_budgeted_ones() -> None:
    found = set().union(
        *(
            gateway_subclasses(path.read_text("utf-8"))
            for path in python_files(SRC)
            if not path.is_relative_to(SRC / "gateway")
        )
    )
    assert found == {"CappedGateway", "BudgetedGateway"}


def test_red_proof_the_class_scan_sees_a_new_gateway() -> None:
    source = "class Mine(gateway.LLMGateway): ...\nclass Other(CappedGateway): ..."
    assert gateway_subclasses(source) == {"Mine", "Other"}


def can_take_a_cache(gateway: type[LLMGateway]) -> bool:
    """Whether `gateway`'s constructor could forward a cache: a `cache` parameter, `*args` or
    `**kwargs`."""
    parameters = inspect.signature(gateway.__init__).parameters
    variadic = {inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL}
    return "cache" in parameters or any(p.kind in variadic for p in parameters.values())


@pytest.mark.parametrize("gateway", [CappedGateway, BudgetedGateway])
def test_no_harness_gateway_can_be_handed_a_cache(gateway: type[LLMGateway]) -> None:
    assert not can_take_a_cache(gateway)


def test_red_proof_the_signature_pin_sees_a_forwarded_cache() -> None:
    # Both classes are fenced (O6), so the probe is a subclass here, not an edit there.
    class Forwards(CappedGateway):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)

    class Named(BudgetedGateway):
        def __init__(self, limiter: Any, cache: object = None) -> None: ...

    assert can_take_a_cache(Forwards) and can_take_a_cache(Named)
    assert can_take_a_cache(LLMGateway)  # the base takes `cache=`: the pin is not vacuous


def test_tripwire_the_fingerprint_names_no_cache_while_no_harness_gateway_can_hold_one() -> None:
    # If this fails because a cache field was added, 8b's fingerprint change landed: update the
    # harness pins above in the same PR. If the pins above fail, add `response_cache` here first.
    fields = set(inspect.signature(fingerprint_payload).parameters) | set(ConfigInfo.model_fields)
    assert {name for name in fields if "cache" in name} == set()
