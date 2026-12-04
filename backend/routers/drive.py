import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from core.config import get_settings
from routers.auth import get_current_user
from models.user import User
from models.document import HealthDocument
from models.integration import DriveSearchProfile
from services import google_oauth
from services import logger
from services.drive.client_drive import DriveClient
from services.drive.sync_drive import start_integrations_drive_sync, DRIVE_SCOPES
from services.integration_helpers import (
    active_integration,
    disconnect_integration_for_user,
    get_user_integration,
    integration_status,
    oauth_browser_binding,
)
from services.boss_conversations import start_boss_conversation

router = APIRouter(prefix="/integrations/drive", tags=["drive"])

@router.get("/connect")
async def drive_connect(response: Response, current_user: User = Depends(get_current_user)):
    return google_oauth.start_authorization("drive", DRIVE_SCOPES, get_settings().DRIVE_REDIRECT_URI, current_user.id, response)

@router.get("/callback")
async def drive_callback(request: Request, code: str, state: str, db: AsyncSession = Depends(get_db)):
    return await google_oauth.handle_callback(
        db,
        provider="drive",
        scopes=DRIVE_SCOPES,
        redirect_uri=get_settings().DRIVE_REDIRECT_URI,
        code=code,
        state=state,
        binding=oauth_browser_binding(request, "drive"),
        error_prefix="Drive OAuth failed",
        on_first_connect=lambda db, user_id: start_boss_conversation(db, user_id, "drive"),
    )

@router.post("/setup-chat")
async def drive_setup_chat(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not await active_integration(db, current_user.id, "drive"):
        raise HTTPException(status_code=400, detail="Drive not connected")
    conversation_id = await start_boss_conversation(db, current_user.id, "drive")
    if not conversation_id:
        raise HTTPException(status_code=500, detail="Setup chat failed")
    return {"conversation_id": conversation_id}


@router.get("/status")
async def drive_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await integration_status(db, current_user.id, "drive")

@router.delete("/disconnect/{integration_id}")
async def drive_disconnect(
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

    logger.integration("drive_disconnect id=%s email=%s", str(integration_id), integration.account_email)
    return {"status": "disconnected"}

@router.post("/sync/{integration_id}")
async def drive_sync(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    integration = await get_user_integration(db, integration_id, current_user.id, active=True)
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Drive integration not found")

    access_token, refresh_token = await google_oauth.fresh_tokens_or_409(db, integration, DRIVE_SCOPES)

    sync_result = await start_integrations_drive_sync(str(current_user.id), access_token, refresh_token, db, str(integration.id))
    return {"status": "ok", **sync_result}

async def _get_active_drive(current_user: User, db: AsyncSession):
    integration = await active_integration(db, current_user.id, "drive")
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Drive not connected")
    return integration

@router.get("/search-profiles")
async def list_drive_profiles(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DriveSearchProfile).where(DriveSearchProfile.user_id == current_user.id))
    return result.scalars().all()

@router.post("/search-profiles")
async def create_drive_profile(data: dict, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    duplicate_detail = "A Drive search with this query and folder already exists"
    query = data.get("query", "")
    folder_id = data.get("folder_id") or None
    duplicate = await db.execute(select(DriveSearchProfile.id).where(
        DriveSearchProfile.user_id == current_user.id,
        DriveSearchProfile.query == query,
        DriveSearchProfile.folder_id.is_not_distinct_from(folder_id),
    ))
    if duplicate.first():
        raise HTTPException(status_code=409, detail=duplicate_detail)
    profile = DriveSearchProfile(
        user_id=current_user.id,
        display_name=data.get("display_name") or query,
        query=query,
        folder_id=folder_id,
        folder_name=data.get("folder_name"),
        full_text=bool(data.get("full_text", False)),
        is_active=data.get("is_active", True),
    )
    db.add(profile)
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=duplicate_detail) from e
    await db.refresh(profile)
    return profile

@router.delete("/search-profiles/{profile_id}")
async def delete_drive_profile(profile_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DriveSearchProfile).where(
        DriveSearchProfile.id == profile_id,
        DriveSearchProfile.user_id == current_user.id,
    ))
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Not found")
    await db.delete(profile)
    await db.commit()
    return {"status": "deleted"}

@router.get("/folders")
async def list_drive_folders(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await _get_active_drive(current_user, db)
    access_token, refresh_token = await google_oauth.fresh_tokens_or_409(db, integration, DRIVE_SCOPES)
    credentials = google_oauth.credentials_from_tokens(access_token, refresh_token, DRIVE_SCOPES)
    client = DriveClient(credentials)
    try:
        folders = await client.list_folders(page_size=100)
        return [{"id": f["id"], "name": f["name"]} for f in folders]
    finally:
        await client.close()

@router.get("/files")
async def list_drive_files(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == current_user.id,
            HealthDocument.external_id.startswith("drive:"),
        ).order_by(HealthDocument.recorded_at.desc()).limit(100)
    )
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "file_key": r.file_key,
            "document_type": r.document_type,
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "raw_notes": r.raw_notes,
        }
        for r in rows
    ]
