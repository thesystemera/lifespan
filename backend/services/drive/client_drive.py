import asyncio
import httpx
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

from core.config import get_settings
from services import logger

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
HEALTH_MIME_TYPES = {
    "application/pdf",
    "image/png", "image/jpeg", "image/jpg",
    "text/plain", "text/csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
}
HEALTH_KEYWORDS = [
    "blood", "lab", "report", "health", "medical", "doctor", "gp", "prescription",
    "vaccine", "scan", "xray", "imaging", "diagnosis", "test", "result", "patient",
    "clinic", "hospital", "surgery", "referral", "discharge", "allergy", "medication",
    "supplement", "weight", "exercise", "sleep", "diet", "nutrition",
]

def _escape_q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")

class DriveClient:
    def __init__(self, credentials: Credentials):
        settings = get_settings()
        self.creds = credentials
        self._client = httpx.AsyncClient(
            timeout=settings.WEARABLE_HTTP_TIMEOUT,
        )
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
                    logger.warning("Drive 5xx — retry %d/%d in %.1fs", attempt + 1, self._retries, delay)
                    await asyncio.sleep(delay)
                    last_err = e
                    continue
                raise
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as e:
                if attempt < self._retries:
                    delay = self._retry_delay * (2 ** attempt)
                    logger.warning("Drive %s — retry %d/%d in %.1fs", type(e).__name__, attempt + 1, self._retries, delay)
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
            f"{DRIVE_API_BASE}{path}",
            params=params,
            headers={"Authorization": f"Bearer {self.creds.token}"},
        )
        resp.raise_for_status()
        return resp.json()

    async def _download(self, file_id: str) -> bytes:
        self._ensure_fresh()
        return await self._retry(lambda: self._do_download(file_id))

    async def _do_download(self, file_id: str) -> bytes:
        resp = await self._client.get(
            f"{DRIVE_API_BASE}/files/{file_id}",
            params={"alt": "media"},
            headers={"Authorization": f"Bearer {self.creds.token}"},
        )
        resp.raise_for_status()
        return resp.content

    async def list_health_files(self, page_size: int = 50) -> list[dict]:
        mime_query = " or ".join(f"mimeType='{m}'" for m in HEALTH_MIME_TYPES)
        keyword_query = " or ".join(f"name contains '{k}'" for k in HEALTH_KEYWORDS[:10])
        q = f"({mime_query}) and ({keyword_query}) and trashed=false"
        return await self._list_with_q(q, page_size)

    async def list_files_for_profile(
        self,
        query_text: str,
        folder_id: str | None = None,
        full_text: bool = False,
        page_size: int = 100,
    ) -> list[dict]:
        clauses = ["trashed=false"]
        mime_query = " or ".join(f"mimeType='{m}'" for m in HEALTH_MIME_TYPES)
        clauses.append(f"({mime_query})")

        if query_text:
            esc = _escape_q(query_text)
            field = "fullText" if full_text else "name"
            clauses.append(f"{field} contains '{esc}'")

        if folder_id:
            clauses.append(f"'{_escape_q(folder_id)}' in parents")

        q = " and ".join(clauses)
        return await self._list_with_q(q, page_size)

    async def list_folders(self, page_size: int = 100) -> list[dict]:
        q = "mimeType='application/vnd.google-apps.folder' and trashed=false"
        params = {
            "pageSize": min(page_size, 100),
            "fields": "files(id,name,parents)",
            "q": q,
            "orderBy": "name",
        }
        result = await self._get("/files", params)
        return result.get("files", [])

    async def _list_with_q(self, q: str, page_size: int) -> list[dict]:
        files: list[dict] = []
        page_token = None
        while len(files) < page_size:
            params = {
                "pageSize": min(page_size, 100),
                "fields": "nextPageToken,files(id,name,mimeType,createdTime,size,webViewLink)",
                "q": q,
                "orderBy": "createdTime desc",
            }
            if page_token:
                params["pageToken"] = page_token

            result = await self._get("/files", params)
            files.extend(result.get("files", []))
            page_token = result.get("nextPageToken")
            if not page_token:
                break

        return files[:page_size]

    async def download_file(self, file_id: str, file_name: str, mime_type: str) -> tuple[bytes, str, str]:
        if mime_type == "application/vnd.google-apps.document":
            content = await self._export(file_id, "application/pdf")
            return content, file_name + ".pdf", "application/pdf"
        if mime_type == "application/vnd.google-apps.spreadsheet":
            content = await self._export(file_id, "text/csv")
            return content, file_name + ".csv", "text/csv"
        content = await self._download(file_id)
        return content, file_name, mime_type

    async def _export(self, file_id: str, mime: str) -> bytes:
        self._ensure_fresh()
        return await self._retry(lambda: self._do_export(file_id, mime))

    async def _do_export(self, file_id: str, mime: str) -> bytes:
        resp = await self._client.get(
            f"{DRIVE_API_BASE}/files/{file_id}/export",
            params={"mimeType": mime},
            headers={"Authorization": f"Bearer {self.creds.token}"},
        )
        resp.raise_for_status()
        return resp.content