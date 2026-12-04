from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import is_admin_email
from db.database import get_db
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.suggest_service import suggest_service

router = APIRouter(prefix="/search", tags=["search"])

@router.get("/suggest")
async def suggest_lookup(
    q: str = Query(..., min_length=1, description="Partial query text"),
    category: str = Query("supplements", description="Search category"),
    limit: int = Query(5, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
    _user: None = Depends(get_current_user),
    _rate: None = Depends(RateLimiter("searches")),
):
    result = await suggest_service.suggest(q, category, db, limit=limit)
    return result

@router.get("/suggest/stats")
async def suggest_stats(current_user: User = Depends(get_current_user)):
    return suggest_service.get_stats(include_queries=is_admin_email(current_user.email))