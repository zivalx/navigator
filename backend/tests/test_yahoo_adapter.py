"""The Yahoo provider is a thin adapter over `connectors.yahoo`."""
from datetime import date

import connectors
import pytest
from connectors.yahoo import YahooClient

from app.providers import yahoo as yahoo_module
from app.providers.yahoo import YahooFinanceProvider

YAHOO_HOST = "query1.finance.yahoo.com"
# 2025-12-17T19:33:20Z
MARKET_TIME = 1766000000


def _chart(symbol, meta, closes=()):
    result = {
        "meta": {
            "symbol": symbol,
            "exchangeTimezoneName": "America/New_York",
            "regularMarketTime": MARKET_TIME,
            **meta,
        }
    }
    if closes:
        first = MARKET_TIME - 86400 * (len(closes) - 1)
        result["timestamp"] = [first + 86400 * i for i in range(len(closes))]
        result["indicators"] = {"quote": [{"close": list(closes)}]}
    return {"chart": {"result": [result], "error": None}}


@pytest.mark.asyncio
async def test_quote_without_price_raises_not_zero(web):
    web.route(YAHOO_HOST, "/v8/finance/chart/AAPL", json=_chart("AAPL", {"currency": "USD"}))

    async with YahooFinanceProvider() as provider:
        with pytest.raises(connectors.BadData):
            await provider.get_quote("AAPL")


@pytest.mark.asyncio
async def test_quote_without_price_uses_last_close(web):
    web.route(
        YAHOO_HOST, "/v8/finance/chart/AAPL",
        json=_chart("AAPL", {"currency": "USD"}, closes=[10.0, 11.0]),
    )

    async with YahooFinanceProvider() as provider:
        quote = await provider.get_quote("AAPL")

    assert quote["price"] == 11.0


@pytest.mark.asyncio
async def test_chart_error_body_is_none_for_meta(web):
    web.route(
        YAHOO_HOST, "/v8/finance/chart/NOPE", status=404,
        json={"chart": {"result": None, "error": {
            "code": "Not Found", "description": "No data found, symbol may be delisted"}}},
    )
    web.route(YAHOO_HOST, "/v8/finance/chart/DOWN", status=503, text="unavailable")

    async with YahooFinanceProvider() as provider:
        assert await provider.get_chart_meta("NOPE") is None
        with pytest.raises(connectors.SourceDown):
            await provider.get_chart_meta("DOWN")


@pytest.mark.asyncio
async def test_get_daily_bars_returns_major_units(web):
    web.route(
        YAHOO_HOST, "/v8/finance/chart/TEVA.TA",
        json=_chart("TEVA.TA", {"currency": "ILA", "regularMarketPrice": 1250.0},
                    closes=[1234.0, 1250.0]),
    )

    async with YahooFinanceProvider() as provider:
        chart = await provider.get_daily_bars("TEVA.TA", date(2025, 12, 1))

    assert [bar.close for bar in chart.bars] == [12.34, 12.5]
    assert chart.meta.currency == "ILS"
    [request] = web.calls
    assert "period1" in request.url.params and "range" not in request.url.params


@pytest.mark.asyncio
async def test_injected_client_not_closed(monkeypatch):
    closed = []

    async def aclose(self):
        closed.append(self)

    monkeypatch.setattr(YahooClient, "aclose", aclose)
    injected = YahooClient()

    provider = YahooFinanceProvider(client=injected)
    await provider.close()
    assert closed == []

    owned = YahooFinanceProvider()
    owned.client  # build the default client
    await owned.close()
    assert closed == [owned.client]


@pytest.mark.asyncio
async def test_download_closes_passes_bulk_settings(monkeypatch):
    seen = {}

    async def fake_download(symbols, *, period, chunk_size):
        seen.update(symbols=list(symbols), period=period, chunk_size=chunk_size)
        return "closes"

    monkeypatch.setattr(yahoo_module, "download_closes", fake_download)

    result = await YahooFinanceProvider().download_closes(["AAPL", "MSFT"])

    assert result == "closes"
    assert seen == {"symbols": ["AAPL", "MSFT"], "period": "1y", "chunk_size": 100}


@pytest.mark.asyncio
async def test_fx_history_without_points_in_range_is_incomplete(web):
    # One bar, dated 2025-12-17: outside the 2025-12-01..2025-12-05 window asked for.
    web.route(
        YAHOO_HOST, "/v8/finance/chart/ILS=X",
        json=_chart("ILS=X", {"currency": "ILS", "regularMarketPrice": 3.6}, closes=[3.6]),
    )

    async with YahooFinanceProvider() as provider:
        with pytest.raises(connectors.Incomplete):
            await provider.get_fx_history("ILS", date(2025, 12, 1), date(2025, 12, 5))
