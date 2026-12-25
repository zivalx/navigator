"""Yield-scale cutover: ^TNX/^TYX quotes moved from x10 units to percent.

Pre-cutover alerts on those symbols are paused until
scripts.convert_yield_alerts --apply scales their prices by 0.1.
"""
import io
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models.alert import PriceAlert
from app.models.asset import Currency
from app.models.holding import HoldingLot
from app.models.maintenance import (
    YIELD_ALERTS_CONVERTED_MARKER,
    YIELD_CUTOVER_MARKER,
    get_marker,
    set_marker,
)
from app.models.price import PriceSnapshot
from app.models.watchlist import Watchlist, WatchlistItem
from app.tasks import scheduler as scheduler_module
from scripts.convert_yield_alerts import convert
from tests.factories import make_alert, make_asset, patch_quotes, reload_alert

T = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
PRE = T - timedelta(days=3)
POST = T + timedelta(hours=1)


def _alert(db, created_at, threshold, symbol="^TNX"):
    asset = make_asset(db, symbol=symbol, exchange="CGI")
    alert = make_alert(db, asset, threshold=threshold)
    alert.created_at = created_at
    db.commit()
    return alert.id


@pytest.mark.asyncio
async def test_pre_cutover_yield_alert_is_paused(eval_db, monkeypatch, caplog):
    set_marker(eval_db, YIELD_CUTOVER_MARKER, at=T)
    aid = _alert(eval_db, PRE, threshold=40.0)  # 4.0% in the old x10 unit
    patch_quotes(monkeypatch, {"^TNX": {"price": 4.25}})
    with caplog.at_level(logging.WARNING):
        await scheduler_module.evaluate_price_alerts()
    a = reload_alert(eval_db, aid)
    assert a.is_active and a.triggered_at is None
    assert any("paused pre-cutover" in r.getMessage() and "^TNX" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_null_created_at_counts_as_pre_cutover(eval_db, monkeypatch):
    set_marker(eval_db, YIELD_CUTOVER_MARKER, at=T)
    aid = _alert(eval_db, None, threshold=40.0)
    patch_quotes(monkeypatch, {"^TNX": {"price": 4.25}})
    await scheduler_module.evaluate_price_alerts()
    assert reload_alert(eval_db, aid).is_active


@pytest.mark.asyncio
async def test_post_cutover_yield_alert_evaluates(eval_db, monkeypatch):
    set_marker(eval_db, YIELD_CUTOVER_MARKER, at=T)
    aid = _alert(eval_db, POST, threshold=4.5)
    patch_quotes(monkeypatch, {"^TNX": {"price": 4.25}})
    await scheduler_module.evaluate_price_alerts()
    a = reload_alert(eval_db, aid)
    assert not a.is_active and a.triggered_price == 4.25


@pytest.mark.asyncio
async def test_non_yield_symbol_not_paused(eval_db, monkeypatch):
    set_marker(eval_db, YIELD_CUTOVER_MARKER, at=T)
    aid = _alert(eval_db, PRE, threshold=100.0, symbol="AAPL")
    patch_quotes(monkeypatch, {"AAPL": {"price": 90.0}})
    await scheduler_module.evaluate_price_alerts()
    assert not reload_alert(eval_db, aid).is_active


@pytest.mark.asyncio
async def test_no_yield_cutover_marker_means_no_pause(eval_db, monkeypatch):
    aid = _alert(eval_db, PRE, threshold=40.0)
    patch_quotes(monkeypatch, {"^TNX": {"price": 4.25}})
    await scheduler_module.evaluate_price_alerts()
    assert not reload_alert(eval_db, aid).is_active


@pytest.mark.asyncio
async def test_converted_alert_evaluates_after_marker(eval_db, monkeypatch):
    set_marker(eval_db, YIELD_CUTOVER_MARKER, at=T)
    aid = _alert(eval_db, PRE, threshold=40.0)
    assert convert(eval_db, apply=True, out=io.StringIO()) == 0
    assert get_marker(eval_db, YIELD_ALERTS_CONVERTED_MARKER) is not None
    assert reload_alert(eval_db, aid).threshold == pytest.approx(4.0)

    patch_quotes(monkeypatch, {"^TNX": {"price": 4.25}})
    await scheduler_module.evaluate_price_alerts()
    assert reload_alert(eval_db, aid).is_active  # 4.25 > 4.0: no false trigger

    patch_quotes(monkeypatch, {"^TNX": {"price": 3.9}})
    await scheduler_module.evaluate_price_alerts()
    assert not reload_alert(eval_db, aid).is_active


# --- scripts.convert_yield_alerts -------------------------------------------

def _legacy(db):
    """^TNX and ^TYX with pre/post-cutover alerts, a target, a lot and a snapshot."""
    tnx = make_asset(db, symbol="^TNX", exchange="CGI")
    tyx = make_asset(db, symbol="^tyx", exchange="CGI")  # stored lower-case
    aapl = make_asset(db, symbol="AAPL")
    pre = make_alert(db, tnx, threshold=40.0)
    pre.trail_amount, pre.high_water_mark, pre.triggered_price = 2.0, 45.0, 41.0
    pre.created_at = PRE
    pre_tyx = make_alert(db, tyx, threshold=48.0)
    pre_tyx.created_at = PRE
    post = make_alert(db, tnx, threshold=4.5)
    post.created_at = POST
    other = make_alert(db, aapl, threshold=150.0)
    other.created_at = PRE
    wl = Watchlist(id=str(uuid.uuid4()), name="w")
    db.add(wl)
    db.flush()
    item = WatchlistItem(id=str(uuid.uuid4()), watchlist_id=wl.id, asset_id=tnx.id,
                         target_price=45.0, created_at=PRE)
    db.add(item)
    db.add(HoldingLot(id=str(uuid.uuid4()), asset_id=tnx.id, quantity=3.0, avg_cost=42.0,
                      cost_currency=Currency.USD, account_name="acc", purchase_date=PRE))
    db.add(PriceSnapshot(id=str(uuid.uuid4()), asset_id=tnx.id, price=43.1,
                         currency=Currency.USD, timestamp=PRE, source="yahoo"))
    db.commit()
    return pre.id, pre_tyx.id, post.id, other.id, item.id


def _state(db):
    db.expire_all()
    return (
        sorted((a.threshold, a.trail_amount, a.high_water_mark, a.triggered_price)
               for a in db.query(PriceAlert)),
        [i.target_price for i in db.query(WatchlistItem)],
        [(l.quantity, l.avg_cost) for l in db.query(HoldingLot)],
        [s.price for s in db.query(PriceSnapshot)],
        get_marker(db, YIELD_ALERTS_CONVERTED_MARKER),
    )


def test_dry_run_changes_nothing(db_session):
    set_marker(db_session, YIELD_CUTOVER_MARKER, at=T)
    _legacy(db_session)
    before = _state(db_session)
    out = io.StringIO()
    assert convert(db_session, apply=False, out=out) == 0
    assert _state(db_session) == before
    text = out.getvalue()
    assert "^TNX: 1 alert(s), 1 watch target(s)" in text
    assert "^tyx: 1 alert(s), 0 watch target(s)" in text
    assert "AAPL" not in text
    # symbols and counts only: no prices
    for value in ("40", "45", "48", "41", "42", "43.1", "4.5"):
        assert value not in text


def test_apply_converts_once_and_second_run_is_noop(db_session):
    set_marker(db_session, YIELD_CUTOVER_MARKER, at=T)
    pre_id, tyx_id, post_id, other_id, item_id = _legacy(db_session)
    assert convert(db_session, apply=True, out=io.StringIO()) == 0
    db_session.expire_all()
    pre = db_session.get(PriceAlert, pre_id)
    assert pre.threshold == pytest.approx(4.0)
    assert pre.trail_amount == pytest.approx(0.2)
    assert pre.high_water_mark == pytest.approx(4.5)
    assert pre.triggered_price == pytest.approx(4.1)
    assert db_session.get(PriceAlert, tyx_id).threshold == pytest.approx(4.8)
    assert db_session.get(PriceAlert, post_id).threshold == 4.5
    assert db_session.get(PriceAlert, other_id).threshold == 150.0
    assert db_session.get(WatchlistItem, item_id).target_price == pytest.approx(4.5)
    lot = db_session.query(HoldingLot).one()
    assert (lot.quantity, lot.avg_cost) == (3.0, 42.0)
    assert db_session.query(PriceSnapshot).one().price == 43.1
    assert get_marker(db_session, YIELD_ALERTS_CONVERTED_MARKER) is not None

    first = _state(db_session)
    out = io.StringIO()
    assert convert(db_session, apply=True, out=out) == 0
    assert _state(db_session) == first
    assert "already" in out.getvalue()


def test_no_cutover_marker_exits_1_and_writes_nothing(db_session):
    _legacy(db_session)
    before = _state(db_session)
    for apply in (False, True):
        assert convert(db_session, apply=apply, out=io.StringIO()) == 1
    assert _state(db_session) == before


def test_main_dry_run_by_default(db_session, monkeypatch):
    from scripts import convert_yield_alerts as script

    calls = []

    def fake_convert(db, *, apply, out):
        calls.append(apply)
        return 0

    monkeypatch.setattr(script, "convert", fake_convert)
    monkeypatch.setattr("app.database.SessionLocal", lambda: db_session)
    assert script.main([]) == 0
    assert script.main(["--apply"]) == 0
    assert calls == [False, True]
