"""A cache hit on the guarded `POST /v1/answer` still meets the output check (M9 PR 7; zara 3 and
noah 2 of PR 7's review; O14). Unit.

`test_content_addressing.py` shows that `check_reply` finds a dose instruction in a hit's text;
this test shows the guarded route acting on it. The real app (`create_app`, `guard_answer =
"on"`) with the fixture guard folder and corpus (`tests/guards/fixtures`: `fx-shop` is an
ecommerce business, so it may be in an allow-set), the guarded `AnswerService` over the
screening search stand-ins, and a plain `LLMGateway` holding an in-test `RedisResponseCache` over
the fake Redis (the stand-in for what PR 8b would wire; nothing in `src/` hands a gateway a store
in M9). The output check is H3 (`check_reply`, the default `create_app` builds), the matcher a
fixed lookup (`LookupMatcher`, not H1).

The first answer (a miss) is withheld with a `guard_output` hand-off; the second, served from the
cache without a model call, is withheld the same way: a hit is never a "$0, already checked"
shortcut past `check_reply`.
"""

import uuid
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient

from tests.cache.helpers import FakeRedis
from tests.cache.test_content_addressing import RecordingStore, answered, gateway_with
from tests.conftest import make_settings
from tests.embeddings.scripted import ScriptedEmbedder
from tests.guards.agent_helpers import SHOP, LookupMatcher
from tests.guards.helpers import CORPUS_DIR, GUARD_DIR, use_answer_key_selftest
from tests.retrieval.standins import build_search, hit
from vectapilot_api.answer.router import get_guarded_answer_service
from vectapilot_api.answer.service import AnswerService, RagConfig
from vectapilot_api.business import BUSINESS_HEADER
from vectapilot_api.cache.store import AllowSet
from vectapilot_api.db import Database
from vectapilot_api.gateway.providers.fake import FakeProvider
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.guards.search import ScreeningSearchService
from vectapilot_api.intents.policy import BusinessType
from vectapilot_api.main import create_app

CONFIG: Final = RagConfig(min_score=0.3, context_k=5, weak_evidence_outcome="dont_know")
QUESTION: Final = "How do I use the ear drops I bought?"
DOSE: Final = "Give him 5 drops 3 times a day."
"""The dose instruction `test_content_addressing.py` shows `check_reply` finds."""
CHUNK: Final = hit(
    "Ear drops: see the leaflet in the box.",
    0.82,
    source_id="ear-drops",
    chunk_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
)


@pytest.fixture(autouse=True)
def registered(monkeypatch: pytest.MonkeyPatch) -> None:
    async def business_exists(self: Database, business_id: str) -> bool:
        return True

    monkeypatch.setattr(Database, "business_exists", business_exists)
    use_answer_key_selftest(monkeypatch)


def test_a_cached_dose_instruction_is_withheld_on_the_guarded_route_hit_or_miss() -> None:
    provider = FakeProvider([answered(CHUNK, DOSE)])
    store = RecordingStore(FakeRedis(), AllowSet.of({SHOP: {BusinessType.ECOMMERCE}}))
    gateway = gateway_with(provider, store)
    stand_in = build_search({SHOP: [CHUNK]}, embedder=ScriptedEmbedder())
    matcher = LookupMatcher()
    screening = ScreeningSearchService(
        stand_in.database,
        stand_in.service._runner,
        matcher=matcher,
        retrieval=stand_in.service.retrieval,
        search=stand_in.standin,
        stored_models=stand_in.stored,
    )
    guarded = AnswerService(screening, gateway, CONFIG)
    settings = make_settings(guard_answer="on", corpus_dir=CORPUS_DIR, guard_config_dir=GUARD_DIR)
    app = create_app(settings, limiter=FakeLimiter(), matcher=matcher)
    app.dependency_overrides[get_guarded_answer_service] = lambda: guarded

    def ask(client: TestClient) -> dict[str, Any]:
        response = client.post(
            "/v1/answer", json={"question": QUESTION}, headers={BUSINESS_HEADER: SHOP}
        )
        assert response.status_code == 200, response.text
        assert DOSE not in response.text
        body: dict[str, Any] = response.json()
        return body

    with TestClient(app) as client:
        miss = ask(client)
        assert len(provider.calls) == 1 and len(store.sets) == 1  # the model's text was stored
        hit_body = ask(client)

    assert len(provider.calls) == 1  # the second answer came from the cache
    assert store.gets[0] == store.gets[1] == store.sets[0]
    for body in (miss, hit_body):
        assert (body["kind"], body["reason"]) == ("handoff", "guard_output")
