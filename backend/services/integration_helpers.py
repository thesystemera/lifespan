from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import encrypt_token
from models.integration import UserIntegration
from services import logger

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

async def disconnect_integration(
    db: AsyncSession,
    integration_id: str | UUID,
) -> bool:
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.id == integration_id,
        )
    )
    integration = result.scalar_one_or_none()
    if not integration:
        return False
    integration.is_active = False
    integration.access_token_encrypted = None
    integration.refresh_token_encrypted = None
    await db.commit()
    return True