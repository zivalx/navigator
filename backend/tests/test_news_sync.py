"""News sync through `connectors.marketaux` (services/news.py, GET /api/news/sync)."""
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_db
from app.models.asset import Asset, AssetType, Currency, MarketRegion
from app.models.news import NewsItem
from app.routers import news as news_router

HOST, PATH = "api.marketaux.com", "/v1/news/all"


@pytest.fixture(autouse=True)
def marketaux_key(monkeypatch):
    monkeypatch.setattr(settings, "marketaux_api_key", "test-token")


@pytest.fixture()
def fake_cache(monkeypatch):
    store = {}

    async def _get(key):
        return store.get(key)

    async def _set(key, value, ttl=60):
        store[key] = value

    monkeypatch.setattr("app.routers.news.cache.get", _get)
    monkeypatch.setattr("app.routers.news.cache.set", _set)
    return store


@pytest.fixture()
def client(db_session, fake_cache):
    app = FastAPI()
    app.include_router(news_router.router, prefix="/api/news")
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _article(n, **overrides):
    article = {
        "uuid": f"uuid-{n}",
        "title": f"Headline {n}",
        "description": f"Description {n}",
        "snippet": f"Snippet {n}",
        "url": f"https://example.com/{n}",
        "source": "example.com",
        "published_at": "2026-12-24T10:00:00.000000Z",
        "sentiment_score": None,
        "entities": [],
    }
    return {**article, **overrides}


def _serve(web, *articles):
    web.route(HOST, PATH, json={"meta": {"returned": len(articles)}, "data": list(articles)})


def _rows(db_session):
    return {row.url: row for row in db_session.query(NewsItem).all()}


def test_sync_inserts_and_links(client, db_session, fake_cache, web):
    asset = Asset(
        id=str(uuid.uuid4()),
        symbol="AAPL",
        name="Apple Inc.",
        currency=Currency.USD,
        asset_type=AssetType.STOCK,
        market_region=MarketRegion.US,
    )
    db_session.add(asset)
    db_session.commit()
    asset_id = asset.id
    _serve(
        web,
        _article(1, entities=[{"symbol": "ZZZZ"}, {"symbol": "AAPL"}], sentiment_score=5.0),
        _article(2, entities=[{"symbol": "ZZZZ"}], source=None),
    )

    resp = client.get("/api/news/sync")

    assert resp.json() == {"synced": 2}
    assert fake_cache["news:gen"] == 1
    params = web.calls[0].url.params
    assert params["api_token"] == "test-token"
    assert (params["language"], params["filter_entities"], params["limit"]) == ("en", "true", "50")

    rows = _rows(db_session)
    linked, unlinked = rows["https://example.com/1"], rows["https://example.com/2"]
    assert (linked.asset_id, linked.relevance_score, linked.sentiment_score) == (asset_id, 0.9, 0.5)
    assert (linked.title, linked.summary, linked.publisher) == ("Headline 1", "Snippet 1", "example.com")
    assert (unlinked.asset_id, unlinked.relevance_score, unlinked.sentiment_score) == (None, 0.5, 0.0)
    assert unlinked.publisher == "Unknown"


def test_sync_skips_existing_url(client, db_session, web):
    _serve(web, _article(1))
    assert client.get("/api/news/sync").json() == {"synced": 1}

    _serve(web, _article(1), _article(2))
    assert client.get("/api/news/sync").json() == {"synced": 1}
    assert len(_rows(db_session)) == 2


def test_snippet_none_uses_description(client, db_session, web):
    _serve(
        web,
        _article(1, snippet=None, description="d" * 600),
        _article(2, snippet=None, description=None),
    )

    assert client.get("/api/news/sync").json() == {"synced": 2}

    rows = _rows(db_session)
    assert rows["https://example.com/1"].summary == "d" * 500
    assert rows["https://example.com/2"].summary == ""


def test_sync_source_error_is_502(client, db_session, fake_cache, web):
    web.route(HOST, PATH, status=500, text="boom")

    resp = client.get("/api/news/sync")

    assert resp.status_code == 502
    assert resp.json() == {"detail": "news source unavailable"}
    assert _rows(db_session) == {}
    assert "news:gen" not in fake_cache


def test_sync_without_key_makes_no_request(client, web, monkeypatch):
    monkeypatch.setattr(settings, "marketaux_api_key", "")

    assert client.get("/api/news/sync").json() == {"synced": 0}
    assert web.calls == []
