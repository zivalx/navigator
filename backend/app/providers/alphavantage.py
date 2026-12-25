"""Alpha Vantage US market movers, as an adapter over `connectors.alphavantage`.

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from typing import Dict, List, Optional

from connectors.alphavantage import AlphaVantageClient, AlphaVantageClientConfig, AVMover


def _mover_dicts(movers: List[AVMover]) -> List[Dict]:
    """Movers without a positive price are skipped."""
    return [
        {
            "symbol": m.symbol,
            "name": "",
            "price": round(m.price, 2),
            "change": round(m.change, 2),
            "changePercent": round(m.change_percent, 2),
            "volume": m.volume,
            "source": "alphavantage",
        }
        for m in movers
        if round(m.price, 2) > 0
    ]


class AlphaVantageProvider:
    """Alpha Vantage provider: real market-wide data."""

    def __init__(self, api_key: str, client: Optional[AlphaVantageClient] = None):
        self._api_key = api_key
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> AlphaVantageClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = AlphaVantageClient(AlphaVantageClientConfig(api_key=self._api_key))
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()

    async def get_all_movers(self) -> Dict[str, List[Dict]]:
        """A single API call returns gainers and losers for the whole US market."""
        movers = await self.client.get_top_movers()
        return {
            "gainers": _mover_dicts(movers.gainers),
            "losers": _mover_dicts(movers.losers),
        }
