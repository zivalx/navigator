from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas.company import CompanyOut
from ..services import company_links

router = APIRouter()


@router.get("/", response_model=List[CompanyOut])
def get_companies(db: Session = Depends(get_db)):
    """Companies listed on two or more exchanges."""
    return company_links.list_companies(db)


@router.post("/relink")
async def relink(db: Session = Depends(get_db)) -> Dict[str, int]:
    """Re-run auto-linking over every stock asset."""
    return await company_links.relink_all(db)


@router.delete("/{company_id}/listings/{symbol}", status_code=204)
def unlink(company_id: str, symbol: str, db: Session = Depends(get_db)):
    if not company_links.unlink_listing(db, company_id, symbol):
        raise HTTPException(status_code=404, detail="listing not in company")
    return Response(status_code=204)
