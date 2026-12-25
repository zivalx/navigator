"""A failed or thin movers scan never replaces the cached copies, and the
movers_refresh job says which region failed. No network, no Redis."""
import pytest

from app.providers.yahoo import YahooFinanceProvider
from app.services.market_data import MarketDataService
from app.tasks import scheduler as scheduler_module

from tests.test_movers_perf import FakeCache, _no_keys, _q


@pytest.fixture()
def fake_cache(monkeypatch):
    _no_keys(monkeypatch)
    c = FakeCache()
    monkeypatch.setattr("app.services.market_data.cache.get", c.get)
    monkeypatch.setattr("app.services.market_data.cache.set", c.set)
    return c


def _quotes(monkeypatch, pct_for):
    """Patch get_quote: `pct_for(symbol)` is the % change, None means it fails."""

    async def get_quote(self, symbol):
        pct = pct_for(symbol)
        if pct is None:
            raise ValueError("no data")
        return _q(symbol, pct)

    monkeypatch.setattr(YahooFinanceProvider, "get_quote", get_quote)


def _seed(cache, prefix, *suffixes):
    for direction in ("gainers", "losers"):
        for suffix in suffixes:
            cache.store[f"{prefix}:{direction}{suffix}"] = [_q(f"OLD-{direction}", 1.0)]
    return dict(cache.store)


@pytest.mark.asyncio
async def test_il_scan_with_no_quotes_keeps_stale_copy(db_session, fake_cache, monkeypatch):
    before = _seed(fake_cache, "movers:IL", ":stale")
    _quotes(monkeypatch, lambda s: None)

    assert await MarketDataService(db_session).refresh_movers("IL") is False
    assert fake_cache.store == before


@pytest.mark.asyncio
async def test_us_scan_below_fraction_keeps_stale(db_session, fake_cache, monkeypatch):
    before = _seed(fake_cache, "movers", ":stale")
    tickers = YahooFinanceProvider.MOVER_TICKERS
    half = set(tickers[: len(tickers) // 2])
    _quotes(monkeypatch, lambda s: 1.0 if s in half else None)

    assert await MarketDataService(db_session).refresh_movers("US") is False
    assert fake_cache.store == before


@pytest.mark.asyncio
@pytest.mark.parametrize("quoted, writes", [(14, False), (15, True)])
async def test_us_scan_75_percent_boundary(db_session, fake_cache, monkeypatch, quoted, writes):
    """20 tickers: 14 quoted (70%, one short of 75%) writes nothing; 15 (exactly 75%) writes."""
    tickers = [f"T{i:02d}" for i in range(20)]
    monkeypatch.setattr(YahooFinanceProvider, "MOVER_TICKERS", tickers)
    before = _seed(fake_cache, "movers", "", ":stale")
    ok = set(tickers[:quoted])
    _quotes(monkeypatch, lambda s: 1.0 if s in ok else None)

    assert await MarketDataService(db_session).refresh_movers("US") is writes
    if writes:
        assert fake_cache.store != before
        assert {q["symbol"] for q in fake_cache.store["movers:gainers"]} <= ok
        assert fake_cache.store["movers:gainers:stale"] == fake_cache.store["movers:gainers"]
    else:
        assert fake_cache.store == before


@pytest.mark.asyncio
async def test_il_all_losers_is_valid(db_session, fake_cache, monkeypatch):
    _quotes(monkeypatch, lambda s: -1.0)

    assert await MarketDataService(db_session).refresh_movers("IL") is True
    assert fake_cache.store["movers:IL:gainers"] == []
    assert fake_cache.store["movers:IL:gainers:stale"] == []
    assert len(fake_cache.store["movers:IL:losers"]) == 20
    assert len(fake_cache.store["movers:IL:losers:stale"]) == 20


@pytest.mark.asyncio
async def test_refresh_reports_failure_even_with_fresh_copy(db_session, fake_cache, monkeypatch):
    before = _seed(fake_cache, "movers:IL", "", ":stale")
    _quotes(monkeypatch, lambda s: None)

    assert await MarketDataService(db_session).refresh_movers("IL") is False
    assert fake_cache.store == before


@pytest.mark.asyncio
async def test_movers_job_fails_when_one_region_fails(fake_cache, monkeypatch):
    _quotes(monkeypatch, lambda s: None if s.endswith(".TA") else 1.0)

    with pytest.raises(RuntimeError, match=r"^movers_refresh: failed for IL$"):
        await scheduler_module.movers_refresh()
    assert "movers:gainers" in fake_cache.store  # US still ran and was written


class _Polygon:
    async def get_movers(self, direction, limit):
        return [_q("POLY", 2.0)] if direction == "gainers" else []

    async def close(self):
        pass


class _AlphaVantage:
    async def get_all_movers(self):
        return {"gainers": [_q("AV", 2.0)], "losers": []}

    async def close(self):
        pass


@pytest.mark.parametrize(
    "attr, provider", [("polygon", _Polygon()), ("alphavantage", _AlphaVantage())]
)
@pytest.mark.asyncio
async def test_one_empty_direction_falls_through(
    db_session, fake_cache, monkeypatch, attr, provider
):
    _quotes(monkeypatch, lambda s: 1.0)
    service = MarketDataService(db_session)
    setattr(service, attr, provider)

    assert await service.refresh_movers("US") is True
    for key in ("movers:gainers", "movers:losers"):
        assert {m["source"] for m in fake_cache.store[key]} == {"yahoo"}
        assert fake_cache.store[key][0]["symbol"] not in ("POLY", "AV")
