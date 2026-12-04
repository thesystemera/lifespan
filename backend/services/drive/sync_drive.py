import asyncio
import uuid as _uuid
from datetime import datetime, timezone

import httpx
from google.oauth2.credentials import Credentials
from sqlalchemy import select as db_select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from db.database import async_session_maker
from models.document import HealthDocument
from models.integration import DriveSearchProfile, UserIntegration
from services import google_oauth
from services.progress_hub import ProgressTracker, upload_completed, make_group_key
from services.drive.client_drive import DriveClient
from services.document_ingest import ingest_document_bytes
from services.integration_helpers import exclusive_sync
from services import logger
settings = get_settings()

DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

async def _gather_files_for_profiles(client: DriveClient, profiles: list[DriveSearchProfile], page_size: int) -> list[dict]:
    if not profiles:
        return await client.list_health_files(page_size=page_size)

    seen_ids: set[str] = set()
    out: list[dict] = []
    for p in profiles:
        files = await client.list_files_for_profile(
            query_text=p.query,
            folder_id=p.folder_id,
            full_text=bool(p.full_text),
            page_size=page_size,
        )
        for f in files:
            if f["id"] in seen_ids:
                continue
            seen_ids.add(f["id"])
            out.append(f)
    return out

def drive_external_id(file_id: str) -> str:
    return f"drive:{file_id}"

async def _synced_drive_file_ids(user_id: str, file_ids: list[str]) -> set[str]:
    if not file_ids:
        return set()
    keys = {drive_external_id(fid): fid for fid in file_ids}
    async with async_session_maker() as session:
        result = await session.execute(
            db_select(HealthDocument.external_id).where(
                HealthDocument.user_id == user_id,
                HealthDocument.external_id.in_(list(keys)),
            )
        )
        return {keys[row[0]] for row in result.all()}

async def sync_drive_files(
    user_id: str,
    credentials: Credentials,
    max_files: int = 1000,
    *,
    profiles: list[DriveSearchProfile] | None = None,
    progress=None,
) -> dict:

    client = DriveClient(credentials)
    counters = {"downloaded": 0, "skipped": 0, "processed": 0, "other": 0, "failed": 0}
    counters_lock = asyncio.Lock()
    sem = asyncio.Semaphore(settings.INTEGRATION_PARALLEL_FETCH)

    async def _process_one(f: dict):
        try:
            await _process_file(f)
        except (httpx.HTTPError, SQLAlchemyError, OSError, RuntimeError, ValueError) as e:
            logger.warning("Drive file sync failed: %s (%s) %s", f.get("name"), f.get("id"), e)
            async with counters_lock:
                counters["failed"] += 1
            if progress:
                await progress(f.get("name") or f.get("id") or "file", "failed")

    async def _process_file(f: dict):
        file_id = f["id"]
        file_name = f["name"]
        mime_type = f.get("mimeType", "application/octet-stream")
        async with sem:
            async with async_session_maker() as session:
                existing = await session.execute(
                    db_select(HealthDocument.id).where(
                        HealthDocument.user_id == user_id,
                        HealthDocument.external_id == drive_external_id(file_id),
                    )
                )
                if existing.scalar_one_or_none():
                    async with counters_lock:
                        counters["skipped"] += 1
                    if progress:
                        await progress(file_name, "skipped")
                    return

            if progress:
                await progress(file_name, "downloading")

            try:
                content, name, _mime = await client.download_file(file_id, file_name, mime_type)
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
                logger.warning("Drive download failed: %s (%s) %s", file_name, file_id, e)
                async with counters_lock:
                    counters["failed"] += 1
                if progress:
                    await progress(file_name, "failed")
                return

            async with counters_lock:
                counters["downloaded"] += 1

            if progress:
                await progress(file_name, "extracting")

            async with async_session_maker() as session:
                doc = await ingest_document_bytes(session,
                    user_id=user_id,
                    content=content,
                    filename=name,
                    notes=f"Synced from Google Drive: {name}",
                    recorded_at=datetime.now(timezone.utc),
                )
                if doc is None:
                    async with counters_lock:
                        counters["skipped"] += 1
                    if progress:
                        await progress(file_name, "skipped")
                    return

                extracted = {**(doc.extracted_data or {}), "_drive_file_id": file_id}
                doc.extracted_data = extracted
                doc.external_id = drive_external_id(file_id)
                await session.commit()

                if extracted.get("_other_flag"):
                    async with counters_lock:
                        counters["other"] += 1
                    if progress:
                        await progress(file_name, "other")
                    return

                async with counters_lock:
                    counters["processed"] += 1

            if progress:
                await progress(file_name, "done")

    try:
        found = await _gather_files_for_profiles(client, profiles or [], max_files)
        synced_ids = await _synced_drive_file_ids(user_id, [f["id"] for f in found])
        files = [f for f in found if f["id"] not in synced_ids]
        counters["skipped"] += len(found) - len(files)
        cap = settings.SYNC_MAX_DRIVE_FILES_PER_RUN
        if len(files) > cap:
            logger.integration("sync_drive_files CAP user=%s pending=%d > limit=%d — processing first %d", user_id, len(files), cap, cap)
            files = files[:cap]
        logger.integration("sync_drive_files user=%s found=%d processing=%d profiles=%d", user_id, len(found), len(files), len(profiles or []))
        await asyncio.gather(*(_process_one(f) for f in files))
        logger.integration("sync_drive_files DONE user=%s counters=%s", user_id, counters)
    finally:
        await client.close()

    return {
        "files_found": len(found),
        **counters,
        "other_filtered": counters["other"],
    }

async def start_integrations_drive_sync(
    user_id: str,
    access_token: str,
    refresh_token: str | None,
    db: AsyncSession | None = None,
    integration_id: str | None = None,
) -> dict:
    creds = google_oauth.credentials_from_tokens(access_token, refresh_token, DRIVE_SCOPES)

    profiles: list[DriveSearchProfile] = []
    if db is not None:
        prof_result = await db.execute(
            db_select(DriveSearchProfile).where(
                DriveSearchProfile.user_id == user_id,
                DriveSearchProfile.is_active == True,
            )
        )
        profiles = list(prof_result.scalars().all())

    job_id = f"drive_sync_{user_id}_{_uuid.uuid4().hex[:8]}"
    tracker = ProgressTracker(user_id, job_id, "drive_sync", "Drive sync",
                              group_key=make_group_key("sync", "drive"))

    async def _progress(filename: str, status: str):
        if status == "downloading":
            await tracker.stage("Downloading", detail={"file": filename})
        elif status in ("done", "other", "failed"):
            label = {"done": "Processed", "other": "Other", "failed": "Failed"}[status]
            await upload_completed(user_id, f"{job_id}/{filename}", filename, label,
                                   group_key=make_group_key("sync", "drive"))

    async def _run():
        async with exclusive_sync(f"drive:{integration_id or user_id}", integration_id) as acquired:
            if not acquired:
                logger.integration("Drive sync already running user=%s integration=%s - skipped", user_id, integration_id)
                return
            try:
                await tracker.started()
                result = await sync_drive_files(user_id, creds, profiles=profiles, progress=_progress)
                if integration_id:
                    async with async_session_maker() as session:
                        integration = await session.get(UserIntegration, _uuid.UUID(integration_id))
                        if integration:
                            integration.last_synced_at = datetime.now(timezone.utc)
                            await session.commit()
                await tracker.completed({**result, "message": "Drive sync complete"}, stage="Drive sync complete")
            except (httpx.HTTPError, SQLAlchemyError, OSError, ValueError, RuntimeError):
                logger.exception("Drive sync failed for user %s", user_id)
                await tracker.failed("Drive sync failed - check token and try reconnecting")

    spawn(_run())
    return {
        "message": "Drive sync started. Progress will appear as toast notifications.",
        "job_id": job_id,
        "profiles": len(profiles),
    }
