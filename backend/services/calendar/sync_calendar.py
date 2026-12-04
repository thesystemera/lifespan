import uuid as _uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from google.oauth2.credentials import Credentials
from sqlalchemy import select as db_select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from db.database import async_session_maker
from models.document import HealthDocument
from models.integration import CalendarEventArchive, CalendarSyncState, UserIntegration
from services import google_oauth, logger
from services.calendar.client_calendar import CalendarClient
from services.document_ingest import create_generated_document
from services.document_schemas import empty_extracted
from services.health_utils import clean_text
from services.integration_helpers import exclusive_sync
from services.progress_hub import ProgressTracker, make_group_key

settings = get_settings()

_PAGE_SIZE = 250
_SYNC_RESET_STATUSES = (400, 410)

CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

HEALTH_EVENT_KEYWORDS = (
    "doctor",
    "gp",
    "clinic",
    "hospital",
    "medical",
    "dentist",
    "dental",
    "physio",
    "physiotherapy",
    "therapy",
    "therapist",
    "counsellor",
    "psychologist",
    "psychiatrist",
    "lab result",
    "laboratory",
    "blood test",
    "pathology",
    "scan",
    "xray",
    "x-ray",
    "mri",
    "ct scan",
    "ultrasound",
    "pharmacy",
    "prescription",
    "vaccine",
    "vaccination",
    "checkup",
    "check-up",
    "specialist",
    "dermatologist",
    "cardiologist",
    "optometrist",
    "eye test",
    "surgery",
)

SKIPPED_CALENDAR_SUMMARY_KEYWORDS = (
    "holiday",
    "birthdays",
    "contacts",
)

def _parse_google_dt(value: dict[str, Any]) -> tuple[datetime | None, bool]:
    raw = value.get("dateTime") or value.get("date")
    if not raw:
        return None, False
    all_day = "date" in value and "dateTime" not in value
    if all_day:
        return datetime.fromisoformat(raw).replace(tzinfo=timezone.utc), True
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt, False

def _clean_text(value: str | None, limit: int = 4000) -> str | None:
    if not value:
        return None
    return clean_text(value, limit) or None

def _calendar_is_syncable(calendar: dict) -> bool:
    summary = (calendar.get("summary") or "").lower()
    calendar_id = (calendar.get("id") or "").lower()
    if any(token in summary or token in calendar_id for token in SKIPPED_CALENDAR_SUMMARY_KEYWORDS):
        return False
    return bool(calendar.get("primary") or calendar.get("selected"))

def _event_text(event: dict) -> str:
    return " ".join(
        str(part or "")
        for part in (
            event.get("summary"),
            event.get("description"),
            event.get("location"),
            event.get("organizer", {}).get("email"),
        )
    ).lower()

def _is_health_event(event: dict) -> bool:
    text = _event_text(event)
    return any(keyword in text for keyword in HEALTH_EVENT_KEYWORDS)

def _event_type(event: dict, is_health_related: bool) -> str:
    if is_health_related:
        return "appointment"
    if event.get("attendees") or event.get("hangoutLink") or event.get("conferenceData"):
        return "meeting"
    return "calendar_event"

def _raw_event(event: dict) -> dict:
    keys = (
        "id",
        "iCalUID",
        "status",
        "summary",
        "description",
        "location",
        "start",
        "end",
        "organizer",
        "creator",
        "htmlLink",
        "eventType",
        "recurringEventId",
    )
    return {key: event.get(key) for key in keys if key in event}

def _calendar_external_id(calendar_id: str, event_id: str) -> str:
    return f"calendar:{calendar_id}:{event_id}"

async def _ensure_appointment_document(
    db: AsyncSession,
    *,
    user_id: str,
    integration_id: str | None,
    calendar_id: str,
    calendar_summary: str | None,
    event_id: str,
    title: str,
    description: str | None,
    location: str | None,
    organizer_email: str | None,
    start_at: datetime,
    all_day: bool,
) -> bool:
    existing = await db.execute(
        db_select(HealthDocument.id).where(
            HealthDocument.user_id == user_id,
            HealthDocument.external_id == _calendar_external_id(calendar_id, event_id),
        )
    )
    if existing.scalar_one_or_none():
        return False

    date_text = start_at.date().isoformat()
    time_text = None if all_day else start_at.strftime("%H:%M")
    provider = location or organizer_email or calendar_summary or "Google Calendar"
    notes = description or f"Calendar event from {calendar_summary or 'Google Calendar'}."
    extracted_data = {
        "document_category": "appointment",
        "document_categories": ["appointment"],
        "document_subcategory": "calendar_event",
        "document_date": date_text,
        "provider": provider,
        "confidence": 0.75,
        "extracted": {
            **empty_extracted(),
            "appointments": [{
                "type": title,
                "date": date_text,
                "time": time_text,
                "provider": provider,
                "notes": notes,
            }],
        },
        "follow_up_required": False,
        "follow_up_details": None,
        "raw_summary": f"Google Calendar appointment: {title} on {date_text}.",
        "_calendar_event_id": event_id,
        "_calendar_id": calendar_id,
        "_calendar_integration_id": integration_id,
    }
    content_md = f"# {title}\n\nDate: {date_text}\n\n{notes}"
    doc = await create_generated_document(
        db,
        user_id=user_id,
        document_type="appointment",
        title=title,
        extracted_data=extracted_data,
        content_md=content_md,
        raw_notes=f"Synced from Google Calendar: {title}",
        recorded_at=start_at,
    )
    doc.external_id = _calendar_external_id(calendar_id, event_id)
    return True

def _incremental(state: CalendarSyncState, now: datetime, lookahead: timedelta) -> bool:
    if not state.sync_token:
        return False
    if state.page_token:
        return True
    return state.window_max is not None and state.window_max - now >= lookahead / 2

def _page_params(state: CalendarSyncState, now: datetime, lookback: timedelta, lookahead: timedelta) -> dict[str, Any]:
    if not state.page_token and not _incremental(state, now, lookahead):
        state.sync_token = None
        state.window_min = now - lookback
        state.window_max = now + lookahead
    params: dict[str, Any] = {"singleEvents": "true", "maxResults": _PAGE_SIZE}
    if state.sync_token:
        params["syncToken"] = state.sync_token
    else:
        params["timeMin"] = state.window_min.isoformat()
        params["timeMax"] = state.window_max.isoformat()
    if state.page_token:
        params["pageToken"] = state.page_token
    return params

async def _load_sync_states(db: AsyncSession, integration_uuid: _uuid.UUID | None) -> dict[str, CalendarSyncState]:
    if integration_uuid is None:
        return {}
    result = await db.execute(db_select(CalendarSyncState).where(CalendarSyncState.integration_id == integration_uuid))
    return {row.calendar_id: row for row in result.scalars().all()}

async def _existing_archive_rows(db: AsyncSession, user_id: str, calendar_id: str, event_ids: list[str]) -> dict[str, CalendarEventArchive]:
    if not event_ids:
        return {}
    result = await db.execute(
        db_select(CalendarEventArchive).where(
            CalendarEventArchive.user_id == user_id,
            CalendarEventArchive.calendar_id == calendar_id,
            CalendarEventArchive.google_event_id.in_(event_ids),
        )
    )
    return {row.google_event_id: row for row in result.scalars().all()}

async def sync_calendar_events(
    user_id: str,
    credentials: Credentials,
    db: AsyncSession,
    *,
    integration_id: str | None = None,
    lookback_days: int | None = None,
    lookahead_days: int | None = None,
    max_events: int | None = None,
) -> dict:
    lookback = timedelta(days=lookback_days if lookback_days is not None else settings.CALENDAR_SYNC_LOOKBACK_DAYS)
    lookahead = timedelta(days=lookahead_days if lookahead_days is not None else settings.CALENDAR_SYNC_LOOKAHEAD_DAYS)
    cap = max_events if max_events is not None else settings.SYNC_MAX_CALENDAR_EVENTS_PER_RUN
    now = datetime.now(timezone.utc)
    integration_uuid = _uuid.UUID(integration_id) if integration_id else None
    client = CalendarClient(credentials)
    counters = {
        "calendars": 0,
        "events_found": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "cancelled": 0,
        "health_documents": 0,
        "failed": 0,
        "incremental": 0,
        "full": 0,
    }

    try:
        calendars = [c for c in await client.list_calendars() if _calendar_is_syncable(c)]
        counters["calendars"] = len(calendars)
        states = await _load_sync_states(db, integration_uuid)
        remaining = cap
        for calendar in calendars:
            if remaining <= 0:
                break
            calendar_id = calendar.get("id") or "primary"
            state = states.get(calendar_id)
            if state is None:
                state = CalendarSyncState(integration_id=integration_uuid, calendar_id=calendar_id)
                if integration_uuid is not None:
                    db.add(state)
                states[calendar_id] = state
            counters["incremental" if _incremental(state, now, lookahead) else "full"] += 1
            remaining -= await _sync_calendar(
                db,
                client,
                user_id=user_id,
                integration_id=integration_id,
                integration_uuid=integration_uuid,
                calendar_id=calendar_id,
                calendar_summary=calendar.get("summary"),
                state=state,
                budget=remaining,
                counters=counters,
                now=now,
                lookback=lookback,
                lookahead=lookahead,
            )
        return counters
    finally:
        await client.close()

async def _sync_calendar(
    db: AsyncSession,
    client: CalendarClient,
    *,
    user_id: str,
    integration_id: str | None,
    integration_uuid: _uuid.UUID | None,
    calendar_id: str,
    calendar_summary: str | None,
    state: CalendarSyncState,
    budget: int,
    counters: dict[str, int],
    now: datetime,
    lookback: timedelta,
    lookahead: timedelta,
) -> int:
    fetched = 0
    restarted = False
    while fetched < budget:
        params = _page_params(state, now, lookback, lookahead)
        try:
            page = await client.list_events_page(calendar_id, params)
        except httpx.HTTPStatusError as e:
            resumable = bool(state.sync_token or state.page_token)
            if e.response.status_code in _SYNC_RESET_STATUSES and resumable and not restarted:
                logger.integration(
                    "Calendar sync cursor rejected user=%s calendar=%s status=%s - full resync",
                    user_id, calendar_id, e.response.status_code,
                )
                state.sync_token = None
                state.page_token = None
                restarted = True
                continue
            raise
        events = page.get("items", [])
        fetched += len(events)
        counters["events_found"] += len(events)
        await _archive_events(
            db,
            user_id=user_id,
            integration_id=integration_id,
            integration_uuid=integration_uuid,
            calendar_id=calendar_id,
            calendar_summary=calendar_summary,
            events=events,
            counters=counters,
            now=now,
        )
        next_page = page.get("nextPageToken")
        state.page_token = next_page
        if not next_page:
            state.sync_token = page.get("nextSyncToken")
        await db.commit()
        if not next_page:
            break
    return fetched

async def _archive_events(
    db: AsyncSession,
    *,
    user_id: str,
    integration_id: str | None,
    integration_uuid: _uuid.UUID | None,
    calendar_id: str,
    calendar_summary: str | None,
    events: list[dict],
    counters: dict[str, int],
    now: datetime,
) -> None:
    existing_rows = await _existing_archive_rows(db, user_id, calendar_id, [e["id"] for e in events if e.get("id")])
    for event in events:
        event_id = event.get("id")
        if not event_id:
            counters["skipped"] += 1
            continue
        if event.get("status") == "cancelled":
            cancelled_row = existing_rows.get(event_id)
            if cancelled_row:
                cancelled_row.status = "cancelled"
                cancelled_row.synced_at = now
                counters["cancelled"] += 1
            else:
                counters["skipped"] += 1
            continue
        try:
            start_at, all_day = _parse_google_dt(event.get("start") or {})
            if start_at is None:
                counters["skipped"] += 1
                continue
            end_at, _ = _parse_google_dt(event.get("end") or {})
            title = _clean_text(event.get("summary"), 500) or "(busy)"
            description = _clean_text(event.get("description"))
            location = _clean_text(event.get("location"), 1000)
            attendees = event.get("attendees") or []
            organizer_email = (event.get("organizer") or {}).get("email")
            is_health_related = _is_health_event(event)
            event_type = _event_type(event, is_health_related)
            row = existing_rows.get(event_id)
            if row:
                counters["updated"] += 1
            else:
                row = CalendarEventArchive(
                    user_id=user_id,
                    integration_id=integration_uuid,
                    calendar_id=calendar_id,
                    google_event_id=event_id,
                )
                db.add(row)
                existing_rows[event_id] = row
                counters["created"] += 1
            row.integration_id = integration_uuid or row.integration_id
            row.calendar_summary = calendar_summary
            row.title = title
            row.description = description
            row.location = location
            row.start_at = start_at
            row.end_at = end_at
            row.all_day = all_day
            row.status = event.get("status")
            row.organizer_email = organizer_email
            row.attendees_count = len(attendees)
            row.html_link = event.get("htmlLink")
            row.is_health_related = is_health_related
            row.event_type = event_type
            row.raw_event = _raw_event(event)
            row.synced_at = now
            if is_health_related:
                created_doc = await _ensure_appointment_document(
                    db,
                    user_id=user_id,
                    integration_id=integration_id,
                    calendar_id=calendar_id,
                    calendar_summary=calendar_summary,
                    event_id=event_id,
                    title=title,
                    description=description,
                    location=location,
                    organizer_email=organizer_email,
                    start_at=start_at,
                    all_day=all_day,
                )
                if created_doc:
                    counters["health_documents"] += 1
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            counters["failed"] += 1
            logger.warning("Calendar event sync failed user=%s event=%s error=%s", user_id, event_id, exc)

async def start_integrations_calendar_sync(
    user_id: str,
    access_token: str,
    refresh_token: str | None,
    _db: AsyncSession | None = None,
    integration_id: str | None = None,
) -> dict:
    creds = google_oauth.credentials_from_tokens(access_token, refresh_token, CALENDAR_SCOPES)
    job_id = f"calendar_sync_{user_id}_{_uuid.uuid4().hex[:8]}"
    tracker = ProgressTracker(
        user_id,
        job_id,
        "calendar_sync",
        "Calendar sync",
        group_key=make_group_key("sync", "calendar"),
    )

    async def _run():
        async with exclusive_sync(f"calendar:{integration_id or user_id}", integration_id) as acquired:
            if not acquired:
                logger.integration("Calendar sync already running user=%s integration=%s - skipped", user_id, integration_id)
                return
            try:
                await tracker.started()
                await tracker.stage("Reading Calendar")
                async with async_session_maker() as session:
                    result = await sync_calendar_events(
                        user_id,
                        creds,
                        session,
                        integration_id=integration_id,
                    )
                    if integration_id:
                        integration = await session.get(UserIntegration, _uuid.UUID(integration_id))
                        if integration:
                            integration.last_synced_at = datetime.now(timezone.utc)
                            await session.commit()
                await tracker.completed({**result, "message": "Calendar sync complete"}, stage="Calendar sync complete")
            except (httpx.HTTPError, SQLAlchemyError, OSError, ValueError, RuntimeError):
                logger.exception("Calendar sync failed for user %s", user_id)
                await tracker.failed("Calendar sync failed - check token and try reconnecting")

    spawn(_run())
    return {
        "message": "Calendar sync started. Progress will appear as toast notifications.",
        "job_id": job_id,
    }