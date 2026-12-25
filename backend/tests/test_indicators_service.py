"""Unit tests for IndicatorsService — yields taken as the connector scaled
them, breadth cache-only serving, sentiment caching and per-indicator error
isolation. No network calls.
"""
import pytest

from app.services import breadth as breadth_service
from app.services import indicators as indicators_module
from app.services.indicators import IndicatorsService, REGISTRY, REGISTRY_BY_KEY


@pytest.fixture()
def service():
    svc = IndicatorsService()
    yield svc


@pytest.mark.asyncio
async def test_registry_has_expected_keys():
    expected = {
        "fear_greed_stocks", "fear_greed_crypto", "vix", "sp500", "nasdaq",
        "dow", "russell2000", "stoxx50", "dax", "smi", "nikkei", "ta35", "ta125", "us10y",
        "us30y", "s5fi", "s5th", "dxy", "gold", "oil_wti", "btc",
    }
    assert set(REGISTRY_BY_KEY.keys()) == expected
    assert len(REGISTRY) == len(expected)


@pytest.mark.asyncio
async def test_us10y_value_is_connector_scaled(service, web):
    """`^TNX` is scaled x0.1 by the connector only; the service must not
    scale it a second time."""
    web.route(
        "query1.finance.yahoo.com", "/v8/finance/chart/^TNX",
        json={"chart": {"result": [{"meta": {
            "symbol": "^TNX", "currency": "USD",
            "regularMarketPrice": 42.5, "chartPreviousClose": 42.0,
        }}], "error": None}},
    )

    result = await service._get_one(REGISTRY_BY_KEY["us10y"])

    assert result["error"] is None
    assert result["value"] == pytest.approx(4.25)
    assert result["change"] == pytest.approx(0.05)
    assert result["change_pct"] == pytest.approx(1.19)
    assert result["unit"] == "%"


@pytest.mark.asyncio
async def test_us30y_quote_passes_through_unscaled(service, monkeypatch):
    async def fake_get_quote(symbol):
        assert symbol == "^TYX"
        return {"symbol": "^TYX", "price": 4.48, "change": 0.12, "changePercent": 2.75}

    monkeypatch.setattr(service.yahoo, "get_quote", fake_get_quote)

    result = await service._get_one(REGISTRY_BY_KEY["us30y"])

    assert result["value"] == pytest.approx(4.48)
    assert result["change"] == pytest.approx(0.12)
    assert result["change_pct"] == pytest.approx(2.75)


@pytest.mark.asyncio
async def test_regular_index_is_not_scaled(service, monkeypatch):
    async def fake_get_quote(symbol):
        return {"symbol": symbol, "price": 5000.0, "change": 12.5, "changePercent": 0.25}

    monkeypatch.setattr(service.yahoo, "get_quote", fake_get_quote)

    entry = REGISTRY_BY_KEY["sp500"]
    result = await service._get_one(entry)

    assert result["value"] == 5000.0
    assert result["change"] == 12.5
    assert result["unit"] == "points"


@pytest.mark.asyncio
async def test_yahoo_failure_yields_null_value_and_error(service, monkeypatch):
    async def failing_get_quote(symbol):
        raise ValueError("Yahoo is down")

    monkeypatch.setattr(service.yahoo, "get_quote", failing_get_quote)

    entry = REGISTRY_BY_KEY["vix"]
    result = await service._get_one(entry)

    assert result["value"] is None
    assert result["error"] == "Yahoo is down"


@pytest.mark.asyncio
async def test_cnn_failure_yields_null_value_and_error(service, monkeypatch):
    async def failing_cnn():
        raise RuntimeError("CNN blocked the request")

    monkeypatch.setattr(service.cnn, "get_fear_greed", failing_cnn)

    entry = REGISTRY_BY_KEY["fear_greed_stocks"]
    result = await service._get_one(entry)

    assert result["value"] is None
    assert result["error"] == "CNN blocked the request"
    assert result["rating"] is None


@pytest.mark.asyncio
async def test_cnn_success_populates_rating_and_change(service, monkeypatch):
    async def fake_cnn():
        return {"value": 38.0, "rating": "fear", "change": -4.0}

    monkeypatch.setattr(service.cnn, "get_fear_greed", fake_cnn)

    entry = REGISTRY_BY_KEY["fear_greed_stocks"]
    result = await service._get_one(entry)

    assert result["value"] == 38.0
    assert result["rating"] == "fear"
    assert result["change"] == -4.0
    assert result["category"] == "sentiment"
    assert result["error"] is None


@pytest.mark.asyncio
async def test_breadth_cold_cache_returns_error_not_null_500(service, monkeypatch):
    async def cold_cache(key):
        return None

    monkeypatch.setattr(breadth_service, "get_cached_breadth", cold_cache)

    entry = REGISTRY_BY_KEY["s5fi"]
    result = await service._get_one(entry)

    assert result["value"] is None
    assert result["error"] == "breadth not yet computed"


@pytest.mark.asyncio
async def test_breadth_warm_cache_computes_change(service, monkeypatch):
    async def warm_cache(key):
        assert key == "s5th"
        return {"value": 63.5, "previous": 60.0, "computed_at": "2026-07-23T00:00:00Z"}

    monkeypatch.setattr(breadth_service, "get_cached_breadth", warm_cache)

    entry = REGISTRY_BY_KEY["s5th"]
    result = await service._get_one(entry)

    assert result["value"] == 63.5
    assert result["change"] == pytest.approx(3.5)
    assert result["change_pct"] is None
    assert result["error"] is None


@pytest.mark.asyncio
async def test_none_sentiment_is_not_cached(service, monkeypatch):
    stored = []

    async def cache_miss(key):
        return None

    async def record_set(key, value, ttl=None):
        stored.append(key)

    async def empty_cnn():
        return {"value": None, "rating": None, "change": None}

    monkeypatch.setattr(indicators_module.cache, "get", cache_miss)
    monkeypatch.setattr(indicators_module.cache, "set", record_set)
    monkeypatch.setattr(service.cnn, "get_fear_greed", empty_cnn)

    result = await service._get_one(REGISTRY_BY_KEY["fear_greed_stocks"])

    assert result["value"] is None
    assert result["error"] == "cnn: no value"
    assert "indicators:fear_greed_stocks" not in stored


@pytest.mark.asyncio
async def test_cached_none_sentiment_is_refetched(service, monkeypatch):
    async def stale_none(key):
        return {"value": None, "rating": None, "change": None}

    async def record_set(key, value, ttl=None):
        return None

    async def fake_cnn():
        return {"value": 38.0, "rating": "fear", "change": -4.0}

    monkeypatch.setattr(indicators_module.cache, "get", stale_none)
    monkeypatch.setattr(indicators_module.cache, "set", record_set)
    monkeypatch.setattr(service.cnn, "get_fear_greed", fake_cnn)

    result = await service._get_one(REGISTRY_BY_KEY["fear_greed_stocks"])

    assert result["value"] == 38.0


@pytest.mark.asyncio
async def test_cnn_blocked_returns_error_not_500(service, web):
    web.route(
        "production.dataviz.cnn.io", "/index/fearandgreed/graphdata",
        status=418, text="I'm a teapot",
    )

    result = await service._get_one(REGISTRY_BY_KEY["fear_greed_stocks"])

    assert result["value"] is None
    assert result["error"]
