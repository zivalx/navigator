"""Link the exchange listings of one company (TEVA / TEVA.TA) by Yahoo long name."""
import re
import asyncio
import logging
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ..models.asset import Asset, AssetType
from ..models.company import Company, CompanyLinkExclusion, CompanyListing
from ..providers.yahoo import YahooFinanceProvider
from ..models.asset import MarketRegion
from .asset_identity import VENUE_REGION


# Yahoo venue suffixes. Class suffixes (BRK-B, .B) are deliberately not here.
VENUE_SUFFIXES = (
    ".TA .L .DE .F .PA .AS .MI .MC .ST .CO .HE .OL .BR .LS .VI .IR .T .HK "
    ".SS .SZ .KS .TW .SI .NS .BO"
).split()


def name_key(name: str) -> str:
    """Casefolded long name with whitespace collapsed (the match key)."""
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()


def base_ticker(symbol: str) -> str:
    """Upper-cased symbol with a known Yahoo venue suffix removed."""
    s = (symbol or "").strip().upper()
    for suffix in VENUE_SUFFIXES:
        if s.endswith(suffix) and len(s) > len(suffix):
            return s[: -len(suffix)]
    return s


logger = logging.getLogger(__name__)

SEARCH_LIMIT = 10
BACKGROUND_TIMEOUT_SECONDS = 10


@dataclass
class LinkResult:
    status: str  # linked | no_match | no_long_name | error
    company_id: Optional[str]
    symbols: List[str] = field(default_factory=list)
    company_name: Optional[str] = None


async def _find_candidates(
    provider, symbol: str, meta: dict, key: str, excluded: set
) -> List[dict]:
    """Listings of the same company: matching search rows plus the asset itself.

    Sister listings are kept only on US venues or in the asset's own region.
    Signals arrive in US tickers, so a Tel Aviv or Amsterdam listing needs its
    US sibling, while a US stock's secondary listings (e.g. XETRA) add noise.
    """
    allowed = {MarketRegion.US}
    own_region = VENUE_REGION.get(meta.get("exchangeName"))
    if own_region is not None:
        allowed.add(own_region)
    hits: Dict[str, dict] = {}
    for query in (base_ticker(symbol), meta["longName"]):
        for row in await provider.search_listings(query, SEARCH_LIMIT):
            hits.setdefault((row.get("symbol") or "").upper(), row)

    found: Dict[str, dict] = {}
    for sym, row in hits.items():
        if (
            sym
            and row.get("quote_type") == "EQUITY"
            and name_key(row.get("long_name") or "") == key
            and VENUE_REGION.get(row.get("exchange")) in allowed
            and sym not in excluded
        ):
            found[sym] = {
                "symbol": sym,
                "exchange": row.get("exchange"),
                "exchange_name": row.get("exchange_name"),
                "currency": None,
            }

    own = symbol.upper()
    if own not in excluded:
        entry = found.get(own) or {
            "symbol": own,
            "exchange": meta.get("exchangeName"),
            "exchange_name": meta.get("fullExchangeName"),
            "currency": None,
        }
        entry["currency"] = meta.get("currency")
        entry["exchange"] = entry["exchange"] or meta.get("exchangeName")
        entry["exchange_name"] = entry["exchange_name"] or meta.get("fullExchangeName")
        found[own] = entry
    return list(found.values())


def _write(db: Session, name: str, key: str, candidates: List[dict]) -> Optional[Company]:
    """Get or create the company and upsert listings. Caller handles IntegrityError."""
    existing = {
        l.symbol: l
        for l in db.query(CompanyListing).filter(
            CompanyListing.symbol.in_([c["symbol"] for c in candidates])
        )
    }
    company = db.query(Company).filter(Company.name_key == key).first()
    keep = []
    for c in candidates:
        row = existing.get(c["symbol"])
        if row is not None and (company is None or row.company_id != company.id):
            logger.warning("listing %s already belongs to another company, left alone", c["symbol"])
            continue
        keep.append(c)
    # An existing company's listings count toward the threshold, so a new
    # listing joins even when this run's search missed its siblings.
    current = {l.symbol for l in company.listings} if company is not None else set()
    if len(current | {c["symbol"] for c in keep}) < 2:
        return None

    if company is None:
        company = Company(name=name, name_key=key)
        db.add(company)
        db.flush()
    for c in keep:
        row = existing.get(c["symbol"])
        if row is None:
            db.add(CompanyListing(
                company_id=company.id, symbol=c["symbol"], exchange=c["exchange"],
                exchange_name=c["exchange_name"], currency=c["currency"],
            ))
        elif c["currency"] and not row.currency:
            row.currency = c["currency"]
    db.commit()
    return company


async def link_symbol(
    db: Session,
    symbol: str,
    provider: Optional[YahooFinanceProvider] = None,
    apply: bool = True,
) -> LinkResult:
    """Best-effort: group `symbol` with its other listings by exact Yahoo long
    name. Never raises. Logs symbol and outcome only."""
    symbol = (symbol or "").upper()
    own_provider = provider is None
    provider = provider or YahooFinanceProvider()
    try:
        meta = await provider.get_chart_meta(symbol)
        long_name = (meta or {}).get("longName")
        if not long_name:
            logger.info("company link %s: no_long_name", symbol)
            return LinkResult("no_long_name", None)
        key = name_key(long_name)
        excluded = {
            r.symbol
            for r in db.query(CompanyLinkExclusion).filter(CompanyLinkExclusion.name_key == key)
        }
        candidates = await _find_candidates(provider, symbol, meta, key, excluded)

        if not apply:
            # Mirror _write's filtering without writing.
            owned = {
                l.symbol: l.company.name_key
                for l in db.query(CompanyListing).filter(
                    CompanyListing.symbol.in_([c["symbol"] for c in candidates])
                )
            }
            keep = [c for c in candidates if owned.get(c["symbol"], key) == key]
            existing_company = (
                db.query(Company).options(selectinload(Company.listings))
                .filter(Company.name_key == key).first()
            )
            if existing_company is not None:
                have = {c["symbol"] for c in keep}
                keep += [{"symbol": l.symbol} for l in existing_company.listings if l.symbol not in have]
            if len(keep) < 2:
                return LinkResult("no_match", None)
            return LinkResult("linked", None, sorted(c["symbol"] for c in keep), long_name)

        company = None
        for attempt in (1, 2):
            try:
                company = _write(db, long_name, key, candidates)
                break
            except IntegrityError:
                db.rollback()
                if attempt == 2:
                    raise
        if company is None:
            logger.info("company link %s: no_match", symbol)
            return LinkResult("no_match", None)
        symbols = sorted(l.symbol for l in company.listings)
        logger.info("company link %s: linked (%d listings)", symbol, len(symbols))
        return LinkResult("linked", company.id, symbols, company.name)
    except Exception as e:  # best-effort: never raise to the caller
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("company link %s failed: %s", symbol, type(e).__name__)
        return LinkResult("error", None)
    finally:
        if own_provider:
            try:
                await provider.close()
            except Exception:
                pass


async def relink_all(
    db: Session,
    provider: Optional[YahooFinanceProvider] = None,
    apply: bool = True,
    on_result: Optional[Callable[[str, LinkResult], None]] = None,
) -> Dict[str, int]:
    """Run link_symbol over every stock asset. Returns outcome counts."""
    counts = {"linked": 0, "no_match": 0, "no_long_name": 0, "error": 0}
    own_provider = provider is None
    provider = provider or YahooFinanceProvider()
    try:
        symbols = [
            s for (s,) in db.query(Asset.symbol)
            .filter(Asset.asset_type == AssetType.STOCK).order_by(Asset.symbol)
        ]
        for sym in symbols:
            result = await link_symbol(db, sym, provider=provider, apply=apply)
            counts[result.status] += 1
            if on_result:
                on_result(sym, result)
    finally:
        if own_provider:
            await provider.close()
    return counts


async def link_symbol_background(symbol: str) -> None:
    """Post-response task for asset creation: own session, 10 s budget, logs only."""
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        await asyncio.wait_for(link_symbol(db, symbol), timeout=BACKGROUND_TIMEOUT_SECONDS)
    except Exception as e:
        logger.warning("company link %s background failed: %s", symbol.upper(), type(e).__name__)
    finally:
        db.close()


# ------------------------------------------------------------ read / unlink
from typing import Iterable

from ..schemas.company import CompanyListingOut, CompanyOut


def _to_out(company: Company) -> CompanyOut:
    return CompanyOut(
        id=company.id,
        name=company.name,
        listings=[
            CompanyListingOut(
                symbol=l.symbol, exchange=l.exchange,
                exchange_name=l.exchange_name, currency=l.currency,
            )
            for l in company.listings
        ],
    )


def list_companies(db: Session) -> List[CompanyOut]:
    """Companies with two or more listings, sorted by name."""
    companies = (
        db.query(Company).options(selectinload(Company.listings))
        .order_by(Company.name, Company.id).all()
    )
    return [_to_out(c) for c in companies if len(c.listings) >= 2]


def companies_by_symbol(db: Session, symbols: Iterable[str]) -> Dict[str, CompanyOut]:
    """symbol -> its company (two or more listings only), one query for all."""
    wanted = {s.upper() for s in symbols}
    if not wanted:
        return {}
    company_ids = {
        cid for (cid,) in db.query(CompanyListing.company_id)
        .filter(CompanyListing.symbol.in_(wanted))
    }
    if not company_ids:
        return {}
    out: Dict[str, CompanyOut] = {}
    for company in (
        db.query(Company).options(selectinload(Company.listings))
        .filter(Company.id.in_(company_ids))
    ):
        if len(company.listings) < 2:
            continue
        dto = _to_out(company)
        for l in company.listings:
            if l.symbol in wanted:
                out[l.symbol] = dto
    return out


def unlink_listing(db: Session, company_id: str, symbol: str) -> bool:
    """Remove a listing and remember it so auto-linking never re-adds it.
    A company left with one listing is deleted (its exclusions stay)."""
    symbol = symbol.upper()
    company = db.get(Company, company_id)
    listing = (
        db.query(CompanyListing)
        .filter(CompanyListing.company_id == company_id, CompanyListing.symbol == symbol)
        .first()
    ) if company else None
    if listing is None:
        return False
    already = db.query(CompanyLinkExclusion).filter(
        CompanyLinkExclusion.name_key == company.name_key,
        CompanyLinkExclusion.symbol == symbol,
    ).first()
    if already is None:
        db.add(CompanyLinkExclusion(name_key=company.name_key, symbol=symbol))
    db.delete(listing)
    db.flush()
    db.expire(company, ["listings"])
    if len(company.listings) <= 1:
        db.delete(company)
    db.commit()
    return True
