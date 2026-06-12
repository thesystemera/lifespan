import asyncio
from datetime import date
from typing import Any

import httpx

from core.config import get_settings
from services import logger


class BaseWearableClient:
    def __init__(self, access_token: str, base_url: str):
        settings = get_settings()
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=settings.WEARABLE_HTTP_TIMEOUT,
        )
        self._retries = settings.WEARABLE_HTTP_RETRIES
        self._retry_delay = settings.WEARABLE_HTTP_RETRY_DELAY

    async def close(self):
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        return await self._retry(lambda: self._client.get(path, params=params))

    async def _post(self, path: str, data: dict) -> dict[str, Any]:
        return await self._retry(lambda: self._client.post(path, data=data))

    async def _retry(self, fn):
        last_err = None
        for attempt in range(self._retries + 1):
            try:
                resp = await fn()
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPStatusError as e:
                if e.response.status_code >= 500 and attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("Wearable 5xx — retry %d/%d in %.1fs", attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as e:
                if attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("Wearable %s — retry %d/%d in %.1fs", type(e).__name__, attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
        raise last_err


class FitbitClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://api.fitbit.com")

    async def get_heart_rate(self, day: date | None = None) -> dict:
        d = day or date.today()
        return await self._get(f"/1/user/-/activities/heart/date/{d.isoformat()}/1d.json")

    async def get_sleep(self, day: date | None = None) -> dict:
        d = day or date.today()
        return await self._get(f"/1.2/user/-/sleep/date/{d.isoformat()}.json")

    async def get_activity_summary(self, day: date | None = None) -> dict:
        d = day or date.today()
        return await self._get(f"/1/user/-/activities/date/{d.isoformat()}.json")

    async def get_weight(self, start: date, end: date | None = None) -> dict:
        e = end or start
        return await self._get(f"/1/user/-/body/weight/date/{start.isoformat()}/{e.isoformat()}.json")

    async def get_spo2(self, day: date | None = None) -> dict:
        d = day or date.today()
        return await self._get(f"/1/user/-/spo2/date/{d.isoformat()}.json")

    async def get_hrv(self, day: date | None = None) -> dict:
        d = day or date.today()
        return await self._get(f"/1/user/-/hrv/date/{d.isoformat()}.json")


class OuraClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://api.ouraring.com/v2")

    async def get_daily_sleep(self, start: date, end: date | None = None) -> list[dict]:
        end = end or start
        data = await self._get("/usercollection/daily_sleep", {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        })
        return data.get("data", [])

    async def get_daily_activity(self, start: date, end: date | None = None) -> list[dict]:
        end = end or start
        data = await self._get("/usercollection/daily_activity", {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        })
        return data.get("data", [])

    async def get_daily_readiness(self, start: date, end: date | None = None) -> list[dict]:
        end = end or start
        data = await self._get("/usercollection/daily_readiness", {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        })
        return data.get("data", [])

    async def get_workout(self, start: date, end: date | None = None) -> list[dict]:
        end = end or start
        data = await self._get("/usercollection/workout", {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        })
        return data.get("data", [])


class WithingsClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://wbsapi.withings.net")

    async def get_measurements(self, lastupdate: int | None = None) -> list[dict]:
        payload: dict = {"action": "getmeas"}
        if lastupdate:
            payload["lastupdate"] = str(lastupdate)
        result = await self._post("/measure", payload)
        groups = result.get("body", {}).get("measuregrps", [])
        return groups

    async def get_sleep(self, startdate: str, enddate: str) -> list[dict]:
        result = await self._post("/v2/sleep", {
            "action": "getsummary",
            "startdateymd": startdate,
            "enddateymd": enddate,
        })
        return result.get("body", {}).get("series", [])

    async def get_activity(self, startdateymd: str, enddateymd: str) -> list[dict]:
        result = await self._post("/v2/measure", {
            "action": "getactivity",
            "startdateymd": startdateymd,
            "enddateymd": enddateymd,
        })
        return result.get("body", {}).get("activities", [])
