import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import relationship

from ..database import Base


def _new_id() -> str:
    return str(uuid.uuid4())


class Company(Base):
    """One company, possibly listed on several exchanges (TEVA / TEVA.TA)."""
    __tablename__ = "companies"

    id = Column(String, primary_key=True, default=_new_id)
    name = Column(String, nullable=False)  # Yahoo long name as shown
    name_key = Column(String, nullable=False, unique=True)  # normalized long name
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    listings = relationship(
        "CompanyListing",
        back_populates="company",
        cascade="all, delete-orphan",
        order_by="(CompanyListing.created_at, CompanyListing.symbol)",
    )


class CompanyListing(Base):
    """A Yahoo symbol of a company. Need not be a Navigator asset."""
    __tablename__ = "company_listings"

    id = Column(String, primary_key=True, default=_new_id)
    company_id = Column(
        String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    symbol = Column(String, nullable=False, unique=True)
    exchange = Column(String, nullable=True)  # Yahoo venue code (NYQ, TLV)
    exchange_name = Column(String, nullable=True)  # Yahoo exchDisp (NYSE, Tel Aviv)
    currency = Column(String, nullable=True)  # plain major-unit code when known
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    company = relationship("Company", back_populates="listings")


class CompanyLinkExclusion(Base):
    """An unlink: auto-linking never re-adds this symbol to that company."""
    __tablename__ = "company_link_exclusions"
    __table_args__ = (
        UniqueConstraint("name_key", "symbol", name="uq_company_link_exclusions_key_symbol"),
    )

    id = Column(String, primary_key=True, default=_new_id)
    name_key = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
