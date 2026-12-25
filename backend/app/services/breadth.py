"""
Market breadth computation (S5FI / S5TH) — % of S&P 500 constituents trading
above their 50-day / 200-day simple moving average.

There is no free API for these StockCharts-style breadth indices, so we
compute them ourselves from raw price history. This is slow (network- and
CPU-heavy — minutes, not seconds) and is intended to run ONLY from the
background scheduler (see app/tasks/scheduler.py). The /indicators endpoint
only ever reads the cached result (see get_cached_breadth).
"""

import logging
import math
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import connectors
import pandas as pd

from ..cache import cache
from ..providers import sp500
from ..providers.yahoo import YahooFinanceProvider
from .log_redaction import redact_secrets

logger = logging.getLogger(__name__)

FALLBACK_PATH = Path(__file__).resolve().parent.parent / "data" / "sp500_constituents.txt"

# Prices for at least this share of the constituents, or the run fails and the
# last good value stays cached.
BREADTH_MIN_FRACTION = 0.9

CACHE_KEYS = {
    "s5fi": "breadth:s5fi",
    "s5th": "breadth:s5th",
}


def _load_fallback_constituents() -> List[str]:
    """Load the bundled snapshot of S&P 500 tickers (one per line)."""
    if not FALLBACK_PATH.exists():
        return []
    with open(FALLBACK_PATH) as f:
        return [line.strip() for line in f if line.strip()]


async def _constituents() -> List[str]:
    """Current S&P 500 tickers, or the bundled snapshot if Wikipedia fails."""
    try:
        return await sp500.constituent_symbols()
    except connectors.SourceError as e:
        logger.warning(
            "Breadth: Wikipedia constituent fetch failed (%s); using bundled fallback",
            type(e).__name__,
        )
        return _load_fallback_constituents()


def _closes_frame(closes: Dict[str, Dict[date, float]]) -> pd.DataFrame:
    """One column per symbol, one row per trading day, oldest first."""
    frame = pd.DataFrame(closes)
    frame.index = pd.DatetimeIndex(frame.index)
    return frame.sort_index()


def compute_breadth_from_closes(
    closes: pd.DataFrame, *, min_members: int = 0
) -> Dict[str, Dict[str, Optional[float]]]:
    """
    Compute % of constituents above their 50-day (s5fi) and 200-day (s5th)
    SMA, for the latest and previous trading day.

    `closes` must have one column per symbol and one row per trading day,
    in ascending chronological order. Symbols with insufficient history for
    a given window are naturally excluded from that window's percentage
    (their rolling SMA is NaN) rather than failing the whole computation.
    A figure over fewer than `min_members` symbols is None.
    """
    if closes.empty or len(closes) < 2:
        raise ValueError("Not enough price history to compute breadth")

    sma50 = closes.rolling(window=50, min_periods=50).mean()
    sma200 = closes.rolling(window=200, min_periods=200).mean()

    def pct_above(price_row: pd.Series, sma_row: pd.Series) -> Optional[float]:
        valid = price_row.notna() & sma_row.notna()
        total = int(valid.sum())
        if total == 0 or total < min_members:
            return None
        above = int((price_row[valid] > sma_row[valid]).sum())
        return round(above / total * 100, 2)

    latest_prices, prev_prices = closes.iloc[-1], closes.iloc[-2]
    latest_sma50, prev_sma50 = sma50.iloc[-1], sma50.iloc[-2]
    latest_sma200, prev_sma200 = sma200.iloc[-1], sma200.iloc[-2]

    return {
        "s5fi": {
            "value": pct_above(latest_prices, latest_sma50),
            "previous": pct_above(prev_prices, prev_sma50),
        },
        "s5th": {
            "value": pct_above(latest_prices, latest_sma200),
            "previous": pct_above(prev_prices, prev_sma200),
        },
    }


async def compute_and_store_breadth() -> None:
    """
    Full breadth pipeline: fetch constituents, batch-download ~1y of daily
    closes, compute S5FI/S5TH, and cache the results in Redis without
    expiry (overwritten on the next run). Intended to be called only from
    the background scheduler — never inline from a request.

    Nothing is written unless prices arrived for BREADTH_MIN_FRACTION of the
    constituents, overall and on each of the last two days, and both
    indicators have a value; otherwise it raises.
    """
    try:
        symbols = await _constituents()
        if not symbols:
            raise RuntimeError("Breadth: no constituents available")

        async with YahooFinanceProvider() as provider:
            bulk = await provider.download_closes(symbols)
        connectors.expect(
            list(bulk.closes),
            min_fraction_of=len(symbols),
            fraction=BREADTH_MIN_FRACTION,
            source="yahoo",
            what="breadth closes",
        )

        closes = _closes_frame(bulk.closes)
        # The indicators are computed on the last two days only, so those need
        # the same coverage: a few symbols ahead of the rest must not decide them.
        for _, day in closes.tail(2).iterrows():
            connectors.expect(
                list(day.dropna()),
                min_fraction_of=len(symbols),
                fraction=BREADTH_MIN_FRACTION,
                source="yahoo",
                what="breadth closes on the latest days",
            )

        # A date only a few symbols have puts a NaN in everyone else's rolling
        # window, which would leave those few to decide the figure.
        min_members = math.ceil(round(BREADTH_MIN_FRACTION * len(symbols), 9))
        closes = closes[closes.count(axis=1) >= min_members]

        results = compute_breadth_from_closes(closes, min_members=min_members)
        empty = [key for key, values in results.items() if values["value"] is None]
        if empty:
            raise connectors.Incomplete(
                f"yahoo: not enough price history for {', '.join(empty)}",
                got=len(results) - len(empty),
                required=len(results),
                source="yahoo",
            )

        computed_at = datetime.now(timezone.utc).isoformat()
        for key, values in results.items():
            await cache.set(CACHE_KEYS[key], {**values, "computed_at": computed_at}, ttl=None)

        logger.info(
            "Breadth: computed and cached s5fi=%s s5th=%s",
            results["s5fi"]["value"],
            results["s5th"]["value"],
        )
    except Exception as e:
        logger.error("Breadth: computation job failed: %s", redact_secrets(e))
        raise  # the heartbeat wrapper records the failure


async def get_cached_breadth(key: str) -> Optional[Dict]:
    """Read a cached breadth indicator (s5fi | s5th) written by the background job."""
    cache_key = CACHE_KEYS.get(key)
    if not cache_key:
        return None
    return await cache.get(cache_key)


async def ensure_breadth_warm() -> None:
    """Run the breadth computation once if the cache is cold (startup hook)."""
    cached = await get_cached_breadth("s5fi")
    if cached:
        logger.info("Breadth: cache already warm, skipping startup computation")
        return
    logger.info("Breadth: cache cold, running startup computation")
    await compute_and_store_breadth()
