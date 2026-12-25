"""Unit tests for S5FI/S5TH breadth (app/services/breadth.py): the pure
computation on synthetic prices, and the pipeline around it with the
constituent list, the bulk download and the cache faked. No network, no Redis.
"""
from datetime import date, timedelta

import connectors
import numpy as np
import pandas as pd
import pytest
from connectors.sp500 import Constituent
from connectors.yahoo import BulkCloses

from app.providers import sp500
from app.providers.yahoo import YahooFinanceProvider
from app.services import breadth
from app.services.breadth import compute_breadth_from_closes


def _build_synthetic_closes(n=205):
    """
    Four synthetic symbols over `n` trading days:
    - SYM_A: flat at 100, then jumps to 200 for the last two days -> above
      its 50-day and 200-day SMA on both the latest and previous day.
    - SYM_B: flat at 100 the whole time -> exactly AT its SMA, never
      strictly above (tests that equality doesn't count as "above").
    - SYM_C: flat at 100, spikes to 300 two days ago, then crashes to 10 on
      the latest day -> above its SMA on the previous day, below on the
      latest day (tests that latest/previous are computed independently).
    - SYM_D: only has 30 days of real history (rest NaN) -> insufficient
      for either the 50-day or 200-day window, so it must be excluded from
      both indicators' denominators entirely (not counted as "below").
    """
    idx = pd.date_range("2025-01-01", periods=n, freq="D")

    a = np.full(n, 100.0)
    a[-2:] = 200.0

    b = np.full(n, 100.0)

    c = np.full(n, 100.0)
    c[-2] = 300.0
    c[-1] = 10.0

    d = np.full(n, np.nan)
    d[-30:] = 100.0

    return pd.DataFrame({"SYM_A": a, "SYM_B": b, "SYM_C": c, "SYM_D": d}, index=idx)


def test_compute_breadth_percentages_exclude_insufficient_history():
    closes = _build_synthetic_closes()
    result = compute_breadth_from_closes(closes)

    assert set(result.keys()) == {"s5fi", "s5th"}

    # Denominator is 3 (SYM_A, SYM_B, SYM_C) — SYM_D is excluded, not "below".
    # Latest day: only SYM_A is above -> 1/3.
    assert result["s5fi"]["value"] == pytest.approx(33.33, abs=0.01)
    assert result["s5th"]["value"] == pytest.approx(33.33, abs=0.01)

    # Previous day: SYM_A and SYM_C (pre-crash) are above -> 2/3.
    assert result["s5fi"]["previous"] == pytest.approx(66.67, abs=0.01)
    assert result["s5th"]["previous"] == pytest.approx(66.67, abs=0.01)


def test_compute_breadth_equal_to_sma_does_not_count_as_above():
    """A symbol sitting exactly on its moving average (SYM_B) must never be
    counted as "above" — this is implicitly covered above, but assert it
    directly with a single-symbol, all-constant series."""
    n = 205
    idx = pd.date_range("2025-01-01", periods=n, freq="D")
    flat = pd.DataFrame({"SYM_B": np.full(n, 100.0)}, index=idx)

    result = compute_breadth_from_closes(flat)

    assert result["s5fi"]["value"] == 0.0
    assert result["s5th"]["value"] == 0.0


def test_compute_breadth_raises_on_insufficient_rows():
    closes = pd.DataFrame({"SYM_A": [100.0]})
    with pytest.raises(ValueError):
        compute_breadth_from_closes(closes)


def test_compute_breadth_raises_on_empty_dataframe():
    with pytest.raises(ValueError):
        compute_breadth_from_closes(pd.DataFrame())


def test_compute_breadth_needs_min_members_per_figure():
    closes = _build_synthetic_closes()  # 3 symbols have enough history, SYM_D not

    enough = compute_breadth_from_closes(closes, min_members=3)
    assert enough["s5fi"]["value"] == pytest.approx(33.33, abs=0.01)

    thin = compute_breadth_from_closes(closes, min_members=4)
    assert thin == {key: {"value": None, "previous": None} for key in ("s5fi", "s5th")}


# --- pipeline -----------------------------------------------------------------

SYMBOLS = [f"S{i:03d}" for i in range(100)]
OLD = {"value": 55.0, "previous": 54.0, "computed_at": "2026-12-23T22:00:00+00:00"}


class FakeCache:
    def __init__(self):
        self.store = {"breadth:s5fi": dict(OLD), "breadth:s5th": dict(OLD)}
        self.writes = []

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ttl=None):
        self.writes.append((key, ttl))
        self.store[key] = value


@pytest.fixture()
def fake_cache(monkeypatch):
    c = FakeCache()
    monkeypatch.setattr("app.services.breadth.cache", c)
    return c


def _bulk(symbols, with_data, days=250):
    start = date(2026, 1, 1)
    # Newest first, so the pipeline has to sort.
    series = {start + timedelta(days=i): 100.0 + i for i in reversed(range(days))}
    return BulkCloses(
        closes={s: dict(series) for s in symbols[:with_data]},
        missing=list(symbols[with_data:]),
    )


def _fake_sources(monkeypatch, constituents=None, download=None):
    """Patch the two outside reads. Returns the symbol lists `download` was given."""
    asked = []

    async def default_constituents():
        return list(SYMBOLS)

    async def download_closes(self, symbols):
        asked.append(list(symbols))
        if download is None:
            return _bulk(symbols, len(symbols))
        return download(symbols)

    monkeypatch.setattr(sp500, "constituent_symbols", constituents or default_constituents)
    monkeypatch.setattr(YahooFinanceProvider, "download_closes", download_closes)
    return asked


def _assert_untouched(fake_cache):
    assert fake_cache.writes == []
    assert fake_cache.store == {"breadth:s5fi": OLD, "breadth:s5th": OLD}


@pytest.mark.asyncio
async def test_partial_download_keeps_old_value_and_fails(monkeypatch, fake_cache):
    _fake_sources(monkeypatch, download=lambda s: _bulk(s, 89))
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_ninety_percent_is_enough(monkeypatch, fake_cache):
    _fake_sources(monkeypatch, download=lambda s: _bulk(s, 90))
    await breadth.compute_and_store_breadth()
    assert fake_cache.writes == [("breadth:s5fi", None), ("breadth:s5th", None)]
    for key in ("breadth:s5fi", "breadth:s5th"):
        # A steadily rising series is above its averages on both days.
        assert fake_cache.store[key]["value"] == 100.0
        assert fake_cache.store[key]["previous"] == 100.0
        assert fake_cache.store[key]["computed_at"] != OLD["computed_at"]


@pytest.mark.asyncio
async def test_thin_latest_row_keeps_old_value_and_fails(monkeypatch, fake_cache):
    def one_symbol_ahead(symbols):
        bulk = _bulk(symbols, len(symbols))
        series = bulk.closes[symbols[0]]
        series[max(series) + timedelta(days=1)] = 1.0
        return bulk

    _fake_sources(monkeypatch, download=one_symbol_ahead)
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_thin_previous_row_fails(monkeypatch, fake_cache):
    def half_missing_a_day(symbols):
        bulk = _bulk(symbols, len(symbols))
        for symbol in symbols[:50]:
            series = bulk.closes[symbol]
            del series[sorted(series)[-2]]
        return bulk

    _fake_sources(monkeypatch, download=half_missing_a_day)
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_sparse_date_inside_window_is_dropped(monkeypatch, fake_cache):
    def lone_date(symbols):
        bulk = _bulk(symbols, len(symbols))
        first = bulk.closes[symbols[0]]
        # The first symbol falls, the rest rise, and only it has this date.
        for i, day in enumerate(sorted(first)):
            first[day] = 1000.0 - i
        day = sorted(first)[-10]
        for symbol in symbols[1:]:
            del bulk.closes[symbol][day]
        return bulk

    _fake_sources(monkeypatch, download=lone_date)
    await breadth.compute_and_store_breadth()
    for key in ("breadth:s5fi", "breadth:s5th"):
        assert fake_cache.store[key]["value"] == 99.0
        assert fake_cache.store[key]["previous"] == 99.0


@pytest.mark.asyncio
async def test_too_few_members_for_sma_fails(monkeypatch, fake_cache):
    def half_recently_listed(symbols):
        bulk = _bulk(symbols, len(symbols))
        for symbol in symbols[50:]:
            series = bulk.closes[symbol]
            for day in sorted(series)[:-100]:
                del series[day]
        return bulk

    _fake_sources(monkeypatch, download=half_recently_listed)
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_scattered_gaps_leave_too_few_members(monkeypatch, fake_cache):
    def gaps(symbols):
        bulk = _bulk(symbols, len(symbols))
        # A different missing day for each of 20 symbols: no row is sparse, but
        # only 80 symbols have a full 50-day window.
        for offset, symbol in enumerate(symbols[:20]):
            series = bulk.closes[symbol]
            del series[sorted(series)[-5 - offset]]
        return bulk

    _fake_sources(monkeypatch, download=gaps)
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_constituents_fall_back_to_bundled_list(monkeypatch, fake_cache):
    async def short_page():
        raise connectors.Incomplete(
            "wikipedia: got 3 rows, required 450", got=3, required=450
        )

    asked = _fake_sources(monkeypatch, constituents=short_page)
    await breadth.compute_and_store_breadth()
    assert asked == [breadth._load_fallback_constituents()]
    assert "BRK-B" in asked[0]


@pytest.mark.asyncio
async def test_download_rate_limited_fails_without_write(monkeypatch, fake_cache):
    def limited(symbols):
        raise connectors.RateLimited("yahoo: rate limited", source="yahoo")

    _fake_sources(monkeypatch, download=limited)
    with pytest.raises(connectors.RateLimited):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_none_result_is_not_cached(monkeypatch, fake_cache):
    _fake_sources(monkeypatch, download=lambda s: _bulk(s, len(s), days=30))
    with pytest.raises(connectors.Incomplete):
        await breadth.compute_and_store_breadth()
    _assert_untouched(fake_cache)


@pytest.mark.asyncio
async def test_constituent_symbols_are_the_connector_symbols(monkeypatch):
    async def fetch():
        return [Constituent(symbol="BRK-B", wiki_symbol="BRK.B", name="Berkshire", sector=None)]

    monkeypatch.setattr(sp500, "fetch_sp500_constituents", fetch)
    assert await sp500.constituent_symbols() == ["BRK-B"]
