"""Pins what each provider returns, with HTTP faked through `web`.

Routes match host and path only, so the pins do not depend on how a request's
query string is built.
"""
from datetime import date, datetime, timezone

import connectors
import pytest

from app.providers.alphavantage import AlphaVantageProvider
from app.providers.alternative_me import AlternativeMeFearGreedProvider
from app.providers.cnn import CNNFearGreedProvider
from app.providers.coingecko import CoinGeckoProvider
from app.providers.finnhub import FinnhubProvider
from app.providers.polygon import PolygonProvider
from app.providers.yahoo import YahooFinanceProvider

YAHOO_HOST = "query1.finance.yahoo.com"
YAHOO_SEARCH_HOST = "query2.finance.yahoo.com"
POLYGON_HOST = "api.polygon.io"

# 2025-12-17T19:33:20Z
MARKET_TIME = 1766000000


def _route_chart(web, symbol, meta, closes, timestamps=None):
    """Serve a complete v8 chart payload for `symbol`, one daily bar per close."""
    if timestamps is None:
        first = MARKET_TIME - 86400 * (len(closes) - 1)
        timestamps = [first + 86400 * i for i in range(len(closes))]
    full_meta = {
        "symbol": symbol,
        "currency": "USD",
        "exchangeName": "NMS",
        "fullExchangeName": "NasdaqGS",
        "instrumentType": "EQUITY",
        "longName": f"{symbol} Long Name",
        "exchangeTimezoneName": "America/New_York",
        "regularMarketTime": MARKET_TIME,
        "gmtoffset": -18000,
        "dataGranularity": "1d",
        **meta,
    }
    payload = {
        "chart": {
            "result": [
                {
                    "meta": full_meta,
                    "timestamp": timestamps,
                    "indicators": {
                        "quote": [
                            {
                                "open": list(closes),
                                "high": list(closes),
                                "low": list(closes),
                                "close": list(closes),
                                "volume": [1000] * len(closes),
                            }
                        ],
                        "adjclose": [{"adjclose": list(closes)}],
                    },
                }
            ],
            "error": None,
        }
    }
    web.route(YAHOO_HOST, f"/v8/finance/chart/{symbol}", json=payload)


async def _yahoo_quote(web, symbol, **meta):
    _route_chart(web, symbol, meta, [meta["regularMarketPrice"]])
    async with YahooFinanceProvider() as provider:
        return await provider.get_quote(symbol)


def _assert_iso(value):
    assert isinstance(value, str)
    datetime.fromisoformat(value)


@pytest.mark.asyncio
async def test_yahoo_quote_usd(web):
    quote = await _yahoo_quote(
        web, "AAPL", currency="USD", regularMarketPrice=190.5, chartPreviousClose=188.0
    )

    assert quote["symbol"] == "AAPL"
    assert quote["price"] == 190.5
    assert quote["change"] == 2.5
    assert quote["changePercent"] == 1.33
    assert quote["currency"] == "USD"
    assert quote["unitFactor"] == 1.0
    assert quote["exchange"] == "NasdaqGS"
    assert quote["exchangeTimezone"] == "America/New_York"
    assert quote["marketTime"] == "2025-12-17T19:33:20+00:00"
    assert quote["source"] == "yahoo"
    _assert_iso(quote["timestamp"])


@pytest.mark.asyncio
async def test_yahoo_quote_agorot(web):
    quote = await _yahoo_quote(
        web, "TEVA.TA", currency="ILA", regularMarketPrice=1234.0,
        chartPreviousClose=1200.0, exchangeTimezoneName="Asia/Jerusalem",
        exchangeName="TLV", fullExchangeName="Tel Aviv",
    )

    assert quote["price"] == 12.34
    assert quote["change"] == 0.34
    assert quote["changePercent"] == 2.83
    assert quote["currency"] == "ILS"
    assert quote["unitFactor"] == 0.01


@pytest.mark.asyncio
async def test_yahoo_quote_blank_currency_is_usd(web):
    quote = await _yahoo_quote(
        web, "AAPL", currency="", regularMarketPrice=190.5, chartPreviousClose=188.0
    )

    assert quote["currency"] == "USD"


@pytest.mark.asyncio
async def test_yahoo_quote_tnx_scaled_by_connector(web):
    quote = await _yahoo_quote(
        web, "^TNX", currency="USD", regularMarketPrice=42.5,
        chartPreviousClose=42.0, instrumentType="INDEX",
    )

    assert quote["price"] == 4.25


@pytest.mark.asyncio
async def test_yahoo_chart_meta(web):
    _route_chart(
        web, "AAPL",
        {"regularMarketPrice": 190.5, "chartPreviousClose": 188.0, "longName": "Apple Inc."},
        [190.5],
    )
    web.route(
        YAHOO_HOST, "/v8/finance/chart/NOPE", status=404,
        json={"chart": {"result": None, "error": {
            "code": "Not Found", "description": "No data found, symbol may be delisted"}}},
    )

    async with YahooFinanceProvider() as provider:
        found = await provider.get_chart_meta("AAPL")
        missing = await provider.get_chart_meta("NOPE")

    assert found == {
        "currency": "USD",
        "unitFactor": 1.0,
        "exchangeName": "NMS",
        "fullExchangeName": "NasdaqGS",
        "instrumentType": "EQUITY",
        "longName": "Apple Inc.",
    }
    assert missing is None


@pytest.mark.asyncio
async def test_yahoo_historical_changes(web):
    closes = [float(c) for c in range(100, 130)]
    _route_chart(web, "AAPL", {"regularMarketPrice": 130.0, "chartPreviousClose": 99.0}, closes)

    async with YahooFinanceProvider() as provider:
        changes = await provider.get_historical_changes("AAPL")

    assert changes == {
        "change_1d": round((130 - 128) / 128 * 100, 2),
        "change_1m": round((130 - 109) / 109 * 100, 2),
        "change_6m": 30.0,
    }


@pytest.mark.asyncio
async def test_yahoo_fx_quote_and_history(web):
    # Summer bars: London midnight is 23:00 UTC the previous day.
    bars = [
        int(datetime(2025, 6, day, 23, tzinfo=timezone.utc).timestamp())
        for day in (29, 30)
    ]
    bars.append(int(datetime(2025, 7, 1, 23, tzinfo=timezone.utc).timestamp()))
    _route_chart(
        web, "ILS=X",
        {
            "currency": "ILS", "regularMarketPrice": 3.6, "chartPreviousClose": 3.55,
            "exchangeName": "CCY", "fullExchangeName": "CCY",
            "instrumentType": "CURRENCY", "exchangeTimezoneName": "Europe/London",
        },
        [3.55, 3.58, 3.6],
        timestamps=bars,
    )

    async with YahooFinanceProvider() as provider:
        rate = await provider.get_fx_quote("ILS")
        history = await provider.get_fx_history("ILS", date(2025, 6, 30), date(2025, 7, 2))

    assert rate == 3.6
    assert history == [
        (date(2025, 6, 30), 3.55),
        (date(2025, 7, 1), 3.58),
        (date(2025, 7, 2), 3.6),
    ]


def _route_search(web):
    web.route(
        YAHOO_SEARCH_HOST, "/v1/finance/search",
        json={"quotes": [
            {"symbol": "AAPL", "quoteType": "EQUITY", "shortname": "Apple Inc.",
             "longname": "Apple Incorporated", "exchange": "NMS", "exchDisp": "NASDAQ"},
            {"symbol": "SPY", "quoteType": "ETF", "longname": "SPDR S&P 500 ETF Trust",
             "exchange": "PCX", "exchDisp": "NYSEArca"},
            {"symbol": "AAPL261218C00200000", "quoteType": "option",
             "shortname": "AAPL Dec 2026 200 call", "exchange": "OPR", "exchDisp": "OPR"},
        ]},
    )


@pytest.mark.asyncio
async def test_yahoo_search_filters_types(web):
    _route_search(web)

    async with YahooFinanceProvider() as provider:
        results = await provider.search("apple")

    assert [(r["symbol"], r["asset_type"], r["name"]) for r in results] == [
        ("AAPL", "stock", "Apple Inc."),
        ("SPY", "etf", "SPDR S&P 500 ETF Trust"),
    ]


@pytest.mark.asyncio
async def test_yahoo_search_listings_raw(web):
    _route_search(web)

    async with YahooFinanceProvider() as provider:
        results = await provider.search_listings("apple")

    assert [(r["symbol"], r["quote_type"]) for r in results] == [
        ("AAPL", "EQUITY"),
        ("SPY", "ETF"),
        ("AAPL261218C00200000", "OPTION"),
    ]


@pytest.mark.asyncio
async def test_coingecko_quote(web):
    web.route(
        "api.coingecko.com", "/api/v3/simple/price",
        json={"bitcoin": {"usd": 50000, "usd_24h_change": 2.0, "usd_24h_vol": 1e9}},
    )

    async with CoinGeckoProvider() as provider:
        quote = await provider.get_quote("BTC")

    assert quote["symbol"] == "BTC"
    assert quote["price"] == 50000
    assert quote["change"] == 1000.0
    assert quote["changePercent"] == 2.0
    assert quote["currency"] == "USD"
    assert quote["volume24h"] == 1e9
    _assert_iso(quote["timestamp"])


def _snapshot(symbol, close, prev_close, volume):
    return {
        "ticker": symbol,
        "day": {"o": prev_close, "h": close, "l": prev_close, "c": close, "v": volume},
        "prevDay": {"o": prev_close, "h": prev_close, "l": prev_close, "c": prev_close, "v": volume},
    }


@pytest.mark.asyncio
async def test_polygon_quote_and_movers(web):
    bar_ms = 1766005200000
    web.route(
        POLYGON_HOST, "/v2/aggs/ticker/AAPL/prev",
        json={"status": "OK", "ticker": "AAPL", "resultsCount": 1, "results": [
            {"T": "AAPL", "o": 100.0, "h": 112.0, "l": 99.0, "c": 110.0,
             "v": 12345, "t": bar_ms},
        ]},
    )
    base = "/v2/snapshot/locale/us/markets/stocks"
    web.route(
        POLYGON_HOST, f"{base}/gainers",
        json={"status": "OK", "tickers": [_snapshot("UPP", 12.5, 10.0, 500)]},
    )
    web.route(
        POLYGON_HOST, f"{base}/losers",
        json={"status": "OK", "tickers": [_snapshot("DWN", 7.25, 8.0, 700)]},
    )

    async with PolygonProvider(api_key="k") as provider:
        quote = await provider.get_quote("AAPL")
        gainers = await provider.get_movers("gainers")
        losers = await provider.get_movers("losers")

    assert quote["symbol"] == "AAPL"
    assert quote["price"] == 110.0
    assert quote["change"] == 10.0
    assert quote["changePercent"] == 10.0
    assert quote["timestamp"] == datetime.fromtimestamp(bar_ms / 1000, tz=timezone.utc)
    assert quote["currency"] == "USD"
    assert (quote["open"], quote["high"], quote["low"], quote["volume"]) == (
        100.0, 112.0, 99.0, 12345)
    assert gainers == [{
        "symbol": "UPP", "name": "", "price": 12.5, "change": 2.5,
        "changePercent": 25.0, "volume": 500, "source": "polygon",
    }]
    assert losers == [{
        "symbol": "DWN", "name": "", "price": 7.25, "change": -0.75,
        "changePercent": -9.38, "volume": 700, "source": "polygon",
    }]


@pytest.mark.asyncio
async def test_finnhub_quote(web):
    web.route(
        "finnhub.io", "/api/v1/quote",
        json={"c": 10.0, "d": 0.5, "dp": 5.26, "h": 10.25, "l": 9.4, "o": 9.6,
              "pc": 9.5, "t": MARKET_TIME},
    )

    async with FinnhubProvider(api_key="k") as provider:
        quote = await provider.get_quote("F")

    assert quote == {
        "symbol": "F",
        "price": 10.0,
        "change": 0.5,
        "changePercent": 5.26,
        "timestamp": datetime.fromtimestamp(MARKET_TIME, tz=timezone.utc),
        "currency": "USD",
        "high": 10.25,
        "low": 9.4,
        "open": 9.6,
        "previousClose": 9.5,
    }


@pytest.mark.asyncio
async def test_alphavantage_movers(web):
    web.route(
        "www.alphavantage.co", "/query",
        json={
            "metadata": "Top gainers, losers, and most actively traded US tickers",
            "last_updated": "2025-12-17 16:15:59 US/Eastern",
            "top_gainers": [{"ticker": "UPP", "price": "12.50", "change_amount": "0.62",
                             "change_percentage": "5.2%", "volume": "500"}],
            "top_losers": [{"ticker": "DWN", "price": "7.25", "change_amount": "-0.75",
                            "change_percentage": "-9.38%", "volume": "700"}],
            "most_actively_traded": [],
        },
    )

    async with AlphaVantageProvider(api_key="k") as provider:
        movers = await provider.get_all_movers()

    assert movers == {
        "gainers": [{
            "symbol": "UPP", "name": "", "price": 12.5, "change": 0.62,
            "changePercent": 5.2, "volume": 500, "source": "alphavantage",
        }],
        "losers": [{
            "symbol": "DWN", "name": "", "price": 7.25, "change": -0.75,
            "changePercent": -9.38, "volume": 700, "source": "alphavantage",
        }],
    }


@pytest.mark.asyncio
async def test_polygon_movers_skip_missing_close(web):
    no_close = _snapshot("NOC", 5.0, 4.0, 1)
    del no_close["day"]["c"]
    web.route(
        POLYGON_HOST, "/v2/snapshot/locale/us/markets/stocks/gainers",
        json={"status": "OK", "tickers": [
            no_close,
            _snapshot("ZER", 0, 4.0, 1),
            _snapshot("SUB", 0.001, 0.002, 1),  # rounds to 0.0
            _snapshot("UPP", 12.5, 10.0, 500),
        ]},
    )

    async with PolygonProvider(api_key="k") as provider:
        gainers = await provider.get_movers("gainers", 1)

    # The limit counts usable tickers only.
    assert [m["symbol"] for m in gainers] == ["UPP"]


@pytest.mark.asyncio
async def test_alphavantage_movers_skip_zero_price(web):
    def mover(ticker, price):
        return {"ticker": ticker, "price": price, "change_amount": "0.1",
                "change_percentage": "1%", "volume": "5"}

    web.route(
        "www.alphavantage.co", "/query",
        json={"top_gainers": [mover("ZER", "0.0"), mover("UPP", "2.0")],
              "top_losers": [mover("SUB", "0.0012")]},
    )

    async with AlphaVantageProvider(api_key="k") as provider:
        movers = await provider.get_all_movers()

    assert [m["symbol"] for m in movers["gainers"]] == ["UPP"]
    assert movers["losers"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, symbol, host, path, payload", [
    (CoinGeckoProvider(), "BTC", "api.coingecko.com", "/api/v3/simple/price",
     {"bitcoin": {"usd": 0}}),
    (CoinGeckoProvider(), "BTC", "api.coingecko.com", "/api/v3/simple/price", {}),
    (PolygonProvider(api_key="k"), "AAPL", POLYGON_HOST, "/v2/aggs/ticker/AAPL/prev",
     {"status": "OK", "results": [
         {"o": 1.0, "h": 1.0, "l": 0, "c": 0, "v": 1, "t": 1766005200000}]}),
    (FinnhubProvider(api_key="k"), "F", "finnhub.io", "/api/v1/quote",
     {"c": -1.0, "t": MARKET_TIME}),
])
async def test_quote_without_a_positive_price_is_bad_data(
    web, provider, symbol, host, path, payload
):
    web.route(host, path, json=payload)

    async with provider:
        with pytest.raises(connectors.BadData):
            await provider.get_quote(symbol)


@pytest.mark.asyncio
async def test_finnhub_missing_change_is_zero(web):
    web.route("finnhub.io", "/api/v1/quote",
              json={"c": 10.0, "d": None, "dp": None, "t": MARKET_TIME})

    async with FinnhubProvider(api_key="k") as provider:
        quote = await provider.get_quote("F")

    assert (quote["change"], quote["changePercent"], quote["high"],
            quote["previousClose"]) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_cnn_and_alternative_me(web):
    web.route(
        "production.dataviz.cnn.io", "/index/fearandgreed/graphdata",
        json={"fear_and_greed": {
            "score": 55.123, "rating": "Greed", "previous_close": 50.0,
            "timestamp": "2025-12-17T23:59:59+00:00",
        }},
    )
    web.route(
        "api.alternative.me", "/fng/",
        json={
            "name": "Fear and Greed Index",
            "data": [
                {"value": "60", "value_classification": "Extreme Greed",
                 "timestamp": "1766016000"},
                {"value": "55", "value_classification": "Extreme Greed",
                 "timestamp": "1765929600"},
            ],
            "metadata": {"error": None},
        },
    )

    async with CNNFearGreedProvider() as cnn:
        stocks = await cnn.get_fear_greed()
    async with AlternativeMeFearGreedProvider() as alternative_me:
        crypto = await alternative_me.get_fear_greed()

    assert stocks == {"value": 55.12, "rating": "greed", "change": 5.12}
    assert crypto == {"value": 60.0, "rating": "extreme_greed", "change": 5.0}
