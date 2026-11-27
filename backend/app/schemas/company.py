from typing import List, Optional

from pydantic import BaseModel


class CompanyListingOut(BaseModel):
    symbol: str
    exchange: Optional[str] = None
    exchange_name: Optional[str] = None
    currency: Optional[str] = None


class CompanyOut(BaseModel):
    id: str
    name: str
    listings: List[CompanyListingOut]
