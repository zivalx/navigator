"""ExchangeRate-API, as an adapter over `connectors.exchangerate`.

With a key the connector calls the v6 pair endpoint, without one the open v4
endpoint. Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from connectors.exchangerate import ExchangeRateClient, ExchangeRateClientConfig


class ExchangeRateProvider:
    """ExchangeRate-API provider; the API key is optional."""

    def __init__(self, api_key: str | None, client=None):
        self.api_key = api_key
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> ExchangeRateClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = ExchangeRateClient(ExchangeRateClientConfig(api_key=self.api_key, timeout=10))
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def get_rate(self, base: str, quote: str) -> float:
        """Units of `quote` per 1 `base`."""
        return await self.client.get_rate(base, quote)
