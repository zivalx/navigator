"""Yahoo Finance, as an adapter over `connectors.yahoo`.

Every request goes through `connectors.yahoo.YahooClient` (paced, retried and
behind the shared source breaker); this module only maps the connector's
records onto the dicts Navigator's services use. Connector errors
(`connectors.SourceError` subclasses) propagate.
"""
import asyncio
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from connectors import NotFound, expect
from connectors.yahoo import (
    BulkCloses,
    Chart,
    Quote,
    YahooClient,
    YahooClientConfig,
    download_closes,
)

from ..config import settings

_SEARCH_TYPES = {
    "EQUITY": "stock",
    "ETF": "etf",
    "MUTUALFUND": "fund",
    "INDEX": "index",
    "CRYPTOCURRENCY": "crypto",
}

# A movers scan that quoted less than this share of its list is incomplete.
MOVERS_MIN_FRACTION = 0.75


def _quote_dict(symbol: str, q: Quote) -> Dict:
    factor = q.unit_factor * q.value_scale
    if q.change is None:
        change = 0
    else:
        change = round(q.change, 2) if factor == 1 else round(q.change, 6)
    return {
        "symbol": symbol,
        "price": q.price,
        "change": change,
        # 0 when the previous close is missing, as before the connector.
        "changePercent": 0 if q.change_percent is None else round(q.change_percent, 2),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "marketTime": q.market_time.isoformat() if q.market_time else None,
        "exchangeTimezone": q.exchange_tz,
        "currency": q.currency or "USD",
        "unitFactor": q.unit_factor,
        "exchange": q.exchange or "",
        "source": "yahoo",
    }


def _expect_movers(quotes: Dict[str, Dict], tickers) -> None:
    expect(
        list(quotes.values()),
        min_fraction_of=len(tickers),
        fraction=MOVERS_MIN_FRACTION,
        source="yahoo",
        what="movers quotes",
    )


class YahooFinanceProvider:
    """Yahoo Finance provider — free, no API key required."""

    # Major US tickers to scan for movers (S&P 100 subset + popular names)
    MOVER_TICKERS = [
        "AAPL", "MSFT", "AMZN", "NVDA", "GOOGL", "META", "TSLA", "BRK-B",
        "UNH", "JNJ", "V", "XOM", "JPM", "PG", "MA", "HD", "CVX", "MRK",
        "ABBV", "LLY", "PEP", "KO", "COST", "AVGO", "WMT", "MCD", "CSCO",
        "TMO", "ACN", "ABT", "DHR", "NEE", "LIN", "TXN", "PM", "UPS",
        "AMD", "CRM", "NFLX", "INTC", "BA", "DIS", "NKE", "AMGN", "IBM",
        "GS", "CAT", "LOW", "SBUX", "PFE", "RTX", "ORCL", "QCOM", "AMAT",
        "DE", "BKNG", "ADP", "MDLZ", "GILD", "MMM", "SYK", "ADI", "PYPL",
        "ISRG", "REGN", "VRTX", "LRCX", "MU", "PANW", "SNPS", "CDNS",
        "MRVL", "KLAC", "CRWD", "SMCI", "ARM", "PLTR", "COIN", "SQ",
        "SHOP", "UBER", "ABNB", "RIVN", "LCID", "SOFI", "HOOD", "RBLX",
    ]

    # Tel Aviv large caps (TA-35 names) scanned for region=IL movers.
    # Yahoo quotes these in agorot (ILA); get_quote normalizes to ILS.
    IL_MOVER_NAMES = {
        "LUMI.TA": "Bank Leumi", "POLI.TA": "Bank Hapoalim",
        "DSCT.TA": "Israel Discount Bank", "MZTF.TA": "Mizrahi Tefahot",
        "FIBI.TA": "First International Bank", "TEVA.TA": "Teva",
        "NICE.TA": "NICE", "ESLT.TA": "Elbit Systems", "ICL.TA": "ICL Group",
        "BEZQ.TA": "Bezeq", "AZRG.TA": "Azrieli Group", "ALHE.TA": "Alony Hetz",
        "MLSR.TA": "Melisron", "BIG.TA": "BIG Shopping Centers",
        "AMOT.TA": "Amot Investments", "HARL.TA": "Harel Insurance",
        "PHOE.TA": "Phoenix Financial", "CLIS.TA": "Clal Insurance",
        "MGDL.TA": "Migdal Insurance", "DLEKG.TA": "Delek Group",
        "NWMD.TA": "NewMed Energy", "ENLT.TA": "Enlight Renewable",
        "ORA.TA": "Ormat", "TSEM.TA": "Tower Semiconductor", "NVMI.TA": "Nova",
        "CAMT.TA": "Camtek", "SPEN.TA": "Shapir Engineering",
        "OPCE.TA": "OPC Energy", "STRS.TA": "Strauss Group",
        "SAE.TA": "Shufersal", "ENOG.TA": "Energean", "NXSN.TA": "Next Vision",
    }

    def __init__(self, client: Optional[YahooClient] = None):
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> YahooClient:
        """The connector client; the default one is built on first use."""
        if self._client is None:
            self._client = YahooClient(
                YahooClientConfig(
                    requests_per_second=settings.yahoo_requests_per_second,
                    max_concurrency=settings.yahoo_max_concurrency,
                )
            )
        return self._client

    async def close(self):
        """Close the connector client if this provider built it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()

    def supports_symbol(self, symbol: str, asset_type: str = "stock") -> bool:
        """Yahoo supports stocks, ETFs, indices — everything except crypto (use CoinGecko)."""
        return asset_type in ("stock", "etf", "index", "fund")

    async def get_quote(self, symbol: str) -> Dict:
        """Quote in major units. No usable price raises `connectors.BadData`."""
        symbol = symbol.upper()
        return _quote_dict(symbol, await self.client.get_quote(symbol))

    async def get_chart_meta(self, symbol: str) -> Optional[Dict]:
        """Chart metadata (normalized currency, venue). None if Yahoo has no data."""
        try:
            chart = await self.client.get_chart(symbol.upper(), range_="1d")
        except NotFound:
            return None
        meta = chart.meta
        return {
            "currency": meta.currency or "USD",
            "unitFactor": meta.unit_factor,
            "exchangeName": meta.exchange_name,
            "fullExchangeName": meta.full_exchange_name,
            "instrumentType": meta.instrument_type,
            "longName": meta.long_name,
        }

    async def get_quotes(self, symbols: List[str]) -> Dict[str, Dict]:
        """Get quotes for multiple symbols, concurrently.

        In-flight requests are capped at settings.yahoo_max_concurrency.
        Failed symbols are skipped; result order follows `symbols`.
        """
        semaphore = asyncio.Semaphore(max(1, settings.yahoo_max_concurrency))

        async def one(symbol: str):
            async with semaphore:
                try:
                    return symbol.upper(), await self.get_quote(symbol)
                except Exception:
                    return None

        pairs = await asyncio.gather(*(one(s) for s in symbols))
        return dict(p for p in pairs if p)

    async def get_daily_bars(self, symbol: str, start: date) -> Chart:
        """Daily bars from `start` to now, in major units."""
        return await self.client.get_chart(symbol, start=start)

    async def download_closes(self, symbols: List[str]) -> BulkCloses:
        """A year of daily closes for many symbols at once (yfinance, unscaled)."""
        return await download_closes(symbols, period="1y", chunk_size=100)

    async def get_historical_changes(self, symbol: str) -> Dict:
        """Price change % over 1d, 1mo and 6mo, from six months of daily closes."""
        try:
            chart = await self.client.get_chart(symbol.upper(), range_="6mo")
        except NotFound:
            return {}

        closes = [bar.close for bar in chart.bars]
        if not closes:
            return {}

        current = chart.meta.regular_market_price
        if current is None:
            current = closes[-1]

        changes = {}

        # 1d change — use second-to-last close as yesterday's close
        if len(closes) >= 2:
            prev = closes[-2]
            if prev and prev > 0:
                changes["change_1d"] = round((current - prev) / prev * 100, 2)

        # 1mo change (~21 trading days back)
        if len(closes) >= 21:
            price_1m = closes[-21]
            if price_1m and price_1m > 0:
                changes["change_1m"] = round((current - price_1m) / price_1m * 100, 2)

        # 6mo change (first close in range)
        price_6m = closes[0]
        if price_6m and price_6m > 0:
            changes["change_6m"] = round((current - price_6m) / price_6m * 100, 2)

        return changes

    async def get_fx_quote(self, currency: str) -> float:
        """Live {currency}=X rate (units of currency per 1 USD).

        Same symbol and units as get_fx_history. No positive rate raises
        `connectors.BadData`.
        """
        return await self.client.get_fx_rate(currency)

    async def get_fx_history(
        self, currency: str, start: date, end: date
    ) -> List[tuple]:
        """Daily closes of {currency}=X (units of currency per 1 USD) for start..end inclusive.

        Bars are dated in the exchange's time zone. No points raises
        `connectors.Incomplete`.
        """
        points = await self.client.get_fx_history(currency, start, end)
        return [(point.date, point.rate) for point in points]

    async def get_movers(self, direction: str = "gainers", limit: int = 10) -> List[Dict]:
        """
        Get top gainers or losers by fetching quotes for major tickers
        and sorting by % change. Real prices, real moves.
        """
        both = await self.get_us_movers(limit)
        return both["gainers" if direction == "gainers" else "losers"]

    async def get_us_movers(self, limit: int = 10) -> Dict[str, List[Dict]]:
        """Gainers and losers from ONE pass over MOVER_TICKERS.

        Too few quotes raises `connectors.Incomplete`.
        """
        quotes = await self.get_quotes(self.MOVER_TICKERS)
        _expect_movers(quotes, self.MOVER_TICKERS)
        movers = sorted(quotes.values(), key=lambda q: q.get("changePercent", 0), reverse=True)
        return {"gainers": movers[:limit], "losers": movers[::-1][:limit]}

    async def get_il_movers(self, limit: int = 10) -> Dict[str, List[Dict]]:
        """Tel Aviv gainers and losers from one pass over IL_MOVER_NAMES.

        Prices are ILS major units (agorot normalized by get_quote). Only
        names that actually moved are listed on each side. Too few quotes
        raises `connectors.Incomplete`.
        """
        quotes = await self.get_quotes(list(self.IL_MOVER_NAMES))
        _expect_movers(quotes, self.IL_MOVER_NAMES)
        movers = []
        for symbol, quote in quotes.items():
            movers.append({**quote, "name": self.IL_MOVER_NAMES.get(symbol, symbol)})
        movers.sort(key=lambda q: q.get("changePercent") or 0, reverse=True)
        gainers = [q for q in movers if (q.get("changePercent") or 0) > 0]
        losers = [q for q in reversed(movers) if (q.get("changePercent") or 0) < 0]
        return {"gainers": gainers[:limit], "losers": losers[:limit]}

    async def search_listings(self, query: str, limit: int = 10) -> List[Dict]:
        """Raw, unfiltered Yahoo search hits with the long name (used to link
        the listings of one company)."""
        hits = await self.client.search(query, limit=limit)
        return [
            {
                "symbol": hit.symbol.upper(),
                "exchange": hit.exchange,
                "exchange_name": hit.exchange_name,
                "quote_type": hit.quote_type,
                "long_name": hit.long_name,
            }
            for hit in hits
        ]

    async def search(self, query: str, limit: int = 10) -> List[Dict]:
        """Search for assets by name or symbol."""
        hits = await self.client.search(query, limit=limit)
        return [
            {
                "symbol": hit.symbol,
                "name": hit.short_name or hit.long_name or "",
                "exchange": hit.exchange or "",
                # Yahoo's display name for the venue ("NYSE", "Tel Aviv").
                "exchange_name": hit.exchange_name,
                "asset_type": _SEARCH_TYPES[hit.quote_type],
                # Search hits carry no currency; never invent one (the
                # quote / asset record is the source of truth).
                "currency": hit.currency,
            }
            for hit in hits
            if hit.quote_type in _SEARCH_TYPES
        ]
