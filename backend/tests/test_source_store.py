"""DB-backed connectors StatusStore (SQLite)."""
import asyncio
from datetime import datetime, timedelta, timezone

import connectors
import pytest
from connectors.common.guard import reset_registry
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.source_status import SourceStatusRow
from app.source_store import DbStatusStore, configure_sources

AT = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
URL = "https://example.test/quote"


@pytest.fixture()
def session_factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SourceStatusRow.__table__.create(engine)
    yield sessionmaker(autocommit=False, autoflush=False, bind=engine)
    engine.dispose()


@pytest.fixture()
def store(session_factory):
    return DbStatusStore(session_factory)


async def _get():
    async with connectors.SourceClient("yahoo") as http:
        return await http.get_json(URL)


def test_save_then_load_roundtrip(store):
    saved = connectors.SourceStatus(
        source="yahoo", consecutive_failures=3, last_failure_class="SourceDown",
        last_failure_at=AT, cooldown_until=AT + timedelta(minutes=1),
    )
    asyncio.run(store.save(saved))
    loaded = asyncio.run(store.load("yahoo"))
    assert loaded == saved
    assert loaded.cooldown_until.tzinfo == timezone.utc


def test_save_upserts(store, session_factory):
    asyncio.run(store.save(connectors.SourceStatus(source="yahoo", consecutive_failures=1, last_error="a")))
    asyncio.run(store.save(connectors.SourceStatus(source="yahoo", consecutive_failures=2, last_success_at=AT)))
    with session_factory() as db:
        row = db.query(SourceStatusRow).one()
    assert (row.consecutive_failures, row.last_error, row.state) == (2, None, "ok")
    assert row.last_success_at is not None


def test_load_all_and_missing(store):
    assert asyncio.run(store.load("nope")) is None
    for name in ("yahoo", "polygon"):
        asyncio.run(store.save(connectors.SourceStatus(source=name)))
    assert [s.source for s in asyncio.run(store.load_all())] == ["polygon", "yahoo"]


def test_configure_sources_uses_the_db_store(monkeypatch):
    seen = {}
    monkeypatch.setattr(connectors, "configure", lambda **kw: seen.update(kw))
    configure_sources()
    assert isinstance(seen["store"], DbStatusStore)


def test_breaker_state_survives_restart(store, web):
    web.route("example.test", "/quote", status=503)
    policy = connectors.BreakerPolicy(failure_threshold=1)
    connectors.configure(store=store, policy=policy)
    with pytest.raises(connectors.SourceError):
        asyncio.run(_get())
    calls = len(web.calls)
    assert calls > 0

    reset_registry()  # "restart": nothing left in memory
    connectors.configure(store=store, policy=policy)
    with pytest.raises(connectors.SourceCoolingDown):
        asyncio.run(_get())
    assert len(web.calls) == calls


def test_store_failure_does_not_fail_source_call(web, caplog):
    def broken():
        raise RuntimeError("db is gone")

    web.route("example.test", "/quote", json={"ok": True})
    connectors.configure(store=DbStatusStore(broken))
    assert asyncio.run(_get()) == {"ok": True}
    assert "could not load status" in caplog.text and "could not save status" in caplog.text
