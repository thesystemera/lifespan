import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from core.config import get_settings
from core.background import spawn
from core.security import encrypt_token, decrypt_token
from db.database import async_session_maker
from models.document import HealthDocument
from models.integration import UserIntegration, EmailSearchProfile, EmailArchive
from services import google_oauth
from services.document_ingest import ingest_document_bytes
from services.gmail import client_gmail, parsers
from services.processing_hub import batch_progress, upload_completed, upload_failed, make_group_key
from services import logger

settings = get_settings()

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

_gmail_pending_ids: set[str] = set()

@event.listens_for(HealthDocument, "after_insert")
def _on_doc_inserted(_mapper, _connection, target):
    if target.document_type == "integrations":
        ext = target.extracted_data or {}
        if ext.get("gmail_queries"):
            _gmail_pending_ids.add(str(target.id))

@event.listens_for(Session, "after_commit")
def _on_commit(_session):
    if not _gmail_pending_ids:
        return
    ids = _gmail_pending_ids.copy()
    _gmail_pending_ids.clear()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    for doc_id in ids:
        loop.create_task(_handle_gmail_document(doc_id))

async def _handle_gmail_document(doc_id: str):
    async with async_session_maker() as db:
        doc = await db.get(HealthDocument, doc_id)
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
                UserIntegration.user_id == user_id,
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
        integration.access_token_encrypted,
        integration.refresh_token_encrypted,
        queries,
        lookback_days=lookback_days,
    ))
    return {
        "profiles_created": new_count,
        "queries": queries,
        "message": f"Background sync started for {len(queries)} sender(s). Progress will appear as toast notifications.",
    }

async def run_pull(user_id: str, integration_id: str, enc_access: str, enc_refresh: str | None, queries: list[str], since: datetime | None = None, lookback_days: int | None = None):
    logger.integration("run_pull START user=%s integration=%s queries=%d lookback_days=%s", user_id, integration_id, len(queries), lookback_days)
    access_token = decrypt_token(enc_access)
    refresh_token = decrypt_token(enc_refresh) if enc_refresh else None

    creds = google_oauth.refresh_credentials(GMAIL_SCOPES, refresh_token) if refresh_token else None
    if creds and creds.token:
        access_token = creds.token
        async with async_session_maker() as db:
            integration = await db.get(UserIntegration, uuid.UUID(integration_id))
            if integration:
                integration.access_token_encrypted = encrypt_token(creds.token)
                if creds.refresh_token:
                    integration.refresh_token_encrypted = encrypt_token(creds.refresh_token)
                integration.token_expiry = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
                await db.commit()
        logger.integration("run_pull token refreshed user=%s", user_id)

    gmail = client_gmail.GmailClient(access_token, refresh_token)

    if since is None:
        lookback = lookback_days if lookback_days is not None else settings.GMAIL_DEFAULT_LOOKBACK_DAYS
        since = datetime.now(timezone.utc) - timedelta(days=lookback)
    query = " OR ".join(f"({q})" for q in queries)
    query = f"({query}) -in:spam -in:trash"
    if since:
        query += f" after:{since.strftime('%Y/%m/%d')}"
    logger.integration("run_pull built query=%s", query)

    message_refs = []
    page_token = None
    while True:
        msgs, next_token = gmail.search_messages(query, max_results=100, page_token=page_token)
        message_refs.extend(msgs)
        if not next_token or len(message_refs) >= 500:
            break
        page_token = next_token
    logger.integration("run_pull search returned total_refs=%d", len(message_refs))

    async with async_session_maker() as db:
        existing_result = await db.execute(
            select(EmailArchive.gmail_message_id, EmailArchive.content_hash).where(
                EmailArchive.user_id == uuid.UUID(user_id),
            )
        )
        rows = existing_result.all()
        existing_ids = {row[0] for row in rows}
        existing_hashes = {row[1] for row in rows if row[1]}

    batch_id = f"gmail_sync_{user_id}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    pending_refs = [r for r in message_refs if r["id"] not in existing_ids]
    cap = settings.SYNC_MAX_EMAILS_PER_RUN
    capped = False
    if len(pending_refs) > cap:
        logger.integration("run_pull CAP user=%s pending=%d > limit=%d — processing first %d only", user_id, len(pending_refs), cap, cap)
        pending_refs = pending_refs[:cap]
        capped = True
    total = len(pending_refs)
    logger.integration("run_pull pending=%d already_archived=%d existing_hashes=%d capped=%s batch=%s", total, len(existing_ids), len(existing_hashes), capped, batch_id)
    completed_lock = asyncio.Lock()
    completed = 0
    seen_hashes: set[str] = set()
    sem = asyncio.Semaphore(settings.INTEGRATION_PARALLEL_FETCH)

    async def _process_one(ref: dict):
        nonlocal completed
        subject = "(no subject)"
        ai_category = "other"
        async with sem:
            task_gmail = client_gmail.GmailClient(access_token, refresh_token)
            try:
                msg = await asyncio.to_thread(task_gmail.get_message_full, ref["id"])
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
                    if content_hash in existing_hashes or content_hash in seen_hashes:
                        is_dup = True
                    else:
                        seen_hashes.add(content_hash)
                        is_dup = False

                if is_dup:
                    logger.integration("DUP user=%s msg=%s subject=%s from=%s", user_id, ref["id"], logger.preview(subject, limit=80), from_addr)
                    async with async_session_maker() as db:
                        db.add(EmailArchive(
                            user_id=uuid.UUID(user_id),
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

                images: list[tuple[bytes, str]] = []
                pdfs: list[tuple[bytes, str]] = []
                for att in attachments:
                    try:
                        content = await asyncio.to_thread(task_gmail.get_attachment, ref["id"], att["attachmentId"])
                        mime = att.get("mimeType", "")
                        if mime.startswith("image/") or att["filename"].lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")):
                            images.append((content, att["filename"]))
                        elif mime == "application/pdf" or att["filename"].lower().endswith(".pdf"):
                            pdfs.append((content, att["filename"]))
                    except (OSError, RuntimeError):
                        logger.warning("Gmail attachment download failed for %s", att.get("filename", "?"))
                        continue

                note = f"Email from {from_addr or 'unknown'}: {subject}"
                doc_category = "other"

                async with async_session_maker() as db:
                    archive = EmailArchive(
                        user_id=uuid.UUID(user_id),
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

                    if images or pdfs:
                        docs = []
                        for content, filename in images:
                            doc = await ingest_document_bytes(db,
                                user_id=uuid.UUID(user_id),
                                content=content,
                                filename=filename,
                                notes=note,
                                recorded_at=parsed_date or datetime.now(timezone.utc),
                            )
                            if doc:
                                docs.append(doc)
                        for content, filename in pdfs:
                            doc = await ingest_document_bytes(db,
                                user_id=uuid.UUID(user_id),
                                content=content,
                                filename=filename,
                                notes=note,
                                recorded_at=parsed_date or datetime.now(timezone.utc),
                            )
                            if doc:
                                docs.append(doc)
                        if docs:
                            doc_category = (docs[0].extracted_data or {}).get("document_category", "other")
                            archive.ai_extracted = docs[0].extracted_data or {}
                    else:
                        doc = await ingest_document_bytes(db,
                            user_id=uuid.UUID(user_id),
                            content=markdown.encode("utf-8"),
                            filename=f"{subject[:80] or 'email'}.md",
                            notes=note,
                            recorded_at=parsed_date or datetime.now(timezone.utc),
                        )
                        if doc:
                            doc_category = (doc.extracted_data or {}).get("document_category", "other")
                            archive.ai_extracted = doc.extracted_data or {}

                    await db.commit()

                async with completed_lock:
                    completed += 1
                logger.integration("DONE user=%s msg=%s category=%s subject=%s", user_id, ref["id"], doc_category, logger.preview(subject, limit=80))
                await upload_completed(user_id, ref["id"], subject, doc_category,
                                       group_key=make_group_key("sync", "gmail"))
            except (ValueError, RuntimeError, OSError) as e:
                logger.integration("FAIL user=%s msg=%s subject=%s error=%s", user_id, ref["id"], logger.preview(subject, limit=80), logger.preview(str(e), limit=200))
                await upload_failed(user_id, ref["id"], subject, "Processing failed", category=ai_category,
                                    group_key=make_group_key("sync", "gmail"))

    await asyncio.gather(*(_process_one(r) for r in pending_refs), return_exceptions=True)
    async with async_session_maker() as db:
        integration = await db.get(UserIntegration, uuid.UUID(integration_id))
        if integration:
            integration.last_synced_at = datetime.now(timezone.utc)
            await db.commit()
    logger.integration("run_pull END user=%s completed=%d/%d batch=%s", user_id, completed, total, batch_id)
    await batch_progress(user_id, batch_id, completed, total, "done", provider="gmail")
