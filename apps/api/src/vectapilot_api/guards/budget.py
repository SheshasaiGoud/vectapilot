"""`BudgetedGateway`: every paid call a guarded route makes, reserved on its business's day's budget
first (M7 PR 5; G9, D4 (a)). `gateway/` and `agent/llm.py` are unchanged.

**A subclass, as `CappedGateway` is** (`evalrun/budget.py`): the services take a concrete
`LLMGateway`, so the seam overrides its two entry points, `complete` and `complete_structured`
(G13). Before the call it reserves the worst case of this exact request, M1's formula
(`measure.budget.request_reservation`) with this gateway's retry and repair limits, keyed by the
request's `business_id` (`Limiter.reserve`). A refusal raises `GuardRefused` and the provider is
never called; a refused call writes no `llm_call` record, so the `guard` record counts it
(`BudgetTally.refused`).

**The settle** (`Limiter.settle`, on the key captured at reservation):
- a result with a complete cost counts its `cost_usd`, rounded up to micro-USD;
- a result with an incomplete cost counts `max(reservation, cost)` (its cost is a lower bound);
- any exception, a cancel included, keeps the whole reservation (a `GatewayError` carries no
  cost), with no Redis call;
- a settle that fails is swallowed: the reservation then stays counted, and a settle never
  replaces the call's own result or exception.

An alias missing from the catalog has no reservation: the call goes to `LLMGateway`, which
rejects it before any provider call (and writes its pre-call `llm_call` record).

**Per request**, the route opens `track_budget()` (PR 6): every `BudgetedGateway` reached inside
it adds to the same `BudgetTally` (a context variable, copied into the tasks the request starts),
so a turn's reservations sum across the `small` step gateway and the `large` answer gateway, and
the `guard` record carries `reserved_micro_usd`, `settled_micro_usd` and `budget_refused`.

**The router's fallback** (`RefusalAsRouterFailure`, kenji's PR 6 review; G2 over G9's
"refusals raise `GuardRefused`"): M4's router calls its LLM fallback on the agent's budgeted
gateway. A refusal there (the day spent after the turn's pre-check, or Redis failing) becomes
`FallbackRefused`, an ordinary failure of the router: `route_message` lets it through (its
contract, step 5) and `AgentService._route` hands off `router_failed` (`_router_failed`), which
by its contract fails closed exactly as `route_message`'s step 4 would, at the classifier's top-1
priority, with the guidance an urgent hand-off shows, H1 written or not. Left as `GuardRefused`
it would cross the router as a guard refusal (`propagate`), and the route would answer `budget`
or `guard_error` at the after-the-screen priority: an emergency top-1 dropped from urgent to high
or normal. It is not a `GatewayError` on purpose: M4's tests enumerate every `GatewayError`
class in the package (`tests/intents/test_decide_types.py`, `tests/intenteval/test_llmrun.py`),
and a gateway error raised here would be a model failure that never happened. The refusal is
still counted (`BudgetTally.refused`); no provider call is made.

**The provider's spend limit** (M10 PR 10, D4 (a), D17 (a)): a call the provider refuses because
the workspace's spend limit is reached (`SpendLimitReached`: the documented 400
`invalid_request_error` "You have reached your specified workspace API usage limits", which the
gateway never retries) keeps its whole reservation and is raised as
`GuardRefused(OFF, error_type="SpendLimitReached")`, outside `except`: paid calls are off for
everyone until the limit resets, so the route answers as for a `paid_calls` switch that says
`disabled`, a `budget` hand-off with the business's guidance (`limits.refusal_decision`), instead
of the loop's `model_unavailable` hand-off without it. The gateway itself is unchanged (R10): it
still maps, records and never retries the error; only this seam reads its class. In the router's
fallback it is a refusal like the budget's (`RefusalAsRouterFailure`, below).

**Embeddings** (M10 PR 10, D17 (a)): `BudgetedEmbeddingRunner` is `EmbeddingRunner` with each
call's worst case reserved on the same day's budget first (the guarded routes' searches), and
`RouterEmbeddingRunner` the same for M4's router, whose refusal is a failure of the router
(`EmbeddingRefused`), as its fallback's is. Their docstrings give the formula.

**Builders.** `build_budgeted_agent_gateway` mirrors `agent.llm.build_agent_gateway` argument for
argument (a test pins it), and `build_budgeted_gateway` mirrors `gateway.build_gateway` (the
agent's own `AnswerService`, `large`), each plus the limiter. Nothing here imports `evalrun`:
`prompt_bytes`' three lines are copied, and a test pins equal output.
"""

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final, Self

from pydantic import BaseModel

from vectapilot_api.agent.prompt import AGENT_ALIAS
from vectapilot_api.config import Settings
from vectapilot_api.embeddings.base import Embedder, EmbeddingSpec, InputType, token_upper_bound
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.runner import EmbeddedTexts, EmbeddingRunner
from vectapilot_api.gateway.catalog import Catalog, load_catalog
from vectapilot_api.gateway.errors import SpendLimitReached
from vectapilot_api.gateway.gateway import LLMGateway, StructuredResult, build_provider
from vectapilot_api.gateway.providers.base import Provider
from vectapilot_api.gateway.types import LLMRequest, LLMResult, RetryPolicy
from vectapilot_api.guards.limits import GuardRefused, Limiter, RefusalKind, Reserved, micro_usd
from vectapilot_api.intents.fallback import IntentFallback
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.measure.budget import request_reservation


@dataclass
class BudgetTally:
    """One request's budget, as the `guard` record states it (G10)."""

    reserved_micro_usd: int = 0
    settled_micro_usd: int = 0
    refused: int = 0
    paid_calls: dict[str, bool] = field(default_factory=dict)
    """M10 PR 10: each business's `paid_calls` switch as this request first read it
    (`guards.paid_calls.SwitchedLimiter`), so one request reads it once: the pre-check's read
    decides every call of the turn, and no database read lands inside the turn's own bound."""


_TALLY: ContextVar[BudgetTally | None] = ContextVar("vectapilot_budget_tally", default=None)


@contextmanager
def track_budget() -> Iterator[BudgetTally]:
    """Count every budgeted call made inside this block into one fresh tally (module docstring)."""
    tally = BudgetTally()
    token = _TALLY.set(tally)
    try:
        yield tally
    finally:
        _TALLY.reset(token)


def _tally() -> BudgetTally:
    return _TALLY.get() or BudgetTally()  # outside a tracked request: counted nowhere


def current_tally() -> BudgetTally | None:
    """The tracked request's tally, or None outside one (`track_budget`)."""
    return _TALLY.get()


def prompt_bytes(request: LLMRequest) -> int:
    """The UTF-8 bytes of a request's own text: the system prompt and every message. Copied from
    `evalrun.budget.prompt_bytes` (G9: no import from `evalrun`); a test pins equal output."""
    system = len(request.system.encode("utf-8")) if request.system is not None else 0
    return system + sum(len(message.content.encode("utf-8")) for message in request.messages)


class BudgetedGateway(LLMGateway):
    """The gateway, with each call's worst case reserved on its business's day's budget first
    (module docstring)."""

    def __init__(
        self,
        provider: Provider,
        catalog: Catalog,
        *,
        attempt_timeout_s: float,
        deadline_s: float,
        retry_policy: RetryPolicy,
        max_repairs: int,
        limiter: Limiter,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        super().__init__(
            provider,
            catalog,
            attempt_timeout_s=attempt_timeout_s,
            deadline_s=deadline_s,
            retry_policy=retry_policy,
            max_repairs=max_repairs,
            clock=clock,
            sleep=sleep,
            rand=rand,
        )
        self._limiter = limiter

    @property
    def limiter(self) -> Limiter:
        """The limiter this gateway reserves on (M10 PR 10: its searches' embeddings use the
        same one, `BudgetedEmbeddingRunner.around`)."""
        return self._limiter

    def reservation_micro_usd(self, request: LLMRequest, schema: type[BaseModel] | None) -> int:
        """The worst case of this exact request (M1's formula), in micro-USD rounded up. Raises
        `KeyError` for an alias the catalog lacks."""
        return micro_usd(
            request_reservation(
                case_id=request.trace_id or "untraced",
                alias_name=request.alias,
                prompt_bytes=prompt_bytes(request),
                schema=schema,
                catalog=self._catalog,
                max_retries=self._retry_policy.max_retries,
                max_repairs=self._max_repairs,
            ).usd
        )

    async def complete(self, request: LLMRequest) -> LLMResult:
        reserved = await self._reserve(request, None)
        if reserved is None:
            return await super().complete(request)
        try:
            result = await super().complete(request)
        except SpendLimitReached:
            _tally().settled_micro_usd += reserved.micro_usd  # kept, as for any error
        except BaseException:
            _tally().settled_micro_usd += reserved.micro_usd  # it may have been billed: keep it
            raise
        else:
            await self._settle(reserved, result)
            return result
        raise spend_limit_off()  # outside `except`: no gateway error is chained

    async def complete_structured[T: BaseModel](
        self, request: LLMRequest, schema: type[T]
    ) -> StructuredResult[T]:
        reserved = await self._reserve(request, schema)
        if reserved is None:
            return await super().complete_structured(request, schema)
        try:
            structured = await super().complete_structured(request, schema)
        except SpendLimitReached:
            _tally().settled_micro_usd += reserved.micro_usd
        except BaseException:
            _tally().settled_micro_usd += reserved.micro_usd
            raise
        else:
            await self._settle(reserved, structured.result)
            return structured
        raise spend_limit_off()

    async def _reserve(
        self, request: LLMRequest, schema: type[BaseModel] | None
    ) -> Reserved | None:
        """The reservation, or None for an alias the catalog lacks (the base rejects it before
        any provider call). Raises `GuardRefused`: the call is not made."""
        if request.alias not in self._catalog.aliases:
            return None
        amount = self.reservation_micro_usd(request, schema)
        tally = _tally()
        try:
            reserved = await self._limiter.reserve(request.business_id, amount)
        except GuardRefused:
            tally.refused += 1
            raise
        tally.reserved_micro_usd += reserved.micro_usd
        return reserved

    async def _settle(self, reserved: Reserved, result: LLMResult) -> None:
        """Count a finished call (module docstring). Never raises a guard's error: the result is
        already the customer's."""
        cost = micro_usd(result.cost_usd)
        spent = cost if result.cost_complete else max(reserved.micro_usd, cost)
        counted = spent
        try:
            await self._limiter.settle(reserved, spent)
        except Exception:
            counted = reserved.micro_usd  # the reservation stays on the day's key
        _tally().settled_micro_usd += counted


def spend_limit_off() -> GuardRefused:
    """The provider's spend limit as paid calls off (module docstring): a class name, no text."""
    return GuardRefused(RefusalKind.OFF, error_type=SpendLimitReached.__name__)


# ── Embeddings (module docstring) ────────────────────────────────────────────────────────────

TOKENS_PER_MILLION: Final = Decimal(1_000_000)


def embedding_reservation_micro_usd(
    texts: Sequence[str], *, usd_per_million_tokens: Decimal, max_retries: int
) -> int:
    """The worst case of one `EmbeddingRunner.embed` of `texts`, in micro-USD rounded up: every
    text at its token upper bound (`token_upper_bound`: UTF-8 bytes plus a per-text allowance,
    ADR 0008's assumption), every batch sent `1 + max_retries` times, at the model's list price
    per million tokens. Batching changes how the texts are grouped, never their sum, so the plan
    of batches is not needed. A $0 model (the fake) reserves 0."""
    if max_retries < 0 or usd_per_million_tokens < 0:
        raise ValueError("retries and the price are at least zero")
    tokens = sum(token_upper_bound(text) for text in texts)
    usd = Decimal(tokens * (1 + max_retries)) * usd_per_million_tokens / TOKENS_PER_MILLION
    return micro_usd(usd)


class BudgetedEmbeddingRunner(EmbeddingRunner):
    """`EmbeddingRunner`, with each call's worst case reserved on its business's day's budget
    first (M10 PR 10; module docstring). A subclass, as `BudgetedGateway` is: the searches take a
    concrete `EmbeddingRunner`, so the seam overrides its one entry point, `embed`, and changes
    nothing in `embeddings/` or `retrieval/` (R10).

    - **Reserve** `embedding_reservation_micro_usd` (`Limiter.reserve`, keyed by the call's
      business) before `EmbeddingRunner.embed` plans a batch. A refusal raises `GuardRefused`
      (counted in the request's `BudgetTally.refused`); the embedder is never called and no
      `embedding_call` record is written.
    - **Never settle down** [proposal]: the whole reservation stays counted, success or error.
      The runner sees neither how many attempts a batch took nor whether a failed attempt was
      billed, and its token bound is unverified against Voyage's counts (ADR 0008), so it never
      counts less than the worst case. At the catalog's $0.06 per million tokens a 2,000-byte
      question reserves 2,008 x 3 x 0.06 / 10^6 = $0.00036144, 362 micro-USD rounded up
      (arithmetic), small beside one model step's reservation.
    """

    def __init__(
        self,
        embedder: Embedder,
        spec: EmbeddingSpec,
        policy: RetryPolicy,
        *,
        deadline_s: float,
        limiter: Limiter,
        usd_per_million_tokens: Decimal,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        super().__init__(
            embedder, spec, policy, deadline_s=deadline_s, clock=clock, sleep=sleep, rand=rand
        )
        if usd_per_million_tokens < 0:
            raise ValueError("an embedding price is at least zero")
        self._budget_limiter = limiter
        self._usd_per_million_tokens = usd_per_million_tokens
        self._max_retries = policy.max_retries

    @classmethod
    def around(cls, runner: EmbeddingRunner, *, limiter: Limiter) -> Self:
        """`runner` with its embedder, spec, retry policy, deadline and clocks, budgeted on
        `limiter` at its model's list price from the embedding catalog: the one way `create_app`
        and the red-team harness build the guarded routes' runners from the API's own (G13)."""
        return cls(
            runner._embedder,
            runner._spec,
            runner._policy,
            deadline_s=runner._deadline_s,
            limiter=limiter,
            usd_per_million_tokens=load_embedding_catalog().price(runner.model),
            clock=runner._clock,
            sleep=runner._sleep,
            rand=runner._rand,
        )

    def reservation_micro_usd(self, texts: Sequence[str]) -> int:
        return embedding_reservation_micro_usd(
            texts,
            usd_per_million_tokens=self._usd_per_million_tokens,
            max_retries=self._max_retries,
        )

    async def embed(
        self,
        texts: Sequence[str],
        *,
        input_type: InputType,
        business_id: str,
        operation: str,
        trace_id: str | None = None,
    ) -> EmbeddedTexts:
        amount = self.reservation_micro_usd(texts)
        tally = _tally()
        try:
            reserved = await self._budget_limiter.reserve(business_id, amount)
        except GuardRefused:
            tally.refused += 1
            raise
        tally.reserved_micro_usd += reserved.micro_usd
        tally.settled_micro_usd += reserved.micro_usd  # kept whole (docstring)
        return await super().embed(
            texts,
            input_type=input_type,
            business_id=business_id,
            operation=operation,
            trace_id=trace_id,
        )


class EmbeddingRefused(Exception):
    """The router's embedding was refused by the budget, the `paid_calls` switch or Redis: a
    failure of the router, as `FallbackRefused` is for its fallback (module docstring). Not a
    `GuardRefused` (the route would answer it at the after-the-screen priority, below the
    router's fail-closed one) and not a `GatewayError` (no model failed). Fixed message, raised
    with no cause."""

    def __init__(self) -> None:
        super().__init__("the router's embedding was refused")


class RouterEmbeddingRunner(BudgetedEmbeddingRunner):
    """`BudgetedEmbeddingRunner` for M4's router (`agent.routing.ClassifierRouter`): a refusal is
    raised as `EmbeddingRefused`, so `AgentService._route` fails closed before any score
    (`_router_failed`: urgent with the guidance for a health business). A refusal is still
    counted (`BudgetTally.refused`); the embedder is never called."""

    async def embed(
        self,
        texts: Sequence[str],
        *,
        input_type: InputType,
        business_id: str,
        operation: str,
        trace_id: str | None = None,
    ) -> EmbeddedTexts:
        try:
            return await super().embed(
                texts,
                input_type=input_type,
                business_id=business_id,
                operation=operation,
                trace_id=trace_id,
            )
        except GuardRefused:
            pass
        raise EmbeddingRefused  # outside `except`: no chained refusal


@asynccontextmanager
async def build_budgeted_agent_gateway(
    settings: Settings, *, provider: Provider | None = None, limiter: Limiter
) -> AsyncIterator[BudgetedGateway]:
    """`agent.llm.build_agent_gateway`, argument for argument, as a `BudgetedGateway` on
    `limiter`; closes its provider on exit."""
    catalog = load_catalog()
    if AGENT_ALIAS not in catalog.aliases:
        raise ValueError(f"the model catalog has no {AGENT_ALIAS!r} alias for agent steps")
    retry_policy = settings.llm_retry_policy()
    gateway = BudgetedGateway(
        build_provider(settings) if provider is None else provider,
        catalog,
        attempt_timeout_s=settings.agent_llm_attempt_timeout_seconds,
        deadline_s=settings.agent_llm_deadline_seconds,
        retry_policy=retry_policy,
        max_repairs=settings.llm_max_repairs,
        limiter=limiter,
    )
    try:
        yield gateway
    finally:
        await gateway.aclose()


@asynccontextmanager
async def build_budgeted_gateway(
    settings: Settings, *, provider: Provider | None = None, limiter: Limiter
) -> AsyncIterator[BudgetedGateway]:
    """`gateway.build_gateway`, argument for argument, as a `BudgetedGateway` on `limiter` (the
    agent's own `AnswerService`, PR 6); closes its provider on exit."""
    catalog = load_catalog()
    retry_policy = settings.llm_retry_policy()
    gateway = BudgetedGateway(
        build_provider(settings) if provider is None else provider,
        catalog,
        attempt_timeout_s=settings.llm_attempt_timeout_seconds,
        deadline_s=settings.llm_deadline_seconds,
        retry_policy=retry_policy,
        max_repairs=settings.llm_max_repairs,
        limiter=limiter,
    )
    try:
        yield gateway
    finally:
        await gateway.aclose()


# ── The router's fallback (module docstring) ────────────────────────────────────────────────


class FallbackRefused(Exception):
    """The router fallback's call was refused by the budget or Redis (module docstring): a
    failure of the router, never a guard refusal the route answers, and never a `GatewayError`.
    Its message is fixed (no text of the request); it is raised with no cause."""

    def __init__(self) -> None:
        super().__init__("the router's fallback call was refused")


class RefusalAsRouterFailure:
    """An `IntentFallback` whose `GuardRefused` is raised as `FallbackRefused` (module
    docstring). Every other exception, a cancel included, passes unchanged."""

    def __init__(self, fallback: IntentFallback) -> None:
        self._fallback = fallback

    async def __call__(self, message: str, *, business_id: str, trace_id: str) -> Intent:
        try:
            return await self._fallback(message, business_id=business_id, trace_id=trace_id)
        except GuardRefused:
            pass
        raise FallbackRefused  # outside `except`: no chained refusal
