"""User-facing sentiment and the FX fallback never wait longer than
PROVIDER_WAIT_SECONDS for a paced source; connector configs carry a 10 s
request timeout."""
import asyncio
import uuid
from datetime import datetime

import pytest

from app.config import settings
from app.models.asset import Currency
from app.models.price import FxRate
from app.providers.alternative_me import AlternativeMeFearGreedProvider
from app.providers.cnn import CNNFearGreedProvider
from app.providers.exchangerate import ExchangeRateProvider
from app.providers.marketaux import MarketauxProvider
from app.services import fx as fx_module
from app.services import indicators as indicators_module
from app.services.fx import FxService
from app.services.indicators import REGISTRY_BY_KEY, IndicatorsService


async def _never_in_time(*args, **kwargs):
    """A call still queued for its pacing slot (a real sleep, not the harness's)."""
    await asyncio.sleep(10)


@pytest.mark.parametrize("provider", [
    lambda: CNNFearGreedProvider(),
    lambda: AlternativeMeFearGreedProvider(),
    lambda: ExchangeRateProvider(api_key=None),
    lambda: MarketauxProvider(api_key="k"),
])
def test_connector_configs_use_a_10s_timeout(provider):
    assert provider().client.config.timeout == 10


@pytest.fixture()
def recorded_cache(monkeypatch):
    stored = []

    async def miss(key):
        return None

    async def record(key, value, ttl=None):
        stored.append(key)

    for module in (indicators_module, fx_module):
        monkeypatch.setattr(module.cache, "get", miss)
        monkeypatch.setattr(module.cache, "set", record)
    return stored


@pytest.mark.asyncio
@pytest.mark.parametrize("key, provider_attr", [
    ("fear_greed_stocks", "cnn"),
    ("fear_greed_crypto", "alt_me"),
])
async def test_slow_sentiment_becomes_indicator_error(monkeypatch, recorded_cache, key, provider_attr):
    monkeypatch.setattr(settings, "provider_wait_seconds", 0.05)
    service = IndicatorsService()
    monkeypatch.setattr(getattr(service, provider_attr), "get_fear_greed", _never_in_time)

    result = await asyncio.wait_for(service._get_one(REGISTRY_BY_KEY[key]), 2)

    assert result["value"] is None
    assert result["error"] == "TimeoutError"
    assert recorded_cache == []


@pytest.mark.asyncio
async def test_slow_exchangerate_falls_through_to_db_row(db_session, monkeypatch, recorded_cache):
    monkeypatch.setattr(settings, "provider_wait_seconds", 0.05)
    monkeypatch.setattr(settings, "exchangerate_api_key", None)
    db_session.add(FxRate(id=str(uuid.uuid4()), base_currency=Currency.USD,
                          quote_currency=Currency.ILS, rate=3.6, timestamp=datetime.now()))
    db_session.commit()
    svc = FxService(db_session)

    async def yahoo_down(code):
        raise RuntimeError("yahoo down")

    monkeypatch.setattr(svc, "_yahoo_per_usd", yahoo_down)
    monkeypatch.setattr(ExchangeRateProvider, "get_rate", _never_in_time)

    rate = await asyncio.wait_for(svc.get_rate(Currency.USD, Currency.ILS), 2)

    assert rate == pytest.approx(3.6)
    assert recorded_cache == []
    assert db_session.query(FxRate).count() == 1
    await svc.close()
