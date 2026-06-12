import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services import logger

from db.database import get_db
from core.config import get_settings
from core.security import decrypt_token
from routers.auth import get_current_user, RateLimiter
from models.user import User
from models.integration import UserIntegration, EmailSearchProfile, EmailArchive
from services import google_oauth
from services.document_ingest import ingest_document_bytes
from services.gmail.sync_gmail import GMAIL_SCOPES, run_pull
from services.integration_helpers import upsert_integration, disconnect_integration
from services.boss_conversations import start_boss_conversation

router = APIRouter(prefix="/integrations/gmail", tags=["gmail"])

@router.get("/connect")
async def gmail_connect(current_user: User = Depends(get_current_user)):
    settings = get_settings()
    auth_url, _ = google_oauth.get_authorization_url(GMAIL_SCOPES,
        state=str(current_user.id),
        redirect_uri=settings.GMAIL_REDIRECT_URI,
    )
    return {"authorization_url": auth_url}

@router.get("/callback")
async def gmail_callback(code: str, state: str, db: AsyncSession = Depends(get_db)):
    logger.integration("gmail_callback hit state=%s code_present=%s", state, bool(code))
    settings = get_settings()
    result = google_oauth.exchange_code_safe(GMAIL_SCOPES, settings.GMAIL_REDIRECT_URI, code, state=state)
    if result.error:
        logger.integration("gmail_callback FAILED — error=%s scope_changed=%s state=%s", result.error, result.is_scope_changed, state)
        if result.is_scope_changed:
            logger.integration("gmail_callback scope changed — revoking old tokens for state=%s", state)
            user_id = uuid.UUID(state)
            old_result = await db.execute(select(UserIntegration).where(
                UserIntegration.user_id == user_id,
                UserIntegration.provider == "gmail",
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
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'gmail-reconnect'}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?gmail=reconnect';
    }}
}})();
</script>
</body></html>""", status_code=200)
        raise HTTPException(status_code=400, detail=f"OAuth failed: {result.error}")

    user_id = uuid.UUID(state)
    account_email = await google_oauth.fetch_google_email(result.credentials.token)
    logger.integration("gmail_callback email=%s user=%s", account_email, str(user_id))
    await upsert_integration(db,
        user_id=user_id,
        provider="gmail",
        access_token=result.credentials.token,
        refresh_token=result.credentials.refresh_token,
        token_expiry=result.credentials.expiry.replace(tzinfo=timezone.utc) if result.credentials.expiry else None,
        scope=" ".join(result.credentials.scopes) if result.credentials.scopes else None,
        account_email=account_email,
    )

    active_result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == user_id,
        UserIntegration.provider == "gmail",
        UserIntegration.is_active == True,
    ))
    gmail_count = len(active_result.scalars().all())

    setup_conversation_id = None
    if gmail_count == 1:
        setup_conversation_id = await start_boss_conversation(db, user_id, "gmail")

    frontend = settings.FRONTEND_URL
    conv_param = f"&conversation_id={setup_conversation_id}" if setup_conversation_id else ""
    conv_js = f"'{setup_conversation_id}'" if setup_conversation_id else "null"
    return HTMLResponse(content=f"""<!DOCTYPE html>
<html><head><title>Gmail Connected</title></head><body>
<p>Gmail connected. This window will close shortly.</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        try {{ window.opener.postMessage({{source: 'lifespan', event: 'gmail-connected', conversation_id: {conv_js}}}, '*'); }} catch(e) {{}}
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = '{frontend}/integrations?gmail=connected{conv_param}';
    }}
}})();
</script>
</body></html>""", status_code=200)

@router.post("/setup-chat")
async def gmail_setup_chat(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "gmail",
        UserIntegration.is_active == True,
    ))
    if not result.first():
        raise HTTPException(status_code=400, detail="Gmail not connected")

    conversation_id = await start_boss_conversation(db, current_user.id, "gmail")
    if not conversation_id:
        raise HTTPException(status_code=500, detail="Setup chat failed")
    return {"conversation_id": conversation_id}

@router.get("/status")
async def gmail_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.user_id == current_user.id,
        UserIntegration.provider == "gmail",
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
async def gmail_disconnect(integration_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.id == integration_id,
        UserIntegration.user_id == current_user.id,
    ))
    integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    logger.integration("gmail_disconnect id=%s email=%s", str(integration_id), integration.account_email)
    if integration.access_token_encrypted:
        access_token = decrypt_token(integration.access_token_encrypted)
        revoked = await google_oauth.revoke_google_token(access_token)
        logger.integration("gmail_disconnect google revoke result=%s", revoked)

    await disconnect_integration(db, integration_id)
    return {"status": "disconnected"}

@router.get("/search-profiles")
async def list_search_profiles(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(EmailSearchProfile).where(EmailSearchProfile.user_id == current_user.id))
    return result.scalars().all()

@router.post("/search-profiles")
async def create_search_profile(data: dict, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = EmailSearchProfile(
        user_id=current_user.id,
        display_name=data.get("display_name", ""),
        query=data.get("query", ""),
        is_active=data.get("is_active", True),
    )
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return profile

@router.delete("/search-profiles/{profile_id}")
async def delete_search_profile(profile_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(EmailSearchProfile).where(
        EmailSearchProfile.id == profile_id,
        EmailSearchProfile.user_id == current_user.id,
    ))
    profile = result.scalar_one_or_none()
    if not profile:
        raise HTTPException(status_code=404, detail="Not found")
    await db.delete(profile)
    await db.commit()
    return {"status": "deleted"}

@router.post("/sync/{integration_id}")
async def gmail_sync(
    integration_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    since_date: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    result = await db.execute(select(UserIntegration).where(
        UserIntegration.id == integration_id,
        UserIntegration.user_id == current_user.id,
        UserIntegration.is_active == True,
    ))
    integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=400, detail="Gmail integration not found")

    profiles_result = await db.execute(select(EmailSearchProfile).where(
        EmailSearchProfile.user_id == current_user.id,
        EmailSearchProfile.is_active == True,
    ))
    profiles = profiles_result.scalars().all()
    if not profiles:
        raise HTTPException(status_code=400, detail="No search profiles")

    parsed_since = None
    lookback_days = get_settings().GMAIL_DEFAULT_LOOKBACK_DAYS
    if since_date:
        try:
            parsed_since = datetime.strptime(since_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            lookback_days = None
        except ValueError:
            raise HTTPException(status_code=400, detail="since_date must be YYYY-MM-DD")

    background_tasks.add_task(
        run_pull,
        str(current_user.id),
        str(integration.id),
        integration.access_token_encrypted,
        integration.refresh_token_encrypted,
        [p.query for p in profiles],
        parsed_since,
        lookback_days,
    )
    return {"status": "sync_started", "profiles": len(profiles), "lookback_days": lookback_days}

@router.get("/emails")
async def list_emails(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(EmailArchive).where(EmailArchive.user_id == current_user.id).order_by(EmailArchive.date.desc())
    )
    return result.scalars().all()

@router.post("/emails/{email_id}/process")
async def process_email(
    email_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    result = await db.execute(select(EmailArchive).where(
        EmailArchive.id == email_id,
        EmailArchive.user_id == current_user.id,
    ))
    email = result.scalar_one_or_none()
    if not email:
        raise HTTPException(status_code=404, detail="Email not found")

    doc = await ingest_document_bytes(db,
        user_id=str(current_user.id),
        content=email.markdown.encode("utf-8"),
        filename=f"{email.subject[:80] or 'email'}.md",
        notes=f"Email from {email.from_address}: {email.subject}",
        recorded_at=email.date or datetime.now(timezone.utc),
        full_name=current_user.full_name,
    )

    if doc:
        email.ai_extracted = doc.extracted_data or {}
    email.ai_processed_at = datetime.now(timezone.utc)

    await db.commit()
    await db.refresh(email)

    extracted = email.ai_extracted or {}
    return {"status": "processed", "category": extracted.get("document_category"), "extracted": extracted}
