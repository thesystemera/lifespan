from datetime import datetime

from google.oauth2.credentials import Credentials as GoogleCreds
import datetime as _dt
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import decrypt_token
from models.document import HealthDocument
from models.integration import CalendarEventArchive, DriveSearchProfile, EmailArchive, UserIntegration
from services.calendar.sync_calendar import start_integrations_calendar_sync
from services.drive.client_drive import DriveClient
from services.drive.sync_drive import start_integrations_drive_sync
from services.gmail.client_gmail import GmailClient
from services.gmail.sync_gmail import start_integrations_gmail_sync
from services.wearable.sync_fitbit import start_integrations_fitbit_sync
from services.wearable.sync_oura import start_integrations_oura_sync
from services.wearable.sync_withings import start_integrations_withings_sync

from .helpers import SORT_VALUES, apply_sort, settings

INTEGRATIONS_SCHEMAS = [
    {
        "name": "integrations_gmail",
        "cost": "low",
        "description": "Gmail integration command. Use action='archive_search' to search already-synced email archive rows, action='search' to preview live Gmail query results without downloading bodies, and action='sync' to explicitly start a background Gmail sync from provided queries or the latest integrations document. Normal setup usually saves a create_document(document_type='integrations') record; the existing Gmail watcher starts sync automatically from that document.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["archive_search", "search", "sync"],
                    "description": "archive_search reads synced email archive rows. search previews Gmail results. sync explicitly starts Gmail background sync."
                },
                "subject_keyword": {"type": "string", "description": "Search in email subject lines."},
                "from_address": {"type": "string", "description": "Filter by sender email domain or address."},
                "start_date": {"type": "string", "description": "ISO date (YYYY-MM-DD)."},
                "end_date": {"type": "string", "description": "ISO date (YYYY-MM-DD)."},
                "limit": {"type": "integer", "description": "Max results. Default 10."},
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order. Default 'recent' (newest first)."
                },
                "query": {
                    "type": "string",
                    "description": "For search: a Gmail search query. Examples: 'from:iherb.com', '\"lab results\" OR \"blood test\"', 'from:doctor has:attachment'."
                },
                "max_results": {
                    "type": "integer",
                    "description": "Max messages to preview (default 10, max 30)."
                },
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "For sync: Gmail queries to sync. If omitted, reads from the most recent integrations document."
                },
                "lookback_days": {
                    "type": "integer",
                    "description": "For sync: days to search back. Defaults to 1825 (5 years)."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "integrations_drive",
        "cost": "medium",
        "description": "Google Drive integration command. Use action='list_folders' to return Drive folder names and IDs, action='search' to preview matching files without downloading them, and action='sync' to save optional profiles and start the background Drive import.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list_folders", "search", "sync"],
                    "description": "list_folders maps folder structure. search previews files. sync saves profiles and starts import."
                },
                "query": {"type": "string", "description": "For search and sync profiles: query text."},
                "full_text": {"type": "boolean", "description": "Search file contents instead of filenames."},
                "folder_id": {"type": "string", "description": "Restrict to a Drive folder ID from list_folders."},
                "max_results": {"type": "integer", "description": "Max search results (default 20, max 100)."},
                "profiles": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "display_name": {"type": "string"},
                            "query": {"type": "string"},
                            "folder_id": {"type": "string"},
                            "folder_name": {"type": "string"},
                            "full_text": {"type": "boolean"}
                        }
                    },
                    "description": "For sync: Drive search profiles to save and run."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "integrations_calendar",
        "cost": "low",
        "description": "Google Calendar integration command. Use action='search' to search already-synced calendar events by date/text/health-only filters, and action='sync' to start a background Calendar sync. Calendar events are useful context for stress, HRV, sleep, and appointment-day correlation questions.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "sync"],
                    "description": "search reads synced calendar archive rows. sync pulls recent Calendar events in the background."
                },
                "query": {"type": "string", "description": "Text to match in title, location, description, organizer, or calendar name."},
                "start_date": {"type": "string", "description": "ISO date (YYYY-MM-DD)."},
                "end_date": {"type": "string", "description": "ISO date (YYYY-MM-DD)."},
                "health_only": {"type": "boolean", "description": "Only return events classified as likely health appointments."},
                "limit": {"type": "integer", "description": "Max results. Default 25, max 100."},
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order. Default 'recent' (newest first)."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "integrations_wearable",
        "cost": "high",
        "description": "Wearable integration command. Use action='sync' with provider='fitbit', 'oura', or 'withings' to pull wearable metrics from a connected account. Progress appears as toast notifications.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["sync"],
                    "description": "Currently supports sync."
                },
                "provider": {
                    "type": "string",
                    "enum": ["fitbit", "oura", "withings"],
                    "description": "Wearable provider to sync."
                },
            },
            "required": ["action", "provider"]
        }
    },
]

async def _active_integration(db: AsyncSession, user_id: str, provider: str) -> UserIntegration | None:
    result = await db.execute(
        select(UserIntegration).where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == provider,
            UserIntegration.is_active == True,
        ).limit(1)
    )
    return result.scalar_one_or_none()

async def _gmail_archive_search(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(EmailArchive).where(EmailArchive.user_id == user_id)

    if args.get("subject_keyword"):
        query = query.where(EmailArchive.subject.ilike(f"%{args['subject_keyword']}%"))
    if args.get("from_address"):
        query = query.where(EmailArchive.from_address.ilike(f"%{args['from_address']}%"))
    if args.get("start_date"):
        dt = datetime.fromisoformat(args["start_date"])
        query = query.where(EmailArchive.date >= dt)
    if args.get("end_date"):
        dt = datetime.fromisoformat(args["end_date"])
        query = query.where(EmailArchive.date <= dt)

    query = apply_sort(query, args.get("sort", "recent"), EmailArchive.date, EmailArchive.subject).limit(args.get("limit", 10))
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "subject": r.subject,
            "from_address": r.from_address,
            "date": r.date.isoformat() if r.date else None,
            "attachment_count": r.attachment_count,
            "ai_summary": r.ai_extracted.get("raw_summary") if r.ai_extracted else None,
        }
        for r in rows
    ]

async def _gmail_live_search(args: dict, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, "gmail")
    if not integration or not integration.access_token_encrypted:
        return {"error": "Gmail not connected. Please connect Gmail in Integrations first."}

    query = args["query"].strip()
    if not query:
        raise ValueError("query is required")

    max_results = min(args.get("max_results", 10) or 10, 30)
    access_token = decrypt_token(integration.access_token_encrypted)
    gmail = GmailClient(access_token)

    messages, _ = gmail.search_messages(query, max_results=max_results)
    if not messages:
        return {"mode": "search", "query": query, "results": [], "total": 0}

    results = []
    for msg in messages:
        try:
            meta = gmail.get_message_metadata(msg["id"])
            headers = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
            results.append({
                "message_id": msg["id"],
                "thread_id": msg.get("threadId"),
                "from": headers.get("from", "(unknown)"),
                "subject": headers.get("subject", "(no subject)"),
                "date": headers.get("date", ""),
            })
        except (ValueError, KeyError, OSError):
            continue

    return {"mode": "search", "query": query, "results": results, "total": len(results)}

def _drive_creds(integration: UserIntegration) -> tuple[str, str | None, GoogleCreds]:
    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None
    creds = GoogleCreds(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    return access_token, refresh_token, creds

async def _drive_search(args: dict, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, "drive")
    if not integration or not integration.access_token_encrypted:
        return {"error": "Drive not connected. Please connect Google Drive in Integrations first."}

    _, _, creds = _drive_creds(integration)

    if args.get("action") == "list_folders":
        client = DriveClient(creds)
        try:
            folders = await client.list_folders(page_size=100)
            return {"mode": "folders", "folders": [{"id": f["id"], "name": f["name"]} for f in folders]}
        finally:
            await client.close()

    query = (args.get("query") or "").strip()
    folder_id = (args.get("folder_id") or "").strip() or None
    full_text = bool(args.get("full_text", False))
    max_results = min(args.get("max_results", 20) or 20, 100)

    if not query and not folder_id:
        return {"error": "Provide query or folder_id, or use action='list_folders'."}

    client = DriveClient(creds)
    try:
        files = await client.list_files_for_profile(
            query_text=query, folder_id=folder_id, full_text=full_text, page_size=max_results,
        )
        return {
            "mode": "search",
            "query": query,
            "folder_id": folder_id,
            "full_text": full_text,
            "results": [{
                "drive_id": f["id"],
                "name": f["name"],
                "mime_type": f.get("mimeType", ""),
                "created": f.get("createdTime", ""),
                "size": f.get("size", 0),
            } for f in files],
            "total": len(files),
        }
    finally:
        await client.close()

def _parse_start_date(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=_dt.timezone.utc)

def _parse_end_date(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if "T" not in value:
        dt = dt + _dt.timedelta(days=1)
    return dt if dt.tzinfo else dt.replace(tzinfo=_dt.timezone.utc)

def _preview(value: str | None, limit: int = 240) -> str | None:
    if not value:
        return None
    cleaned = " ".join(value.split())
    return cleaned[:limit] if cleaned else None

async def _calendar_archive_search(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(CalendarEventArchive).where(CalendarEventArchive.user_id == user_id)

    text = (args.get("query") or "").strip()
    if text:
        pattern = f"%{text}%"
        query = query.where(
            CalendarEventArchive.title.ilike(pattern)
            | CalendarEventArchive.description.ilike(pattern)
            | CalendarEventArchive.location.ilike(pattern)
            | CalendarEventArchive.organizer_email.ilike(pattern)
            | CalendarEventArchive.calendar_summary.ilike(pattern)
        )
    if args.get("start_date"):
        query = query.where(CalendarEventArchive.start_at >= _parse_start_date(args["start_date"]))
    if args.get("end_date"):
        query = query.where(CalendarEventArchive.start_at < _parse_end_date(args["end_date"]))
    if args.get("health_only"):
        query = query.where(CalendarEventArchive.is_health_related == True)

    limit = min(args.get("limit", 25) or 25, 100)
    query = apply_sort(query, args.get("sort", "recent"), CalendarEventArchive.start_at, CalendarEventArchive.title).limit(limit)
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "title": r.title,
            "calendar": r.calendar_summary,
            "start_at": r.start_at.isoformat() if r.start_at else None,
            "end_at": r.end_at.isoformat() if r.end_at else None,
            "all_day": r.all_day,
            "location": r.location,
            "organizer_email": r.organizer_email,
            "attendees_count": r.attendees_count,
            "event_type": r.event_type,
            "is_health_related": r.is_health_related,
            "description": _preview(r.description),
        }
        for r in rows
    ]

async def _gmail_queries_from_latest_document(db: AsyncSession, user_id: str) -> list[str]:
    doc_result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "integrations",
        ).order_by(desc(HealthDocument.recorded_at)).limit(1)
    )
    doc = doc_result.scalar_one_or_none()
    if not doc or not doc.extracted_data:
        return []
    ed = doc.extracted_data
    for key in ("gmail_queries", "integrations_config", "queries", "sender_queries"):
        if isinstance(ed.get(key), list):
            return ed[key]
    if isinstance(ed.get("extracted"), dict):
        inner = ed["extracted"]
        for key in ("gmail_queries", "integrations_config", "queries"):
            if isinstance(inner.get(key), list):
                return inner[key]
    for val in ed.values():
        if isinstance(val, list) and all(isinstance(v, str) for v in val[:3]):
            return val
    return []

async def _sync_gmail(args: dict, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, "gmail")
    if not integration or not integration.access_token_encrypted:
        return {"error": "Gmail not connected. Please connect Gmail in Integrations first."}

    queries: list[str] = args.get("queries") or []
    if not queries:
        queries = await _gmail_queries_from_latest_document(db, user_id)
    if not queries:
        raise ValueError("No Gmail queries found. Pass queries directly or save an integrations document with gmail_queries.")

    sync_result = await start_integrations_gmail_sync(user_id, queries, integration, db, lookback_days=args.get("lookback_days"))
    await db.commit()
    return {"mode": "sync", "provider": "gmail", **sync_result}

async def _sync_drive(args: dict, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, "drive")
    if not integration or not integration.access_token_encrypted:
        return {"error": "Drive not connected. Please connect Google Drive in Integrations first."}

    access_token, refresh_token, _ = _drive_creds(integration)
    new_profiles: list[DriveSearchProfile] = []
    for p in (args.get("profiles") or []):
        q = (p.get("query") or "").strip()
        if not q:
            continue
        existing = await db.execute(
            select(DriveSearchProfile).where(
                DriveSearchProfile.user_id == user_id,
                DriveSearchProfile.query == q,
                DriveSearchProfile.folder_id == (p.get("folder_id") or None),
            )
        )
        if existing.scalar_one_or_none():
            continue
        profile = DriveSearchProfile(
            user_id=user_id,
            display_name=p.get("display_name") or q,
            query=q,
            folder_id=p.get("folder_id"),
            folder_name=p.get("folder_name"),
            full_text=bool(p.get("full_text", False)),
            is_active=True,
        )
        db.add(profile)
        new_profiles.append(profile)
    await db.commit()

    sync_result = await start_integrations_drive_sync(user_id, access_token, refresh_token, db)
    return {"mode": "sync", "provider": "drive", "profiles_created": len(new_profiles), **sync_result}

async def _sync_calendar(_args: dict, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, "calendar")
    if not integration or not integration.access_token_encrypted:
        return {"error": "Calendar not connected. Please connect Google Calendar in Integrations first."}

    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None
    sync_result = await start_integrations_calendar_sync(user_id, access_token, refresh_token, db, str(integration.id))
    return {"mode": "sync", "provider": "calendar", **sync_result}

async def _sync_wearable(provider: str, user_id: str, db: AsyncSession) -> dict:
    integration = await _active_integration(db, user_id, provider)
    if not integration or not integration.access_token_encrypted:
        return {"error": f"{provider.title()} not connected. Please connect {provider.title()} in Integrations first."}

    access_token = decrypt_token(integration.access_token_encrypted)
    refresh_token = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else None
    if provider == "fitbit":
        return start_integrations_fitbit_sync(user_id, access_token, refresh_token or "", db)
    if provider == "oura":
        return start_integrations_oura_sync(user_id, access_token, db)
    if provider == "withings":
        return start_integrations_withings_sync(user_id, access_token, db)
    raise ValueError("Unknown wearable provider")

async def _integrations_gmail(args: dict, user_id: str, db: AsyncSession) -> dict | list[dict]:
    action = args["action"]
    if action == "archive_search":
        return await _gmail_archive_search(args, user_id, db)
    if action == "search":
        return await _gmail_live_search(args, user_id, db)
    if action == "sync":
        return await _sync_gmail(args, user_id, db)
    raise ValueError("action must be archive_search, search, or sync")

async def _integrations_drive(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    if action in {"list_folders", "search"}:
        return await _drive_search(args, user_id, db)
    if action == "sync":
        return await _sync_drive(args, user_id, db)
    raise ValueError("action must be list_folders, search, or sync")

async def _integrations_calendar(args: dict, user_id: str, db: AsyncSession) -> dict | list[dict]:
    action = args["action"]
    if action == "search":
        return await _calendar_archive_search(args, user_id, db)
    if action == "sync":
        return await _sync_calendar(args, user_id, db)
    raise ValueError("action must be search or sync")

async def _integrations_wearable(args: dict, user_id: str, db: AsyncSession) -> dict:
    if args["action"] != "sync":
        raise ValueError("action must be sync")
    result = await _sync_wearable(args["provider"], user_id, db)
    if isinstance(result, dict):
        return {"provider": args["provider"], **result}
    return {"provider": args["provider"], "result": result}

INTEGRATIONS_HANDLERS = {
    "integrations_gmail": _integrations_gmail,
    "integrations_drive": _integrations_drive,
    "integrations_calendar": _integrations_calendar,
    "integrations_wearable": _integrations_wearable,
}

