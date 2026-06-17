import asyncio
import os
import secrets
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, ConfigDict, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.security import (
    verify_password,
    get_password_hash,
    create_access_token,
    create_refresh_token,
    decode_token,
)
from fastapi import Request

from core.rate_limit import check_rate_limit, check_auth_rate_limit
from core.user_time import user_time_context, valid_timezone_name
from core.ws_tickets import create_ticket
from db.database import get_db
from models.user import User
from services import storage_service
from services.health_utils import clean_text

router = APIRouter(prefix="/auth", tags=["auth"])
settings = get_settings()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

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

async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token_data = decode_token(token)
    if token_data is None or token_data.user_id is None or token_data.token_type != "access":
        raise credentials_exception

    result = await db.execute(select(User).where(User.id == token_data.user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise credentials_exception
    return user

class RateLimiter:
    def __init__(self, limit_key: str):
        self.limit_key = limit_key

    async def __call__(self, user: User = Depends(get_current_user)):
        await check_rate_limit(str(user.id), user.tier, self.limit_key, user.email or "")

async def auth_rate_limit(request: Request):
    ip = request.client.host if request.client else "unknown"
    await check_auth_rate_limit(ip)

@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(
    user_in: UserCreate,
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(auth_rate_limit),
):
    if not settings.REGISTRATION_ENABLED:
        raise HTTPException(status_code=403, detail="Registration is currently disabled")
    if settings.INVITE_CODE and user_in.invite_code != settings.INVITE_CODE:
        raise HTTPException(status_code=400, detail="Invalid invite code")

    result = await db.execute(select(User).where(User.email == user_in.email))
    existing = result.scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")

    user = User(
        email=str(user_in.email),
        password_hash=await asyncio.to_thread(get_password_hash, user_in.password),
    )
    _apply_profile_update(user, user_in)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user

@router.post("/login", response_model=TokenPair)
async def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(auth_rate_limit),
):
    result = await db.execute(select(User).where(User.email == form_data.username))
    user = result.scalar_one_or_none()
    password_ok = await asyncio.to_thread(verify_password, form_data.password, user.password_hash) if user else False
    if not user or not password_ok:
        raise HTTPException(status_code=400, detail="Incorrect email or password")

    token_version = secrets.token_hex(16)
    user.token_version = token_version

    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token(str(user.id), token_version)
    await db.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
    }

class RefreshRequest(BaseModel):
    refresh_token: str

@router.post("/refresh", response_model=TokenPair)
async def refresh(data: RefreshRequest, request: Request, db: AsyncSession = Depends(get_db), _rate: None = Depends(auth_rate_limit)):
    token_data = decode_token(data.refresh_token)
    if token_data is None or token_data.token_type != "refresh":
        raise HTTPException(status_code=400, detail="Invalid refresh token")

    result = await db.execute(select(User).where(User.id == token_data.user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=400, detail="User not found")

    if user.token_version and token_data.token_version != user.token_version:
        raise HTTPException(status_code=400, detail="Refresh token has been revoked")

    new_version = secrets.token_hex(16)
    user.token_version = new_version

    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token(str(user.id), new_version)
    await db.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
    }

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
    content = await file.read()
    if len(content) > settings.MAX_AVATAR_SIZE:
        raise HTTPException(status_code=413, detail="Image too large (max 5MB)")

    ext = os.path.splitext(file.filename or "profile.jpg")[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise HTTPException(status_code=400, detail="Only PNG, JPG, or WebP accepted")

    file_key = await storage_service.upload_bytes(
        content, f"profile_{current_user.id}{ext}", str(current_user.id)
    )

    current_user.profile_picture_url = f"/api/uploads/{file_key}"
    db.add(current_user)
    await db.commit()
    await db.refresh(current_user)
    return current_user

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
