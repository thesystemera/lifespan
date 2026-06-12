from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from routers.auth import get_current_user, RateLimiter
from services.research_seed import initial_research_service

router = APIRouter(prefix="/search", tags=["search"])

@router.get("/autocomplete")
async def autocomplete(
    q: str = Query(..., min_length=1, description="Partial query text"),
    category: str = Query("supplements", description="Search category"),
    limit: int = Query(5, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
    _user: None = Depends(get_current_user),
    _rate: None = Depends(RateLimiter("searches")),
):
    result = await initial_research_service.suggest(q, category, db, limit=limit)
    return result

@router.get("/autocomplete/stats")
async def autocomplete_stats():
    return initial_research_service.get_stats()