from collections.abc import Awaitable, Callable
from datetime import datetime, timezone, timedelta
from typing import List, Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from db.database import get_db
from models.health_record import HealthMetric
from models.integration import EmailSearchProfile, UserIntegration
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.wearable.sync_fitbit import start_integrations_fitbit_sync
from services.document_ingest import create_generated_document
from services.document_schemas import empty_extracted
from services.integration_helpers import (
    IntegrationRevokedError,
    OAuthStart,
    active_integration,
    begin_oauth,
    bind_oauth_browser,
    clear_oauth_binding,
    disconnect_integration_for_user,
    oauth_browser_binding,
    read_oauth_state,
    upsert_integration,
)
from services.wearable.sync_oura import start_integrations_oura_sync
from services.gmail.sync_gmail import run_pull as gmail_run_pull
from services.drive.sync_drive import DRIVE_SCOPES, start_integrations_drive_sync
from services.calendar.sync_calendar import CALENDAR_SCOPES, start_integrations_calendar_sync
from services import google_oauth, logger
from services.wearable.oauth import (
    FITBIT_SCOPES,
    OURA_SCOPES,
    TokenGrantRejected,
    WITHINGS_SCOPES,
    fitbit_authorization_url,
    fitbit_exchange_code,
    fitbit_revoke_token,
    oura_authorization_url,
    oura_exchange_code,
    token_expiry_from,
    withings_authorization_url,
    withings_exchange_code,
)
from services.wearable.sync_withings import start_integrations_withings_sync

router = APIRouter(prefix="/integrations", tags=["integrations"])
settings = get_settings()

@router.post("/sync-stale")
async def sync_stale(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    threshold = datetime.now(timezone.utc) - timedelta(hours=settings.SYNC_STALE_HOURS)
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.is_active == True,
    ))
    integrations = result.scalars().all()
    triggered: list[dict] = []
    for integ in integrations:
        if integ.last_synced_at and integ.last_synced_at > threshold:
            continue
        if not integ.access_token_encrypted:
            continue

        try:
            if integ.provider == "gmail":
                profiles_result = await db.execute(select(EmailSearchProfile).where(
                    EmailSearchProfile.user_id == current_user.id,
                    EmailSearchProfile.is_active == True,
                ))
                profiles = profiles_result.scalars().all()
                if not profiles:
                    continue
                spawn(gmail_run_pull(
                    str(current_user.id),
                    str(integ.id),
                    integ.access_token_encrypted,
                    integ.refresh_token_encrypted,
                    [p.query for p in profiles],
                ))
            elif integ.provider == "drive":
                access_token, refresh_token = await google_oauth.refresh_integration_credentials(db, integ, DRIVE_SCOPES)
                await start_integrations_drive_sync(str(current_user.id), access_token, refresh_token, db, str(integ.id))
            elif integ.provider == "calendar":
                access_token, refresh_token = await google_oauth.refresh_integration_credentials(db, integ, CALENDAR_SCOPES)
                await start_integrations_calendar_sync(str(current_user.id), access_token, refresh_token, db, str(integ.id))
            else:
                continue
        except IntegrationRevokedError as e:
            logger.integration("sync_stale skipped provider=%s integration=%s: %s", integ.provider, str(integ.id), e)
            continue
        triggered.append({"provider": integ.provider, "integration_id": str(integ.id), "account": integ.account_email})

    if triggered:
        logger.integration("sync_stale user=%s triggered=%d providers=%s", str(current_user.id), len(triggered), [t["provider"] for t in triggered])
    return {"triggered": triggered, "stale_hours": settings.SYNC_STALE_HOURS}

def _oauth_connect(
    provider: str,
    client_id: str,
    auth_url_fn: Callable[[OAuthStart], str],
    user_id: UUID,
    response: Response,
) -> dict:
    if not client_id:
        raise HTTPException(status_code=500, detail=f"{provider.title()} client ID not configured")
    start = begin_oauth(provider, user_id)
    bind_oauth_browser(response, start)
    return {"authorization_url": auth_url_fn(start)}

async def _oauth_callback(
    provider: str,
    code: str,
    state: str,
    request: Request,
    exchange_fn: Callable[[str, str | None], Awaitable[dict]],
    default_scope: str,
    db: AsyncSession,
) -> RedirectResponse:
    try:
        user_id, code_verifier = read_oauth_state(state, provider, oauth_browser_binding(request, provider))
    except ValueError as e:
        logger.integration("%s_callback rejected state: %s", provider, e)
        raise HTTPException(status_code=400, detail="Invalid or expired state")

    try:
        tokens = await exchange_fn(code, code_verifier)
    except (TokenGrantRejected, httpx.HTTPError, ValueError, OSError) as e:
        logger.integration("%s_callback exchange failed user=%s error=%s", provider, str(user_id), e)
        raise HTTPException(status_code=400, detail="Failed to exchange code")

    access = tokens.get("access_token")
    if not access:
        raise HTTPException(status_code=400, detail="No access token received")

    await upsert_integration(db,
        user_id=user_id,
        provider=provider,
        access_token=access,
        refresh_token=tokens.get("refresh_token"),
        token_expiry=token_expiry_from(provider, tokens),
        scope=tokens.get("scope") or default_scope,
    )

    return clear_oauth_binding(RedirectResponse(url=f"{settings.FRONTEND_URL}/integrations?{provider}=connected"), provider)

async def _start_wearable_sync(provider: str, user: User, db: AsyncSession, start_fn: Callable[[str, str], dict]) -> dict:
    integration = await active_integration(db, user.id, provider)
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail=f"{provider.title()} not connected")
    return {"status": "ok", **start_fn(str(user.id), str(integration.id))}

class WearableReading(BaseModel):
    type: str
    value: float
    unit: Optional[str] = None
    timestamp: datetime
    record_metadata: Optional[dict] = None

class WearableSyncPayload(BaseModel):
    source: str
    readings: List[WearableReading]

@router.post("/sync")
async def sync_wearable_data(
    payload: WearableSyncPayload,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    if not payload.readings:
        return {"synced": 0, "source": payload.source}
    recorded_at = datetime.now(timezone.utc)
    doc = await create_generated_document(db,
        user_id=current_user.id,
        document_type="wearable_sync",
        title=f"{payload.source.title()} Wearable Sync",
        extracted_data={
            "document_category": "wearable_sync",
            "document_subcategory": payload.source,
            "document_date": recorded_at.strftime("%Y-%m-%d"),
            "confidence": 1.0,
            "provider": payload.source,
            "raw_summary": f"Synced {len(payload.readings)} readings from {payload.source}.",
            "extracted": {
                **empty_extracted(),
                "metrics": [
                    {
                        "name": reading.type,
                        "value": reading.value,
                        "unit": reading.unit,
                        "date": reading.timestamp.strftime("%Y-%m-%d"),
                    }
                    for reading in payload.readings
                ],
            },
            "_meta": {"source": payload.source, "projection_created": True},
        },
        content_md=f"# {payload.source.title()} Wearable Sync\n\nSynced {len(payload.readings)} readings from {payload.source}.",
        recorded_at=recorded_at,
    )
    await db.flush()

    records = []
    for reading in payload.readings:
        metadata = reading.record_metadata or {}
        metadata["document_id"] = str(doc.id)
        records.append(
            HealthMetric(
                user_id=current_user.id,
                metric_type=reading.type,
                value=reading.value,
                unit=reading.unit,
                source=payload.source,
                source_document_id=doc.id,
                recorded_at=reading.timestamp,
                record_metadata=metadata,
            )
        )

    db.add_all(records)
    await db.commit()

    return {"synced": len(records), "source": payload.source}

@router.get("/fitbit/connect")
async def fitbit_connect(response: Response, current_user: User = Depends(get_current_user)):
    return _oauth_connect("fitbit", settings.FITBIT_CLIENT_ID, fitbit_authorization_url, current_user.id, response)

@router.get("/fitbit/callback")
async def fitbit_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "fitbit", code, state, request, fitbit_exchange_code,
        " ".join(FITBIT_SCOPES),
        db,
    )

@router.post("/fitbit/sync")
async def fitbit_sync(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    return await _start_wearable_sync("fitbit", current_user, db, start_integrations_fitbit_sync)

@router.get("/fitbit/status")
async def fitbit_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    integration = await active_integration(db, current_user.id, "fitbit")
    return {
        "connected": integration is not None,
        "provider": "fitbit",
    }

@router.delete("/fitbit/disconnect")
async def fitbit_disconnect(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    integration = await active_integration(db, current_user.id, "fitbit")
    if integration:
        await disconnect_integration_for_user(db, integration.id, current_user.id, revoke_token=fitbit_revoke_token)
    return {"disconnected": True}

@router.get("/oura/connect")
async def oura_connect(response: Response, current_user: User = Depends(get_current_user)):
    return _oauth_connect("oura", settings.OURA_CLIENT_ID, oura_authorization_url, current_user.id, response)

@router.get("/oura/callback")
async def oura_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "oura", code, state, request, oura_exchange_code,
        " ".join(OURA_SCOPES),
        db,
    )

@router.get("/oura/status")
async def oura_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await active_integration(db, current_user.id, "oura")
    return {"connected": integration is not None}

@router.post("/oura/sync")
async def oura_sync(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db), _rate: None = Depends(RateLimiter("documents"))):
    return await _start_wearable_sync("oura", current_user, db, start_integrations_oura_sync)

@router.delete("/oura/disconnect")
async def oura_disconnect(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await active_integration(db, current_user.id, "oura")
    if integration:
        await disconnect_integration_for_user(db, integration.id, current_user.id)
    return {"disconnected": True}

@router.get("/withings/connect")
async def withings_connect(response: Response, current_user: User = Depends(get_current_user)):
    return _oauth_connect("withings", settings.WITHINGS_CLIENT_ID, withings_authorization_url, current_user.id, response)

@router.get("/withings/callback")
async def withings_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "withings", code, state, request, withings_exchange_code,
        WITHINGS_SCOPES.replace(",", " "),
        db,
    )

@router.get("/withings/status")
async def withings_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await active_integration(db, current_user.id, "withings")
    return {"connected": integration is not None}

@router.post("/withings/sync")
async def withings_sync(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db), _rate: None = Depends(RateLimiter("documents"))):
    return await _start_wearable_sync("withings", current_user, db, start_integrations_withings_sync)

@router.delete("/withings/disconnect")
async def withings_disconnect(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await active_integration(db, current_user.id, "withings")
    if integration:
        await disconnect_integration_for_user(db, integration.id, current_user.id)
    return {"disconnected": True}
