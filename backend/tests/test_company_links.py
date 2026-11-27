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
