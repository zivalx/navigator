"""GET /api/markets/quote/{symbol}: 404 is for a symbol that does not exist,
503 for a quote no provider can give right now."""
import connectors
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_db
from app.models.asset import AssetType
from app.routers import markets
from tests.factories import make_asset

YAHOO = "query1.finance.yahoo.com"


@pytest.fixture()
def api(db_session, monkeypatch):
    """The markets router with no provider keys and no cache."""
    async def _miss(*args, **kwargs):
        return None

    monkeypatch.setattr("app.services.market_data.cache.get", _miss)
    monkeypatch.setattr("app.services.market_data.cache.set", _miss)
    for key in ("polygon_api_key", "finnhub_api_key", "alpha_vantage_api_key"):
        monkeypatch.setattr(settings, key, "")

    app = FastAPI()
    app.include_router(markets.router, prefix="/api/markets")
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _chart(web, symbol, **response):
    web.route(YAHOO, f"/v8/finance/chart/{symbol}", **response)


def _unknown(web, symbol):
    _chart(web, symbol, status=404, json={"chart": {
        "result": None, "error": {"code": "Not Found", "description": "No data found"}}})


def test_unknown_symbol_is_404(web, api):
    _unknown(web, "NOPE")

    response = api.get("/api/markets/quote/NOPE")

    assert response.status_code == 404
    assert "Retry-After" not in response.headers


def test_cooling_down_is_503_with_retry_after(web, api):
    connectors.configure(policy=connectors.BreakerPolicy(failure_threshold=1))
    _chart(web, "AAPL", status=503, text="unavailable")
    api.get("/api/markets/quote/AAPL")  # opens the breaker
    requests = len(web.calls)

    response = api.get("/api/markets/quote/AAPL")

    assert len(web.calls) == requests
    assert response.status_code == 503
    assert response.json()["detail"] == "quote temporarily unavailable: yahoo cooling down"
    assert int(response.headers["Retry-After"]) >= 1


def test_upstream_failure_without_a_known_wait_has_no_retry_after(web, api):
    _chart(web, "AAPL", status=503, text="unavailable")

    response = api.get("/api/markets/quote/AAPL")

    assert response.status_code == 503
    assert response.json()["detail"] == "quote temporarily unavailable: yahoo unreachable"
    assert "Retry-After" not in response.headers


def test_rate_limit_passes_its_retry_after_on(web, api):
    _chart(web, "AAPL", handler=lambda request: httpx.Response(
        429, text="slow down", headers={"Retry-After": "600"}))

    response = api.get("/api/markets/quote/AAPL")

    assert response.status_code == 503
    assert 590 <= int(response.headers["Retry-After"]) <= 600


def test_fallback_not_found_does_not_make_a_symbol_unknown(web, api, monkeypatch):
    """Finnhub's coverage is partial: only Yahoo can say a symbol is unknown."""
    monkeypatch.setattr(settings, "finnhub_api_key", "sekrit123")
    _chart(web, "TEVA.TA", status=503, text="unavailable")
    web.route("finnhub.io", "/api/v1/quote", json={"c": 0})

    response = api.get("/api/markets/quote/TEVA.TA")

    assert response.status_code == 503
    assert "sekrit123" not in response.text


def test_known_coin_is_not_unknown_while_coingecko_is_down(web, api, db_session):
    asset = make_asset(db_session, symbol="BTC")
    asset.asset_type = AssetType.CRYPTO
    db_session.commit()
    web.route("api.coingecko.com", "/api/v3/simple/price", status=503, text="unavailable")
    _unknown(web, "BTC-USD")

    assert api.get("/api/markets/quote/BTC").status_code == 503


def test_success_is_unchanged(web, api):
    _chart(web, "AAPL", json={"chart": {"error": None, "result": [{
        "meta": {"symbol": "AAPL", "currency": "USD", "regularMarketPrice": 110.0,
                 "chartPreviousClose": 100.0, "exchangeTimezoneName": "America/New_York"},
    }]}})

    response = api.get("/api/markets/quote/AAPL")

    assert response.status_code == 200
    body = response.json()
    assert (body["price"], body["change"], body["source"]) == (110.0, 10.0, "yahoo")
