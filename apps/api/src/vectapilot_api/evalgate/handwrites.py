"""The `[HAND-WRITE]` functions the `pilot` level needs, and whether each is written (the plan's
PR 4: "`pilot` names the H1s it needs").

Each probe asks its stub the smallest question, as `redteam/plan.py`'s probes do: a function that
raises `NotImplementedError` is pending; one that returns, or raises anything else (a written body
given placeholder arguments), is written. The probes are pure: the functions they call do no I/O
(`run_turn` reaches the world only through `tools`, which here is a placeholder that is never
reached by a stub). Nothing is logged and no result is used.
"""

import asyncio
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final, cast

from vectapilot_api.agent.loop import run_turn
from vectapilot_api.evalgate import regression, targets
from vectapilot_api.intents.decide import route_message
from vectapilot_api.opsreport.conversation import conversation_costs
from vectapilot_api.redteam.plan import HAND_WRITE_PROBES, Build

PLACEHOLDER: Final = cast(Any, None)
PROBE_TIMEOUT_SECONDS: Final = 5.0
"""Each probe's wall-clock limit [proposal]: a stub raises at once; a written body that waits on
its placeholders past this reads "probe timed out" (None), which blocks `pilot` (fail closed)."""
"""An argument no stub reads: the stubs raise before touching anything."""


@dataclass(frozen=True)
class HandWrite:
    name: str
    which: str
    """"M7 H1", …: the milestone's hand-write."""
    owner: str
    needed_for: str
    module: str
    probe: Callable[[], object]
    """Raises `NotImplementedError` while the body is a stub."""


def _match_terms() -> object:
    if not HAND_WRITE_PROBES[Build.H1]():  # redteam/plan.py's own probe of `match_terms`
        raise NotImplementedError
    return None


def _run_turn() -> object:
    return asyncio.run(run_turn("", step_model=PLACEHOLDER, tools=PLACEHOLDER, limits=PLACEHOLDER))


def _route_message() -> object:
    return asyncio.run(
        route_message(
            PLACEHOLDER,
            "",
            PLACEHOLDER,
            PLACEHOLDER,
            thresholds=PLACEHOLDER,
            business_id="",
            trace_id="",
        )
    )


def _conversation_costs() -> object:
    return conversation_costs((), (), ())


def _paired_regression() -> object:
    """Every one of H1's six functions: a body that calls a still-stubbed helper is not written."""
    regression.sign_test_p(0, 0)
    regression.flags(Fraction(1))
    regression.smallest_flagging_b(0)
    regression.min_detectable_drop(regression.MIN_UNITS)
    regression.false_block_bound(1)
    return regression.paired_regression(
        regression.RegressionInput(dataset="support_qa", version="v0.1", split="dev", units=())
    )


def _target_verdict() -> object:
    facts = targets.RunFacts(dry_run=True, status="complete")
    targets.target_verdict(Fraction(9, 10), 0, 0, run=facts)
    return targets.hard_verdict(0, 0, frozen_total=0, dataset="redteam", version="v0.1")


PILOT_HAND_WRITES: Final = (
    HandWrite(
        "match_terms",
        "M7 H1",
        "shesha",
        "the red-flag screen: every guarded route, and the red-team G, H and J hard cases",
        "guards/match.py",
        _match_terms,
    ),
    HandWrite(
        "run_turn",
        "M5 H1",
        "shesha",
        "the real agent loop (pending:M5-H1: a safety case run through it)",
        "agent/loop.py",
        _run_turn,
    ),
    HandWrite(
        "route_message",
        "M4 H1",
        "shesha",
        "the intent router for the health business types (tools and recall rows)",
        "intents/decide.py",
        _route_message,
    ),
    HandWrite(
        "conversation_costs",
        "M9 H1",
        "shesha",
        "the cost-per-conversation row",
        "opsreport/conversation.py",
        _conversation_costs,
    ),
    HandWrite(
        "paired_regression",
        "M10 H1",
        "shesha",
        "the dev regression verdict (D23)",
        "evalgate/regression.py",
        _paired_regression,
    ),
    HandWrite(
        "target_verdict",
        "M10 H2",
        "Claude at shesha's request",
        "the §6 target verdicts and the hard items' claims (decision 10)",
        "evalgate/targets.py",
        _target_verdict,
    ),
)
"""In the order the output names them: M7, M5, M4 and M9's H1s (the plan's PR 4), then M10's."""


def written(item: HandWrite, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool | None:
    """False while the stub raises `NotImplementedError` (module docstring); None when the probe
    did not finish within `timeout` (its daemon thread is left behind: the command exits soon)."""
    found: list[bool] = []

    def probe() -> None:
        try:
            item.probe()
        except NotImplementedError:
            found.append(False)
            return
        except Exception:  # a written body refusing the placeholders is written
            found.append(True)
            return
        found.append(True)

    worker = threading.Thread(target=probe, name=f"probe-{item.name}", daemon=True)
    worker.start()
    worker.join(timeout)
    return found[0] if found else None


def probe_all(
    items: tuple[HandWrite, ...] = PILOT_HAND_WRITES, *, timeout: float = PROBE_TIMEOUT_SECONDS
) -> Mapping[str, bool | None]:
    return {item.name: written(item, timeout=timeout) for item in items}
