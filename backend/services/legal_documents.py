import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from core.document_filesystem import DOCUMENT_SPACE_SYSTEM, SYSTEM_USER_ID
from db.database import async_session_maker
from models.user import User
from models.document import HealthDocument
from services import logger

LEGAL_DIR = Path(__file__).resolve().parent.parent / "legal"

LEGAL_DOCUMENT_TITLES = {
    "terms": "Terms of Service",
    "privacy": "Privacy Policy",
    "medical-disclaimer": "Medical Disclaimer",
    "cookies": "Cookie Policy",
    "data-handling": "Data Handling & Security",
    "acceptable-use": "Acceptable Use Policy",
}

async def _ensure_system_user():
    async with async_session_maker() as db:
        existing = await db.get(User, SYSTEM_USER_ID)
        if existing:
            return
        system_user = User(
            id=SYSTEM_USER_ID,
            email="system@lifespan.local",
            password_hash="$system$inaccessible",
            full_name="Lifespan System",
        )
        db.add(system_user)
        try:
            await db.commit()
            logger.info("System user created for legal documents")
        except IntegrityError:
            await db.rollback()

async def seed_legal_documents(create_document: Callable[..., Awaitable[HealthDocument]]):
    await _ensure_system_user()

    legal_files = sorted(await asyncio.to_thread(lambda: list(LEGAL_DIR.glob("*.md"))))
    if not legal_files:
        logger.warning("No legal documents found in %s", LEGAL_DIR)
        return

    async with async_session_maker() as db:
        for md_path in legal_files:
            slug = md_path.stem
            title = LEGAL_DOCUMENT_TITLES.get(slug, slug.replace("-", " ").title())
            existing = await db.execute(
                select(HealthDocument.id).where(
                    HealthDocument.document_space == DOCUMENT_SPACE_SYSTEM,
                    HealthDocument.directory == "legal",
                    HealthDocument.extracted_data["document_subcategory"].astext == slug,
                )
            )
            if existing.first():
                continue

            content = await asyncio.to_thread(md_path.read_text, encoding="utf-8")

            await create_document(db,
                user_id=SYSTEM_USER_ID,
                document_type="legal",
                title=title,
                extracted_data={
                    "content_md": content,
                    "document_category": "legal",
                    "document_subcategory": slug,
                    "title": title,
                    "provider": "Lifespan",
                    "confidence": 1.0,
                    "raw_summary": f"Lifespan {title} — effective May 2026",
                },
                content_md=content,
                raw_notes=title,
                document_space=DOCUMENT_SPACE_SYSTEM,
                directory="legal",
                created_by_user_id=None,
                storage_prefix="system/legal",
                recorded_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
            )
            logger.info("Seeded legal document: %s", slug)

        await db.commit()
        logger.info("Legal documents seeded: %d files", len(legal_files))