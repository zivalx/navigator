"""Live FX: Yahoo {CCY}=X first, then ExchangeRate-API, then the DB. All offline."""
import uuid
from datetime import datetime

import connectors
import httpx
import pytest
from connectors.exchangerate import ExchangeRateClient
from connectors.yahoo import YahooClient

from app.config import settings
from app.models.asset import Currency
from app.models.price import FxRate
from app.providers.yahoo import YahooFinanceProvider
from app.services import fx as fx_module
from app.services.fx import FxService

YAHOO_HOST = "query1.finance.yahoo.com"
CHART_PATH = "/v8/finance/chart/"
ERAPI = "exchangerate-api.com"


def _yahoo_body(price):
    return {"chart": {"result": [{"meta": {"currency": "ILS", "regularMarketPrice": price}}]}}


class _Net:
    """Answers Yahoo charts and ExchangeRate-API on the fake web; fails what isn't configured."""

    def __init__(self, web):
        self.web = web
        self.yahoo = {}  # code -> per-USD price (or Exception)
        self.erapi = None  # json body for exchangerate-api, or None to fail
        web.route(YAHOO_HOST, CHART_PATH + "*", handler=self._yahoo)
        for host in ("api.exchangerate-api.com", "v6.exchangerate-api.com"):
            web.route(host, "/*", handler=self._erapi)

    def _yahoo(self, request):
        code = request.url.path[len(CHART_PATH):].removesuffix("=X")
        value = self.yahoo.get(code)
        if value is None:
            return httpx.Response(404, json={"chart": {"result": None}})
        if isinstance(value, Exception):
            raise value
        return httpx.Response(200, json=_yahoo_body(value))

    def _erapi(self, request):
        if self.erapi is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, json=self.erapi)

    @property
    def calls(self):
        return self.web.calls

    def hit(self, needle):
        return [str(r.url) for r in self.web.calls if needle in str(r.url)]


@pytest.fixture()
def net(web, monkeypatch):
    monkeypatch.setattr(settings, "exchangerate_api_key", None)
    return _Net(web)


@pytest.fixture()
def fake_cache(monkeypatch):
    store, sets = {}, []

    async def get(key):
        return store.get(key)

    async def set_(key, value, ttl=60):
        sets.append((key, value, ttl))
        store[key] = value

    monkeypatch.setattr(fx_module.cache, "get", get)
    monkeypatch.setattr(fx_module.cache, "set", set_)
    return store, sets


# --- provider ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_fx_quote_reads_regular_market_price(net):
    net.yahoo = {"ILS": 3.71}
    provider = YahooFinanceProvider()
    assert await provider.get_fx_quote("ILS") == 3.71
    [request] = net.calls
    assert (request.url.host, request.url.path) == (YAHOO_HOST, CHART_PATH + "ILS=X")
    assert dict(request.url.params) == {"interval": "1d", "range": "1d"}


@pytest.mark.asyncio
@pytest.mark.parametrize("price", [0, -1.0, None])
async def test_get_fx_quote_rejects_bad_price(net, price):
    net.yahoo = {"ILS": price} if price is not None else {}
    provider = YahooFinanceProvider()
    with pytest.raises(connectors.SourceError):
        await provider.get_fx_quote("ILS")


@pytest.mark.asyncio
async def test_get_fx_quote_reads_numeric_string_price(net):
    # The connector reads any finite number, a numeric string included.
    net.yahoo = {"ILS": "3.7"}
    assert await YahooFinanceProvider().get_fx_quote("ILS") == 3.7


@pytest.mark.asyncio
async def test_get_fx_quote_missing_meta_price(web):
    web.route(YAHOO_HOST, CHART_PATH + "*", json={"chart": {"result": [{"meta": {}}]}})
    with pytest.raises(connectors.BadData):
        await YahooFinanceProvider().get_fx_quote("ILS")


# --- FxService.get_rate -----------------------------------------------------

@pytest.mark.asyncio
async def test_get_rate_prefers_yahoo(db_session, net):
    net.yahoo = {"ILS": 3.7}
    net.erapi = {"rates": {"ILS": 3.9}}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.7)
    assert await svc.get_rate(Currency.ILS, Currency.USD) == pytest.approx(1 / 3.7)
    assert net.hit(ERAPI) == []
    # USD leg needs no request
    assert net.hit("USD=X") == []
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_crosses_through_usd(db_session, net):
    net.yahoo = {"ILS": 3.7, "EUR": 0.925}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.EUR, Currency.ILS) == pytest.approx(3.7 / 0.925)
    assert len(net.hit("EUR=X")) == 1 and len(net.hit("ILS=X")) == 1
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_falls_back_to_exchangerate_api(db_session, net):
    net.yahoo = {"ILS": httpx.ConnectError("down")}
    net.erapi = {"rates": {"ILS": 3.9}}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.9)
    assert len(net.hit(ERAPI)) == 1
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_falls_back_when_one_cross_leg_missing(db_session, net):
    net.yahoo = {"ILS": 3.7}  # EUR=X 404s
    net.erapi = {"rates": {"ILS": 4.0}}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.EUR, Currency.ILS) == pytest.approx(4.0)
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_falls_back_to_db_when_all_providers_fail(db_session, net):
    db_session.add(FxRate(id=str(uuid.uuid4()), base_currency=Currency.USD,
                          quote_currency=Currency.ILS, rate=3.6, timestamp=datetime.now()))
    db_session.commit()
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.6)
    assert await svc.get_rate(Currency.ILS, Currency.USD) == pytest.approx(1 / 3.6)
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_raises_when_nothing_available(db_session, net):
    svc = FxService(db_session)
    with pytest.raises(ValueError):
        await svc.get_rate(Currency.USD, Currency.ILS)
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_stores_yahoo_rate_in_db(db_session, net):
    net.yahoo = {"ILS": 3.7}
    svc = FxService(db_session)
    await svc.get_rate(Currency.USD, Currency.ILS)
    row = db_session.query(FxRate).one()
    assert (row.base_currency, row.quote_currency) == (Currency.USD, Currency.ILS)
    assert row.rate == pytest.approx(3.7)
    await svc.close()


@pytest.mark.asyncio
async def test_get_rate_keeps_cache_key_and_ttl(db_session, net, fake_cache):
    store, sets = fake_cache
    net.yahoo = {"ILS": 3.7}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.7)
    assert sets == [("fx:USD:ILS", pytest.approx(3.7), settings.fx_cache_ttl)]

    net.calls.clear()
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.7)
    assert net.calls == []  # served from cache
    await svc.close()


@pytest.mark.asyncio
async def test_close_closes_yahoo_client(db_session, net, monkeypatch):
    closed = []
    real_aclose = YahooClient.aclose

    async def aclose(self):
        closed.append(self)
        await real_aclose(self)

    monkeypatch.setattr(YahooClient, "aclose", aclose)
    net.yahoo = {"ILS": 3.7}
    svc = FxService(db_session)
    await svc.get_rate(Currency.USD, Currency.ILS)
    yahoo_client = svc._yahoo.client
    await svc.close()
    assert closed == [yahoo_client]


# --- ExchangeRate-API through the connector ---------------------------------

def _yahoo_down(web):
    web.route(YAHOO_HOST, CHART_PATH + "ILS=X", status=503)


@pytest.mark.asyncio
async def test_keyed_quota_error_falls_back_to_db(db_session, web, fake_cache, monkeypatch):
    monkeypatch.setattr(settings, "exchangerate_api_key", "k")
    db_session.add(FxRate(id=str(uuid.uuid4()), base_currency=Currency.USD,
                          quote_currency=Currency.ILS, rate=3.5, timestamp=datetime(2026, 1, 1)))
    db_session.add(FxRate(id=str(uuid.uuid4()), base_currency=Currency.USD,
                          quote_currency=Currency.ILS, rate=3.6, timestamp=datetime(2026, 1, 2)))
    db_session.commit()
    _yahoo_down(web)
    web.route("v6.exchangerate-api.com", "/v6/k/pair/USD/ILS",
              json={"result": "error", "error-type": "quota-reached"})
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.6)
    # The monthly quota is not spent on retries.
    assert [r.url.host for r in web.calls].count("v6.exchangerate-api.com") == 1
    assert db_session.query(FxRate).count() == 2
    await svc.close()


@pytest.mark.asyncio
async def test_keyless_rate(db_session, web, fake_cache, monkeypatch):
    monkeypatch.setattr(settings, "exchangerate_api_key", "")
    _yahoo_down(web)
    web.route("api.exchangerate-api.com", "/v4/latest/USD", json={"rates": {"ILS": 3.7}})
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.USD, Currency.ILS) == pytest.approx(3.7)
    row = db_session.query(FxRate).one()
    assert (row.base_currency, row.quote_currency) == (Currency.USD, Currency.ILS)
    assert row.rate == pytest.approx(3.7)
    await svc.close()


@pytest.mark.asyncio
async def test_yahoo_rate_crossed_through_usd(db_session, net, fake_cache):
    net.yahoo = {"ILS": 3.6, "EUR": 0.9}
    svc = FxService(db_session)
    assert await svc.get_rate(Currency.ILS, Currency.EUR) == pytest.approx(0.9 / 3.6)
    assert net.hit(ERAPI) == []
    await svc.close()


@pytest.mark.asyncio
async def test_close_closes_exchangerate_client(db_session, net, fake_cache, monkeypatch):
    closed = []
    real_aclose = ExchangeRateClient.aclose

    async def aclose(self):
        closed.append(self)
        await real_aclose(self)

    monkeypatch.setattr(ExchangeRateClient, "aclose", aclose)
    net.erapi = {"rates": {"ILS": 3.9}}  # Yahoo 404s
    svc = FxService(db_session)
    await svc.get_rate(Currency.USD, Currency.ILS)
    exchangerate_client = svc._exchangerate.client
    await svc.close()
    assert closed == [exchangerate_client]
