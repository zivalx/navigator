"""The harness itself: no live network, a fake web, and no state between tests."""
import time

import connectors
import httpx
import pytest
from connectors.yahoo import YahooClient

YAHOO = "query1.finance.yahoo.com"
CHART = "/v8/finance/chart/*"


def _chart(price: float) -> dict:
    meta = {
        "symbol": "AAPL",
        "currency": "USD",
        "regularMarketPrice": price,
        "chartPreviousClose": price - 1,
        "exchangeTimezoneName": "America/New_York",
    }
    return {"chart": {"result": [{"meta": meta}], "error": None}}


@pytest.mark.asyncio
async def test_live_network_is_blocked(network_guard):
    async with httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError, match="live network in tests"):
            await client.get("https://example.com")

    assert network_guard.blocked == ["https://example.com/"]
    network_guard.blocked.clear()


@pytest.mark.asyncio
async def test_blocked_call_records_no_query_string(network_guard):
    async with httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError) as err:
            await client.get("https://example.com/v1/x?apikey=secret-token")

    assert network_guard.blocked == ["https://example.com/v1/x"]
    assert "secret-token" not in str(err.value)
    network_guard.blocked.clear()


@pytest.mark.asyncio
async def test_unrouted_web_request_is_recorded_by_the_guard(web, network_guard):
    """Code that swallows the RuntimeError still fails the test at teardown."""
    async with httpx.AsyncClient() as client:
        try:
            await client.get("https://unrouted.example/path?token=secret-token")
        except RuntimeError as e:
            assert "secret-token" not in str(e)

    assert network_guard.blocked == ["unrouted request: https://unrouted.example/path"]
    network_guard.blocked.clear()


@pytest.mark.asyncio
async def test_web_routes_requests(web):
    web.route(YAHOO, CHART, json={"ok": 1})

    async with connectors.SourceClient("yahoo") as client:
        data = await client.get_json(f"https://{YAHOO}/v8/finance/chart/AAPL")

    assert data == {"ok": 1}
    assert len(web.calls) == 1


@pytest.mark.asyncio
async def test_breaker_state_does_not_leak_part1(web):
    connectors.configure(policy=connectors.BreakerPolicy(failure_threshold=1))
    web.route(YAHOO, CHART, status=503)

    async with YahooClient() as yahoo:
        with pytest.raises(connectors.SourceError):
            await yahoo.get_quote("AAPL")
        with pytest.raises(connectors.SourceCoolingDown):
            await yahoo.get_quote("AAPL")


@pytest.mark.asyncio
async def test_breaker_state_does_not_leak_part2(web):
    web.route(YAHOO, CHART, json=_chart(101.0))

    async with YahooClient() as yahoo:
        quote = await yahoo.get_quote("AAPL")

    assert quote.price == 101.0


@pytest.mark.asyncio
async def test_retries_do_not_sleep(web):
    web.route(YAHOO, CHART, status=503)
    started = time.monotonic()

    async with YahooClient() as yahoo:
        with pytest.raises(connectors.SourceError):
            await yahoo.get_quote("AAPL")

    assert len(web.calls) == 3
    assert time.monotonic() - started < 1
