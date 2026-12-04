import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services import logger

from db.database import get_db
from core.config import get_settings
from routers.auth import get_current_user, RateLimiter
from models.user import User
from models.integration import EmailSearchProfile, EmailArchive
from services import google_oauth
from services.document_ingest import ingest_document_bytes
from services.gmail.sync_gmail import GMAIL_SCOPES, run_pull
from services.integration_helpers import (
    active_integration,
    disconnect_integration_for_user,
    get_user_integration,
    integration_status,
    oauth_browser_binding,
)
from services.boss_conversations import start_boss_conversation

router = APIRouter(prefix="/integrations/gmail", tags=["gmail"])

@router.get("/connect")
async def gmail_connect(response: Response, current_user: User = Depends(get_current_user)):
    return google_oauth.start_authorization("gmail", GMAIL_SCOPES, get_settings().GMAIL_REDIRECT_URI, current_user.id, response)

@router.get("/callback")
async def gmail_callback(request: Request, code: str, state: str, db: AsyncSession = Depends(get_db)):
    return await google_oauth.handle_callback(
        db,
        provider="gmail",
        scopes=GMAIL_SCOPES,
        redirect_uri=get_settings().GMAIL_REDIRECT_URI,
        code=code,
        state=state,
        binding=oauth_browser_binding(request, "gmail"),
        on_first_connect=lambda db, user_id: start_boss_conversation(db, user_id, "gmail"),
    )

@router.post("/setup-chat")
async def gmail_setup_chat(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not await active_integration(db, current_user.id, "gmail"):
        raise HTTPException(status_code=400, detail="Gmail not connected")

    conversation_id = await start_boss_conversation(db, current_user.id, "gmail")
    if not conversation_id:
        raise HTTPException(status_code=500, detail="Setup chat failed")
    return {"conversation_id": conversation_id}

@router.get("/status")
async def gmail_status(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await integration_status(db, current_user.id, "gmail")

@router.delete("/disconnect/{integration_id}")
async def gmail_disconnect(integration_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    integration = await disconnect_integration_for_user(
        db,
        integration_id,
        current_user.id,
        revoke_token=google_oauth.revoke_google_token,
    )
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    logger.integration("gmail_disconnect id=%s email=%s", str(integration_id), integration.account_email)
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
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A Gmail search with this query already exists") from e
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
    integration = await get_user_integration(db, integration_id, current_user.id, active=True)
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