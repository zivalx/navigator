import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import get_db
from app.models.asset import Asset, AssetType
from app.models.company import Company, CompanyLinkExclusion, CompanyListing
from app.routers import assets as assets_router
from app.routers import companies as companies_router
from app.services import company_links
from app.services.company_links import link_symbol, name_key
from tests.test_company_links import TEVA_NAME, FakeYahoo


@pytest.fixture()
def api(db_session):
    app = FastAPI()
    app.include_router(companies_router.router, prefix="/api/companies")
    app.include_router(assets_router.router, prefix="/api/assets")
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _company(db, name, symbols):
    c = Company(name=name, name_key=name_key(name))
    db.add(c)
    db.flush()
    for s in symbols:
        db.add(CompanyListing(company_id=c.id, symbol=s, exchange="X", exchange_name=f"{s} venue"))
    db.commit()
    return c


def test_get_lists_only_companies_with_two_or_more_listings(api, db_session):
    _company(db_session, "Teva", ["TEVA", "TEVA.TA"])
    _company(db_session, "Solo", ["SOLO"])
    r = api.get("/api/companies/")
    assert r.status_code == 200
    body = r.json()
    assert [c["name"] for c in body] == ["Teva"]
    assert [l["symbol"] for l in body[0]["listings"]] == ["TEVA", "TEVA.TA"]
    assert set(body[0]["listings"][0]) == {"symbol", "exchange", "exchange_name", "currency"}


def test_delete_writes_exclusion_and_relink_does_not_readd(api, db_session):
    c = _company(db_session, TEVA_NAME, ["TEVA", "TEVA.TA", "TEVA.L"])
    r = api.delete(f"/api/companies/{c.id}/listings/TEVA.L")
    assert r.status_code == 204
    assert db_session.query(Company).count() == 1
    assert db_session.query(CompanyLinkExclusion).filter_by(symbol="TEVA.L").count() == 1
    assert {l.symbol for l in db_session.query(CompanyListing)} == {"TEVA", "TEVA.TA"}

    from tests.test_company_links import _row
    rows = [_row("TEVA"), _row("TEVA.TA", "TLV"), _row("TEVA.L", "LSE", disp="London")]
    import asyncio
    res = asyncio.run(link_symbol(db_session, "TEVA.TA", provider=FakeYahoo(rows=rows)))
    assert res.status == "linked" and res.symbols == ["TEVA", "TEVA.TA"]
    assert db_session.query(CompanyListing).filter_by(symbol="TEVA.L").count() == 0


def test_unlink_down_to_one_deletes_company_keeps_exclusion_and_does_not_recreate(api, db_session):
    c = _company(db_session, TEVA_NAME, ["TEVA", "TEVA.TA"])
    assert api.delete(f"/api/companies/{c.id}/listings/TEVA").status_code == 204
    assert db_session.query(Company).count() == 0
    assert db_session.query(CompanyListing).count() == 0
    assert db_session.query(CompanyLinkExclusion).filter_by(symbol="TEVA").count() == 1

    import asyncio
    res = asyncio.run(link_symbol(db_session, "TEVA.TA", provider=FakeYahoo()))
    assert res.status == "no_match"
    assert db_session.query(Company).count() == 0


def test_unlink_twice_is_404_and_exclusion_not_duplicated(api, db_session):
    c = _company(db_session, "Teva", ["TEVA", "TEVA.TA", "TEVA.L"])
    assert api.delete(f"/api/companies/{c.id}/listings/TEVA.L").status_code == 204
    r = api.delete(f"/api/companies/{c.id}/listings/TEVA.L")
    assert r.status_code == 404 and r.json()["detail"] == "listing not in company"
    assert db_session.query(CompanyLinkExclusion).count() == 1


def test_delete_unknown_is_404(api, db_session):
    c = _company(db_session, "Teva", ["TEVA", "TEVA.TA"])
    assert api.delete(f"/api/companies/{c.id}/listings/NOPE").status_code == 404
    assert api.delete("/api/companies/nope/listings/TEVA").status_code == 404
    assert db_session.query(CompanyLinkExclusion).count() == 0


def test_relink_returns_counts(api, db_session, monkeypatch):
    a = Asset(id="1", symbol="TEVA.TA", name="Teva", exchange="X", currency="ILS",
              asset_type=AssetType.STOCK, market_region="IL")
    db_session.add(a)
    db_session.commit()
    fake = FakeYahoo()
    monkeypatch.setattr(company_links, "YahooFinanceProvider", lambda: fake)
    r = api.post("/api/companies/relink")
    assert r.status_code == 200
    assert r.json() == {"linked": 1, "no_match": 0, "no_long_name": 0, "error": 0}
    assert db_session.query(CompanyListing).count() == 2


# -------------------------------------------------- POST /assets/ scheduling
def _meta(monkeypatch):
    from app.providers.yahoo import YahooFinanceProvider

    async def fake(self, symbol):
        return {"currency": "USD", "unitFactor": 1.0, "exchangeName": "NMS",
                "fullExchangeName": "NasdaqGS", "instrumentType": "EQUITY"}

    monkeypatch.setattr(YahooFinanceProvider, "get_chart_meta", fake)


def _body(symbol, asset_type):
    return {"symbol": symbol, "name": symbol, "asset_type": asset_type,
            "currency": "USD", "market_region": "US"}


def test_create_stock_schedules_link_and_stays_201_when_it_raises(api, monkeypatch):
    _meta(monkeypatch)
    calls = []

    async def boom(symbol):
        calls.append(symbol)
        raise RuntimeError("yahoo down")

    monkeypatch.setattr("app.routers.assets.link_symbol_background", boom)
    # The task runs after the response is sent; a raise there must not change it.
    quiet = TestClient(api.app, raise_server_exceptions=False)
    r = quiet.post("/api/assets/", json=_body("AAPL", "stock"))
    assert r.status_code == 201
    assert calls == ["AAPL"]


@pytest.mark.parametrize("asset_type", ["crypto", "etf"])
def test_create_non_stock_does_not_schedule_link(api, monkeypatch, asset_type):
    _meta(monkeypatch)
    calls = []

    async def rec(symbol):
        calls.append(symbol)

    monkeypatch.setattr("app.routers.assets.link_symbol_background", rec)
    assert api.post("/api/assets/", json=_body("XYZ", asset_type)).status_code == 201
    assert calls == []


@pytest.mark.asyncio
async def test_link_symbol_background_swallows_errors_and_times_out(monkeypatch):
    import asyncio
    import app.database as database

    async def slow(db, symbol, **kw):
        await asyncio.sleep(5)

    monkeypatch.setattr(company_links, "link_symbol", slow)
    monkeypatch.setattr(company_links, "BACKGROUND_TIMEOUT_SECONDS", 0.05)
    closed = []

    class S:
        def close(self):
            closed.append(1)

    monkeypatch.setattr(database, "SessionLocal", lambda: S())
    await company_links.link_symbol_background("TEVA.TA")  # must not raise
    assert closed == [1]
