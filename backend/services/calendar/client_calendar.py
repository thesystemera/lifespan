from datetime import datetime
from urllib.parse import quote

from services.http_client import GoogleApiClient

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


class CalendarClient(GoogleApiClient):
    log_label = "Calendar"

    async def _get(self, path: str, params: dict | None = None) -> dict:
        return await self._retry(lambda: self._do_get(path, params))

    async def _do_get(self, path: str, params: dict | None = None) -> dict:
        resp = await self._client.get(
            f"{CALENDAR_API_BASE}{path}",
            params=params,
            headers=self._auth_headers(),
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
