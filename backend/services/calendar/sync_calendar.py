import asyncio
import uuid as _uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from google.oauth2.credentials import Credentials
from sqlalchemy import select as db_select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from db.database import async_session_maker
from models.document import HealthDocument
from models.integration import CalendarEventArchive, UserIntegration
from services import logger
from services.calendar.client_calendar import CalendarClient
from services.document_ingest import create_generated_document
from services.health_utils import clean_text
from services.processing_hub import ProgressTracker, make_group_key

settings = get_settings()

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
            HealthDocument.extracted_data["_calendar_event_id"].astext == event_id,
            HealthDocument.extracted_data["_calendar_id"].astext == calendar_id,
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
            "metrics": [],
            "medications": [],
            "supplements": [],
            "diagnoses": [],
            "appointments": [{
                "type": title,
                "date": date_text,
                "time": time_text,
                "provider": provider,
                "notes": notes,
            }],
            "recommendations": [],
            "contacts": [],
            "orders": [],
        },
        "follow_up_required": False,
        "follow_up_details": None,
        "raw_summary": f"Google Calendar appointment: {title} on {date_text}.",
        "_calendar_event_id": event_id,
        "_calendar_id": calendar_id,
        "_calendar_integration_id": integration_id,
    }
    content_md = f"# {title}\n\nDate: {date_text}\n\n{notes}"
    await create_generated_document(
        db,
        user_id=user_id,
        document_type="appointment",
        title=title,
        extracted_data=extracted_data,
        content_md=content_md,
        raw_notes=f"Synced from Google Calendar: {title}",
        recorded_at=start_at,
    )
    return True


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
    lookback = lookback_days if lookback_days is not None else settings.CALENDAR_SYNC_LOOKBACK_DAYS
    lookahead = lookahead_days if lookahead_days is not None else settings.CALENDAR_SYNC_LOOKAHEAD_DAYS
    cap = max_events if max_events is not None else settings.SYNC_MAX_CALENDAR_EVENTS_PER_RUN
    now = datetime.now(timezone.utc)
    time_min = now - timedelta(days=lookback)
    time_max = now + timedelta(days=lookahead)
    client = CalendarClient(credentials)
    counters = {
        "calendars": 0,
        "events_found": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "health_documents": 0,
        "failed": 0,
    }

    try:
        calendars = [c for c in await client.list_calendars() if _calendar_is_syncable(c)]
        counters["calendars"] = len(calendars)
        remaining = cap
        for calendar in calendars:
            if remaining <= 0:
                break
            calendar_id = calendar.get("id") or "primary"
            calendar_summary = calendar.get("summary")
            events = await client.list_events(
                calendar_id,
                time_min=time_min,
                time_max=time_max,
                max_results=remaining,
            )
            remaining -= len(events)
            counters["events_found"] += len(events)
            for event in events:
                event_id = event.get("id")
                if not event_id or event.get("status") == "cancelled":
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
                    organizer_email = event.get("organizer", {}).get("email")
                    is_health_related = _is_health_event(event)
                    event_type = _event_type(event, is_health_related)
                    existing = await db.execute(
                        db_select(CalendarEventArchive).where(
                            CalendarEventArchive.user_id == user_id,
                            CalendarEventArchive.calendar_id == calendar_id,
                            CalendarEventArchive.google_event_id == event_id,
                        )
                    )
                    row = existing.scalar_one_or_none()
                    if row:
                        counters["updated"] += 1
                    else:
                        row = CalendarEventArchive(
                            user_id=user_id,
                            integration_id=_uuid.UUID(integration_id) if integration_id else None,
                            calendar_id=calendar_id,
                            google_event_id=event_id,
                        )
                        db.add(row)
                        counters["created"] += 1
                    row.integration_id = _uuid.UUID(integration_id) if integration_id else row.integration_id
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
        await db.commit()
        return counters
    finally:
        await client.close()


async def start_integrations_calendar_sync(
    user_id: str,
    access_token: str,
    refresh_token: str | None,
    db: AsyncSession | None = None,
    integration_id: str | None = None,
) -> dict:
    creds = Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GMAIL_CLIENT_ID,
        client_secret=settings.GMAIL_CLIENT_SECRET,
        scopes=CALENDAR_SCOPES,
    )
    job_id = f"calendar_sync_{user_id}_{_uuid.uuid4().hex[:8]}"
    tracker = ProgressTracker(
        user_id,
        job_id,
        "calendar_sync",
        "Calendar sync",
        group_key=make_group_key("sync", "calendar"),
    )

    async def _run():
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
        except (OSError, ValueError, RuntimeError):
            logger.exception("Calendar sync failed for user %s", user_id)
            await tracker.failed("Calendar sync failed - check token and try reconnecting")

    spawn(_run())
    return {
        "message": "Calendar sync started. Progress will appear as toast notifications.",
        "job_id": job_id,
    }
