"""missed_daily_slots: catch up the three daily New York jobs after host sleep.

Dec 2026 is EST (UTC-5): 16:30 NY = 21:30 UTC, 17:00 = 22:00, 17:15 = 22:15.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.job_heartbeat import JobHeartbeat
from app.tasks import heartbeat as heartbeat_module, leader, scheduler as sm

HOUR = timedelta(hours=1)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# --- _latest_ny_slot ---------------------------------------------------------

def test_slot_saturday_is_friday():
    assert sm._latest_ny_slot(utc(2026, 12, 19, 12), 16, 30, weekdays_only=True) == utc(2026, 12, 18, 21, 30)


def test_slot_monday_before_is_friday():
    assert sm._latest_ny_slot(utc(2026, 12, 21, 21, 29), 16, 30, weekdays_only=True) == utc(2026, 12, 18, 21, 30)


def test_slot_monday_at_slot_is_monday():
    assert sm._latest_ny_slot(utc(2026, 12, 21, 21, 30), 16, 30, weekdays_only=True) == utc(2026, 12, 21, 21, 30)


def test_slot_counts_weekends_by_default():
    assert sm._latest_ny_slot(utc(2026, 12, 28, 6), 16, 30) == utc(2026, 12, 27, 21, 30)


def test_latest_eod_slot_wrapper_unchanged():
    assert sm._latest_eod_slot(utc(2026, 12, 19, 12)) == utc(2026, 12, 18, 21, 30)


# --- _slot_not_started -------------------------------------------------------

def _started(db, name, when):
    db.add(JobHeartbeat(job_name=name, last_started_at=when))
    db.commit()


def test_not_started_true_without_heartbeat(db_session):
    now = utc(2026, 12, 22, 3)
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is True


def test_not_started_false_while_us_open(db_session):
    now = utc(2026, 12, 22, 16)
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is False


def test_not_started_false_within_settle(db_session):
    now = utc(2026, 12, 21, 22, 0)  # slot + 30 min
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is False


def test_not_started_compares_with_slot(db_session):
    now = utc(2026, 12, 22, 3)
    slot = utc(2026, 12, 21, 21, 30)
    _started(db_session, "eod_snapshot", slot + timedelta(minutes=1))
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is False
    row = db_session.query(JobHeartbeat).one()
    row.last_started_at = slot - timedelta(minutes=1)
    db_session.commit()
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is True


def test_weekend_slot_counts(db_session):
    """The jobs run every day, so a Sunday slot missed while the host slept is caught up on
    Monday morning; otherwise health calls them overdue until Monday's own run."""
    db_session.add(JobHeartbeat(
        job_name="eod_snapshot",
        last_started_at=utc(2026, 12, 26, 21, 57), last_success_at=utc(2026, 12, 26, 21, 57),
    ))
    db_session.commit()
    monday = utc(2026, 12, 28, 6)
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, monday, HOUR) is True
    # Sunday before that day's slot: Saturday's run is the latest one due.
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, utc(2026, 12, 27, 12), HOUR) is False


def test_not_started_naive_timestamp_is_utc(db_session):
    now = utc(2026, 12, 22, 3)
    # naive value 22:00 means 22:00 UTC, after the 21:30 UTC slot
    _started(db_session, "eod_snapshot", datetime(2026, 12, 21, 22, 0))
    db_session.expire_all()
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is False
    db_session.query(JobHeartbeat).one().last_started_at = datetime(2026, 12, 21, 21, 0)
    db_session.commit()
    db_session.expire_all()
    assert sm._slot_not_started(db_session, "eod_snapshot", 16, 30, now, HOUR) is True


# --- missed_daily_slots ------------------------------------------------------

@pytest.fixture
def env(db_session, monkeypatch):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(sm, "SessionLocal", factory)
    monkeypatch.setattr(heartbeat_module, "SessionLocal", factory)
    monkeypatch.setattr(leader, "is_leader", lambda: True)
    clock = {"now": utc(2026, 12, 22, 3)}
    monkeypatch.setattr(sm, "_utcnow", lambda: clock["now"])

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    # heartbeat stamps follow the fake clock, so "started" times are comparable
    monkeypatch.setattr(heartbeat_module, "datetime", FakeDatetime)
    calls = []

    def rec(name, fail=False):
        async def run(*args, **kwargs):
            calls.append((name, kwargs))
            if fail:
                raise RuntimeError(f"{name} broke")
        return run

    monkeypatch.setattr(sm, "snapshot_eod_prices", rec("eod_snapshot"))
    monkeypatch.setattr(sm, "eod_catchup", rec("eod_catchup"))
    monkeypatch.setattr(sm.breadth_service, "compute_and_store_breadth", rec("breadth_snapshot"))
    return db_session, clock, calls, rec, monkeypatch, factory


def names(calls):
    return [c[0] for c in calls]


@pytest.mark.asyncio
async def test_runs_all_in_order_and_stamps(env):
    db, clock, calls, *_ = env
    await sm.missed_daily_slots()
    assert names(calls) == ["eod_snapshot", "eod_catchup", "breadth_snapshot"]
    assert calls[0][1] == {"only_closed": True}
    db.expire_all()
    rows = {r.job_name: r for r in db.query(JobHeartbeat).all()}
    assert set(rows) == {"eod_snapshot", "eod_catchup", "breadth_snapshot"}
    assert all(r.last_started_at is not None for r in rows.values())


@pytest.mark.asyncio
async def test_runs_nothing_during_us_session(env):
    _, clock, calls, *_ = env
    clock["now"] = utc(2026, 12, 22, 16)
    await sm.missed_daily_slots()
    assert calls == []


@pytest.mark.asyncio
async def test_runs_only_steps_not_started(env):
    db, _, calls, *_ = env
    _started(db, "eod_snapshot", utc(2026, 12, 21, 21, 35))
    await sm.missed_daily_slots()
    assert names(calls) == ["eod_catchup", "breadth_snapshot"]


@pytest.mark.asyncio
async def test_failing_first_step_does_not_stop_later(env):
    _, _, calls, rec, mp, _ = env
    mp.setattr(sm, "snapshot_eod_prices", rec("eod_snapshot", fail=True))
    await sm.missed_daily_slots()
    assert names(calls) == ["eod_snapshot", "eod_catchup", "breadth_snapshot"]


@pytest.mark.asyncio
async def test_nothing_when_not_leader(env):
    _, _, calls, _, mp, _ = env
    mp.setattr(leader, "is_leader", lambda: False)
    await sm.missed_daily_slots()
    assert calls == []


@pytest.mark.asyncio
async def test_second_call_runs_nothing(env):
    _, clock, calls, *_ = env
    await sm.missed_daily_slots()
    assert len(calls) == 3
    clock["now"] = clock["now"] + timedelta(minutes=15)
    await sm.missed_daily_slots()
    assert len(calls) == 3
