"""Shared pytest fixtures for backend tests.

Uses an in-memory SQLite DB. SQLite has no native ARRAY type, so we teach
it to compile `HoldingLot.tags` (a Postgres ARRAY column in production) as
a JSON column purely for test purposes - no production model changes.
"""
import os
import sys
import time
from pathlib import Path

import connectors
import httpx
import pytest
import yfinance
from connectors.common.guard import reset_registry
from sqlalchemy import create_engine, ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure `app` package is importable when running pytest from the backend/ dir.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `app.database` builds its engine from settings at import time, and the setting's
# default (and a developer's .env) points at localhost:5432, where a real database
# may be listening. Pin it BEFORE `app` is imported: in-memory SQLite, or the pg
# lane's throwaway server when TEST_POSTGRES_URL is set.
os.environ["DATABASE_URL"] = os.environ.get("TEST_POSTGRES_URL") or "sqlite://"


@compiles(ARRAY, "sqlite")
def _compile_array_as_json_for_sqlite(element, compiler, **kw):
    return "JSON"


from app.database import Base  # noqa: E402
from tests.fake_web import FakeWeb, safe_url  # noqa: E402
# Import all models so they're registered on Base.metadata before create_all.
from app.models import asset, holding, price, watchlist, news, alert, portfolio_snapshot, maintenance, job_heartbeat, source_status  # noqa: E402,F401


@pytest.fixture()
def db_session():
    """A fresh in-memory SQLite session per test.

    StaticPool (one shared connection) instead of the default per-thread
    pool: tests that drive requests through TestClient run ASGI calls on a
    worker thread, and a per-thread pool would hand that thread a brand-new
    (tableless) :memory: database.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)

    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


class NetworkGuard:
    """What a test tried to fetch from the real network."""

    def __init__(self):
        self.blocked: list[str] = []

    def record(self, target: str):
        """`target` is scheme + host + path (never a query string)."""
        self.blocked.append(target)

    def block(self, target: str):
        self.record(target)
        raise RuntimeError(f"live network in tests: {target}")


@pytest.fixture(autouse=True)
def _source_guard_isolation(monkeypatch):
    """Fresh connector breakers and pacer, instant waits, no live network.

    A blocked call fails the test at teardown even if the code under test
    swallowed the error.
    """
    reset_registry()
    guard = NetworkGuard()

    async def async_transport(self, request):
        guard.block(safe_url(request.url))

    def sync_transport(self, request):
        guard.block(safe_url(request.url))

    def download(*args, **kwargs):
        guard.block(f"yfinance.download {args or kwargs.get('tickers')}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_transport)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sync_transport)
    monkeypatch.setattr(yfinance, "download", download)

    # The pacer waits until its clock says so, so a sleep that only returned
    # would spin in real time. Sleeping advances the pacer's clock instead.
    slept = [0.0]
    real_init = connectors.SourceClient.__init__

    async def instant_sleep(seconds):
        slept[0] += seconds

    def init(self, *args, **kwargs):
        kwargs.setdefault("sleep", instant_sleep)
        real_init(self, *args, **kwargs)
        self._pacer._clock = lambda: time.monotonic() + slept[0]

    monkeypatch.setattr(connectors.SourceClient, "__init__", init)

    yield guard

    assert not guard.blocked, f"test reached for the live network: {guard.blocked}"


@pytest.fixture()
def network_guard(_source_guard_isolation):
    return _source_guard_isolation


@pytest.fixture()
def web(monkeypatch, _source_guard_isolation):
    """Fake HTTP for every `httpx.AsyncClient`; see `FakeWeb.route`. An
    unrouted request is recorded by the network guard as well as raised."""
    fake = FakeWeb(on_unrouted=_source_guard_isolation.record)

    async def send(client, request, **kwargs):
        return fake.respond(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return fake


@pytest.fixture(autouse=True)
def no_background_company_link(monkeypatch):
    """POST /assets/ schedules a Yahoo company lookup after the response; keep
    it off the network (and off the global SessionLocal) in every test. Tests
    that exercise the scheduling patch this attribute themselves."""
    async def _noop(symbol):
        return None

    monkeypatch.setattr("app.routers.assets.link_symbol_background", _noop)
    monkeypatch.setattr("app.routers.alerts.link_symbol_background", _noop)


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch):
    """Keep the scheduler's notification pass off the network in every test.

    evaluate_price_alerts() constructs NotificationService directly; without
    this guard, a developer with real Telegram credentials in backend/.env
    would send actual messages just by running the suite. Tests that need to
    observe notification behavior override the same attribute themselves.
    """
    from app.tasks import scheduler as scheduler_module

    class _DisabledNotificationService:
        enabled = False

        async def send(self, text: str) -> bool:
            return False

    monkeypatch.setattr(
        scheduler_module, "NotificationService", _DisabledNotificationService
    )


@pytest.fixture()
def client(db_session):
    """TestClient over the alerts router, bound to the shared test session."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.routers import alerts as alerts_router_module

    app = FastAPI()
    app.include_router(alerts_router_module.router, prefix="/api/alerts")
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


@pytest.fixture()
def eval_db(db_session, monkeypatch):
    """Point the scheduler's SessionLocal() calls at the shared test session
    so evaluate_price_alerts() operates on the same in-memory DB.

    evaluate_price_alerts() calls db.close() in its own finally block (as it
    does in production, where it owns the session end-to-end) — that expunges
    objects from the identity map, so tests re-query by id afterwards instead
    of calling session.refresh() on the original instances.
    """
    from app.tasks import scheduler as scheduler_module

    monkeypatch.setattr(scheduler_module, "SessionLocal", lambda: db_session)
    return db_session


@pytest.fixture(scope="session", autouse=True)
def _never_the_default_postgres():
    """Fail the whole run if the app's engine could reach localhost:5432."""
    from app.database import engine

    url = engine.url
    if url.host in ("localhost", "127.0.0.1", "::1") and (url.port or 5432) == 5432:
        pytest.fail("tests must never use a database on localhost:5432", pytrace=False)
