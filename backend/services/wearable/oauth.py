from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.security import decrypt_token, encrypt_token
from models.integration import UserIntegration
from services import logger
from services.integration_helpers import (
    IntegrationRevokedError,
    OAuthStart,
    locked_integration,
    mark_integration_revoked,
)

FITBIT_AUTH_URL = "https://www.fitbit.com/oauth2/authorize"
FITBIT_TOKEN_URL = "https://api.fitbit.com/oauth2/token"
FITBIT_REVOKE_URL = "https://api.fitbit.com/oauth2/revoke"
FITBIT_SCOPES = ["activity", "heartrate", "sleep", "nutrition", "weight", "profile", "oxygen_saturation"]

OURA_AUTH_URL = "https://cloud.ouraring.com/oauth/authorize"
OURA_TOKEN_URL = "https://api.ouraring.com/oauth/token"
OURA_SCOPES = ["daily", "heartrate", "personal", "session", "workout", "tag", "spo2"]

WITHINGS_AUTH_URL = "https://account.withings.com/oauth2_user/authorize2"
WITHINGS_TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
WITHINGS_SCOPES = "user.metrics,user.activity,user.sleepevents"

_DEFAULT_EXPIRES_SECONDS = {"fitbit": 28800, "oura": 86400, "withings": 10800}
_TOKEN_EXPIRY_SKEW = timedelta(minutes=2)

class TokenGrantRejected(RuntimeError):
    pass

def _fitbit_auth() -> httpx.BasicAuth | None:
    settings = get_settings()
    if settings.FITBIT_CLIENT_SECRET:
        return httpx.BasicAuth(settings.FITBIT_CLIENT_ID, settings.FITBIT_CLIENT_SECRET)
    return None

def _authorization_url(base: str, params: dict[str, str], start: OAuthStart) -> str:
    params = {
        **params,
        "response_type": "code",
        "state": start.state,
        "code_challenge": start.code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{base}?{urlencode(params)}"

def fitbit_authorization_url(start: OAuthStart) -> str:
    settings = get_settings()
    return _authorization_url(FITBIT_AUTH_URL, {
        "client_id": settings.FITBIT_CLIENT_ID,
        "scope": " ".join(FITBIT_SCOPES),
        "redirect_uri": settings.FITBIT_REDIRECT_URI,
    }, start)

def oura_authorization_url(start: OAuthStart) -> str:
    settings = get_settings()
    return _authorization_url(OURA_AUTH_URL, {
        "client_id": settings.OURA_CLIENT_ID,
        "scope": " ".join(OURA_SCOPES),
        "redirect_uri": settings.OURA_REDIRECT_URI,
    }, start)

def withings_authorization_url(start: OAuthStart) -> str:
    settings = get_settings()
    return _authorization_url(WITHINGS_AUTH_URL, {
        "client_id": settings.WITHINGS_CLIENT_ID,
        "scope": WITHINGS_SCOPES,
        "redirect_uri": settings.WITHINGS_REDIRECT_URI,
    }, start)

async def _token_request(url: str, data: dict[str, str], *, auth: httpx.BasicAuth | None = None) -> dict:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(url, data=data, auth=auth)
    if resp.status_code in (400, 401):
        raise TokenGrantRejected(f"{url} rejected grant status={resp.status_code} body={logger.preview(resp.text, limit=200)}")
    resp.raise_for_status()
    return resp.json()

async def _withings_token_request(data: dict[str, str]) -> dict:
    settings = get_settings()
    payload = await _token_request(WITHINGS_TOKEN_URL, {
        "action": "requesttoken",
        "client_id": settings.WITHINGS_CLIENT_ID,
        "client_secret": settings.WITHINGS_CLIENT_SECRET,
        **data,
    })
    if payload.get("status") != 0:
        raise TokenGrantRejected(f"Withings token request failed status={payload.get('status')} error={payload.get('error')}")
    return payload.get("body") or {}

async def fitbit_exchange_code(code: str, code_verifier: str | None) -> dict:
    settings = get_settings()
    return await _token_request(FITBIT_TOKEN_URL, {
        "client_id": settings.FITBIT_CLIENT_ID,
        "code": code,
        "code_verifier": code_verifier or "",
        "grant_type": "authorization_code",
        "redirect_uri": settings.FITBIT_REDIRECT_URI,
    }, auth=_fitbit_auth())

async def oura_exchange_code(code: str, code_verifier: str | None) -> dict:
    settings = get_settings()
    return await _token_request(OURA_TOKEN_URL, {
        "client_id": settings.OURA_CLIENT_ID,
        "client_secret": settings.OURA_CLIENT_SECRET,
        "code": code,
        "code_verifier": code_verifier or "",
        "grant_type": "authorization_code",
        "redirect_uri": settings.OURA_REDIRECT_URI,
    })

async def withings_exchange_code(code: str, _code_verifier: str | None) -> dict:
    settings = get_settings()
    return await _withings_token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.WITHINGS_REDIRECT_URI,
    })

async def _fitbit_refresh(refresh_token: str) -> dict:
    settings = get_settings()
    return await _token_request(FITBIT_TOKEN_URL, {
        "client_id": settings.FITBIT_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }, auth=_fitbit_auth())

async def _oura_refresh(refresh_token: str) -> dict:
    settings = get_settings()
    return await _token_request(OURA_TOKEN_URL, {
        "client_id": settings.OURA_CLIENT_ID,
        "client_secret": settings.OURA_CLIENT_SECRET,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })

async def _withings_refresh(refresh_token: str) -> dict:
    return await _withings_token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })

_REFRESHERS = {
    "fitbit": _fitbit_refresh,
    "oura": _oura_refresh,
    "withings": _withings_refresh,
}

async def fitbit_revoke_token(access_token: str) -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            FITBIT_REVOKE_URL,
            data={"client_id": settings.FITBIT_CLIENT_ID, "token": access_token},
            auth=_fitbit_auth(),
        )
        resp.raise_for_status()

def token_expiry_from(provider: str, tokens: dict) -> datetime:
    try:
        seconds = int(tokens.get("expires_in") or _DEFAULT_EXPIRES_SECONDS.get(provider, 3600))
    except (TypeError, ValueError):
        seconds = _DEFAULT_EXPIRES_SECONDS.get(provider, 3600)
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)

def _expiring(expiry: datetime | None) -> bool:
    if expiry is None:
        return False
    expiry = expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)
    return expiry - _TOKEN_EXPIRY_SKEW < datetime.now(timezone.utc)

async def wearable_access_token(db: AsyncSession, integration: UserIntegration) -> str:
    try:
        return await _access_token_locked(integration.id, integration.provider)
    finally:
        await db.refresh(integration)

async def _access_token_locked(integration_id: UUID, provider: str) -> str:
    label = provider.title()
    async with locked_integration(integration_id) as (lock_db, row):
        if row is None or not row.is_active or not row.access_token_encrypted:
            raise IntegrationRevokedError(f"{label} is disconnected - reconnect required")
        access_token = decrypt_token(row.access_token_encrypted)
        refresher = _REFRESHERS.get(row.provider)
        if not refresher or not row.refresh_token_encrypted or not _expiring(row.token_expiry):
            return access_token
        try:
            tokens = await refresher(decrypt_token(row.refresh_token_encrypted))
        except TokenGrantRejected as e:
            await mark_integration_revoked(lock_db, row, str(e))
            raise IntegrationRevokedError(f"{label} authorization was revoked - reconnect required") from e
        new_access = tokens.get("access_token")
        if not new_access:
            raise RuntimeError(f"{provider} token refresh returned no access token")
        row.access_token_encrypted = encrypt_token(new_access)
        if tokens.get("refresh_token"):
            row.refresh_token_encrypted = encrypt_token(tokens["refresh_token"])
        row.token_expiry = token_expiry_from(row.provider, tokens)
        await lock_db.commit()
        logger.integration("wearable token refreshed provider=%s integration=%s", row.provider, str(row.id))
        return new_access
