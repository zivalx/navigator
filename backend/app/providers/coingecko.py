"""CoinGecko crypto quotes (no API key needed), as an adapter over `connectors.coingecko`.

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from datetime import datetime, timezone
from typing import Dict, Optional

from connectors import BadData
from connectors.coingecko import COIN_IDS, CoinGeckoClient, coin_id


class CoinGeckoProvider:
    """CoinGecko crypto data provider."""

    def __init__(self, client: Optional[CoinGeckoClient] = None):
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> CoinGeckoClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = CoinGeckoClient()
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()

    def supports_symbol(self, symbol: str, asset_type: str = "stock") -> bool:
        """CoinGecko only supports crypto."""
        return asset_type == "crypto" and symbol.upper() in COIN_IDS

    async def get_quote(self, symbol: str) -> Dict:
        """USD quote. No positive price raises `connectors.BadData`."""
        wanted = coin_id(symbol)
        coin = (await self.client.get_prices([wanted])).get(wanted)
        if coin is None or coin.price <= 0:
            raise BadData("coingecko: no usable price", source="coingecko")
        change_percent = coin.change_24h_pct or 0
        return {
            "symbol": symbol.upper(),
            "price": coin.price,
            "change": round(coin.price * (change_percent / 100), 2),
            "changePercent": round(change_percent, 2),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "currency": "USD",
            "volume24h": coin.volume_24h or 0,
        }
