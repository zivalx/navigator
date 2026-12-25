"""MarketAux news, as an adapter over `connectors.marketaux`.

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from connectors.marketaux import MarketauxArticle, MarketauxClient, MarketauxClientConfig


class MarketauxProvider:
    """MarketAux provider."""

    def __init__(self, api_key: str, client=None):
        self.api_key = api_key
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> MarketauxClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = MarketauxClient(MarketauxClientConfig(api_token=self.api_key, timeout=10))
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def get_news(self, limit: int = 50) -> list[MarketauxArticle]:
        """Latest English news with entities."""
        return await self.client.get_news(language="en", filter_entities=True, limit=limit)
