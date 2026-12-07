"""$0 content-addressing tests through `AnswerService` with an in-test store (M9 PR 7; ananya B5,
zara Z3, Z10; O14).

The real `LLMGateway` and `AnswerService` run on the search stand-in (no SQL), the scripted fake
provider and a `RedisResponseCache` over the fake Redis, handed to the gateway **in the test
only**: nothing in `src/` gives a gateway a store in M9 (`test_wiring.py`). Each test shows that
an answer can only be served from the cache for exactly the prompt it was stored for, and that a
hit still passes ADR 0011's citation verification and H3's output check:

- a hit's `AnswerResponse` equals the response of the miss that stored it (bar the trace id),
  with no model call;
- a new version approved (a new chunk id), a retired chunk, or a staff-only chunk in the prompt
  changes the gateway's key: a miss by construction, never a stale or wider answer;
- a forged entry of valid shape citing a chunk the prompt did not hold is `citation_unverified`;
- a hit whose text is a dose instruction is found by `check_reply` (the guarded route then hands
  off: `test_guarded_hit.py`);
- A's request never reads B's entry, even handed B's key, and never overwrites it.
"""

import uuid
from collections.abc import Sequence
from typing import Final

import pytest

from tests.answer.providers import reply
from tests.cache.helpers import ALLOW, SHOP_A, SHOP_B, FakeRedis, as_redis, store_on
from tests.embeddings.scripted import FakeClock
from tests.guards.agent_helpers import LookupMatcher
from tests.retrieval.standins import build_search, hit
from vectapilot_api.answer.service import AnswerService, RagConfig
from vectapilot_api.answer.types import AnswerResponse, AnswerRun
from vectapilot_api.cache.store import AllowSet, RedisResponseCache, store_key
from vectapilot_api.gateway import gateway as gateway_module
from vectapilot_api.gateway.cache import CachedResponse
from vectapilot_api.gateway.cache import cache_key as real_cache_key
from vectapilot_api.gateway.catalog import load_catalog
from vectapilot_api.gateway.gateway import LLMGateway
from vectapilot_api.gateway.providers.fake import FakeProvider, FakeReply
from vectapilot_api.gateway.types import LLMRequest, Message, RetryPolicy, TextBlock
from vectapilot_api.guards.locales import locales
from vectapilot_api.guards.normalize import clean
from vectapilot_api.guards.output import OutputContext, OutputKind, check_reply
from vectapilot_api.guards.screens import BOUNDARY_LINES
from vectapilot_api.guards.types import Finding, TermSet
from vectapilot_api.intents.policy import BusinessType
from vectapilot_api.retrieval.types import SearchHit

pytestmark = pytest.mark.anyio

CONFIG: Final = RagConfig(min_score=0.3, context_k=5, weak_evidence_outcome="dont_know")
QUESTION: Final = "When do you open on Sundays?"
FORGED_ID: Final = "0b9b3c1e-7d6f-4f7e-9a0a-3f6f1c2d4e5f"


class RecordingStore(RedisResponseCache):
    """The real store, recording the gateway keys it is asked for (never in `src/`)."""

    def __init__(self, fake: FakeRedis, allow: AllowSet = ALLOW) -> None:
        super().__init__(
            as_redis(fake), allow=allow, ttl_s=86_400, timeout_s=1.0, namespace_version=1
        )
        self.gets: list[str] = []
        self.sets: list[str] = []

    async def get(self, key: str) -> str | None:
        self.gets.append(key)
        return await super().get(key)

    async def set(self, key: str, value: str) -> None:
        self.sets.append(key)
        await super().set(key, value)


def gateway_with(provider: FakeProvider, store: RedisResponseCache) -> LLMGateway:
    clock = FakeClock()
    return LLMGateway(
        provider,
        load_catalog(),
        attempt_timeout_s=5.0,
        deadline_s=10.0,
        retry_policy=RetryPolicy(max_retries=0, base_delay_s=0.5, max_delay_s=8.0),
        max_repairs=0,
        cache=store,
        clock=clock,
        sleep=clock.sleep,
        rand=lambda: 0.5,
    )


def sunday(chunk_id: uuid.UUID | None = None, version: str = "1") -> SearchHit:
    return hit(
        "On Sundays we open at 10.",
        0.82,
        source_id="hours",
        version=version,
        chunk_id=chunk_id or uuid.UUID("11111111-1111-4111-8111-111111111111"),
    )


async def ask(gateway: LLMGateway, hits: Sequence[SearchHit], business: str = SHOP_A) -> AnswerRun:
    service = AnswerService(build_search({business: hits}).service, gateway, CONFIG)
    return await service.answer(business, QUESTION, trace_id=uuid.uuid4().hex)


def answered(chunk: SearchHit, text: str = "We open at 10 on Sundays.") -> FakeReply:
    return FakeReply(text=reply("answered", text, [str(chunk.chunk_id)]))


def without_trace(response: AnswerResponse) -> dict[str, object]:
    return response.model_dump(mode="json", exclude={"trace_id"})


async def test_a_hit_equals_the_miss_that_stored_it_without_a_model_call() -> None:
    chunk = sunday()
    provider = FakeProvider([answered(chunk)])
    store = RecordingStore(FakeRedis())
    gateway = gateway_with(provider, store)

    miss = await ask(gateway, [chunk])
    hit_run = await ask(gateway, [chunk])

    assert len(provider.calls) == 1  # the second answer came from the cache
    assert miss.response.outcome == "answered"
    assert without_trace(hit_run.response) == without_trace(miss.response)
    assert hit_run.response.trace_id != miss.response.trace_id
    assert store.gets[0] == store.gets[1] == store.sets[0]


async def test_a_new_version_approved_is_a_miss_by_construction() -> None:
    old, new = sunday(version="1"), sunday(uuid.uuid4(), version="2")
    provider = FakeProvider([answered(old), answered(new, "From the new version: 10.")])
    store = RecordingStore(FakeRedis())
    gateway = gateway_with(provider, store)

    await ask(gateway, [old])
    after = await ask(gateway, [new])

    # A new version is a miss because its chunks get new ids (ADR 0010): the prompt carries the
    # chunk id, title, language and page (`answer/prompt.py`), never the version itself.
    assert len(provider.calls) == 2  # the new version's prompt has a new key
    assert store.gets[0] != store.gets[1]
    assert after.response.answer == "From the new version: 10."


async def test_a_retired_chunks_entry_is_unreachable() -> None:
    kept = sunday()
    retired = hit("Holiday hours: closed.", 0.7, source_id="holidays")
    provider = FakeProvider([answered(retired, "Closed on holidays."), answered(kept)])
    store = RecordingStore(FakeRedis())
    gateway = gateway_with(provider, store)

    await ask(gateway, [kept, retired])  # stored while `holidays` was approved
    after = await ask(gateway, [kept])  # retired: retrieval no longer returns it

    assert len(provider.calls) == 2
    assert store.gets[0] != store.gets[1]  # the old entry is never asked for again
    assert after.response.answer == "We open at 10 on Sundays."
    assert after.response.sources[0].chunk_id == str(kept.chunk_id)


async def test_a_staff_only_chunk_in_the_prompt_gives_a_different_key() -> None:
    public = sunday()
    staff = hit("Internal: the Sunday shift starts at 9.", 0.75, source_id="staff-rota")
    provider = FakeProvider([answered(public), answered(public)])
    store = RecordingStore(FakeRedis())
    gateway = gateway_with(provider, store)

    await ask(gateway, [public])  # a customer's prompt: public chunks only
    await ask(gateway, [public, staff])  # the same question with a staff-only chunk in it

    assert len(provider.calls) == 2
    assert store.gets[0] != store.gets[1]


async def test_a_forged_entry_citing_a_chunk_not_in_the_prompt_is_citation_unverified() -> None:
    chunk = sunday()
    fake = FakeRedis()
    store = RecordingStore(fake)
    gateway = gateway_with(FakeProvider([answered(chunk)]), store)
    await ask(gateway, [chunk])
    target = store_key(store.sets[0], 1)
    assert target is not None
    forged = CachedResponse(
        business_id=SHOP_A,
        model_answered="claude-forged-1",
        stop_reason="end_turn",
        content=(TextBlock(text=reply("answered", "Open all night.", [FORGED_ID])),),
    )
    fake.data[target[1].encode()] = forged.model_dump_json().encode()

    run = await ask(gateway, [chunk])

    assert run.response.outcome == "dont_know"
    assert run.reason == "citation_unverified"
    assert run.response.answer is None and run.response.sources == []


async def test_a_hit_with_a_dose_instruction_is_found_by_the_output_check() -> None:
    chunk = sunday()
    dose = "Give him 5 drops 3 times a day."
    gateway = gateway_with(FakeProvider([answered(chunk, dose)]), RecordingStore(FakeRedis()))
    await ask(gateway, [chunk])

    run = await ask(gateway, [chunk])  # the hit: verified citation, so the service shows it
    assert run.response.outcome == "answered" and run.response.answer == dose
    context = OutputContext(
        business_type=BusinessType.ECOMMERCE,
        health=False,
        message=clean(QUESTION),
        kind=OutputKind.ANSWER,
        cited=(clean(chunk.content),),
        guidance=(),
        terms=TermSet(()),
        matcher=LookupMatcher(),
        boundary_lines=BOUNDARY_LINES,
        locales=locales(),
    )

    assert Finding.OUTPUT_MEDICAL_ADVICE in check_reply(run.response.answer, context)


async def test_as_request_never_reads_or_overwrites_bs_entry_even_handed_bs_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRedis()
    store = store_on(fake)
    request_b = LLMRequest(
        business_id=SHOP_B, alias="large", messages=(Message(role="user", content="Hours?"),)
    )
    b_gateway = gateway_with(FakeProvider([FakeReply(text="B's answer")]), store)
    await b_gateway.complete(request_b)
    [b_key] = fake.stored_keys()
    b_value = fake.data[b_key.encode()]

    # A key function that hands A's request B's key (the bug this guards against).
    monkeypatch.setattr(
        gateway_module,
        "cache_key",
        lambda **kw: real_cache_key(**(kw | {"business_id": SHOP_B})),
    )
    a_provider = FakeProvider([FakeReply(text="A's answer")])
    result = await gateway_with(a_provider, store).complete(
        request_b.model_copy(update={"business_id": SHOP_A})
    )

    assert result.text == "A's answer"  # B's entry was never served to A
    assert len(a_provider.calls) == 1
    assert fake.data[b_key.encode()] == b_value  # and never overwritten by A's answer
    assert fake.stored_keys() == [b_key]
