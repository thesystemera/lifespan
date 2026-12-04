import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
from fastapi import HTTPException, Response
from fastapi.responses import HTMLResponse
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from oauthlib.oauth2.rfc6749.errors import OAuth2Error
from requests import RequestException
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.security import decrypt_token, encrypt_token
from models.integration import UserIntegration
from services import logger
from services.integration_helpers import (
    IntegrationRevokedError,
    active_integrations,
    begin_oauth,
    bind_oauth_browser,
    clear_oauth_binding,
    deactivate_provider_integrations,
    frontend_origins,
    locked_integration,
    mark_integration_revoked,
    read_oauth_state,
    upsert_integration,
)

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
_TOKEN_EXPIRY_SKEW = timedelta(minutes=2)

def _normalize_scopes(scopes: list[str]) -> list[str]:
    if any("userinfo.email" in s for s in scopes) and "openid" not in scopes:
        return ["openid", *scopes]
    return scopes

def create_flow(scopes: list[str], redirect_uri: str, code_verifier: str | None = None) -> Flow:
    settings = get_settings()
    scopes = _normalize_scopes(scopes)
    client_config = {
        "web": {
            "client_id": settings.GMAIL_CLIENT_ID,
            "client_secret": settings.GMAIL_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": GOOGLE_TOKEN_URI,
            "redirect_uris": [redirect_uri],
        }
    }
    return Flow.from_client_config(client_config, scopes, redirect_uri=redirect_uri, code_verifier=code_verifier)

def start_authorization(
    provider: str,
    scopes: list[str],
    redirect_uri: str,
    user_id: str | UUID,
    response: Response,
) -> dict:
    start = begin_oauth(provider, user_id)
    flow = create_flow(scopes, redirect_uri, code_verifier=start.code_verifier)
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="false",
        prompt="consent",
        state=start.state,
    )
    bind_oauth_browser(response, start)
    return {"authorization_url": auth_url}

def oauth_window_response(
    provider: str,
    status: str,
    *,
    frontend_url: str,
    conversation_id: str | UUID | None = None,
) -> HTMLResponse:
    label = "Gmail" if provider == "gmail" else provider.title()
    is_reconnect = status == "reconnect"
    title = "Reconnecting..." if is_reconnect else f"{label} Connected"
    message = "Authorization updated. This window will close shortly." if is_reconnect else f"{label} connected. This window will close shortly."
    payload = {"source": "lifespan", "event": f"{provider}-{status}"}
    params = {provider: status}
    if conversation_id:
        payload["conversation_id"] = str(conversation_id)
        params["conversation_id"] = str(conversation_id)
    redirect_url = f"{frontend_url}/integrations?{urlencode(params)}"
    return HTMLResponse(content=f"""<!DOCTYPE html>
<html><head><title>{title}</title></head><body>
<p>{message}</p>
<script>
(function() {{
    if (window.opener && window.opener !== window) {{
        var payload = {json.dumps(payload)};
        {json.dumps(frontend_origins())}.forEach(function(origin) {{
            try {{ window.opener.postMessage(payload, origin); }} catch(e) {{}}
        }});
        setTimeout(function() {{ window.close(); }}, 600);
    }} else {{
        window.location.href = {json.dumps(redirect_url)};
    }}
}})();
</script>
</body></html>""", status_code=200)

def exchange_code(
    scopes: list[str],
    redirect_uri: str,
    code: str,
    code_verifier: str | None,
) -> Credentials:
    flow = create_flow(scopes, redirect_uri, code_verifier=code_verifier)
    try:
        flow.fetch_token(code=code)
    except Warning as e:
        logger.integration("exchange_code fetch_token threw Warning: %s", e)
        if "Scope has changed" in str(e) and hasattr(e, "token") and e.token:
            token_dict = e.token
            raw_scope = token_dict.get("scope", [])
            scopes_list = raw_scope.split() if isinstance(raw_scope, str) else list(raw_scope)
            logger.integration("exchange_code scope changed - using token from warning (token_present=%s scopes=%s)", bool(token_dict.get("access_token")), scopes_list)
            creds = Credentials(
                token=token_dict.get("access_token"),
                refresh_token=token_dict.get("refresh_token"),
                id_token=token_dict.get("id_token"),
                token_uri=GOOGLE_TOKEN_URI,
                client_id=flow.client_config["client_id"],
                client_secret=flow.client_config["client_secret"],
                scopes=scopes_list,
            )
            if creds.token:
                return creds
        raise
    return flow.credentials

@dataclass
class OAuthExchangeResult:
    credentials: Credentials | None = None
    error: str | None = None
    is_scope_changed: bool = False

async def exchange_code_safe(
    scopes: list[str],
    redirect_uri: str,
    code: str,
    code_verifier: str | None,
) -> OAuthExchangeResult:
    try:
        creds = await asyncio.to_thread(exchange_code, scopes, redirect_uri, code, code_verifier)
        return OAuthExchangeResult(credentials=creds)
    except (OAuth2Error, RequestException, Warning, ValueError) as e:
        msg = str(e)
        logger.integration("exchange_code_safe failed: %s", msg)
        return OAuthExchangeResult(error=msg, is_scope_changed="Scope has changed" in msg)

def refresh_credentials(
    scopes: list[str],
    refresh_token: str,
) -> Credentials:
    creds = credentials_from_tokens(None, refresh_token, scopes)
    creds.refresh(Request())
    return creds

def credentials_from_tokens(
    access_token: str | None,
    refresh_token: str | None,
    scopes: list[str],
) -> Credentials:
    settings = get_settings()
    return Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri=GOOGLE_TOKEN_URI,
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=scopes,
    )

def integration_tokens(integration: UserIntegration) -> tuple[str, str | None]:
    if not integration.access_token_encrypted:
        raise IntegrationRevokedError(f"{integration.provider} integration has no access token - reconnect required")
    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None
    return access_token, refresh_token

def _expiry_utc(expiry: datetime | None) -> datetime | None:
    if expiry is None:
        return None
    return expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)

def token_expiring(expiry: datetime | None) -> bool:
    expiry = _expiry_utc(expiry)
    return bool(expiry and expiry - _TOKEN_EXPIRY_SKEW < datetime.now(timezone.utc))

async def refresh_integration_credentials(
    db: AsyncSession,
    integration: UserIntegration,
    scopes: list[str],
    *,
    force: bool = False,
) -> tuple[str, str | None]:
    try:
        return await _refresh_locked(integration.id, integration.provider, scopes, force=force)
    finally:
        await db.refresh(integration)

async def _refresh_locked(integration_id: UUID, provider: str, scopes: list[str], *, force: bool) -> tuple[str, str | None]:
    async with locked_integration(integration_id) as (lock_db, row):
        if row is None or not row.is_active:
            raise IntegrationRevokedError(f"{provider} integration is disconnected - reconnect required")
        access_token, refresh_token = integration_tokens(row)
        if not refresh_token or not (force or token_expiring(row.token_expiry)):
            return access_token, refresh_token

        try:
            creds = await asyncio.to_thread(refresh_credentials, scopes, refresh_token)
        except RefreshError as e:
            if e.retryable:
                logger.integration("google token refresh transient failure provider=%s integration=%s error=%s", row.provider, str(row.id), e)
                return access_token, refresh_token
            await mark_integration_revoked(lock_db, row, str(e))
            raise IntegrationRevokedError(f"{row.provider} authorization was revoked - reconnect required") from e
        except (TransportError, OSError) as e:
            logger.integration("google token refresh transport failure provider=%s integration=%s error=%s", row.provider, str(row.id), e)
            return access_token, refresh_token
        if not creds.token:
            return access_token, refresh_token

        access_token = creds.token
        row.access_token_encrypted = encrypt_token(creds.token)
        if creds.refresh_token:
            refresh_token = creds.refresh_token
            row.refresh_token_encrypted = encrypt_token(creds.refresh_token)
        row.token_expiry = _expiry_utc(creds.expiry)
        await lock_db.commit()
        logger.integration("google token refreshed provider=%s integration=%s", row.provider, str(row.id))
        return access_token, refresh_token

async def fresh_tokens_or_409(db: AsyncSession, integration: UserIntegration, scopes: list[str]) -> tuple[str, str | None]:
    try:
        return await refresh_integration_credentials(db, integration, scopes)
    except IntegrationRevokedError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

async def revoke_google_token(access_token: str) -> bool:
    settings = get_settings()
    try:
        async with httpx.AsyncClient() as client:
            r = await client.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": access_token},
                timeout=settings.OAUTH_HTTP_TIMEOUT,
            )
            logger.integration("revoke_google_token status=%s", r.status_code)
            return r.status_code == 200
    except (httpx.HTTPError, OSError) as e:
        logger.integration("revoke_google_token failed: %s", e)
        return False

async def fetch_google_email(access_token: str) -> str | None:
    settings = get_settings()
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(
                "https://www.googleapis.com/oauth2/v1/userinfo?alt=json",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=settings.OAUTH_HTTP_TIMEOUT,
            )
            if r.status_code == 200:
                email = r.json().get("email")
                logger.integration("fetch_google_email resolved email=%s", email)
                return email
            logger.integration("fetch_google_email non-200 status=%s body=%s", r.status_code, logger.preview(r.text, limit=200))
    except (httpx.HTTPError, OSError, ValueError) as e:
        logger.integration("fetch_google_email exception: %s", e)
    return None

async def handle_callback(
    db: AsyncSession,
    *,
    provider: str,
    scopes: list[str],
    redirect_uri: str,
    code: str,
    state: str,
    binding: str | None,
    error_prefix: str = "OAuth failed",
    on_first_connect: Callable[[AsyncSession, UUID], Awaitable[Any]] | None = None,
) -> HTMLResponse:
    settings = get_settings()
    try:
        user_id, code_verifier = read_oauth_state(state, provider, binding)
    except ValueError as e:
        logger.integration("%s_callback rejected state: %s", provider, e)
        raise HTTPException(status_code=400, detail=f"{error_prefix}: invalid or expired state") from e
    logger.integration("%s_callback hit user=%s code_present=%s", provider, str(user_id), bool(code))
    result = await exchange_code_safe(scopes, redirect_uri, code, code_verifier)
    if result.error:
        logger.integration("%s_callback FAILED error=%s scope_changed=%s user=%s", provider, result.error, result.is_scope_changed, str(user_id))
        if result.is_scope_changed:
            await deactivate_provider_integrations(db, user_id, provider, revoke_token=revoke_google_token)
            return clear_oauth_binding(oauth_window_response(provider, "reconnect", frontend_url=settings.FRONTEND_URL), provider)
        raise HTTPException(status_code=400, detail=f"{error_prefix}: {result.error}")

    account_email = await fetch_google_email(result.credentials.token)
    logger.integration("%s_callback email=%s user=%s", provider, account_email, str(user_id))
    had_accounts = bool(await active_integrations(db, user_id, provider))
    await upsert_integration(
        db,
        user_id=user_id,
        provider=provider,
        access_token=result.credentials.token,
        refresh_token=result.credentials.refresh_token,
        token_expiry=_expiry_utc(result.credentials.expiry),
        scope=" ".join(result.credentials.scopes) if result.credentials.scopes else None,
        account_email=account_email,
    )

    conversation_id = None
    if on_first_connect is not None and not had_accounts:
        conversation_id = await on_first_connect(db, user_id)

    return clear_oauth_binding(oauth_window_response(provider, "connected", frontend_url=settings.FRONTEND_URL, conversation_id=conversation_id), provider)
