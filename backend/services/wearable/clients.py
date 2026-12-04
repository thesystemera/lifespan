from datetime import date
from typing import Any

from services.http_client import RetryingHttpClient

class BaseWearableClient(RetryingHttpClient):
    log_label = "Wearable"

    def __init__(self, access_token: str, base_url: str):
        super().__init__(base_url=base_url, headers={"Authorization": f"Bearer {access_token}"})

    async def _get(self, path: str, params: dict | None = None) -> Any:
        return await self._retry(lambda: self._request("GET", path, params=params))

    async def _post(self, path: str, data: dict) -> Any:
        return await self._retry(lambda: self._request("POST", path, data=data))

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self._client.request(method, path, **kwargs)
        resp.raise_for_status()
        return resp.json()

class FitbitClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://api.fitbit.com")

    async def get_activity_series(self, resource: str, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1/user/-/activities/{resource}/date/{start.isoformat()}/{end.isoformat()}.json")
        return data.get(f"activities-{resource}", []) if isinstance(data, dict) else []

    async def get_heart_rate_range(self, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1/user/-/activities/heart/date/{start.isoformat()}/{end.isoformat()}.json")
        return data.get("activities-heart", []) if isinstance(data, dict) else []

    async def get_sleep_range(self, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1.2/user/-/sleep/date/{start.isoformat()}/{end.isoformat()}.json")
        return data.get("sleep", []) if isinstance(data, dict) else []

    async def get_weight_logs(self, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1/user/-/body/log/weight/date/{start.isoformat()}/{end.isoformat()}.json")
        return data.get("weight", []) if isinstance(data, dict) else []

    async def get_spo2_range(self, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1/user/-/spo2/date/{start.isoformat()}/{end.isoformat()}.json")
        if isinstance(data, list):
            return data
        return [data] if isinstance(data, dict) and data.get("dateTime") else []

    async def get_hrv_range(self, start: date, end: date) -> list[dict]:
        data = await self._get(f"/1/user/-/hrv/date/{start.isoformat()}/{end.isoformat()}.json")
        return data.get("hrv", []) if isinstance(data, dict) else []

class OuraClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://api.ouraring.com/v2")

    async def _collection(self, name: str, start: date, end: date) -> list[dict]:
        items: list[dict] = []
        params: dict[str, str] = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        while True:
            data = await self._get(f"/usercollection/{name}", dict(params))
            items.extend(data.get("data", []) if isinstance(data, dict) else [])
            next_token = data.get("next_token") if isinstance(data, dict) else None
            if not next_token:
                return items
            params["next_token"] = next_token

    async def get_daily_sleep(self, start: date, end: date) -> list[dict]:
        return await self._collection("daily_sleep", start, end)

    async def get_sleep_periods(self, start: date, end: date) -> list[dict]:
        return await self._collection("sleep", start, end)

    async def get_daily_activity(self, start: date, end: date) -> list[dict]:
        return await self._collection("daily_activity", start, end)

    async def get_daily_spo2(self, start: date, end: date) -> list[dict]:
        return await self._collection("daily_spo2", start, end)

    async def get_workout(self, start: date, end: date) -> list[dict]:
        return await self._collection("workout", start, end)

class WithingsApiError(RuntimeError):
    def __init__(self, status: int, error: str | None):
        super().__init__(f"Withings API status={status} error={error}")
        self.status = status

class WithingsClient(BaseWearableClient):
    def __init__(self, access_token: str):
        super().__init__(access_token, "https://wbsapi.withings.net")

    async def _call(self, path: str, payload: dict) -> list[tuple[dict, dict]]:
        pages: list[tuple[dict, dict]] = []
        request = dict(payload)
        while True:
            result = await self._post(path, request)
            status = result.get("status") if isinstance(result, dict) else None
            if status != 0:
                raise WithingsApiError(status if isinstance(status, int) else -1, result.get("error") if isinstance(result, dict) else None)
            body = result.get("body") or {}
            pages.append((result, body))
            if not body.get("more") or body.get("offset") in (None, request.get("offset")):
                return pages
            request["offset"] = body["offset"]

    async def get_measurements(self, startdate: int, enddate: int) -> list[dict]:
        pages = await self._call("/measure", {
            "action": "getmeas",
            "category": "1",
            "startdate": str(startdate),
            "enddate": str(enddate),
        })
        return [group for _result, body in pages for group in body.get("measuregrps", [])]

    async def get_sleep(self, startdate: str, enddate: str) -> list[dict]:
        pages = await self._call("/v2/sleep", {
            "action": "getsummary",
            "startdateymd": startdate,
            "enddateymd": enddate,
            "data_fields": "deepsleepduration,lightsleepduration,remsleepduration,wakeupduration,total_sleep_time,sleep_efficiency,sleep_score,hr_average,rr_average",
        })
        return [series for _result, body in pages for series in body.get("series", [])]

    async def get_activity(self, startdateymd: str, enddateymd: str) -> list[dict]:
        pages = await self._call("/v2/measure", {
            "action": "getactivity",
            "startdateymd": startdateymd,
            "enddateymd": enddateymd,
            "data_fields": "steps,distance,calories,totalcalories,soft,moderate,intense",
        })
        return [activity for _result, body in pages for activity in body.get("activities", [])]
