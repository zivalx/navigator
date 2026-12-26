import asyncio
import math
from typing import Dict, List, Optional
from sqlalchemy.orm import Session
import uuid
import logging
from datetime import datetime, timezone

from connectors import Blocked, NotFound, RateLimited, SourceCoolingDown, SourceDown
from connectors.coingecko import COIN_IDS

from ..providers import PolygonProvider, FinnhubProvider, CoinGeckoProvider, YahooFinanceProvider, AlphaVantageProvider
from ..cache import cache
from ..config import settings
from .log_redaction import redact_secrets
from .waits import bounded
from ..models.asset import Asset, Currency
from ..models.price import PriceSnapshot

logger = logging.getLogger(__name__)

MOVERS_TTL = 1800  # fresh copy
MOVERS_STALE_TTL = 86400  # long-lived copy served while a refresh runs
# Single-flight state is per process (the API runs one uvicorn worker; see Dockerfile):
# region -> the one in-flight refresh task, shared by every waiting request.
_MOVERS_INFLIGHT: Dict[str, "asyncio.Task[bool]"] = {}
_BACKGROUND_TASKS: set = set()  # strong refs so fire-and-forget refreshes aren't GC'd


def _reason(error: Exception) -> str:
    # A timeout has no message of its own.
    if isinstance(error, asyncio.TimeoutError):
        return "TimeoutError"
    return redact_secrets(error)


class SymbolNotFound(ValueError):
    """The source answered that there is no such symbol."""


class QuoteUnavailable(ValueError):
    """No provider could give a quote right now; the symbol may well exist.

    The message carries each provider's (redacted) error. `detail` is the short
    form for API clients; `retry_after` is in seconds, None when unknown.
    """

    def __init__(self, message: str, *, detail: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.detail = detail
        self.retry_after = retry_after


_FAILURES = (
    (SourceCoolingDown, "cooling down"),
    (RateLimited, "rate limited"),
    (Blocked, "blocked"),
    (SourceDown, "unreachable"),
    (asyncio.TimeoutError, "timed out"),
)


def _retry_after(error: Exception) -> Optional[float]:
    if isinstance(error, SourceCoolingDown) and error.until:
        return (error.until - datetime.now(timezone.utc)).total_seconds()
    return getattr(error, "retry_after", None)


def _quote_failure(symbol: str, message: str, failures: Dict[str, Exception]) -> ValueError:
    """The error for a quote that no provider gave.

    Only Yahoo can say a symbol does not exist: the fallbacks cover part of the
    market. For a coin CoinGecko lists, CoinGecko has to have answered too.
    """
    coin_unanswered = "coingecko" in failures and symbol.upper() in COIN_IDS
    if isinstance(failures.get("yahoo"), NotFound) and not coin_unanswered:
        return SymbolNotFound(message)

    detail = "quote temporarily unavailable"
    name = "yahoo" if "yahoo" in failures else next(iter(failures), None)
    if name:
        reason = next((text for kind, text in _FAILURES if isinstance(failures[name], kind)), "failed")
        detail = f"{detail}: {name} {reason}"
    # The soonest any provider is worth asking again.
    waits = [wait for wait in map(_retry_after, failures.values()) if wait is not None]
    retry_after = max(1, math.ceil(min(waits))) if waits else None
    return QuoteUnavailable(message, detail=detail, retry_after=retry_after)


class MarketDataService:
    """Service for fetching market data with provider fallback and caching."""

    def __init__(self, db: Session):
        self.db = db
        self.yahoo = YahooFinanceProvider()
        self.coingecko = CoinGeckoProvider()
        self.polygon = PolygonProvider(api_key=settings.polygon_api_key) if settings.polygon_api_key else None
        self.finnhub = FinnhubProvider(api_key=settings.finnhub_api_key) if settings.finnhub_api_key else None
        self.alphavantage = AlphaVantageProvider(api_key=settings.alpha_vantage_api_key) if settings.alpha_vantage_api_key else None

    async def get_quote(self, symbol: str, asset_type: Optional[str] = None) -> Dict:
        """
        Get quote with caching and provider fallback.

        Priority for stocks/ETFs:
        1. Check cache
        2. Try Yahoo Finance (free, no key needed — default)
        3. Try Polygon (if API key configured)
        4. Try Finnhub (if API key configured)
        5. Return last known price from DB

        Priority for crypto:
        1. Check cache
        2. Try CoinGecko (free, no key needed)
        3. Return last known price from DB
        """
        cache_key = f"quote:v2:{symbol.upper()}"

        # Try cache first
        cached = await cache.get(cache_key)
        if cached:
            return cached

        quote = None
        errors = []
        failures: Dict[str, Exception] = {}
        provider_used = None

        # Always look up asset type from DB for known assets
        asset = self.db.query(Asset).filter(Asset.symbol == symbol.upper()).first()
        if asset and asset.asset_type:
            asset_type = asset.asset_type.value if hasattr(asset.asset_type, 'value') else asset.asset_type
        elif not asset_type:
            asset_type = "stock"

        # Polygon and Finnhub hardcode currency "USD", so they must never price
        # an asset that is known to trade in another currency.
        usd_fallbacks_ok = asset is None or asset.currency == Currency.USD

        # Try crypto provider for crypto assets
        if asset_type == "crypto":
            try:
                quote = await bounded(self.coingecko.get_quote(symbol))
                provider_used = "coingecko"
            except Exception as e:
                errors.append(f"CoinGecko: {_reason(e)}")
                failures["coingecko"] = e
            if not quote:
                # Yahoo crypto pair; the quote keeps the caller's symbol.
                yahoo_symbol = symbol.upper() if "-" in symbol else f"{symbol.upper()}-USD"
                try:
                    quote = await self.yahoo.get_quote(yahoo_symbol)
                    quote["symbol"] = symbol.upper()
                    provider_used = "yahoo"
                except Exception as e:
                    errors.append(f"Yahoo: {redact_secrets(e)}")
                    failures["yahoo"] = e

        # For stocks/ETFs/indices: Yahoo first (free, always available)
        if not quote and asset_type in ["stock", "etf", "index"]:
            try:
                quote = await self.yahoo.get_quote(symbol)
                provider_used = "yahoo"
            except Exception as e:
                errors.append(f"Yahoo: {redact_secrets(e)}")
                failures["yahoo"] = e

        # Try Polygon if configured (higher rate limits / more data)
        if not quote and asset_type in ["stock", "etf"] and self.polygon and usd_fallbacks_ok:
            try:
                quote = await bounded(self.polygon.get_quote(symbol))
                provider_used = "polygon"
                logger.warning("FALLBACK [%s]: Yahoo failed, using Polygon. Errors: %s", symbol, "; ".join(errors))
            except Exception as e:
                errors.append(f"Polygon: {_reason(e)}")
                failures["polygon"] = e

        # Try Finnhub as last resort
        if not quote and self.finnhub and usd_fallbacks_ok:
            try:
                quote = await bounded(self.finnhub.get_quote(symbol))
                provider_used = "finnhub"
                logger.warning("FALLBACK [%s]: upstream providers failed, using Finnhub. Errors: %s", symbol, "; ".join(errors))
            except Exception as e:
                errors.append(f"Finnhub: {_reason(e)}")
                failures["finnhub"] = e

        if quote:
            quote["source"] = provider_used
            # Cache the quote
            await cache.set(cache_key, quote, ttl=settings.quote_cache_ttl)

            # Store in database
            await self._store_price_snapshot(symbol, quote)

            return quote
        else:
            # All providers failed - try to return last known price from DB.
            # PriceSnapshot.asset_id is the Asset UUID, not the ticker, so
            # resolve through the asset row (already looked up above).
            last_price = None
            if asset:
                last_price = self.db.query(PriceSnapshot).filter(
                    PriceSnapshot.asset_id == asset.id
                ).order_by(PriceSnapshot.timestamp.desc()).first()

            if last_price:
                # Age of the snapshot — a very old close being served as the
                # current price silently distorts NAV, so flag it rather than
                # presenting it as a live quote with a real 0.00 daily change.
                age_seconds = None
                snap_ts = last_price.timestamp
                if snap_ts is not None:
                    if snap_ts.tzinfo is None:
                        snap_ts = snap_ts.replace(tzinfo=timezone.utc)
                    age_seconds = (datetime.now(timezone.utc) - snap_ts).total_seconds()
                logger.warning(
                    "FALLBACK [%s]: all providers failed, returning DB cached price "
                    "(age %.0fs). Errors: %s",
                    symbol,
                    age_seconds if age_seconds is not None else -1,
                    "; ".join(errors),
                )
                return {
                    "symbol": symbol,
                    "price": last_price.price,
                    "change": None,
                    "changePercent": None,
                    "timestamp": last_price.timestamp,
                    "currency": last_price.currency.value,
                    "source": "db_cache",
                    "stale": True,
                    "ageSeconds": age_seconds,
                }

            message = f"Could not fetch quote for {symbol}. Errors: {'; '.join(errors)}"
            raise _quote_failure(symbol, message, failures)

    async def get_quotes(self, symbols: List[str]) -> Dict[str, Dict]:
        """Get quotes for multiple symbols."""
        results = {}
        for symbol in symbols:
            try:
                results[symbol] = await self.get_quote(symbol)
            except Exception as e:
                results[symbol] = {"error": str(e)}
        return results

    async def _store_price_snapshot(self, symbol: str, quote: Dict):
        """Store price snapshot in database."""
        try:
            # Find asset by symbol
            asset = self.db.query(Asset).filter(Asset.symbol == symbol.upper()).first()
            if not asset:
                return

            snapshot = PriceSnapshot(
                id=str(uuid.uuid4()),
                asset_id=asset.id,
                price=quote["price"],
                currency=quote.get("currency", "USD"),
                timestamp=quote.get("timestamp", datetime.now()),
                source=quote.get("source", "polygon"),
            )
            self.db.add(snapshot)
            self.db.commit()
        except Exception as exc:
            # Don't fail if we can't store - just skip
            logger.warning("could not store price snapshot for %s: %s", symbol, redact_secrets(exc))
            self.db.rollback()

    async def _cache_movers(self, direction: str, data: List[Dict], region: str = "US") -> None:
        """Write the fresh (30 min) and the long-lived stale (24 h) copy."""
        key = f"movers:IL:{direction}" if region == "IL" else f"movers:{direction}"
        await cache.set(key, data, ttl=MOVERS_TTL)
        await cache.set(f"{key}:stale", data, ttl=MOVERS_STALE_TTL)

    async def _fetch_and_cache_movers(self) -> bool:
        """
        Fetch both gainers and losers and cache them.
        Alpha Vantage (1 call for both) → Polygon → Yahoo (curated fallback,
        one concurrent pass for both directions).

        True when a provider's result was written. Otherwise nothing is
        written, so the fresh and stale copies stay as they were.
        """
        # Try Alpha Vantage — one call gets both gainers + losers
        if self.alphavantage:
            try:
                both = await self.alphavantage.get_all_movers()
                if both.get("gainers") and both.get("losers"):
                    await self._cache_movers("gainers", both["gainers"])
                    await self._cache_movers("losers", both["losers"])
                    return True
            except Exception as e:
                logger.warning("FALLBACK [movers]: Alpha Vantage failed (%s)", redact_secrets(e))

        # Try Polygon for each direction
        if self.polygon:
            try:
                gainers = await self.polygon.get_movers("gainers", 20)
                losers = await self.polygon.get_movers("losers", 20)
                # Before the open no ticker has a day close: ask the next one.
                if gainers and losers:
                    await self._cache_movers("gainers", gainers)
                    await self._cache_movers("losers", losers)
                    return True
            except Exception as e:
                logger.warning("FALLBACK [movers]: Polygon failed (%s)", redact_secrets(e))

        # Yahoo curated list as last resort: one pass feeds both directions
        try:
            both = await self.yahoo.get_us_movers(20)
            for direction in ("gainers", "losers"):
                await self._cache_movers(direction, both[direction])
            logger.warning("FALLBACK [movers]: using Yahoo curated list")
            return True
        except Exception as e:
            logger.warning("FALLBACK [movers]: Yahoo also failed (%s)", redact_secrets(e))

        logger.warning("ALL PROVIDERS FAILED [movers]: no data available")
        return False

    async def _fetch_and_cache_il_movers(self) -> bool:
        """Tel Aviv movers. Yahoo only: Alpha Vantage and Polygon movers are
        US-market lists priced in USD.

        True when the scan was written (one side may be empty). A failed or
        incomplete scan writes nothing.
        """
        try:
            both = await self.yahoo.get_il_movers(20)
        except Exception as e:
            logger.warning("ALL PROVIDERS FAILED [movers:IL]: Yahoo failed (%s)", redact_secrets(e))
            return False
        for direction in ("gainers", "losers"):
            await self._cache_movers(direction, both[direction], region="IL")
        return True

    async def _refresh_movers_once(self, region: str) -> bool:
        """One fetch; never raises. True when a new scan was written."""
        try:
            if region == "IL":
                return await self._fetch_and_cache_il_movers()
            return await self._fetch_and_cache_movers()
        except Exception as e:
            logger.warning("movers refresh [%s] failed: %s", region, redact_secrets(e))
            return False

    async def refresh_movers(self, region: Optional[str] = "US") -> bool:
        """Refresh a region's movers caches. Single-flight: concurrent callers
        (gainers + losers requests, the scheduler job) share one fetch."""
        key = "IL" if (region or "").upper() == "IL" else "US"
        task = _MOVERS_INFLIGHT.get(key)
        if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.ensure_future(self._refresh_movers_once(key))
            _MOVERS_INFLIGHT[key] = task
            task.add_done_callback(
                lambda t, k=key: _MOVERS_INFLIGHT.get(k) is t and _MOVERS_INFLIGHT.pop(k, None)
            )
        return await asyncio.shield(task)

    def _refresh_movers_in_background(self, region: str) -> None:
        task = asyncio.ensure_future(self.refresh_movers(region))
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    async def _get_movers(self, direction: str, limit: int, region: Optional[str] = "US") -> List[Dict]:
        """Get movers from cache, fetching if needed.

        region=IL scans Tel Aviv large caps; any other region keeps the
        US-market providers (cache keys unchanged for them).

        Fresh miss + stale copy: serve the stale copy now and refresh in the
        background. No stale copy: fetch inline (single-flight).
        """
        is_il = (region or "").upper() == "IL"
        cache_key = f"movers:IL:{direction}" if is_il else f"movers:{direction}"
        cached = await cache.get(cache_key)
        if cached is not None and (cached or is_il):
            return cached[:limit]

        stale = await cache.get(f"{cache_key}:stale")
        if stale is not None and (stale or is_il):
            self._refresh_movers_in_background("IL" if is_il else "US")
            return stale[:limit]

        await self.refresh_movers("IL" if is_il else "US")
        cached = await cache.get(cache_key)
        return cached[:limit] if cached else []

    async def get_top_gainers(self, limit: int = 10, region: str = "US") -> List[Dict]:
        """Get top gaining stocks from live providers."""
        return await self._get_movers("gainers", limit, region)

    async def get_top_losers(self, limit: int = 10, region: str = "US") -> List[Dict]:
        """Get top losing stocks from live providers."""
        return await self._get_movers("losers", limit, region)

    async def get_historical_changes(self, symbol: str) -> Dict:
        """Get 1d, 1mo, 6mo change % for a symbol via Yahoo."""
        cache_key = f"hist:{symbol.upper()}"
        cached = await cache.get(cache_key)
        if cached:
            return cached
        try:
            changes = await self.yahoo.get_historical_changes(symbol)
            if changes:
                await cache.set(cache_key, changes, ttl=1800)
            return changes
        except Exception:
            return {}

    async def search_assets(self, query: str, limit: int = 10) -> List[Dict]:
        """Search for assets by name or ticker symbol."""
        try:
            return await self.yahoo.search(query, limit=limit)
        except Exception:
            return []

    async def close(self):
        """Close all provider connections."""
        await self.yahoo.close()
        await self.coingecko.close()
        if self.polygon:
            await self.polygon.close()
        if self.finnhub:
            await self.finnhub.close()
        if self.alphavantage:
            await self.alphavantage.close()
