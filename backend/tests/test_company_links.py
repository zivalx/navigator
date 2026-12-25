import pytest
from sqlalchemy.exc import IntegrityError

from app.models.company import Company, CompanyLinkExclusion, CompanyListing
from app.services.company_links import base_ticker, name_key


def test_name_key_normalizes_case_and_spaces():
    assert name_key("  Teva Pharmaceutical   Industries Limited ") == "teva pharmaceutical industries limited"
    assert name_key("NICE Ltd.") == name_key("nice ltd.")


def test_base_ticker_strips_only_venue_suffixes():
    assert base_ticker("TEVA.TA") == "TEVA"
    assert base_ticker("VOD.L") == "VOD"
    assert base_ticker("teva") == "TEVA"
    assert base_ticker("BRK-B") == "BRK-B"
    assert base_ticker("BRK.B") == "BRK.B"


def _company(db, name="Teva Pharmaceutical Industries Limited"):
    c = Company(name=name, name_key=name_key(name))
    db.add(c)
    db.commit()
    return c


def test_company_name_key_unique(db_session):
    _company(db_session)
    db_session.add(Company(name="x", name_key=name_key("Teva Pharmaceutical Industries Limited")))
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_company_listing_symbol_unique(db_session):
    c1 = _company(db_session)
    c2 = _company(db_session, "Other Co")
    db_session.add(CompanyListing(company_id=c1.id, symbol="TEVA"))
    db_session.commit()
    db_session.add(CompanyListing(company_id=c2.id, symbol="TEVA"))
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_exclusion_unique_per_name_key_and_symbol(db_session):
    db_session.add(CompanyLinkExclusion(name_key="a", symbol="TEVA"))
    db_session.commit()
    db_session.add(CompanyLinkExclusion(name_key="a", symbol="TEVA.TA"))
    db_session.commit()
    db_session.add(CompanyLinkExclusion(name_key="a", symbol="TEVA"))
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_listings_cascade_with_company_and_are_ordered(db_session):
    c = _company(db_session)
    db_session.add_all([
        CompanyListing(company_id=c.id, symbol="TEVA.TA"),
        CompanyListing(company_id=c.id, symbol="TEVA"),
    ])
    db_session.commit()
    db_session.refresh(c)
    assert [l.symbol for l in c.listings] == ["TEVA", "TEVA.TA"]
    db_session.delete(c)
    db_session.commit()
    assert db_session.query(CompanyListing).count() == 0


# ---------------------------------------------------------------- link_symbol
import connectors

from app.models.asset import AssetType
from app.providers.yahoo import YahooFinanceProvider
from app.services.company_links import link_symbol, relink_all
from tests import factories

TEVA_NAME = "Teva Pharmaceutical Industries Limited"


def _row(symbol, exchange="NYQ", name=TEVA_NAME, qtype="EQUITY", disp="NYSE"):
    return {"symbol": symbol, "exchange": exchange, "exchange_name": disp,
            "quote_type": qtype, "long_name": name}


TEVA_ROWS = [
    _row("TEVA"),
    _row("TEVA.TA", "TLV", disp="Tel Aviv"),
    _row("TEVA241220C00010000", "OPR", qtype="OPTION"),
    _row("LFIN11.SA", "SAO", name="Other Company"),
]


class FakeYahoo:
    def __init__(self, metas=None, rows=None, fail=False):
        self.metas = metas if metas is not None else {
            "TEVA.TA": {"currency": "ILS", "exchangeName": "TLV",
                        "fullExchangeName": "Tel Aviv", "longName": TEVA_NAME},
            "TEVA": {"currency": "USD", "exchangeName": "NYQ",
                     "fullExchangeName": "NYSE", "longName": TEVA_NAME},
        }
        self.rows = TEVA_ROWS if rows is None else rows
        self.fail = fail
        self.queries = []

    async def get_chart_meta(self, symbol):
        if self.fail:
            raise connectors.SourceDown("yahoo: down", source="yahoo")
        return self.metas.get(symbol)

    async def search_listings(self, query, limit=10):
        if self.fail:
            raise connectors.SourceDown("yahoo: down", source="yahoo")
        self.queries.append(query)
        return list(self.rows)

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_links_exact_long_name_across_venues(db_session):
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.TA"]
    assert r.company_name == TEVA_NAME
    assert db_session.query(CompanyListing).count() == 2
    assert db_session.query(Company).count() == 1
    own = db_session.query(CompanyListing).filter_by(symbol="TEVA.TA").one()
    assert (own.exchange, own.exchange_name, own.currency) == ("TLV", "Tel Aviv", "ILS")
    other = db_session.query(CompanyListing).filter_by(symbol="TEVA").one()
    assert other.currency is None


@pytest.mark.asyncio
async def test_searches_base_ticker_and_long_name(db_session):
    fake = FakeYahoo()
    await link_symbol(db_session, "TEVA.TA", provider=fake)
    assert fake.queries == ["TEVA", TEVA_NAME]


@pytest.mark.asyncio
async def test_own_symbol_included_even_if_search_omits_it_and_dupes_merged(db_session):
    rows = [_row("TEVA"), _row("TEVA"), _row("teva")]  # TEVA.TA missing; TEVA repeated
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(rows=rows))
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.TA"]
    assert db_session.query(CompanyListing).count() == 2


@pytest.mark.asyncio
async def test_unknown_venue_and_etf_rows_dropped(db_session):
    rows = [
        _row("TEVA"),
        _row("TEVA.DE", "GER", qtype="ETF"),
        _row("TEVAF", "PNK"),  # OTC: not in VENUE_REGION
        _row("TEVA.F", "FRA"),  # minor German venue
    ]
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(rows=rows))
    assert sorted(r.symbols) == ["TEVA", "TEVA.TA"]


@pytest.mark.asyncio
async def test_single_listing_is_no_match_and_writes_nothing(db_session):
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(rows=[]))
    assert r.status == "no_match"
    assert db_session.query(Company).count() == 0
    assert db_session.query(CompanyListing).count() == 0


@pytest.mark.asyncio
async def test_no_long_name(db_session):
    fake = FakeYahoo(metas={"TEVA.TA": {"currency": "ILS"}})
    assert (await link_symbol(db_session, "TEVA.TA", provider=fake)).status == "no_long_name"
    assert (await link_symbol(db_session, "NOPE", provider=fake)).status == "no_long_name"


@pytest.mark.asyncio
async def test_excluded_symbol_not_added(db_session):
    db_session.add(CompanyLinkExclusion(name_key=name_key(TEVA_NAME), symbol="TEVA"))
    db_session.commit()
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    assert r.status == "no_match"
    assert db_session.query(CompanyListing).count() == 0


@pytest.mark.asyncio
async def test_own_symbol_excluded_is_not_added(db_session):
    db_session.add(CompanyLinkExclusion(name_key=name_key(TEVA_NAME), symbol="TEVA.TA"))
    db_session.commit()
    # Without its own (excluded) symbol only TEVA is left: nothing to link.
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    assert r.status == "no_match"
    assert db_session.query(CompanyListing).count() == 0


@pytest.mark.asyncio
async def test_symbol_in_other_company_stays_put(db_session):
    other = Company(name="Other", name_key="other")
    db_session.add(other)
    db_session.commit()
    db_session.add(CompanyListing(company_id=other.id, symbol="TEVA"))
    db_session.commit()
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    assert r.status == "no_match"
    assert db_session.query(CompanyListing).filter_by(symbol="TEVA").one().company_id == other.id
    assert db_session.query(Company).count() == 1


@pytest.mark.asyncio
async def test_yahoo_error_returns_error_and_does_not_raise(db_session):
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(fail=True))
    assert r.status == "error"
    assert db_session.query(Company).count() == 0


@pytest.mark.asyncio
async def test_apply_false_writes_nothing(db_session):
    r = await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(), apply=False)
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.TA"]
    assert db_session.query(Company).count() == 0
    assert db_session.query(CompanyListing).count() == 0


@pytest.mark.asyncio
async def test_rerun_is_idempotent_and_from_other_listing(db_session):
    await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    r = await link_symbol(db_session, "TEVA", provider=FakeYahoo())
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.TA"]
    assert db_session.query(Company).count() == 1
    assert db_session.query(CompanyListing).count() == 2


@pytest.mark.asyncio
async def test_relink_all_counts_stocks_only(db_session):
    for sym, typ in [("TEVA.TA", AssetType.STOCK), ("AAPL", AssetType.STOCK),
                     ("BTC", AssetType.CRYPTO), ("VOO", AssetType.ETF)]:
        a = factories.make_asset(db_session, symbol=sym)
        a.asset_type = typ
        db_session.commit()
    seen = []
    counts = await relink_all(
        db_session, provider=FakeYahoo(), on_result=lambda s, r: seen.append(s)
    )
    assert counts == {"linked": 1, "no_match": 0, "no_long_name": 1, "error": 0}
    assert seen == ["AAPL", "TEVA.TA"]


@pytest.mark.asyncio
async def test_get_chart_meta_returns_long_name(web):
    body = {"chart": {"result": [{"meta": {"currency": "ILA", "longName": TEVA_NAME}}]}}
    web.route("query1.finance.yahoo.com", "/v8/finance/chart/TEVA.TA", json=body)
    p = YahooFinanceProvider()
    assert (await p.get_chart_meta("TEVA.TA"))["longName"] == TEVA_NAME


@pytest.mark.asyncio
async def test_search_listings_is_raw_and_keeps_long_name(web):
    body = {"quotes": [
        {"symbol": "teva", "exchange": "NYQ", "exchDisp": "NYSE", "quoteType": "EQUITY", "longname": TEVA_NAME},
        {"symbol": "X", "exchange": "OPR", "quoteType": "OPTION"},
        {"exchange": "NYQ"},
    ]}
    web.route("query2.finance.yahoo.com", "/v1/finance/search", json=body)
    p = YahooFinanceProvider()
    rows = await p.search_listings("TEVA")
    assert rows[0] == {"symbol": "TEVA", "exchange": "NYQ", "exchange_name": "NYSE",
                       "quote_type": "EQUITY", "long_name": TEVA_NAME}
    assert len(rows) == 2 and rows[1]["quote_type"] == "OPTION"


@pytest.mark.asyncio
async def test_new_listing_joins_existing_company_when_search_misses_siblings(db_session):
    # TEVA + TEVA.TA already linked; a third listing's search returns only itself.
    await link_symbol(db_session, "TEVA.TA", provider=FakeYahoo())
    metas = {"TEVA.L": {"currency": "GBP", "exchangeName": "LSE",
                        "fullExchangeName": "LSE", "longName": TEVA_NAME}}
    lone = FakeYahoo(metas=metas, rows=[_row("TEVA.L", "LSE", disp="LSE")])
    r = await link_symbol(db_session, "TEVA.L", provider=lone)
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.L", "TEVA.TA"]
    assert db_session.query(Company).count() == 1
    dry = await link_symbol(db_session, "TEVA.L", provider=lone, apply=False)
    assert dry.status == "linked"


APPLE = "Apple Inc."


@pytest.mark.asyncio
async def test_us_stock_ignores_secondary_foreign_listings(db_session):
    # AAPL's XETRA line has the same long name; a US stock links only within US venues.
    metas = {"AAPL": {"currency": "USD", "exchangeName": "NMS",
                      "fullExchangeName": "NasdaqGS", "longName": APPLE}}
    rows = [_row("AAPL", "NMS", name=APPLE, disp="NASDAQ"),
            _row("APC.DE", "GER", name=APPLE, disp="XETRA")]
    r = await link_symbol(db_session, "AAPL", provider=FakeYahoo(metas=metas, rows=rows))
    assert r.status == "no_match"
    assert db_session.query(Company).count() == 0


@pytest.mark.asyncio
async def test_foreign_stock_links_us_sibling_and_own_region_only(db_session):
    name = "ASML Holding N.V."
    metas = {"ASML.AS": {"currency": "EUR", "exchangeName": "AMS",
                         "fullExchangeName": "Amsterdam", "longName": name}}
    rows = [_row("ASML", "NMS", name=name, disp="NASDAQ"),
            _row("ASML.AS", "AMS", name=name, disp="Amsterdam"),
            _row("ASML.T", "TYO", name=name, disp="Tokyo")]
    r = await link_symbol(db_session, "ASML.AS", provider=FakeYahoo(metas=metas, rows=rows))
    assert r.status == "linked" and sorted(r.symbols) == ["ASML", "ASML.AS"]
