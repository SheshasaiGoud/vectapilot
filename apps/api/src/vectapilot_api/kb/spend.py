"""The `--max-usd` cap of a paid knowledge-base command (M10 PR 8; D11 (a), D4, ananya M3).

`CappedEmbedder` wraps the paid embedder. Before **every request** it sends (each attempt the
runner's retries make counts again), it reserves that request's worst-case cost and refuses it,
before anything is sent, when the reservation would take the run past the cap:

    reserve = sum(token_upper_bound(text) for text in request) * usd_per_million_tokens / 1,000,000

- `token_upper_bound` is the embeddings package's own bound (UTF-8 bytes plus 8 per text): an
  assumption, like M1's, that one token covers at least one byte; not a documented fact.
- The price is the catalog's list price (`embeddings/models.toml`), with no free allowance
  applied, so the reservation never assumes a discount.
- A failed or retried request keeps its reservation (it may have been billed).

A guard against mistakes, not against automation: what keeps an agent from a paid run is that the
key (shesha's own Voyage key under D4, separate from the server's) never enters an agent's
environment; the provider's spend limit is the backstop.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from vectapilot_api.embeddings.base import Embedder, Embeddings, InputType, token_upper_bound
from vectapilot_api.gateway.types import BusinessId

TOKENS_PER_MTOK: Final = Decimal(1_000_000)


class SpendCapReached(Exception):
    """The next request's reservation would pass `--max-usd`: nothing was sent for it."""

    def __init__(self, cap_usd: Decimal) -> None:
        super().__init__(
            f"the next embedding request could pass --max-usd {cap_usd}: stopped before sending"
            " it (documents stored so far stay; a re-run skips them)"
        )


def request_reservation(texts: Sequence[str], usd_per_million_tokens: Decimal) -> Decimal:
    """One request's worst-case cost (module docstring)."""
    tokens = sum(token_upper_bound(text) for text in texts)
    return Decimal(tokens) * usd_per_million_tokens / TOKENS_PER_MTOK


class CappedEmbedder:
    """An `Embedder` that reserves each request's worst case against a cap (module docstring)."""

    def __init__(
        self, inner: Embedder, *, usd_per_million_tokens: Decimal, cap_usd: Decimal
    ) -> None:
        if cap_usd <= 0 or usd_per_million_tokens < 0:
            raise ValueError("the cap must be above 0 and the price not below 0")
        self._inner = inner
        self._price = usd_per_million_tokens
        self._cap = cap_usd
        self._reserved = Decimal(0)

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def dimension(self) -> int:
        return self._inner.dimension

    @property
    def reserved_usd(self) -> Decimal:
        """Everything reserved so far: an upper bound on what the run cost."""
        return self._reserved

    async def embed(
        self, texts: Sequence[str], *, input_type: InputType, business_id: BusinessId
    ) -> Embeddings:
        reservation = request_reservation(texts, self._price)
        if self._reserved + reservation > self._cap:
            raise SpendCapReached(self._cap)
        self._reserved += reservation
        return await self._inner.embed(texts, input_type=input_type, business_id=business_id)

    async def aclose(self) -> None:
        await self._inner.aclose()
