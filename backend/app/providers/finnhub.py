"""Finnhub stock quotes (fallback), as an adapter over `connectors.finnhub`.

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from typing import Dict, Optional

from connectors import BadData
from connectors.finnhub import FinnhubClient, FinnhubClientConfig


class FinnhubProvider:
    """Finnhub market data provider."""

    def __init__(self, api_key: str, client: Optional[FinnhubClient] = None):
        self._api_key = api_key
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> FinnhubClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = FinnhubClient(FinnhubClientConfig(api_key=self._api_key))
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()

    async def get_quote(self, symbol: str) -> Dict:
        """USD quote. No positive price raises a `connectors.SourceError`."""
        q = await self.client.get_quote(symbol)
        if q.price <= 0:
            raise BadData("finnhub: no usable price", source="finnhub")
        return {
            "symbol": symbol,
            "price": q.price,
            "change": round(q.change or 0, 2),
            "changePercent": round(q.change_percent or 0, 2),
            "timestamp": q.timestamp,
            "currency": "USD",
            "high": q.high or 0,
            "low": q.low or 0,
            "open": q.open or 0,
            "previousClose": q.previous_close or 0,
        }
