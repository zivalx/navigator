"""Polygon.io quotes and US movers, as an adapter over `connectors.polygon`.

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from typing import Dict, List, Literal, Optional

from connectors import BadData
from connectors.polygon import PolygonClient, PolygonClientConfig


class PolygonProvider:
    """Polygon.io market data provider."""

    def __init__(self, api_key: str, client: Optional[PolygonClient] = None):
        self._api_key = api_key
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> PolygonClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = PolygonClient(PolygonClientConfig(api_key=self._api_key))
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
        """Previous session's bar. No positive close raises `connectors.BadData`."""
        bar = await self.client.get_previous_close(symbol)
        if bar.close <= 0:
            raise BadData("polygon: no usable price", source="polygon")
        change = bar.close - bar.open
        change_percent = (change / bar.open * 100) if bar.open else 0
        return {
            "symbol": symbol,
            "price": bar.close,
            "change": round(change, 2),
            "changePercent": round(change_percent, 2),
            "timestamp": bar.timestamp,
            "currency": "USD",
            "volume": bar.volume,
            "high": bar.high,
            "low": bar.low,
            "open": bar.open,
        }

    async def get_movers(
        self, direction: Literal["gainers", "losers"] = "gainers", limit: int = 10
    ) -> List[Dict]:
        """Top gainers or losers. Tickers without a positive close are skipped."""
        results = []
        for ticker in await self.client.get_movers(direction):
            price = round(ticker.day.close or 0, 2)
            if price <= 0:
                continue
            prev_close = ticker.prev_day.close or 0
            change = ticker.day.close - prev_close if prev_close else 0
            change_pct = (change / prev_close * 100) if prev_close else 0
            results.append({
                "symbol": ticker.symbol,
                "name": "",
                "price": price,
                "change": round(change, 2),
                "changePercent": round(change_pct, 2),
                "volume": ticker.day.volume or 0,
                "source": "polygon",
            })
        return results[:limit]
