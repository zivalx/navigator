"""Tests for the price-alerts feature.

Covers docs/superpowers/specs/2026-07-23-price-alerts-design.md:
- CRUD + ?status= filters on /api/alerts
- symbol-based creation (resolve/create asset)
- acknowledge + reactivate flows
- the APScheduler evaluation job: below/above rules, inclusive boundary,
  already-inactive alerts skipped, and quote-fetch failure leaving alerts
  untouched.
"""
from datetime import datetime, timedelta, timezone

import connectors
import pytest

from app.models.alert import AlertRule, PriceAlert
from app.models.asset import Asset, Currency
from app.providers.yahoo import YahooFinanceProvider
from app.services.market_data import MarketDataService
from app.services.sessions import QuoteBatchError
from app.tasks import scheduler as scheduler_module
from tests.factories import make_alert, make_asset, patch_quotes, reload_alert

NOW = datetime.now(timezone.utc)

# db_session (StaticPool), client, and eval_db come from conftest.py.


# ---------------------------------------------------------------------------
# CRUD + status filters
# ---------------------------------------------------------------------------

def test_create_alert_by_asset_id(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")

    response = client.post(
        "/api/alerts/",
        json={"assetId": asset.id, "rule": "price_below", "threshold": 180.0, "note": "stop loss"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["assetId"] == asset.id
    assert body["symbol"] == "AAPL"
    assert body["name"] == "AAPL Inc."
    assert body["rule"] == "price_below"
    assert body["threshold"] == 180.0
    assert body["note"] == "stop loss"
    assert body["isActive"] is True
    assert body["triggeredAt"] is None
    assert body["triggeredPrice"] is None
    assert body["acknowledgedAt"] is None

    # Persisted.
    stored = db_session.query(PriceAlert).filter(PriceAlert.id == body["id"]).first()
    assert stored is not None
    assert stored.threshold == 180.0


def test_create_alert_requires_asset_id_or_symbol(client):
    response = client.post(
        "/api/alerts/",
        json={"rule": "price_below", "threshold": 100.0},
    )
    assert response.status_code == 422


def test_create_alert_rejects_nonpositive_threshold(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    response = client.post(
        "/api/alerts/",
        json={"assetId": asset.id, "rule": "price_below", "threshold": 0},
    )
    # Shape validation lives in the shared create schema → 422 (was 400 when
    # the endpoint hand-checked it).
    assert response.status_code == 422


def test_create_alert_unknown_asset_id_404s(client):
    response = client.post(
        "/api/alerts/",
        json={"assetId": "does-not-exist", "rule": "price_below", "threshold": 100.0},
    )
    assert response.status_code == 404


def test_get_alerts_status_filters(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    active = make_alert(db_session, asset, threshold=100.0)
    triggered_unack = make_alert(
        db_session, asset, threshold=90.0, is_active=False,
        triggered_at=NOW, triggered_price=89.0,
    )
    triggered_ack = make_alert(
        db_session, asset, threshold=80.0, is_active=False,
        triggered_at=NOW, triggered_price=79.0, acknowledged_at=NOW,
    )

    all_ids = {a["id"] for a in client.get("/api/alerts/").json()}
    assert all_ids == {active.id, triggered_unack.id, triggered_ack.id}

    active_ids = {a["id"] for a in client.get("/api/alerts/", params={"status": "active"}).json()}
    assert active_ids == {active.id}

    triggered_ids = {a["id"] for a in client.get("/api/alerts/", params={"status": "triggered"}).json()}
    assert triggered_ids == {triggered_unack.id, triggered_ack.id}

    unack_ids = {a["id"] for a in client.get("/api/alerts/", params={"status": "unacknowledged"}).json()}
    assert unack_ids == {triggered_unack.id}


def test_get_alerts_invalid_status_400s(client):
    response = client.get("/api/alerts/", params={"status": "bogus"})
    assert response.status_code == 400


def test_update_alert_edits_fields(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(db_session, asset, threshold=100.0, note="old note")

    response = client.put(
        f"/api/alerts/{alert.id}",
        json={"threshold": 150.0, "note": "new note", "rule": "price_above"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["threshold"] == 150.0
    assert body["note"] == "new note"
    assert body["rule"] == "price_above"


def test_update_alert_no_fields_400s(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(db_session, asset)
    response = client.put(f"/api/alerts/{alert.id}", json={})
    assert response.status_code == 400


def test_update_alert_not_found_404s(client):
    response = client.put("/api/alerts/does-not-exist", json={"threshold": 1.0})
    assert response.status_code == 404


def test_delete_alert(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(db_session, asset)

    response = client.delete(f"/api/alerts/{alert.id}")
    assert response.status_code == 204
    assert db_session.query(PriceAlert).filter(PriceAlert.id == alert.id).first() is None

    # Deleting again 404s.
    assert client.delete(f"/api/alerts/{alert.id}").status_code == 404


# ---------------------------------------------------------------------------
# Symbol-based creation
# ---------------------------------------------------------------------------

def test_create_alert_by_existing_symbol(client, db_session):
    asset = make_asset(db_session, symbol="MSFT")

    response = client.post(
        "/api/alerts/",
        json={"symbol": "msft", "rule": "price_above", "threshold": 500.0},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["assetId"] == asset.id
    assert body["symbol"] == "MSFT"

    # No duplicate asset created.
    assert db_session.query(Asset).filter(Asset.symbol == "MSFT").count() == 1


def test_create_alert_by_new_symbol_creates_asset(client, db_session, monkeypatch):
    async def fake_meta(self, symbol):
        return {"currency": "USD", "unitFactor": 1.0, "exchangeName": "NMS",
                "fullExchangeName": "NasdaqGS", "instrumentType": "EQUITY"}

    monkeypatch.setattr(YahooFinanceProvider, "get_chart_meta", fake_meta)

    assert db_session.query(Asset).filter(Asset.symbol == "TSLA").first() is None

    response = client.post(
        "/api/alerts/",
        json={"symbol": "tsla", "rule": "price_below", "threshold": 200.0},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["symbol"] == "TSLA"

    created = db_session.query(Asset).filter(Asset.symbol == "TSLA").first()
    assert created is not None
    assert created.currency == Currency.USD
    assert created.market_region == "US"


def test_create_alert_by_new_symbol_when_yahoo_unavailable_503s_without_asset(
    client, db_session, monkeypatch
):
    async def boom(self, symbol):
        raise connectors.SourceDown("yahoo: down", source="yahoo")

    monkeypatch.setattr(YahooFinanceProvider, "get_chart_meta", boom)

    response = client.post(
        "/api/alerts/",
        json={"symbol": "zzzz", "rule": "price_below", "threshold": 10.0},
    )
    assert response.status_code == 503
    assert db_session.query(Asset).filter(Asset.symbol == "ZZZZ").first() is None


def test_create_alert_empty_symbol_400s(client):
    response = client.post(
        "/api/alerts/",
        json={"symbol": "   ", "rule": "price_below", "threshold": 10.0},
    )
    assert response.status_code == 400


@pytest.mark.parametrize("bad_symbol", ["'; DROP TABLE assets;--", "a b c", "<script>", "X" * 40])
def test_create_alert_rejects_malformed_symbol(client, bad_symbol):
    """The resolve-or-create path must not mint arbitrary junk assets."""
    response = client.post(
        "/api/alerts/",
        json={"symbol": bad_symbol, "rule": "price_below", "threshold": 10.0},
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Acknowledge + reactivate flows
# ---------------------------------------------------------------------------

def test_acknowledge_sets_acknowledged_at(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(
        db_session, asset, is_active=False, triggered_at=NOW, triggered_price=89.0,
    )

    response = client.post(f"/api/alerts/{alert.id}/acknowledge")
    assert response.status_code == 200
    body = response.json()
    assert body["acknowledgedAt"] is not None

    db_session.refresh(alert)
    assert alert.acknowledged_at is not None


def test_acknowledge_is_idempotent(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(
        db_session, asset, is_active=False, triggered_at=NOW, triggered_price=89.0,
        acknowledged_at=NOW - timedelta(minutes=5),
    )
    original_ack = alert.acknowledged_at

    response = client.post(f"/api/alerts/{alert.id}/acknowledge")
    assert response.status_code == 200

    db_session.refresh(alert)
    assert alert.acknowledged_at == original_ack


def test_acknowledge_not_found_404s(client):
    response = client.post("/api/alerts/does-not-exist/acknowledge")
    assert response.status_code == 404


def test_reactivate_clears_triggered_and_acknowledged_fields(client, db_session):
    asset = make_asset(db_session, symbol="AAPL")
    alert = make_alert(
        db_session, asset, is_active=False,
        triggered_at=NOW, triggered_price=89.0, acknowledged_at=NOW,
    )

    response = client.put(f"/api/alerts/{alert.id}", json={"isActive": True})
    assert response.status_code == 200
    body = response.json()
    assert body["isActive"] is True
    assert body["triggeredAt"] is None
    assert body["triggeredPrice"] is None
    assert body["acknowledgedAt"] is None

    db_session.refresh(alert)
    assert alert.is_active is True
    assert alert.triggered_at is None
    assert alert.triggered_price is None
    assert alert.acknowledged_at is None


# ---------------------------------------------------------------------------
# Scheduler evaluation job
# ---------------------------------------------------------------------------

# eval_db comes from conftest.py; reload_alert/patch helpers from tests.factories.


@pytest.mark.asyncio
async def test_evaluate_triggers_price_below_when_price_falls_below_threshold(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    alert = make_alert(eval_db, asset, rule=AlertRule.PRICE_BELOW, threshold=180.0)
    alert_id = alert.id
    patch_quotes(monkeypatch, {"AAPL": {"price": 175.0}})

    await scheduler_module.evaluate_price_alerts()

    alert = reload_alert(eval_db, alert_id)
    assert alert.is_active is False
    assert alert.triggered_price == 175.0
    assert alert.triggered_at is not None


@pytest.mark.asyncio
async def test_evaluate_triggers_price_above_when_price_rises_above_threshold(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    alert = make_alert(eval_db, asset, rule=AlertRule.PRICE_ABOVE, threshold=200.0)
    alert_id = alert.id
    patch_quotes(monkeypatch, {"AAPL": {"price": 205.0}})

    await scheduler_module.evaluate_price_alerts()

    alert = reload_alert(eval_db, alert_id)
    assert alert.is_active is False
    assert alert.triggered_price == 205.0


@pytest.mark.asyncio
async def test_evaluate_boundary_is_inclusive(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    below = make_alert(eval_db, asset, rule=AlertRule.PRICE_BELOW, threshold=180.0)
    above = make_alert(eval_db, asset, rule=AlertRule.PRICE_ABOVE, threshold=180.0)
    below_id, above_id = below.id, above.id
    patch_quotes(monkeypatch, {"AAPL": {"price": 180.0}})

    await scheduler_module.evaluate_price_alerts()

    assert reload_alert(eval_db, below_id).is_active is False
    assert reload_alert(eval_db, above_id).is_active is False


@pytest.mark.asyncio
async def test_evaluate_does_not_trigger_when_condition_not_met(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    below = make_alert(eval_db, asset, rule=AlertRule.PRICE_BELOW, threshold=180.0)
    above = make_alert(eval_db, asset, rule=AlertRule.PRICE_ABOVE, threshold=200.0)
    below_id, above_id = below.id, above.id
    patch_quotes(monkeypatch, {"AAPL": {"price": 190.0}})

    await scheduler_module.evaluate_price_alerts()

    below = reload_alert(eval_db, below_id)
    above = reload_alert(eval_db, above_id)
    assert below.is_active is True
    assert below.triggered_at is None
    assert above.is_active is True
    assert above.triggered_at is None


@pytest.mark.asyncio
async def test_evaluate_skips_already_inactive_alerts(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    already_triggered = make_alert(
        eval_db, asset, rule=AlertRule.PRICE_BELOW, threshold=180.0,
        is_active=False, triggered_at=NOW - timedelta(hours=1), triggered_price=175.0,
    )
    already_triggered_id = already_triggered.id
    patch_quotes(monkeypatch, {"AAPL": {"price": 100.0}})

    await scheduler_module.evaluate_price_alerts()

    already_triggered = reload_alert(eval_db, already_triggered_id)
    # Untouched - triggered_price/at from before, not overwritten.
    # (SQLite drops tzinfo on round-trip, so compare naive wall-clock values.)
    assert already_triggered.triggered_price == 175.0
    assert already_triggered.triggered_at.replace(tzinfo=None) == (
        NOW - timedelta(hours=1)
    ).replace(tzinfo=None)


@pytest.mark.asyncio
async def test_evaluate_skips_alert_when_its_own_quote_has_error(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    alert = make_alert(eval_db, asset, rule=AlertRule.PRICE_BELOW, threshold=180.0)
    alert_id = alert.id
    patch_quotes(monkeypatch, {"AAPL": {"error": "no data"}})

    with pytest.raises(QuoteBatchError):  # the only symbol failed: job failure rule
        await scheduler_module.evaluate_price_alerts()

    alert = reload_alert(eval_db, alert_id)
    assert alert.is_active is True


@pytest.mark.asyncio
async def test_evaluate_noop_when_no_active_alerts(eval_db, monkeypatch):
    patch_quotes(monkeypatch, {})
    # Should not raise even with nothing to evaluate.
    await scheduler_module.evaluate_price_alerts()


def test_format_money():
    from app.services.money_format import format_money

    assert format_money(65.12, "ILS") == "₪65.12"
    assert format_money(1234.5, "USD") == "$1,234.50"
    assert format_money(10, "EUR") == "€10.00"
    assert format_money(10, "GBP") == "£10.00"
    assert format_money(10, "JPY") == "¥10.00"
    assert format_money(1234.5, "CHF") == "1,234.50 CHF"
    assert format_money(None, "USD") == "—"


def test_alert_message_uses_shekel_symbol(db_session):
    from app.models.alert import AlertRule
    from app.models.asset import Currency, MarketRegion
    from app.services.notifications import format_alert_message

    asset = make_asset(db_session, symbol="TEVA.TA", currency=Currency.ILS,
                       exchange="TLV", market_region=MarketRegion.IL)
    alert = make_alert(db_session, asset, rule=AlertRule.PRICE_BELOW, threshold=26.5,
                       triggered_price=26.0)
    msg = format_alert_message(alert)
    assert "₪" in msg and "$" not in msg


def test_alert_response_includes_asset_currency(client, db_session):
    asset = make_asset(db_session, symbol="TEVA.TA", currency=Currency.ILS)
    response = client.post(
        "/api/alerts/",
        json={"assetId": asset.id, "rule": "price_below", "threshold": 50.0},
    )
    assert response.status_code == 201
    assert response.json()["currency"] == "ILS"
    listed = client.get("/api/alerts/").json()
    assert listed[0]["currency"] == "ILS"


# ---------------------------------------------------------------------------
# Notification de-duplication across concurrent passes
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_notify_skips_alert_stamped_by_other_pass(eval_db, monkeypatch):
    asset = make_asset(eval_db, symbol="AAPL")
    first = make_alert(eval_db, asset, triggered_at=NOW - timedelta(minutes=2), triggered_price=1.0)
    second = make_alert(eval_db, asset, triggered_at=NOW - timedelta(minutes=1), triggered_price=1.0)
    first_id, second_id = first.id, second.id

    class RacingSender:
        enabled = True

        def __init__(self):
            self.sent_ids = []

        async def send(self, text):
            # Another pass delivers the second alert while we send the first.
            self.sent_ids.append(first_id if not self.sent_ids else "other")
            eval_db.query(PriceAlert).filter(PriceAlert.id == second_id).update(
                {"notified_at": datetime.now(timezone.utc)}
            )
            eval_db.commit()
            return True

    sender = RacingSender()
    monkeypatch.setattr(scheduler_module, "NotificationService", lambda: sender)

    await scheduler_module.notify_triggered_alerts(eval_db)

    assert sender.sent_ids == [first_id]


def test_create_alert_by_new_symbol_schedules_company_link(client, monkeypatch):
    async def fake_meta(self, symbol):
        return {"currency": "USD", "unitFactor": 1.0, "exchangeName": "NMS",
                "fullExchangeName": "NasdaqGS", "instrumentType": "EQUITY"}

    monkeypatch.setattr(YahooFinanceProvider, "get_chart_meta", fake_meta)
    calls = []

    async def rec(symbol):
        calls.append(symbol)

    monkeypatch.setattr("app.routers.alerts.link_symbol_background", rec)
    r = client.post("/api/alerts/", json={"symbol": "nvmi", "rule": "price_below", "threshold": 1.0})
    assert r.status_code == 201
    assert calls == ["NVMI"]
    # an existing asset does not schedule again
    client.post("/api/alerts/", json={"symbol": "NVMI", "rule": "price_above", "threshold": 2.0})
    assert calls == ["NVMI"]
