from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import decrypt_token, encrypt_token
from models.integration import UserIntegration
from services import logger

TokenRevoker = Callable[[str], Awaitable[bool]]


async def _safe_revoke(revoke_token: TokenRevoker | None, access_token_encrypted: str | None) -> None:
    if not revoke_token or not access_token_encrypted:
        return
    try:
        await revoke_token(decrypt_token(access_token_encrypted))
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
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
    integration = UserIntegration(
        user_id=user_id,
        provider=provider,
        access_token_encrypted=encrypt_token(access_token),
        refresh_token_encrypted=encrypt_token(refresh_token) if refresh_token else None,
        token_expiry=token_expiry,
        scope=scope,
        account_email=account_email,
        is_active=True,
    )
    db.add(integration)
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
