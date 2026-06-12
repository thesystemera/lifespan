import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from google.oauth2.credentials import Credentials as GoogleCreds
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from core.config import get_settings
from core.security import encrypt_token, decrypt_token
from routers.auth import get_current_user
from models.user import User
from models.document import HealthDocument
from models.integration import UserIntegration, DriveSearchProfile
from services import google_oauth
from services import logger
from services.drive.client_drive import DriveClient
from services.drive.sync_drive import start_integrations_drive_sync, DRIVE_SCOPES
from services.integration_helpers import upsert_integration, disconnect_integration
from services.boss_conversations import start_boss_conversation

router = APIRouter(prefix="/integrations/drive", tags=["drive"])

@router.get("/connect")
async def drive_connect(current_user: User = Depends(get_current_user)):
    settings = get_settings()
    auth_url, _ = google_oauth.get_authorization_url(DRIVE_SCOPES,
        state=f"drive:{current_user.id}",
        redirect_uri=settings.DRIVE_REDIRECT_URI,
    )
    return {"authorization_url": auth_url}

@router.get("/callback")
async def drive_callback(code: str, state: str, db: AsyncSession = Depends(get_db)):
    logger.integration("drive_callback hit state=%s code_present=%s", state, bool(code))
    settings = get_settings()
    result = google_oauth.exchange_code_safe(DRIVE_SCOPES, settings.DRIVE_REDIRECT_URI, code, state=state)
    if result.error:
        logger.integration("drive_callback FAILED — error=%s scope_changed=%s state=%s", result.error, result.is_scope_changed, state)
        if result.is_scope_changed:
            logger.integration("drive_callback scope changed — revoking old tokens for state=%s", state)
            user_id = uuid.UUID(state.removeprefix("drive:"))
            old_result = await db.execute(select(UserIntegration).where(
                UserIntegration.user_id == user_id,
                UserIntegration.provider == "drive",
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
<html><head><title>Reconnecting…</title></head><body>
<p>Authorization updated. This window will close shortly.</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'drive-reconnect'}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?drive=reconnect';
    }}
}})();
</script>
</body></html>""", status_code=200)
        raise HTTPException(status_code=400, detail=f"Drive OAuth failed: {result.error}")

    user_id = uuid.UUID(state.removeprefix("drive:"))
    account_email = await google_oauth.fetch_google_email(result.credentials.token)
    logger.integration("drive_callback email=%s user=%s", account_email, str(user_id))
    await upsert_integration(db,
        user_id=user_id,
        provider="drive",
        access_token=result.credentials.token,
        refresh_token=result.credentials.refresh_token,
        token_expiry=result.credentials.expiry.replace(tzinfo=timezone.utc) if result.credentials.expiry else None,
        scope=" ".join(result.credentials.scopes) if result.credentials.scopes else None,
        account_email=account_email,
    )

    active_result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == user_id,
        UserIntegration.provider == "drive",
        UserIntegration.is_active == True,
    ))
    drive_count = len(active_result.scalars().all())
    setup_conversation_id = None
    if drive_count == 1:
        setup_conversation_id = await start_boss_conversation(db, user_id, "drive")

    frontend = settings.FRONTEND_URL
    conv_param = f"&conversation_id={setup_conversation_id}" if setup_conversation_id else ""
    conv_js = f"'{setup_conversation_id}'" if setup_conversation_id else "null"
    return HTMLResponse(content=f"""<!DOCTYPE html>
<html><head><title>Drive Connected</title></head><body>
<p>Drive connected. This window will close shortly.</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'drive-connected', conversation_id: {conv_js}}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?drive=connected{conv_param}';
    }}
}})();
</script>
</body></html>""", status_code=200)

@router.post("/setup-chat")
async def drive_setup_chat(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "drive",
        UserIntegration.is_active == True,
    ))
    if not result.first():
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
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == current_user.id,
            UserIntegration.provider == "drive",
            UserIntegration.is_active == True,
        ).order_by(UserIntegration.connected_at.desc())
    )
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
async def drive_disconnect(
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

    logger.integration("drive_disconnect id=%s email=%s", str(integration_id), integration.account_email)
    if integration.access_token_encrypted:
        access_token = decrypt_token(integration.access_token_encrypted)
        revoked = await google_oauth.revoke_google_token(access_token)
        logger.integration("drive_disconnect google revoke result=%s", revoked)

    await disconnect_integration(db, integration_id)
    return {"status": "disconnected"}

@router.post("/sync/{integration_id}")
async def drive_sync(
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.id == integration_id,
            UserIntegration.user_id == current_user.id,
            UserIntegration.is_active == True,
        )
    )
    integration = result.scalar_one_or_none()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Drive integration not found")

    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None

    if integration.token_expiry and integration.token_expiry < datetime.now(timezone.utc) and refresh_token:
        creds = google_oauth.refresh_credentials(DRIVE_SCOPES, refresh_token)
        if creds and creds.token:
            access_token = creds.token
            integration.access_token_encrypted = encrypt_token(creds.token)
            if creds.refresh_token:
                integration.refresh_token_encrypted = encrypt_token(creds.refresh_token)
            integration.token_expiry = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
            await db.commit()

    sync_result = await start_integrations_drive_sync(str(current_user.id), access_token, refresh_token, db, str(integration.id))
    return {"status": "ok", **sync_result}

def _drive_creds(integration: UserIntegration) -> GoogleCreds:
    settings = get_settings()
    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None
    return GoogleCreds(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=DRIVE_SCOPES,
    )

async def _get_active_drive(current_user: User, db: AsyncSession) -> UserIntegration:
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "drive",
        UserIntegration.is_active == True,
    ).order_by(UserIntegration.connected_at.desc()))
    integration = result.scalars().first()
    if not integration or not integration.access_token_encrypted:
        raise HTTPException(status_code=400, detail="Drive not connected")
    return integration

@router.get("/search-profiles")
async def list_drive_profiles(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DriveSearchProfile).where(DriveSearchProfile.user_id == current_user.id))
    return result.scalars().all()

@router.post("/search-profiles")
async def create_drive_profile(data: dict, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = DriveSearchProfile(
        user_id=current_user.id,
        display_name=data.get("display_name") or data.get("query", ""),
        query=data.get("query", ""),
        folder_id=data.get("folder_id"),
        folder_name=data.get("folder_name"),
        full_text=bool(data.get("full_text", False)),
        is_active=data.get("is_active", True),
    )
    db.add(profile)
    await db.commit()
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
    client = DriveClient(_drive_creds(integration))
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
            HealthDocument.extracted_data["_drive_file_id"].astext.isnot(None),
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
