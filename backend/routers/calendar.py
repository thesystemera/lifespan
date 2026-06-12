import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.security import decrypt_token, encrypt_token
from db.database import get_db
from models.integration import CalendarEventArchive, UserIntegration
from models.user import User
from routers.auth import get_current_user
from services import google_oauth
from services import logger
from services.calendar.sync_calendar import CALENDAR_SCOPES, start_integrations_calendar_sync
from services.integration_helpers import disconnect_integration, upsert_integration

router = APIRouter(prefix="/integrations/calendar", tags=["calendar"])


@router.get("/connect")
async def calendar_connect(current_user: User = Depends(get_current_user)):
    settings = get_settings()
    auth_url, _ = google_oauth.get_authorization_url(
        CALENDAR_SCOPES,
        state=f"calendar:{current_user.id}",
        redirect_uri=settings.CALENDAR_REDIRECT_URI,
    )
    return {"authorization_url": auth_url}


@router.get("/callback")
async def calendar_callback(code: str, state: str, db: AsyncSession = Depends(get_db)):
    logger.integration("calendar_callback hit state=%s code_present=%s", state, bool(code))
    settings = get_settings()
    result = google_oauth.exchange_code_safe(CALENDAR_SCOPES, settings.CALENDAR_REDIRECT_URI, code, state=state)
    if result.error:
        logger.integration("calendar_callback FAILED error=%s scope_changed=%s state=%s", result.error, result.is_scope_changed, state)
        if result.is_scope_changed:
            user_id = uuid.UUID(state.removeprefix("calendar:"))
            old_result = await db.execute(select(UserIntegration).where(
                UserIntegration.user_id == user_id,
                UserIntegration.provider == "calendar",
                UserIntegration.is_active == True,
            ))
            for old in old_result.scalars().all():
                if old.access_token_encrypted:
                    await google_oauth.revoke_google_token(decrypt_token(old.access_token_encrypted))
                old.is_active = False
                old.access_token_encrypted = None
                old.refresh_token_encrypted = None
            await db.commit()
            frontend = settings.FRONTEND_URL
            return HTMLResponse(content=f"""<!DOCTYPE html>
<html><head><title>Reconnecting...</title></head><body>
<p>Authorization updated. This window will close shortly.</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'calendar-reconnect'}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?calendar=reconnect';
    }}
}})();
</script>
</body></html>""", status_code=200)
        raise HTTPException(status_code=400, detail=f"Calendar OAuth failed: {result.error}")

    user_id = uuid.UUID(state.removeprefix("calendar:"))
    account_email = await google_oauth.fetch_google_email(result.credentials.token)
    logger.integration("calendar_callback email=%s user=%s", account_email, str(user_id))
    await upsert_integration(
        db,
        user_id=user_id,
        provider="calendar",
        access_token=result.credentials.token,
        refresh_token=result.credentials.refresh_token,
        token_expiry=result.credentials.expiry.replace(tzinfo=timezone.utc) if result.credentials.expiry else None,
        scope=" ".join(result.credentials.scopes) if result.credentials.scopes else None,
        account_email=account_email,
    )

    frontend = settings.FRONTEND_URL
    return HTMLResponse(content=f"""<!DOCTYPE html>
<html><head><title>Calendar Connected</title></head><body>
<p>Calendar connected. This window will close shortly.</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'calendar-connected'}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?calendar=connected';
    }}
}})();
</script>
</body></html>""", status_code=200)


@router.get("/status")
async def calendar_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "calendar",
        UserIntegration.is_active == True,
    ).order_by(UserIntegration.connected_at.desc()))
    accounts = result.scalars().all()
    return {
        "connected": len(accounts) > 0,
        "accounts": [{
            "id": a.id,
            "account_email": a.account_email,
            "connected_at": a.connected_at.isoformat() if a.connected_at else None,
            "scope": a.scope,
        } for a in accounts],
    }


@router.delete("/disconnect/{integration_id}")
async def calendar_disconnect(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.id == integration_id,
        UserIntegration.user_id == current_user.id,
    ))
    integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    logger.integration("calendar_disconnect id=%s email=%s", str(integration_id), integration.account_email)
    if integration.access_token_encrypted:
        access_token = decrypt_token(integration.access_token_encrypted)
        revoked = await google_oauth.revoke_google_token(access_token)
        logger.integration("calendar_disconnect google revoke result=%s", revoked)

    await disconnect_integration(db, integration_id)
    return {"status": "disconnected"}


@router.post("/sync/{integration_id}")
async def calendar_sync(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.id == integration_id,
        UserIntegration.user_id == current_user.id,
        UserIntegration.is_active == True,
    ))
    integration = result.scalar_one_or_none()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Calendar integration not found")

    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None

    if integration.token_expiry and integration.token_expiry < datetime.now(timezone.utc) and refresh_token:
        creds = google_oauth.refresh_credentials(CALENDAR_SCOPES, refresh_token)
        if creds and creds.token:
            access_token = creds.token
            integration.access_token_encrypted = encrypt_token(creds.token)
            if creds.refresh_token:
                integration.refresh_token_encrypted = encrypt_token(creds.refresh_token)
            integration.token_expiry = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
            await db.commit()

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
