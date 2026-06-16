import asyncio
from datetime import datetime, timezone, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from core.security import encrypt_token, decrypt_token
from db.database import get_db
from models.health_record import HealthMetric
from models.integration import UserIntegration
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.wearable.sync_fitbit import start_integrations_fitbit_sync
from services.document_ingest import create_generated_document
from services.integration_helpers import upsert_integration, disconnect_integration
from services.wearable.sync_oura import start_integrations_oura_sync
from services.gmail.sync_gmail import run_pull as gmail_run_pull
from services.drive.sync_drive import start_integrations_drive_sync
from services.calendar.sync_calendar import start_integrations_calendar_sync
from models.integration import EmailSearchProfile
from services import logger
from services.wearable.oauth import fitbit_authorization_url as fitbit_auth_url
from services.wearable.oauth import fitbit_exchange_code as fitbit_exchange
from services.wearable.oauth import fitbit_refresh_token as fitbit_refresh_token
from services.wearable.oauth import fitbit_revoke_token as fitbit_revoke
from services.wearable.oauth import oura_authorization_url as oura_auth_url
from services.wearable.oauth import oura_exchange_code as oura_exchange
from services.wearable.oauth import withings_authorization_url as withings_auth_url
from services.wearable.oauth import withings_exchange_code as withings_exchange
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
            triggered.append({"provider": "gmail", "integration_id": str(integ.id), "account": integ.account_email})

        elif integ.provider == "drive":
            access_token = decrypt_token(integ.access_token_encrypted)
            refresh_token = decrypt_token(integ.refresh_token_encrypted) if integ.refresh_token_encrypted else None
            await start_integrations_drive_sync(str(current_user.id), access_token, refresh_token, db, str(integ.id))
            triggered.append({"provider": "drive", "integration_id": str(integ.id), "account": integ.account_email})

        elif integ.provider == "calendar":
            access_token = decrypt_token(integ.access_token_encrypted)
            refresh_token = decrypt_token(integ.refresh_token_encrypted) if integ.refresh_token_encrypted else None
            await start_integrations_calendar_sync(str(current_user.id), access_token, refresh_token, db, str(integ.id))
            triggered.append({"provider": "calendar", "integration_id": str(integ.id), "account": integ.account_email})

    if triggered:
        logger.integration("sync_stale user=%s triggered=%d providers=%s", str(current_user.id), len(triggered), [t["provider"] for t in triggered])
    return {"triggered": triggered, "stale_hours": settings.SYNC_STALE_HOURS}

def _oauth_connect(client_id: str, label: str, auth_url_fn) -> dict:
    if not client_id:
        raise HTTPException(status_code=500, detail=f"{label} client ID not configured")
    auth_url, state, code_verifier = auth_url_fn()
    encrypted = encrypt_token(f"{state}:::{code_verifier}")
    return {"authorization_url": auth_url, "state": encrypted}

async def _oauth_callback(
    provider: str,
    code: str,
    state: str,
    exchange_fn,
    scope: str,
    user_id,
    db: AsyncSession,
    redirect_suffix: str = "",
    default_expires: int = 86400,
) -> RedirectResponse:
    try:
        decrypted = decrypt_token(state)
        _, code_verifier = decrypted.split(":::", 1)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid state")

    try:
        tokens = await exchange_fn(code, code_verifier)
    except (ValueError, RuntimeError, OSError):
        raise HTTPException(status_code=400, detail="Failed to exchange code")

    access = tokens.get("access_token")
    refresh = tokens.get("refresh_token")
    expires_sec = tokens.get("expires_in", default_expires)

    if not access:
        raise HTTPException(status_code=400, detail="No access token received")

    existing_result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == user_id,
        UserIntegration.provider == provider,
        UserIntegration.is_active == True,
    ))
    for old in existing_result.scalars().all():
        old.is_active = False
        old.access_token_encrypted = None
        old.refresh_token_encrypted = None
    await upsert_integration(db,
        user_id=user_id,
        provider=provider,
        access_token=access,
        refresh_token=refresh,
        token_expiry=datetime.now(timezone.utc) + timedelta(seconds=expires_sec),
        scope=scope,
    )

    return RedirectResponse(url=f"{settings.FRONTEND_URL}{redirect_suffix}")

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
                "metrics": [
                    {
                        "name": reading.type,
                        "value": reading.value,
                        "unit": reading.unit,
                        "date": reading.timestamp.strftime("%Y-%m-%d"),
                    }
                    for reading in payload.readings
                ],
                "supplements": [],
                "medications": [],
                "diagnoses": [],
                "appointments": [],
                "recommendations": [],
                "contacts": [],
                "orders": [],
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

    if records:
        db.add_all(records)
        await db.commit()

    return {"synced": len(records), "source": payload.source}

@router.get("/fitbit/connect")
async def fitbit_connect(_current_user: User = Depends(get_current_user)):
    return _oauth_connect(settings.FITBIT_CLIENT_ID, "Fitbit", fitbit_auth_url)

@router.get("/fitbit/callback")
async def fitbit_callback(
    code: str = Query(...),
    state: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "fitbit", code, state, fitbit_exchange,
        "activity heartrate sleep nutrition weight profile",
        current_user.id, db,
        redirect_suffix="/integrations?fitbit=connected",
        default_expires=28800,
    )

@router.post("/fitbit/sync")
async def fitbit_sync(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == current_user.id,
            UserIntegration.provider == "fitbit",
            UserIntegration.is_active == True,
        )
    )
    integration = result.scalar_one_or_none()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Fitbit not connected")

    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None

    if integration.token_expiry and integration.token_expiry < datetime.now(timezone.utc) and refresh_token:
        try:
            new_tokens = await fitbit_refresh_token(refresh_token)
            access_token = new_tokens["access_token"]
            integration.access_token_encrypted = encrypt_token(access_token)
            if new_tokens.get("refresh_token"):
                integration.refresh_token_encrypted = encrypt_token(new_tokens["refresh_token"])
            integration.token_expiry = datetime.now(timezone.utc) + timedelta(seconds=new_tokens.get("expires_in", 28800))
            await db.commit()
        except (ValueError, RuntimeError, OSError, KeyError):
            raise HTTPException(status_code=400, detail="Failed to refresh Fitbit token — re-connect required")

    result = start_integrations_fitbit_sync(str(current_user.id), access_token, refresh_token or "", db)
    return {"status": "ok", **result}

@router.get("/fitbit/status")
async def fitbit_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == current_user.id,
            UserIntegration.provider == "fitbit",
        )
    )
    integration = result.scalar_one_or_none()
    return {
        "connected": bool(integration and integration.is_active),
        "provider": "fitbit",
    }

@router.delete("/fitbit/disconnect")
async def fitbit_disconnect(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "fitbit",
    ))
    integration = result.scalar_one_or_none()
    if integration and integration.access_token_encrypted:
        try:
            await fitbit_revoke(decrypt_token(integration.access_token_encrypted))
        except (OSError, RuntimeError, ValueError):
            pass
    if integration:
        await disconnect_integration(db, integration.id)
    return {"disconnected": True}

@router.get("/oura/connect")
async def oura_connect(_current_user: User = Depends(get_current_user)):
    return _oauth_connect(settings.OURA_CLIENT_ID, "Oura", oura_auth_url)

@router.get("/oura/callback")
async def oura_callback(
    code: str = Query(...),
    state: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "oura", code, state, oura_exchange,
        "daily heartrate personal session workout tag",
        current_user.id, db,
        redirect_suffix="?oura=connected",
    )

@router.get("/oura/status")
async def oura_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == current_user.id,
            UserIntegration.provider == "oura",
        )
    )
    integration = result.scalar_one_or_none()
    return {"connected": bool(integration and integration.is_active)}

@router.post("/oura/sync")
async def oura_sync(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db), _rate: None = Depends(RateLimiter("documents"))):
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == current_user.id,
            UserIntegration.provider == "oura",
            UserIntegration.is_active == True,
        )
    )
    integration = result.scalar_one_or_none()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Oura not connected")

    access_token = decrypt_token(integration.access_token_encrypted)
    result = start_integrations_oura_sync(str(current_user.id), access_token, db)
    return {"status": "ok", **result}

@router.delete("/oura/disconnect")
async def oura_disconnect(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "oura",
    ))
    integration = result.scalar_one_or_none()
    if integration:
        await disconnect_integration(db, integration.id)
    return {"disconnected": True}

@router.get("/withings/connect")
async def withings_connect(_current_user: User = Depends(get_current_user)):
    return _oauth_connect(settings.WITHINGS_CLIENT_ID, "Withings", withings_auth_url)

@router.get("/withings/callback")
async def withings_callback(
    code: str = Query(...),
    state: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _oauth_callback(
        "withings", code, state, withings_exchange,
        "user.metrics user.activity user.sleepevents",
        current_user.id, db,
        redirect_suffix="?withings=connected",
    )

@router.get("/withings/status")
async def withings_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id, UserIntegration.provider == "withings"))
    integration = result.scalar_one_or_none()
    return {"connected": bool(integration and integration.is_active)}

@router.post("/withings/sync")
async def withings_sync(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db), _rate: None = Depends(RateLimiter("documents"))):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id, UserIntegration.provider == "withings",
        UserIntegration.is_active == True))
    integration = result.scalar_one_or_none()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Withings not connected")
    access_token = decrypt_token(integration.access_token_encrypted)
    result = start_integrations_withings_sync(str(current_user.id), access_token, db)
    return {"status": "ok", **result}

@router.delete("/withings/disconnect")
async def withings_disconnect(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "withings",
    ))
    integration = result.scalar_one_or_none()
    if integration:
        await disconnect_integration(db, integration.id)
    return {"disconnected": True}
