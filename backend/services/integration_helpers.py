import asyncio
import base64
import hashlib
import json
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from cryptography.fernet import InvalidToken
from fastapi import Request, Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.security import decrypt_token, encrypt_token
from db.database import async_session_maker
from models.integration import UserIntegration
from services import logger

TokenRevoker = Callable[[str], Awaitable[bool]]

_OAUTH_STATE_TTL_SECONDS = 900
_OAUTH_BINDING_COOKIE_PREFIX = "ls_oauth_"
_OAUTH_BINDING_COOKIE_PATH = "/"

_active_syncs: set[str] = set()
_refresh_locks: dict[str, asyncio.Lock] = {}

class IntegrationRevokedError(RuntimeError):
    pass

@dataclass(frozen=True)
class OAuthStart:
    provider: str
    state: str
    binding: str
    code_verifier: str
    code_challenge: str

def generate_pkce() -> tuple[str, str]:
    code_verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge

def begin_oauth(provider: str, user_id: str | UUID) -> OAuthStart:
    code_verifier, code_challenge = generate_pkce()
    binding = secrets.token_urlsafe(32)
    payload = {
        "p": provider,
        "u": str(user_id),
        "v": code_verifier,
        "b": binding,
        "t": int(time.time()),
    }
    state = encrypt_token(json.dumps(payload, separators=(",", ":")))
    return OAuthStart(provider=provider, state=state, binding=binding, code_verifier=code_verifier, code_challenge=code_challenge)

def _binding_cookie_name(provider: str) -> str:
    return f"{_OAUTH_BINDING_COOKIE_PREFIX}{provider}"

def _binding_cookie_secure() -> bool:
    return urlsplit(get_settings().FRONTEND_URL).scheme == "https"

def bind_oauth_browser(response: Response, start: OAuthStart) -> None:
    response.set_cookie(
        _binding_cookie_name(start.provider),
        start.binding,
        max_age=_OAUTH_STATE_TTL_SECONDS,
        path=_OAUTH_BINDING_COOKIE_PATH,
        secure=_binding_cookie_secure(),
        httponly=True,
        samesite="lax",
    )

def oauth_browser_binding(request: Request, provider: str) -> str | None:
    return request.cookies.get(_binding_cookie_name(provider))

def clear_oauth_binding(response: Response, provider: str) -> Response:
    response.delete_cookie(
        _binding_cookie_name(provider),
        path=_OAUTH_BINDING_COOKIE_PATH,
        secure=_binding_cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    return response

def read_oauth_state(state: str, provider: str, binding: str | None) -> tuple[UUID, str | None]:
    try:
        payload = json.loads(decrypt_token(state))
        issued_at = int(payload["t"])
        user_id = UUID(str(payload["u"]))
        expected_binding = str(payload["b"])
    except (InvalidToken, ValueError, KeyError, TypeError) as e:
        raise ValueError("Invalid OAuth state") from e
    if payload.get("p") != provider:
        raise ValueError("OAuth state was issued for a different provider")
    if time.time() - issued_at > _OAUTH_STATE_TTL_SECONDS:
        raise ValueError("OAuth state expired")
    if not binding or not secrets.compare_digest(binding.encode(), expected_binding.encode()):
        raise ValueError("OAuth state was not started in this browser")
    return user_id, payload.get("v")

def frontend_origins() -> list[str]:
    settings = get_settings()
    candidates = [
        settings.FRONTEND_URL,
        *settings.CORS_EXTRA_ORIGINS.split(","),
        *settings.DEV_FRONTEND_ORIGINS.split(","),
    ]
    origins: list[str] = []
    for candidate in candidates:
        parts = urlsplit(candidate.strip())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in origins:
            origins.append(origin)
    return origins

async def _claim_sync_lease(integration_id: UUID) -> datetime | None:
    now = datetime.now(timezone.utc)
    lease_until = now + timedelta(minutes=get_settings().INTEGRATION_SYNC_LEASE_MINUTES)
    async with async_session_maker() as db:
        result = await db.execute(
            update(UserIntegration)
            .where(
                UserIntegration.id == integration_id,
                or_(UserIntegration.sync_locked_until.is_(None), UserIntegration.sync_locked_until < now),
            )
            .values(sync_locked_until=lease_until, updated_at=UserIntegration.updated_at)
            .returning(UserIntegration.id)
            .execution_options(synchronize_session=False)
        )
        claimed = result.scalar_one_or_none()
        await db.commit()
    return lease_until if claimed else None

async def _release_sync_lease(integration_id: UUID, lease_until: datetime) -> None:
    try:
        async with async_session_maker() as db:
            await db.execute(
                update(UserIntegration)
                .where(UserIntegration.id == integration_id, UserIntegration.sync_locked_until == lease_until)
                .values(sync_locked_until=None, updated_at=UserIntegration.updated_at)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
    except SQLAlchemyError as e:
        logger.integration("sync lease release failed integration=%s error=%s", str(integration_id), e)

@asynccontextmanager
async def exclusive_sync(key: str, integration_id: str | UUID | None) -> AsyncIterator[bool]:
    if key in _active_syncs:
        yield False
        return
    _active_syncs.add(key)
    try:
        if integration_id is None:
            yield True
            return
        integration_uuid = UUID(str(integration_id))
        lease_until = await _claim_sync_lease(integration_uuid)
        if lease_until is None:
            logger.integration("sync lease held elsewhere key=%s integration=%s", key, str(integration_uuid))
            yield False
            return
        try:
            yield True
        finally:
            await _release_sync_lease(integration_uuid, lease_until)
    finally:
        _active_syncs.discard(key)

@asynccontextmanager
async def _refresh_lock(integration_id: str | UUID) -> AsyncIterator[None]:
    key = str(integration_id)
    lock = _refresh_locks.setdefault(key, asyncio.Lock())
    async with lock:
        yield

@asynccontextmanager
async def locked_integration(integration_id: str | UUID) -> AsyncIterator[tuple[AsyncSession, UserIntegration | None]]:
    async with _refresh_lock(integration_id):
        async with async_session_maker() as db:
            result = await db.execute(
                select(UserIntegration)
                .where(UserIntegration.id == UUID(str(integration_id)))
                .with_for_update()
            )
            yield db, result.scalar_one_or_none()

async def mark_integration_revoked(db: AsyncSession, integration: UserIntegration, reason: str) -> None:
    integration.is_active = False
    integration.access_token_encrypted = None
    integration.refresh_token_encrypted = None
    await db.commit()
    logger.integration(
        "integration revoked provider=%s integration=%s reason=%s",
        integration.provider, str(integration.id), logger.preview(reason, limit=200),
    )

async def _safe_revoke(revoke_token: TokenRevoker | None, access_token_encrypted: str | None) -> None:
    if not revoke_token or not access_token_encrypted:
        return
    try:
        await revoke_token(decrypt_token(access_token_encrypted))
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, InvalidToken) as e:
        logger.integration("token revoke failed (ignored): %s", e)

async def upsert_integration(
    db: AsyncSession,
    *,
    user_id: str | UUID,
    provider: str,
    access_token: str,
    refresh_token: str | None = None,
    token_expiry: datetime | None = None,
    scope: str | None = None,
    account_email: str | None = None,
) -> UserIntegration:
    logger.integration("upsert_integration saving provider=%s email=%s user=%s", provider, account_email, str(user_id))
    email_clause = UserIntegration.account_email == account_email if account_email else UserIntegration.account_email.is_(None)
    result = await db.execute(
        select(UserIntegration)
        .where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == provider,
            UserIntegration.is_active == True,
            email_clause,
        )
        .order_by(UserIntegration.connected_at.desc())
    )
    integration = result.scalars().first()
    if integration is None:
        integration = UserIntegration(user_id=user_id, provider=provider, account_email=account_email, is_active=True)
        db.add(integration)
    integration.access_token_encrypted = encrypt_token(access_token)
    if refresh_token:
        integration.refresh_token_encrypted = encrypt_token(refresh_token)
    integration.token_expiry = token_expiry
    integration.scope = scope
    await db.commit()
    logger.integration("upsert_integration committed id=%s email=%s", str(integration.id), account_email)
    return integration

async def active_integrations(
    db: AsyncSession,
    user_id: str | UUID,
    provider: str,
) -> list[UserIntegration]:
    result = await db.execute(
        select(UserIntegration)
        .where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == provider,
            UserIntegration.is_active == True,
        )
        .order_by(UserIntegration.connected_at.desc())
    )
    return list(result.scalars().all())

async def active_integration(
    db: AsyncSession,
    user_id: str | UUID,
    provider: str,
) -> UserIntegration | None:
    accounts = await active_integrations(db, user_id, provider)
    return accounts[0] if accounts else None

async def get_user_integration(
    db: AsyncSession,
    integration_id: str | UUID,
    user_id: str | UUID,
    *,
    active: bool | None = None,
) -> UserIntegration | None:
    filters = [
        UserIntegration.id == integration_id,
        UserIntegration.user_id == user_id,
    ]
    if active is not None:
        filters.append(UserIntegration.is_active == active)
    result = await db.execute(select(UserIntegration).where(*filters))
    return result.scalar_one_or_none()

def integration_status_payload(accounts: list[UserIntegration]) -> dict:
    return {
        "connected": len(accounts) > 0,
        "accounts": [{
            "id": account.id,
            "account_email": account.account_email,
            "connected_at": account.connected_at.isoformat() if account.connected_at else None,
            "scope": account.scope,
        } for account in accounts],
    }

async def integration_status(
    db: AsyncSession,
    user_id: str | UUID,
    provider: str,
) -> dict:
    return integration_status_payload(await active_integrations(db, user_id, provider))

async def deactivate_provider_integrations(
    db: AsyncSession,
    user_id: str | UUID,
    provider: str,
    *,
    revoke_token: TokenRevoker | None = None,
) -> int:
    accounts = await active_integrations(db, user_id, provider)
    for integration in accounts:
        await _safe_revoke(revoke_token, integration.access_token_encrypted)
        integration.is_active = False
        integration.access_token_encrypted = None
        integration.refresh_token_encrypted = None
    if accounts:
        await db.commit()
    return len(accounts)

async def disconnect_integration_for_user(
    db: AsyncSession,
    integration_id: str | UUID,
    user_id: str | UUID,
    *,
    revoke_token: TokenRevoker | None = None,
) -> UserIntegration | None:
    integration = await get_user_integration(db, integration_id, user_id)
    if not integration:
        return None
    await _safe_revoke(revoke_token, integration.access_token_encrypted)
    integration.is_active = False
    integration.access_token_encrypted = None
    integration.refresh_token_encrypted = None
    await db.commit()
    return integration
