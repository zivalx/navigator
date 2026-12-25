"""CNN Fear & Greed Index (stocks sentiment), as an adapter over
`connectors.fear_greed`.

The connector owns the request (browser headers, pacing, retries, breaker) and
the parsing; connector errors (`connectors.SourceError` subclasses) propagate.
"""
from typing import Dict, Optional

from connectors.fear_greed import CnnFearGreedClient, CnnFearGreedConfig


class CNNFearGreedProvider:
    """CNN Fear & Greed Index provider (stocks sentiment)."""

    def __init__(self, client: Optional[CnnFearGreedClient] = None):
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> CnnFearGreedClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = CnnFearGreedClient(CnnFearGreedConfig(timeout=10))
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()

    async def get_fear_greed(self) -> Dict:
        """The current index: value, rating and change since the previous close."""
        reading = await self.client.get_index()
        return {
            "value": round(reading.value, 2),
            "rating": reading.rating,
            "change": None if reading.change is None else round(reading.change, 2),
        }
