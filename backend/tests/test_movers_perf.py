"""Movers speed: one concurrent Yahoo pass, single-flight, stale-while-revalidate,
and the movers_refresh scheduler job. No network, no Redis."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.providers.yahoo import YahooFinanceProvider
from app.services.market_data import MarketDataService
from app.services import market_data as md_module
from app.tasks.scheduler import build_scheduler


class FakeCache:
    def __init__(self):
        self.store = {}
        self.ttls = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ttl=None):
        self.store[key] = value
        self.ttls[key] = ttl


@pytest.fixture()
def fake_cache(monkeypatch):
    c = FakeCache()
    monkeypatch.setattr("app.services.market_data.cache.get", c.get)
    monkeypatch.setattr("app.services.market_data.cache.set", c.set)
    return c


def _q(symbol, pct):
    return {"symbol": symbol, "price": 10.0, "change": 0.1, "changePercent": pct, "source": "yahoo"}


def _no_keys(monkeypatch):
    for name in ("polygon_api_key", "alpha_vantage_api_key", "finnhub_api_key"):
        monkeypatch.setattr(settings, name, "")


# --- one pass -----------------------------------------------------------------

@pytest.mark.asyncio
async def test_yahoo_fallback_scans_tickers_once_and_orders_both_sides(db_session, fake_cache, monkeypatch):
    _no_keys(monkeypatch)
    fetched = []
    symbols = list(YahooFinanceProvider.MOVER_TICKERS)

    async def get_quote(self, symbol):
        fetched.append(symbol)
        return _q(symbol, float(symbols.index(symbol)) - 40.0)

    monkeypatch.setattr(YahooFinanceProvider, "get_quote", get_quote)
    service = MarketDataService(db_session)
    gainers = await service.get_top_gainers(5)
    losers = await service.get_top_losers(5)

    assert sorted(fetched) == sorted(symbols)  # each symbol fetched exactly once
    assert len(fetched) == len(symbols)
    pcts = [q["changePercent"] for q in gainers]
    assert pcts == sorted(pcts, reverse=True) and pcts[0] == max(float(i) - 40.0 for i in range(len(symbols)))
    lp = [q["changePercent"] for q in losers]
    assert lp == sorted(lp) and lp[0] == -40.0


# --- bounded concurrency --------------------------------------------------------

@pytest.mark.asyncio
async def test_get_quotes_concurrency_is_bounded(monkeypatch):
    monkeypatch.setattr(settings, "yahoo_max_concurrency", 3)
    state = {"cur": 0, "max": 0}

    async def get_quote(self, symbol):
        state["cur"] += 1
        state["max"] = max(state["max"], state["cur"])
        await asyncio.sleep(0.01)
        state["cur"] -= 1
        if symbol == "BAD":
            raise ValueError("no data")
        return _q(symbol, 1.0)

    monkeypatch.setattr(YahooFinanceProvider, "get_quote", get_quote)
    provider = YahooFinanceProvider()
    try:
        out = await provider.get_quotes([f"S{i}" for i in range(20)] + ["BAD"])
    finally:
        await provider.close()
    assert state["max"] == 3
    assert len(out) == 20 and "BAD" not in out  # failed symbols skipped


# --- single flight --------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_misses_share_one_fetch(db_session, fake_cache, monkeypatch):
    calls = []

    async def fetch(self):
        calls.append(1)
        await asyncio.sleep(0.05)
        await self._cache_movers("gainers", [_q("A", 2.0)])
        await self._cache_movers("losers", [_q("B", -2.0)])

    monkeypatch.setattr(MarketDataService, "_fetch_and_cache_movers", fetch)
    service = MarketDataService(db_session)
    other = MarketDataService(db_session)  # a second request has its own service
    g, l = await asyncio.gather(service.get_top_gainers(), other.get_top_losers())
    assert len(calls) == 1
    assert g[0]["symbol"] == "A" and l[0]["symbol"] == "B"


# --- stale while revalidate -----------------------------------------------------

@pytest.mark.asyncio
async def test_stale_copy_served_immediately_and_refreshed_in_background(db_session, fake_cache, monkeypatch):
    fake_cache.store["movers:gainers:stale"] = [_q("OLD", 1.0)]
    gate = asyncio.Event()
    calls = []

    async def fetch(self):
        calls.append(1)
        await gate.wait()
        await self._cache_movers("gainers", [_q("NEW", 3.0)])

    monkeypatch.setattr(MarketDataService, "_fetch_and_cache_movers", fetch)
    service = MarketDataService(db_session)
    out = await asyncio.wait_for(service.get_top_gainers(), timeout=1)  # fetch is still blocked
    assert out[0]["symbol"] == "OLD"
    await asyncio.sleep(0.01)
    assert calls == [1]
    gate.set()
    await asyncio.gather(*list(md_module._BACKGROUND_TASKS))
    assert fake_cache.store["movers:gainers"][0]["symbol"] == "NEW"
    assert fake_cache.store["movers:gainers:stale"][0]["symbol"] == "NEW"
    assert fake_cache.ttls["movers:gainers"] == 1800
    assert fake_cache.ttls["movers:gainers:stale"] == 86400


@pytest.mark.asyncio
async def test_background_refresh_error_is_logged_not_raised(db_session, fake_cache, monkeypatch):
    fake_cache.store["movers:gainers:stale"] = [_q("OLD", 1.0)]

    async def fetch(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(MarketDataService, "_fetch_and_cache_movers", fetch)
    service = MarketDataService(db_session)
    assert (await service.get_top_gainers())[0]["symbol"] == "OLD"
    results = await asyncio.gather(*list(md_module._BACKGROUND_TASKS), return_exceptions=True)
    assert all(not isinstance(r, Exception) for r in results)


@pytest.mark.asyncio
async def test_no_stale_copy_fetches_inline(db_session, fake_cache, monkeypatch):
    async def fetch(self):
        await self._cache_movers("gainers", [_q("NEW", 3.0)])

    monkeypatch.setattr(MarketDataService, "_fetch_and_cache_movers", fetch)
    out = await MarketDataService(db_session).get_top_gainers()
    assert out[0]["symbol"] == "NEW"


@pytest.mark.asyncio
async def test_il_movers_stale_and_one_pass(db_session, fake_cache, monkeypatch):
    calls = []

    async def il(self, limit):
        calls.append(limit)
        return {"gainers": [_q("LUMI.TA", 2.0)], "losers": [_q("TEVA.TA", -2.0)]}

    monkeypatch.setattr(YahooFinanceProvider, "get_il_movers", il)
    service = MarketDataService(db_session)
    assert (await service.get_top_gainers(5, region="IL"))[0]["symbol"] == "LUMI.TA"
    assert (await service.get_top_losers(5, region="IL"))[0]["symbol"] == "TEVA.TA"
    assert calls == [20]
    assert fake_cache.store["movers:IL:gainers:stale"][0]["symbol"] == "LUMI.TA"


# --- scheduler ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_movers_refresh_job_registered_with_interval(monkeypatch):
    monkeypatch.setattr(settings, "movers_refresh_interval_minutes", 9)
    sched = build_scheduler()
    sched.start(paused=True)
    try:
        job = sched.get_job("movers_refresh")
        assert job is not None
        assert job.trigger.interval == timedelta(minutes=9)
        assert job.func.__heartbeat_name__ == "movers_refresh"
    finally:
        sched.shutdown(wait=False)


@pytest.mark.asyncio
async def test_movers_refresh_job_refreshes_us_and_il(monkeypatch):
    from app.tasks import scheduler as scheduler_module

    seen = []

    async def refresh(self, region="US"):
        seen.append(region)
        return True

    async def close(self):
        pass

    monkeypatch.setattr(MarketDataService, "refresh_movers", refresh)
    monkeypatch.setattr(MarketDataService, "close", close)
    await scheduler_module.movers_refresh()
    assert sorted(seen) == ["IL", "US"]


def test_movers_refresh_in_health_job_limits():
    from app.services.health import JOB_LIMITS

    limit, critical = JOB_LIMITS["movers_refresh"]
    assert limit == timedelta(minutes=3 * settings.movers_refresh_interval_minutes)
    assert critical is False
