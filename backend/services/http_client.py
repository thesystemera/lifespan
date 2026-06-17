import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from google.oauth2.credentials import Credentials

from core.config import get_settings
from services import logger

_RETRYABLE = (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)


class RetryingHttpClient:
    log_label = "HTTP"

    def __init__(self, **client_kwargs: Any):
        settings = get_settings()
        client_kwargs.setdefault("timeout", settings.INTEGRATION_HTTP_TIMEOUT)
        self._client = httpx.AsyncClient(**client_kwargs)
        self._retries = settings.INTEGRATION_HTTP_RETRIES
        self._retry_delay = settings.INTEGRATION_HTTP_RETRY_DELAY

    async def close(self):
        await self._client.aclose()

    async def _retry(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        last_err = None
        for attempt in range(self._retries + 1):
            try:
                return await fn()
            except httpx.HTTPStatusError as e:
                if e.response.status_code >= 500 and attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("%s 5xx — retry %d/%d in %.1fs", self.log_label, attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
            except _RETRYABLE as e:
                if attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("%s %s — retry %d/%d in %.1fs", self.log_label, type(e).__name__, attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
        raise last_err


class GoogleApiClient(RetryingHttpClient):
    def __init__(self, credentials: Credentials):
        super().__init__()
        self.creds = credentials

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.creds.token}"}
