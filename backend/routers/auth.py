import asyncio
import mimetypes
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status, UploadFile, File
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, ConfigDict, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.document_filesystem import UPLOADS_URL_PREFIX
from core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_password_hash,
    TokenData,
    new_token_id,
    normalise_email,
    verify_password_constant_time,
)
from core.rate_limit import check_rate_limit, check_auth_rate_limit, client_ip
from core.user_time import user_time_context, valid_timezone_name
from core.ws_tickets import create_ticket
from db.database import get_db
from models.session import UserSession
from models.user import User
from services import logger, storage_service
from services.health_utils import clean_text

router = APIRouter(prefix="/auth", tags=["auth"])
uploads_router = APIRouter(prefix="/uploads", tags=["uploads"])
settings = get_settings()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

class UserCreate(BaseModel):
    email: EmailStr
    password: str
    full_name: Optional[str] = None
    timezone: Optional[str] = None
    locale: Optional[str] = None
    country_code: Optional[str] = None
    region: Optional[str] = None
    city: Optional[str] = None
    location_label: Optional[str] = None
    invite_code: str = ""

class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    email: str
    full_name: Optional[str] = None
    profile_picture_url: Optional[str] = None
    timezone: Optional[str] = None
    locale: Optional[str] = None
    country_code: Optional[str] = None
    region: Optional[str] = None
    city: Optional[str] = None
    location_label: Optional[str] = None
    tier: str = "free"

    @field_validator("tier", mode="before")
    @classmethod
    def coerce_tier(cls, v):
        return v or "free"

class ProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    timezone: Optional[str] = None
    locale: Optional[str] = None
    country_code: Optional[str] = None
    region: Optional[str] = None
    city: Optional[str] = None
    location_label: Optional[str] = None

def _clean_text(value: Optional[str], max_len: int = 160) -> Optional[str]:
    if value is None:
        return None
    return clean_text(value, max_len) or None

def _clean_country_code(value: Optional[str]) -> Optional[str]:
    value = _clean_text(value, 2)
    return value.upper() if value and len(value) == 2 else None

def _clean_timezone(value: Optional[str]) -> Optional[str]:
    value = _clean_text(value, 80)
    if value is None:
        return None
    clean = valid_timezone_name(value)
    if clean is None:
        raise HTTPException(status_code=400, detail="Invalid timezone")
    return clean

def _apply_profile_update(user: User, data: UserCreate | ProfileUpdate) -> None:
    if data.full_name is not None:
        user.full_name = _clean_text(data.full_name)
    if data.timezone is not None:
        user.timezone = _clean_timezone(data.timezone)
    if data.locale is not None:
        user.locale = _clean_text(data.locale, 32)
    if data.country_code is not None:
        user.country_code = _clean_country_code(data.country_code)
    if data.region is not None:
        user.region = _clean_text(data.region)
    if data.city is not None:
        user.city = _clean_text(data.city)
    if data.location_label is not None:
        user.location_label = _clean_text(data.location_label)

class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"

class RefreshRequest(BaseModel):
    refresh_token: str

def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )

async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    token_data = decode_token(token)
    if token_data is None or token_data.user_id is None or token_data.token_type != "access":
        raise _unauthorized("Could not validate credentials")

    result = await db.execute(select(User).where(User.id == token_data.user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.token_version or token_data.token_version != user.token_version:
        raise _unauthorized("Could not validate credentials")
    return user

class RateLimiter:
    def __init__(self, limit_key: str):
        self.limit_key = limit_key

    async def __call__(self, user: User = Depends(get_current_user)):
        await check_rate_limit(str(user.id), user.tier, self.limit_key, user.email or "")

async def auth_rate_limit(request: Request):
    await check_auth_rate_limit(client_ip(request), "login")

async def refresh_rate_limit(request: Request):
    await check_auth_rate_limit(client_ip(request), "refresh")

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

def _issue_tokens(user: User, session: UserSession) -> dict:
    now = _utcnow()
    session.refresh_jti = new_token_id()
    session.last_used_at = now
    session.expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    return {
        "access_token": create_access_token(str(user.id), user.token_version, str(session.id)),
        "refresh_token": create_refresh_token(
            str(user.id), user.token_version, str(session.id), session.refresh_jti, session.expires_at,
        ),
        "token_type": "bearer",
    }

async def _session_from_refresh_token(db: AsyncSession, refresh_token: str, *, lock: bool) -> tuple[UserSession, TokenData] | None:
    token_data = decode_token(refresh_token)
    if token_data is None or token_data.token_type != "refresh" or not token_data.session_id or not token_data.jti:
        return None
    try:
        session_id = uuid.UUID(token_data.session_id)
    except ValueError:
        return None
    query = select(UserSession).where(UserSession.id == session_id)
    if lock:
        query = query.with_for_update()
    session = (await db.execute(query)).scalar_one_or_none()
    if session is None or str(session.user_id) != token_data.user_id:
        return None
    return session, token_data

async def _find_user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(func.lower(User.email) == email))
    return result.scalar_one_or_none()

@router.get("/signup-options")
async def signup_options():
    return {
        "registration_enabled": settings.REGISTRATION_ENABLED,
        "invite_required": bool(settings.INVITE_CODE),
    }

@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(
    user_in: UserCreate,
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(auth_rate_limit),
):
    if not settings.REGISTRATION_ENABLED:
        raise HTTPException(status_code=403, detail="Registration is currently disabled")
    if settings.INVITE_CODE and not secrets.compare_digest(user_in.invite_code.strip(), settings.INVITE_CODE):
        raise HTTPException(status_code=400, detail="Invalid invite code")

    email = normalise_email(str(user_in.email))
    if await _find_user_by_email(db, email):
        raise HTTPException(status_code=400, detail="Email already registered")

    user = User(
        email=email,
        password_hash=await asyncio.to_thread(get_password_hash, user_in.password),
        token_version=new_token_id(),
    )
    _apply_profile_update(user, user_in)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user

@router.post("/login", response_model=TokenPair)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(auth_rate_limit),
):
    user = await _find_user_by_email(db, normalise_email(form_data.username))
    password_ok = await asyncio.to_thread(
        verify_password_constant_time, form_data.password, user.password_hash if user else None,
    )
    if not user or not password_ok:
        raise HTTPException(status_code=400, detail="Incorrect email or password")

    if not user.token_version:
        user.token_version = new_token_id()

    now = _utcnow()
    await db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            or_(UserSession.expires_at <= now, UserSession.revoked_at.is_not(None)),
        )
    )
    session = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
    )
    tokens = _issue_tokens(user, session)
    db.add(session)
    await db.commit()
    return tokens

@router.post("/refresh", response_model=TokenPair)
async def refresh(
    data: RefreshRequest,
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(refresh_rate_limit),
):
    found = await _session_from_refresh_token(db, data.refresh_token, lock=True)
    now = _utcnow()
    if found is None or found[0].revoked_at is not None or found[0].expires_at <= now:
        raise _unauthorized("Session has ended")
    session, token_data = found

    if not secrets.compare_digest(session.refresh_jti, token_data.jti):
        session.revoked_at = now
        await db.commit()
        logger.warning("Refresh token reuse detected - session %s revoked", session.id)
        raise _unauthorized("Refresh token has been revoked")

    user = await db.get(User, session.user_id)
    if user is None or not user.token_version or token_data.token_version != user.token_version:
        session.revoked_at = now
        await db.commit()
        raise _unauthorized("Session has ended")

    tokens = _issue_tokens(user, session)
    await db.commit()
    return tokens

@router.post("/logout")
async def logout(
    data: RefreshRequest,
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(refresh_rate_limit),
):
    found = await _session_from_refresh_token(db, data.refresh_token, lock=False)
    if found is not None and found[0].revoked_at is None:
        found[0].revoked_at = _utcnow()
        await db.commit()
    return {"logged_out": True}

@router.post("/logout-all")
async def logout_all(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    current_user.token_version = new_token_id()
    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == current_user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=_utcnow())
    )
    await db.commit()
    return {"logged_out": True}

@router.post("/ws-ticket")
async def issue_ws_ticket(current_user: User = Depends(get_current_user), _rate: None = Depends(RateLimiter("ws_tickets"))):
    return {"ticket": create_ticket(str(current_user.id)), "expires_in": settings.WS_TICKET_TTL_SECONDS}

@router.get("/me", response_model=UserOut)
async def read_users_me(current_user: User = Depends(get_current_user)):
    return current_user

@router.get("/me/time-context")
async def read_user_time_context(current_user: User = Depends(get_current_user)):
    return user_time_context(current_user)

@router.put("/me", response_model=UserOut)
async def update_profile(
    data: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _apply_profile_update(current_user, data)
    db.add(current_user)
    await db.commit()
    await db.refresh(current_user)
    return current_user

@router.post("/me/picture", response_model=UserOut)
async def upload_profile_picture(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Only image files are accepted")
    if file.size is not None and file.size > settings.MAX_AVATAR_SIZE:
        raise HTTPException(status_code=413, detail="Image too large (max 5MB)")
    content = await file.read()
    if len(content) > settings.MAX_AVATAR_SIZE:
        raise HTTPException(status_code=413, detail="Image too large (max 5MB)")

    ext = os.path.splitext(file.filename or "profile.jpg")[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise HTTPException(status_code=400, detail="Only PNG, JPG, or WebP accepted")

    file_key = await storage_service.upload_bytes(
        content, f"profile_{current_user.id}{ext}", str(current_user.id)
    )

    previous_url = current_user.profile_picture_url or ""
    current_user.profile_picture_url = f"{UPLOADS_URL_PREFIX}{file_key}"
    db.add(current_user)
    await db.commit()
    await db.refresh(current_user)
    previous_key = previous_url.removeprefix(UPLOADS_URL_PREFIX)
    if previous_key != previous_url and previous_key.startswith(f"{current_user.id}/"):
        await storage_service.delete_file(previous_key)
    return current_user

@uploads_router.get("/{file_key:path}")
async def read_own_upload(
    file_key: str,
    current_user: User = Depends(get_current_user),
):
    parts = file_key.split("/")
    if "\\" in file_key or len(parts) < 2 or parts[0] != str(current_user.id) or any(p in ("", ".", "..") for p in parts):
        raise HTTPException(status_code=404, detail="File not found")
    try:
        content = await storage_service.read_bytes(file_key)
    except (OSError, ValueError, BotoCoreError, ClientError):
        raise HTTPException(status_code=404, detail="File not found")
    media_type = mimetypes.guess_type(file_key)[0] or "application/octet-stream"
    return Response(content=content, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})

@router.get("/me/storage")
async def get_storage_usage(
    current_user: User = Depends(get_current_user),
):
    info = await asyncio.to_thread(
        storage_service.get_user_storage_bytes, str(current_user.id)
    )
    return {
        "used_bytes": info["used_bytes"],
        "used_mb": round(info["used_bytes"] / (1024 * 1024), 2),
        "file_count": info["file_count"],
    }

@router.delete("/me")
async def delete_account(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await asyncio.to_thread(
        storage_service.delete_user_files, str(current_user.id)
    )
    await db.delete(current_user)
    await db.commit()
    return {"deleted": True}
