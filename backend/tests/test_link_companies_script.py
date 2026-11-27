import io

import pytest

from app.models.asset import Asset, AssetType
from app.models.company import Company, CompanyListing
from app.models.holding import HoldingLot
from scripts.link_companies import run
from tests.factories import make_asset
from tests.test_company_links import TEVA_NAME, FakeYahoo


def _stocks(db):
    for sym in ("TEVA.TA", "AAPL"):
        make_asset(db, symbol=sym)


@pytest.mark.asyncio
async def test_dry_run_writes_nothing_and_prints_no_quantities(db_session):
    _stocks(db_session)
    out = io.StringIO()
    code = await run(db_session, apply=False, out=out, provider=FakeYahoo())
    text = out.getvalue()
    assert code == 0
    assert f"TEVA.TA -> {TEVA_NAME}: TEVA, TEVA.TA" in text
    assert "linked 1, no match 0, no long name 1, errors 0" in text
    assert "dry run: nothing written" in text
    assert db_session.query(Company).count() == 0
    assert db_session.query(CompanyListing).count() == 0
    assert db_session.query(HoldingLot).count() == 0


@pytest.mark.asyncio
async def test_apply_writes_and_is_rerunnable(db_session):
    _stocks(db_session)
    for _ in range(2):
        out = io.StringIO()
        assert await run(db_session, apply=True, out=out, provider=FakeYahoo()) == 0
        assert "dry run" not in out.getvalue()
    assert db_session.query(Company).count() == 1
    assert db_session.query(CompanyListing).count() == 2


@pytest.mark.asyncio
async def test_all_errors_exit_1_but_no_stocks_exit_0(db_session):
    out = io.StringIO()
    assert await run(db_session, out=out, provider=FakeYahoo(fail=True)) == 0  # no stocks
    _stocks(db_session)
    assert await run(db_session, out=io.StringIO(), provider=FakeYahoo(fail=True)) == 1
