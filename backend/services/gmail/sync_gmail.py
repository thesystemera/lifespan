import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from googleapiclient.errors import HttpError
from sqlalchemy import event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from core.config import get_settings
from core.background import spawn
from db.database import async_session_maker
from models.document import HealthDocument
from models.integration import UserIntegration, EmailSearchProfile, EmailArchive
from services import google_oauth
from services.document_ingest import ingest_document_bytes
from services.gmail import client_gmail, parsers
from services.integration_helpers import IntegrationRevokedError, exclusive_sync
from services.progress_hub import ProgressTracker, batch_progress, upload_completed, upload_failed, make_group_key
from services import logger

settings = get_settings()

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

_SEARCH_PAGE_SIZE = 100
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")

_PENDING_GMAIL_DOC_IDS_KEY = "gmail_sync_pending_doc_ids"

@event.listens_for(Session, "after_flush")
def _on_flush(session, _flush_context):
    inserted = [
        str(obj.id) for obj in session.new
        if isinstance(obj, HealthDocument)
        and obj.document_type == "integrations"
        and (obj.extracted_data or {}).get("gmail_queries")
    ]
    if inserted:
        session.info.setdefault(_PENDING_GMAIL_DOC_IDS_KEY, set()).update(inserted)

@event.listens_for(Session, "after_commit")
def _on_commit(session):
    ids = session.info.pop(_PENDING_GMAIL_DOC_IDS_KEY, None)
    if not ids:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    for doc_id in ids:
        spawn(_handle_gmail_document(doc_id))

async def _handle_gmail_document(doc_id: str):
    async with async_session_maker() as db:
        doc = await db.get(HealthDocument, uuid.UUID(doc_id))
        if doc is None:
            return
        extracted = doc.extracted_data or {}
        gmail_queries = extracted.get("gmail_queries", [])
        if not gmail_queries:
            return
        lookback_days = extracted.get("gmail_lookback_days")
        user_id = str(doc.user_id)
        result = await db.execute(
            select(UserIntegration).where(
                UserIntegration.user_id == doc.user_id,
                UserIntegration.provider == "gmail",
                UserIntegration.is_active == True,
            )
        )
        for integration in result.scalars().all():
            if integration.access_token_encrypted:
                await start_integrations_gmail_sync(user_id, gmail_queries, integration, db, lookback_days=lookback_days)
        await db.commit()

async def start_integrations_gmail_sync(
    user_id: str,
    queries: list[str],
    integration,
    db: AsyncSession,
    lookback_days: int | None = None,
) -> dict:
    existing_result = await db.execute(
        select(EmailSearchProfile.query).where(EmailSearchProfile.user_id == user_id)
    )
    existing = {row[0] for row in existing_result.all()}
    new_count = 0
    for q in queries:
        if q in existing:
            continue
        db.add(EmailSearchProfile(
            user_id=user_id, display_name=q, query=q, is_active=True,
        ))
        existing.add(q)
        new_count += 1

    spawn(run_pull(
        user_id,
        str(integration.id),
        None,
        None,
        queries,
        lookback_days=lookback_days,
    ))
    return {
        "profiles_created": new_count,
        "queries": queries,
        "message": f"Background sync started for {len(queries)} sender(s). Progress will appear as toast notifications.",
    }

def _collect_pending_refs(creds: Credentials, query: str, existing_ids: set[str], cap: int) -> tuple[list[dict], int]:
    gmail = client_gmail.GmailClient(creds)
    pending: list[dict] = []
    scanned = 0
    page_token = None
    while True:
        msgs, page_token = gmail.search_messages(query, max_results=_SEARCH_PAGE_SIZE, page_token=page_token)
        scanned += len(msgs)
        for ref in msgs:
            if ref["id"] not in existing_ids:
                pending.append(ref)
                existing_ids.add(ref["id"])
        if not page_token or len(pending) >= cap:
            return pending[:cap], scanned

def _fetch_message(creds: Credentials, message_id: str) -> tuple[dict, list[tuple[dict, bytes | None]]]:
    gmail = client_gmail.GmailClient(creds)
    msg = gmail.get_message_full(message_id)
    downloads: list[tuple[dict, bytes | None]] = []
    for att in client_gmail.extract_attachments(msg):
        name = att["filename"].lower()
        mime = att.get("mimeType", "")
        if not (mime.startswith("image/") or mime == "application/pdf" or name.endswith(_IMAGE_EXTENSIONS) or name.endswith(".pdf")):
            continue
        try:
            downloads.append((att, gmail.get_attachment(message_id, att["attachmentId"])))
        except (HttpError, OSError, ValueError) as e:
            logger.warning("Gmail attachment download failed for %s: %s", att.get("filename", "?"), e)
    return msg, downloads

async def _batch_failed(user_id: str, batch_id: str, message: str):
    tracker = ProgressTracker(user_id, batch_id, "batch_sync", "Email sync", group_key=make_group_key("sync", "gmail"))
    await tracker.failed(message)

async def run_pull(
    user_id: str,
    integration_id: str,
    _enc_access: str | None,
    _enc_refresh: str | None,
    queries: list[str],
    since: datetime | None = None,
    lookback_days: int | None = None,
):
    async with exclusive_sync(f"gmail:{integration_id}", integration_id) as acquired:
        if not acquired:
            logger.integration("run_pull SKIP user=%s integration=%s - sync already running", user_id, integration_id)
            return
        await _run_pull(user_id, integration_id, queries, since, lookback_days)

async def _run_pull(user_id: str, integration_id: str, queries: list[str], since: datetime | None, lookback_days: int | None):
    logger.integration("run_pull START user=%s integration=%s queries=%d lookback_days=%s", user_id, integration_id, len(queries), lookback_days)
    user_uuid = uuid.UUID(user_id)
    batch_id = f"gmail_sync_{user_id}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"

    async with async_session_maker() as db:
        integration = await db.get(UserIntegration, uuid.UUID(integration_id))
        if integration is None or integration.user_id != user_uuid or not integration.is_active:
            logger.integration("run_pull ABORT user=%s integration=%s - integration missing or inactive", user_id, integration_id)
            return
        try:
            access_token, refresh_token = await google_oauth.refresh_integration_credentials(db, integration, GMAIL_SCOPES, force=True)
        except IntegrationRevokedError as e:
            logger.integration("run_pull ABORT user=%s integration=%s - %s", user_id, integration_id, e)
            await _batch_failed(user_id, batch_id, str(e))
            return
        existing_result = await db.execute(
            select(EmailArchive.gmail_message_id, EmailArchive.content_hash).where(EmailArchive.user_id == user_uuid)
        )
        rows = existing_result.all()
    existing_ids = {row[0] for row in rows}
    existing_hashes = {row[1] for row in rows if row[1]}
    creds = google_oauth.credentials_from_tokens(access_token, refresh_token, GMAIL_SCOPES)

    if since is None:
        lookback = lookback_days if lookback_days is not None else settings.GMAIL_DEFAULT_LOOKBACK_DAYS
        since = datetime.now(timezone.utc) - timedelta(days=lookback)
    query = " OR ".join(f"({q})" for q in queries)
    query = f"({query}) -in:spam -in:trash after:{since.strftime('%Y/%m/%d')}"
    logger.integration("run_pull built query=%s", query)

    cap = settings.SYNC_MAX_EMAILS_PER_RUN
    try:
        pending_refs, scanned = await asyncio.to_thread(_collect_pending_refs, creds, query, set(existing_ids), cap)
    except (HttpError, GoogleAuthError, OSError) as e:
        logger.integration("run_pull SEARCH FAILED user=%s integration=%s error=%s", user_id, integration_id, logger.preview(str(e), limit=200))
        await _batch_failed(user_id, batch_id, "Gmail search failed - check the connection and try again")
        return
    total = len(pending_refs)
    logger.integration("run_pull pending=%d scanned=%d already_archived=%d cap=%d batch=%s", total, scanned, len(existing_ids), cap, batch_id)
    completed_lock = asyncio.Lock()
    completed = 0
    seen_hashes: set[str] = set()
    sem = asyncio.Semaphore(settings.INTEGRATION_PARALLEL_FETCH)

    async def _process_one(ref: dict):
        nonlocal completed
        subject = "(no subject)"
        async with sem:
            try:
                msg, downloads = await asyncio.to_thread(_fetch_message, creds, ref["id"])
                headers = client_gmail.extract_headers(msg)
                body = client_gmail.extract_body_text(msg)
                attachments = client_gmail.extract_attachments(msg)
                markdown = parsers.email_to_markdown(headers, body, attachments)
                parsed_date = parsers.parse_email_date(headers.get("date", ""))
                subject = headers.get("subject", "(no subject)")
                from_addr = headers.get("from")

                content_hash = hashlib.sha256(
                    f"{from_addr}|{subject}|{(body or '')[:4000]}".encode("utf-8")
                ).hexdigest()

                async with completed_lock:
                    is_dup = content_hash in existing_hashes or content_hash in seen_hashes
                    if not is_dup:
                        seen_hashes.add(content_hash)

                if is_dup:
                    logger.integration("DUP user=%s msg=%s subject=%s from=%s", user_id, ref["id"], logger.preview(subject, limit=80), from_addr)
                    async with async_session_maker() as db:
                        db.add(EmailArchive(
                            user_id=user_uuid,
                            gmail_message_id=ref["id"],
                            thread_id=ref.get("threadId"),
                            from_address=from_addr,
                            subject=subject,
                            date=parsed_date,
                            markdown="",
                            attachment_count=len(attachments),
                            attachment_names=[a["filename"] for a in attachments],
                            ai_extracted={"_dedup_skipped": True},
                            ai_processed_at=datetime.now(timezone.utc),
                            content_hash=content_hash,
                        ))
                        await db.commit()
                    async with completed_lock:
                        completed += 1
                        progress = completed
                    await batch_progress(user_id, batch_id, progress, total, f"dup: {subject}", provider="gmail")
                    return

                async with completed_lock:
                    progress = completed
                await batch_progress(user_id, batch_id, progress, total, subject, provider="gmail")
                logger.integration("PROCESS user=%s msg=%s subject=%s from=%s body_chars=%d attachments=%d", user_id, ref["id"], logger.preview(subject, limit=80), from_addr, len(body or ""), len(attachments))

                note = f"Email from {from_addr or 'unknown'}: {subject}"
                recorded_at = parsed_date or datetime.now(timezone.utc)
                doc_category = "other"

                async with async_session_maker() as db:
                    archive = EmailArchive(
                        user_id=user_uuid,
                        gmail_message_id=ref["id"],
                        thread_id=ref.get("threadId"),
                        from_address=from_addr,
                        subject=subject,
                        date=parsed_date,
                        markdown=markdown,
                        attachment_count=len(attachments),
                        attachment_names=[a["filename"] for a in attachments],
                        ai_extracted={},
                        ai_processed_at=datetime.now(timezone.utc),
                        content_hash=content_hash,
                    )
                    db.add(archive)
                    await db.flush()

                    docs = []
                    if downloads:
                        for att, content in downloads:
                            doc = await ingest_document_bytes(db,
                                user_id=user_uuid,
                                content=content,
                                filename=att["filename"],
                                notes=note,
                                recorded_at=recorded_at,
                            )
                            if doc:
                                docs.append(doc)
                    else:
                        doc = await ingest_document_bytes(db,
                            user_id=user_uuid,
                            content=markdown.encode("utf-8"),
                            filename=f"{subject[:80] or 'email'}.md",
                            notes=note,
                            recorded_at=recorded_at,
                        )
                        if doc:
                            docs.append(doc)
                    if docs:
                        doc_category = (docs[0].extracted_data or {}).get("document_category", "other")
                        archive.ai_extracted = docs[0].extracted_data or {}

                    await db.commit()

                async with completed_lock:
                    completed += 1
                logger.integration("DONE user=%s msg=%s category=%s subject=%s", user_id, ref["id"], doc_category, logger.preview(subject, limit=80))
                await upload_completed(user_id, ref["id"], subject, doc_category,
                                       group_key=make_group_key("sync", "gmail"))
            except (HttpError, GoogleAuthError, SQLAlchemyError, ValueError, RuntimeError, OSError) as e:
                logger.integration("FAIL user=%s msg=%s subject=%s error=%s", user_id, ref["id"], logger.preview(subject, limit=80), logger.preview(str(e), limit=200))
                await upload_failed(user_id, ref["id"], subject, "Processing failed", category="other",
                                    group_key=make_group_key("sync", "gmail"))

    await asyncio.gather(*(_process_one(r) for r in pending_refs))
    async with async_session_maker() as db:
        integration = await db.get(UserIntegration, uuid.UUID(integration_id))
        if integration:
            integration.last_synced_at = datetime.now(timezone.utc)
            await db.commit()
    logger.integration("run_pull END user=%s completed=%d/%d batch=%s", user_id, completed, total, batch_id)
    await batch_progress(user_id, batch_id, completed, total, "done", provider="gmail")
