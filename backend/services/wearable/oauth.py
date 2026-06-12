import secrets
from urllib.parse import urlencode

import httpx
from core.config import get_settings
from services.wearable.helpers import generate_pkce

FITBIT_AUTH_URL = "https://www.fitbit.com/oauth2/authorize"
FITBIT_TOKEN_URL = "https://api.fitbit.com/oauth2/token"
FITBIT_REVOKE_URL = "https://api.fitbit.com/oauth2/revoke"
FITBIT_SCOPES = ["activity", "heartrate", "sleep", "nutrition", "weight", "profile"]

OURA_AUTH_URL = "https://cloud.ouraring.com/oauth/authorize"
OURA_TOKEN_URL = "https://api.ouraring.com/oauth/token"
OURA_SCOPES = ["daily", "heartrate", "personal", "session", "workout", "tag"]

WITHINGS_AUTH_URL = "https://account.withings.com/oauth2_user/authorize2"
WITHINGS_TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
WITHINGS_SCOPES = "user.metrics,user.activity,user.sleepevents"


def fitbit_authorization_url() -> tuple[str, str, str]:
    settings = get_settings()
    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = generate_pkce()
    params = {
        "client_id": settings.FITBIT_CLIENT_ID,
        "response_type": "code",
        "scope": " ".join(FITBIT_SCOPES),
        "redirect_uri": settings.FITBIT_REDIRECT_URI,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{FITBIT_AUTH_URL}?{urlencode(params)}", state, code_verifier


async def fitbit_exchange_code(code: str, code_verifier: str) -> dict:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            FITBIT_TOKEN_URL,
            data={
                "client_id": settings.FITBIT_CLIENT_ID,
                "code": code,
                "code_verifier": code_verifier,
                "grant_type": "authorization_code",
                "redirect_uri": settings.FITBIT_REDIRECT_URI,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        return resp.json()


async def fitbit_refresh_token(refresh_token: str) -> dict:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            FITBIT_TOKEN_URL,
            data={
                "client_id": settings.FITBIT_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        return resp.json()


async def fitbit_revoke_token(access_token: str) -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            FITBIT_REVOKE_URL,
            data={
                "client_id": settings.FITBIT_CLIENT_ID,
                "token": access_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()


def oura_authorization_url() -> tuple[str, str, str]:
    settings = get_settings()
    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = generate_pkce()
    params = {
        "client_id": settings.OURA_CLIENT_ID,
        "response_type": "code",
        "scope": " ".join(OURA_SCOPES),
        "redirect_uri": settings.OURA_REDIRECT_URI,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{OURA_AUTH_URL}?{urlencode(params)}", state, code_verifier


async def oura_exchange_code(code: str, code_verifier: str) -> dict:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            OURA_TOKEN_URL,
            data={
                "client_id": settings.OURA_CLIENT_ID,
                "code": code,
                "code_verifier": code_verifier,
                "grant_type": "authorization_code",
                "redirect_uri": settings.OURA_REDIRECT_URI,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        return resp.json()


def withings_authorization_url() -> tuple[str, str, str]:
    settings = get_settings()
    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = generate_pkce()
    params = {
        "client_id": settings.WITHINGS_CLIENT_ID,
        "response_type": "code",
        "scope": WITHINGS_SCOPES,
        "redirect_uri": settings.WITHINGS_REDIRECT_URI,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{WITHINGS_AUTH_URL}?{urlencode(params)}", state, code_verifier


async def withings_exchange_code(code: str, code_verifier: str) -> dict:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=settings.OAUTH_HTTP_TIMEOUT) as client:
        resp = await client.post(
            WITHINGS_TOKEN_URL,
            data={
                "client_id": settings.WITHINGS_CLIENT_ID,
                "client_secret": settings.WITHINGS_CLIENT_SECRET,
                "code": code,
                "code_verifier": code_verifier,
                "grant_type": "authorization_code",
                "redirect_uri": settings.WITHINGS_REDIRECT_URI,
            },
        )
        resp.raise_for_status()
        return resp.json()
