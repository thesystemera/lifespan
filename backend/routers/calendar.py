import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from db.database import get_db
from models.integration import CalendarEventArchive
from models.user import User
from routers.auth import get_current_user
from services import google_oauth
from services import logger
from services.calendar.sync_calendar import CALENDAR_SCOPES, start_integrations_calendar_sync
from services.integration_helpers import (
    disconnect_integration_for_user,
    get_user_integration,
    integration_status,
)

router = APIRouter(prefix="/integrations/calendar", tags=["calendar"])


@router.get("/connect")
async def calendar_connect(current_user: User = Depends(get_current_user)):
    settings = get_settings()
    auth_url, _ = google_oauth.get_authorization_url(
        CALENDAR_SCOPES,
        state=google_oauth.state_for_provider("calendar", current_user.id),
        redirect_uri=settings.CALENDAR_REDIRECT_URI,
    )
    return {"authorization_url": auth_url}


@router.get("/callback")
async def calendar_callback(code: str, state: str, db: AsyncSession = Depends(get_db)):
    return await google_oauth.handle_callback(
        db,
        provider="calendar",
        scopes=CALENDAR_SCOPES,
        redirect_uri=get_settings().CALENDAR_REDIRECT_URI,
        code=code,
        state=state,
        error_prefix="Calendar OAuth failed",
    )


@router.get("/status")
async def calendar_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await integration_status(db, current_user.id, "calendar")


@router.delete("/disconnect/{integration_id}")
async def calendar_disconnect(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    integration = await disconnect_integration_for_user(
        db,
        integration_id,
        current_user.id,
        revoke_token=google_oauth.revoke_google_token,
    )
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    logger.integration("calendar_disconnect id=%s email=%s", str(integration_id), integration.account_email)
    return {"status": "disconnected"}


@router.post("/sync/{integration_id}")
async def calendar_sync(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    integration = await get_user_integration(db, integration_id, current_user.id, active=True)
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Calendar integration not found")

    access_token, refresh_token = await google_oauth.refresh_integration_credentials(db, integration, CALENDAR_SCOPES)

    sync_result = await start_integrations_calendar_sync(str(current_user.id), access_token, refresh_token, db, str(integration.id))
    return {"status": "ok", **sync_result}


@router.get("/events")
async def list_calendar_events(
    health_only: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(CalendarEventArchive).where(CalendarEventArchive.user_id == current_user.id)
    if health_only:
        query = query.where(CalendarEventArchive.is_health_related == True)
    result = await db.execute(query.order_by(CalendarEventArchive.start_at.desc()).limit(limit))
    rows = result.scalars().all()
    return [{
        "id": r.id,
        "calendar_id": r.calendar_id,
        "calendar_summary": r.calendar_summary,
        "google_event_id": r.google_event_id,
        "title": r.title,
        "description": r.description,
        "location": r.location,
        "start_at": r.start_at.isoformat() if r.start_at else None,
        "end_at": r.end_at.isoformat() if r.end_at else None,
        "all_day": r.all_day,
        "status": r.status,
        "organizer_email": r.organizer_email,
        "attendees_count": r.attendees_count,
        "html_link": r.html_link,
        "is_health_related": r.is_health_related,
        "event_type": r.event_type,
    } for r in rows]
