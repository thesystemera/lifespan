import asyncio
from datetime import datetime
from urllib.parse import quote

import httpx
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from core.config import get_settings
from services import logger

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


class CalendarClient:
    def __init__(self, credentials: Credentials):
        settings = get_settings()
        self.creds = credentials
        self._client = httpx.AsyncClient(timeout=settings.WEARABLE_HTTP_TIMEOUT)
        self._retries = settings.WEARABLE_HTTP_RETRIES
        self._retry_delay = settings.WEARABLE_HTTP_RETRY_DELAY

    async def close(self):
        await self._client.aclose()

    def _ensure_fresh(self):
        if self.creds.expired and self.creds.refresh_token:
            self.creds.refresh(Request())

    async def _retry(self, fn):
        last_err = None
        for attempt in range(self._retries + 1):
            try:
                return await fn()
            except httpx.HTTPStatusError as e:
                if e.response.status_code >= 500 and attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("Calendar 5xx retry %d/%d in %.1fs", attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as e:
                if attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("Calendar %s retry %d/%d in %.1fs", type(e).__name__, attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
        raise last_err

    async def _get(self, path: str, params: dict | None = None) -> dict:
        self._ensure_fresh()
        return await self._retry(lambda: self._do_get(path, params))

    async def _do_get(self, path: str, params: dict | None = None) -> dict:
        resp = await self._client.get(
            f"{CALENDAR_API_BASE}{path}",
            params=params,
            headers={"Authorization": f"Bearer {self.creds.token}"},
        )
        resp.raise_for_status()
        return resp.json()

    async def list_calendars(self, page_size: int = 100) -> list[dict]:
        calendars: list[dict] = []
        page_token = None
        while True:
            params = {
                "maxResults": min(page_size, 250),
                "minAccessRole": "reader",
            }
            if page_token:
                params["pageToken"] = page_token
            result = await self._get("/users/me/calendarList", params)
            calendars.extend(result.get("items", []))
            page_token = result.get("nextPageToken")
            if not page_token:
                break
        return calendars

    async def list_events(
        self,
        calendar_id: str,
        *,
        time_min: datetime,
        time_max: datetime,
        max_results: int = 250,
    ) -> list[dict]:
        events: list[dict] = []
        page_token = None
        while len(events) < max_results:
            params = {
                "timeMin": time_min.isoformat(),
                "timeMax": time_max.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": min(max_results - len(events), 250),
            }
            if page_token:
                params["pageToken"] = page_token
            result = await self._get(f"/calendars/{quote(calendar_id, safe='')}/events", params)
            events.extend(result.get("items", []))
            page_token = result.get("nextPageToken")
            if not page_token:
                break
        return events[:max_results]
