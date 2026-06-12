from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from core.config import get_settings
from services import logger
import httpx

_pkce_store: dict[str, str] = {}

def _normalize_scopes(scopes: list[str]) -> list[str]:
    if any("userinfo.email" in s for s in scopes) and "openid" not in scopes:
        return ["openid", *scopes]
    return scopes

def create_flow(scopes: list[str], redirect_uri: str) -> Flow:
    settings = get_settings()
    scopes = _normalize_scopes(scopes)
    client_config = {
        "web": {
            "client_id": settings.GMAIL_CLIENT_ID,
            "client_secret": settings.GMAIL_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect_uri],
        }
    }
    return Flow.from_client_config(client_config, scopes, redirect_uri=redirect_uri)

def get_authorization_url(
    scopes: list[str],
    redirect_uri: str,
    state: str | None = None,
) -> tuple[str, str]:
    flow = create_flow(scopes, redirect_uri)
    auth_url, _state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="false",
        prompt="consent",
        state=state,
    )
    if flow.code_verifier and state:
        _pkce_store[state] = flow.code_verifier
    return auth_url, _state

def exchange_code(
    scopes: list[str],
    redirect_uri: str,
    code: str,
    state: str | None = None,
) -> Credentials:
    flow = create_flow(scopes, redirect_uri)
    if state and state in _pkce_store:
        flow.code_verifier = _pkce_store.pop(state)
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
                token_uri="https://oauth2.googleapis.com/token",
                client_id=flow.client_config["client_id"],
                client_secret=flow.client_config["client_secret"],
                scopes=scopes_list,
            )
            if creds.token:
                return creds
        raise
    return flow.credentials

from dataclasses import dataclass

@dataclass
class OAuthExchangeResult:
    credentials: Credentials | None = None
    error: str | None = None
    is_scope_changed: bool = False

def exchange_code_safe(
    scopes: list[str],
    redirect_uri: str,
    code: str,
    state: str | None = None,
) -> OAuthExchangeResult:
    try:
        creds = exchange_code(scopes, redirect_uri, code, state)
        return OAuthExchangeResult(credentials=creds)
    except Exception as e:
        msg = str(e)
        logger.integration("exchange_code_safe failed: %s", msg)
        return OAuthExchangeResult(error=msg, is_scope_changed="Scope has changed" in msg)

def refresh_credentials(
    scopes: list[str],
    refresh_token: str,
) -> Credentials | None:
    settings = get_settings()
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=scopes,
    )
    try:
        creds.refresh(Request())
        return creds
    except (OSError, ValueError, RuntimeError):
        return None

async def revoke_google_token(access_token: str) -> bool:
    try:
        async with httpx.AsyncClient() as client:
            r = await client.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": access_token},
                timeout=10,
            )
            logger.integration("revoke_google_token status=%s", r.status_code)
            return r.status_code == 200
    except (httpx.HTTPError, OSError) as e:
        logger.integration("revoke_google_token failed: %s", e)
        return False

async def fetch_google_email(access_token: str) -> str | None:
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(
                "https://www.googleapis.com/oauth2/v1/userinfo?alt=json",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            logger.integration("fetch_google_email status=%s body=%s", r.status_code, logger.preview(r.text, limit=200))
            if r.status_code == 200:
                email = r.json().get("email")
                logger.integration("fetch_google_email resolved email=%s", email)
                return email
            logger.integration("fetch_google_email non-200 status=%s body=%s", r.status_code, logger.preview(r.text, limit=200))
    except (httpx.HTTPError, OSError) as e:
        logger.integration("fetch_google_email exception: %s", e)
    return None
