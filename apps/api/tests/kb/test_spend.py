"""`kb.spend.CappedEmbedder`: every request reserved against `--max-usd` before it is sent (M10
PR 8; ananya M3). The inner embedder is the fake: nothing here is paid."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

import pytest

from vectapilot_api.embeddings.base import Embeddings, InputType, token_upper_bound
from vectapilot_api.embeddings.catalog import load_embedding_catalog
from vectapilot_api.embeddings.fake import FakeEmbedder
from vectapilot_api.kb.spend import CappedEmbedder, SpendCapReached, request_reservation

pytestmark = pytest.mark.anyio

BUSINESS: Final = "paws-and-co"
PRICE: Final = Decimal("0.12")
TEXTS: Final = ("one text", "and another")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Counting(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__(load_embedding_catalog().resolve("fake", None, 1024))
        self.sent: list[int] = []
        self.closed = False

    async def embed(
        self, texts: Sequence[str], *, input_type: InputType, business_id: str
    ) -> Embeddings:
        self.sent.append(len(texts))
        return await super().embed(texts, input_type=input_type, business_id=business_id)

    async def aclose(self) -> None:
        self.closed = True


def test_a_reservation_is_the_token_bound_at_the_list_price() -> None:
    tokens = sum(token_upper_bound(text) for text in TEXTS)
    assert request_reservation(TEXTS, PRICE) == Decimal(tokens) * PRICE / Decimal(1_000_000)


async def test_requests_within_the_cap_are_sent_and_reserved() -> None:
    inner = Counting()
    capped = CappedEmbedder(inner, usd_per_million_tokens=PRICE, cap_usd=Decimal("0.01"))

    await capped.embed(TEXTS, input_type="document", business_id=BUSINESS)
    await capped.embed(TEXTS, input_type="document", business_id=BUSINESS)

    assert inner.sent == [2, 2]
    assert capped.reserved_usd == 2 * request_reservation(TEXTS, PRICE)


async def test_the_request_that_would_pass_the_cap_is_never_sent() -> None:
    inner = Counting()
    one = request_reservation(TEXTS, PRICE)
    capped = CappedEmbedder(inner, usd_per_million_tokens=PRICE, cap_usd=one * 3 / 2)

    await capped.embed(TEXTS, input_type="document", business_id=BUSINESS)
    with pytest.raises(SpendCapReached) as stopped:
        await capped.embed(TEXTS, input_type="document", business_id=BUSINESS)

    assert inner.sent == [2]  # the second request was refused before it was sent
    assert capped.reserved_usd == one
    assert "stopped before sending it" in str(stopped.value)


async def test_a_reservation_exactly_at_the_cap_is_allowed() -> None:
    inner = Counting()
    one = request_reservation(TEXTS, PRICE)
    capped = CappedEmbedder(inner, usd_per_million_tokens=PRICE, cap_usd=one)

    await capped.embed(TEXTS, input_type="query", business_id=BUSINESS)

    assert capped.reserved_usd == one


async def test_the_wrapper_passes_model_dimension_and_close_through() -> None:
    inner = Counting()
    capped = CappedEmbedder(inner, usd_per_million_tokens=PRICE, cap_usd=Decimal("1"))

    await capped.aclose()

    assert (capped.model, capped.dimension, inner.closed) == (inner.model, 1024, True)


@pytest.mark.parametrize(("price", "cap"), [(PRICE, Decimal(0)), (Decimal(-1), Decimal(1))])
def test_a_cap_must_be_positive_and_a_price_not_negative(price: Decimal, cap: Decimal) -> None:
    with pytest.raises(ValueError, match="the cap must be above 0"):
        CappedEmbedder(Counting(), usd_per_million_tokens=price, cap_usd=cap)
