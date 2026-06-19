import os

import aiofiles
from uuid import UUID

from sqlalchemy import select, cast, String
from sqlalchemy.ext.asyncio import AsyncSession

from core.document_filesystem import (
    DOCUMENT_SPACE_SHARED,
    DOCUMENT_SPACE_USER,
    SYSTEM_USER_ID,
    document_read_filter,
    document_write_filter,
    normalize_document_directory,
)
from core.config import get_settings
from services.document_schemas import (
    ALL_CATEGORIES,
    DOCUMENT_TYPE_META,
    EXTRACTED_ARRAY_KEYS,
    build_create_document_description,
    build_create_document_type_help,
    document_type_schema,
    empty_extracted,
    normalise_categories,
)
from services.document_processor import process_multimodal
from services.document_ingest import ingest_preparsed_document_bytes
from services.document_lifecycle import delete_document_projections, on_document_created
from services.health_utils import parse_iso_date

from .helpers import HealthDocument, SORT_VALUES, apply_sort

settings = get_settings()
_VALID_DOC_TYPES = set(ALL_CATEGORIES)
_QUERY_DOC_TYPES = set(DOCUMENT_TYPE_META)

def _chat_document_markdown(doc_type: str, title: str, notes: str | None, extracted_data: dict) -> bytes:
    lines = [
        f"# {title}",
        "",
        f"Type: {doc_type}",
    ]
    if notes:
        lines.extend(["", "## Notes", "", notes])
    summary = extracted_data.get("raw_summary")
    if summary and summary != notes:
        lines.extend(["", "## Summary", "", str(summary)])
    return "\n".join(lines).encode("utf-8")

DOCUMENTS_SCHEMAS = [
    {
        "name": "query_documents",
        "cost": "low",
        "description": "Search uploaded health documents. Two modes:\n\n1. LIST mode (omit document_ids, optionally filter by document_type or search_text): returns metadata + raw_summary preview per result. Use this to find documents.\n\n2. BY-ID mode (pass document_ids): returns the FULL extracted_data JSONB per document — all extracted arrays (metrics, medications, supplements, diagnoses, etc.) plus content_md for legal/generated documents. Use this when you need to actually read a document's content.\n\nTypical pattern: list first to find the right docs, then call again with their document_ids to read the full content. When the user has just attached a file, skip the list step — pass the provided document_ids directly.",
        "parameters": {
            "type": "object",
            "properties": {
                "document_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Exact document UUIDs to fetch. Pass multiple IDs to retrieve several documents in one call."
                },
                "document_type": {
                    "type": "string",
                    "description": f"Filter by document type: {', '.join(DOCUMENT_TYPE_META)}"
                },
                "search_text": {
                    "type": "string",
                    "description": "Free-text search across extracted_data and raw_notes."
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results. Default 10."
                },
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order. Default 'recent' (newest first)."
                }
            },
            "required": []
        }
    },
    {
        "name": "query_document_schema",
        "cost": "low",
        "description": "Get the exact extracted_data schema for ONE document type before calling create_document. Returns only the arrays and fields valid for that type (plus its guidance), so you fill the right fields and nothing spills into a document that shouldn't hold them. Call this first whenever you create a document — same pattern as query_metric_types before query_metrics.",
        "parameters": {
            "type": "object",
            "properties": {
                "document_type": {
                    "type": "string",
                    "enum": list(ALL_CATEGORIES),
                    "description": "The document category you intend to create."
                }
            },
            "required": ["document_type"]
        }
    },
    {
        "name": "create_document",
        "cost": "low",
        "description": build_create_document_description(),
        "parameters": {
            "type": "object",
            "properties": {
                "document_type": {
                    "type": "string",
                    "description": (
                        "Primary document category. " + build_create_document_type_help()
                    ),
                },
                "document_date": {
                    "type": "string",
                    "description": "ISO date (YYYY-MM-DD) of the health event. This is the date the event happened â€” the diagnosis date, the appointment date, the symptom onset date. NOT the date the user told you about it. Resolve relative dates like 'last summer' or 'two years ago' to your best estimate."
                },
                "extracted_data": {
                    "type": "object",
                    "description": "Structured document body matching the schema query_document_schema(document_type) returned for this type. Include the top-level keys (document_category, document_categories, document_subcategory, document_date, provider, confidence, raw_summary, follow_up_required, follow_up_details), fill `extracted` with ONLY the arrays that schema listed, and include any `top_level_fields` it listed (e.g. gmail_queries/gmail_lookback_days for integrations, title/body/severity/context for bug_report). Don't invent arrays or fields the schema didn't list."
                },
                "notes": {
                    "type": "string",
                    "description": "Optional free-text notes about this document."
                },
                "universal": {
                    "type": "boolean",
                    "description": "Do not use for normal user records. Bug reports are shared automatically when document_type='bug_report'."
                }
            },
            "required": ["document_type", "document_date", "extracted_data"]
        }
    },
    {
        "name": "refresh_document",
        "cost": "medium",
        "description": "Re-run AI extraction on an uploaded document by its ID. Use this if the initial extraction missed something or was wrong.",
        "parameters": {
            "type": "object",
            "properties": {
                "document_id": {
                    "type": "string",
                    "description": "The UUID of the document to refresh."
                }
            },
            "required": ["document_id"]
        }
    }
]

async def _query_documents(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(HealthDocument).where(document_read_filter(HealthDocument, user_id))

    by_id = False
    doc_ids = args.get("document_ids") or []
    if doc_ids:
        uuids = []
        for did in doc_ids:
            try:
                uuids.append(UUID(str(did).strip()))
            except (ValueError, AttributeError, TypeError):
                continue
        if uuids:
            query = query.where(HealthDocument.id.in_(uuids))
            by_id = True
    if args.get("document_type"):
        doc_type = args["document_type"].strip().lower()
        if doc_type not in _QUERY_DOC_TYPES:
            raise ValueError(f"Invalid document_type '{doc_type}'. Must be one of: {', '.join(sorted(_QUERY_DOC_TYPES))}")
        query = query.where(HealthDocument.document_type == doc_type)
    if args.get("search_text"):
        term = args["search_text"]
        query = query.where(
            (HealthDocument.raw_notes.ilike(f"%{term}%")) |
            (cast(HealthDocument.extracted_data, String).ilike(f"%{term}%"))
        )

    query = apply_sort(query, args.get("sort", "recent"), HealthDocument.recorded_at, HealthDocument.document_type).limit(args.get("limit", 10))
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "document_space": r.document_space,
            "directory": r.directory,
            "title": r.title,
            "document_type": r.document_type,
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "extracted_summary": r.extracted_data.get("raw_summary") if r.extracted_data else None,
            "provider": r.extracted_data.get("provider") if r.extracted_data else None,
            **({"extracted_data": r.extracted_data} if by_id else {}),
        }
        for r in rows
    ]

async def _query_document_schema(args: dict, _user_id: str, _db: AsyncSession) -> dict:
    document_type = args.get("document_type")
    if document_type not in _VALID_DOC_TYPES:
        return {
            "error": f"Unknown document_type '{document_type}'.",
            "valid_types": sorted(_VALID_DOC_TYPES),
        }
    return document_type_schema(document_type)

async def _create_document(args: dict, user_id: str, db: AsyncSession) -> dict:
    doc_type = args["document_type"].strip().lower()
    if doc_type not in _VALID_DOC_TYPES:
        raise ValueError(f"Invalid document_type '{doc_type}'. Must be one of: {', '.join(sorted(_VALID_DOC_TYPES))}")

    doc_date_str = args["document_date"].strip()
    try:
        doc_date = parse_iso_date(doc_date_str)
    except (ValueError, AttributeError):
        raise ValueError(f"Invalid date format: '{doc_date_str}'. Use YYYY-MM-DD.")

    extracted_data = args.get("extracted_data", {})
    if not isinstance(extracted_data, dict):
        raise ValueError("extracted_data must be an object")

    extracted_data.setdefault("document_category", doc_type)
    cats = normalise_categories(extracted_data.get("document_categories"), allow_chat_only=True)
    if doc_type not in cats:
        cats = [doc_type] + [c for c in cats if c != doc_type]
    extracted_data["document_categories"] = cats

    extracted_data.setdefault("document_date", doc_date_str)
    extracted_data.setdefault("confidence", 0.9)
    extracted_data.setdefault("raw_summary", args.get("notes", f"AI-created {doc_type} document"))
    extracted_data.setdefault("provider", None)
    extracted_data.setdefault("document_subcategory", None)
    extracted_data.setdefault("follow_up_required", False)
    extracted_data.setdefault("follow_up_details", None)

    inner = extracted_data.setdefault("extracted", empty_extracted())
    for key in EXTRACTED_ARRAY_KEYS:
        inner.setdefault(key, [])

    extracted_data["_meta"] = {"source": "chat", "created_via": "create_document"}

    directory = normalize_document_directory(doc_type)
    document_space = DOCUMENT_SPACE_USER
    owner_user_id = user_id
    if doc_type == "bug_report" or directory == "bug_reports":
        directory = "bug_reports"
        document_space = DOCUMENT_SPACE_SHARED
        owner_user_id = SYSTEM_USER_ID
    elif args.get("universal"):
        raise ValueError("System documents are seeded by backend system services. Use document_type='bug_report' for shared bug reports.")

    title = str(extracted_data.get("title") or doc_type.replace("_", " ").title())
    if directory == "bug_reports":
        content = _chat_document_markdown(doc_type, title, args.get("notes"), extracted_data)
        doc = await ingest_preparsed_document_bytes(db,
            user_id=owner_user_id,
            content=content,
            filename="bug_report.md",
            document_type=doc_type,
            extracted_data=extracted_data,
            raw_notes=args.get("notes"),
            recorded_at=doc_date,
            document_space=document_space,
            directory=directory,
            created_by_user_id=user_id,
            title=title,
            storage_prefix="shared/bug_reports",
        )
    else:
        content = _chat_document_markdown(doc_type, title, args.get("notes"), extracted_data)
        doc = await ingest_preparsed_document_bytes(db,
            user_id=owner_user_id,
            content=content,
            filename=f"{doc_type}.md",
            document_type=doc_type,
            extracted_data=extracted_data,
            raw_notes=args.get("notes"),
            recorded_at=doc_date,
            document_space=document_space,
            directory=directory,
            created_by_user_id=user_id,
            title=title,
            storage_prefix=f"{owner_user_id}/generated",
        )
    await db.commit()
    await db.refresh(doc)

    return {
        "id": str(doc.id),
        "document_type": doc.document_type,
        "document_date": doc_date_str,
        "category": extracted_data.get("document_category"),
        "message": f"Created {doc_type} document dated {doc_date_str}. It will appear on your health timeline."
    }

async def _refresh_document(args: dict, user_id: str, db: AsyncSession) -> dict:
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == UUID(args["document_id"]),
            document_write_filter(HealthDocument, user_id),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise ValueError("Document not found")

    file_path = os.path.join(settings.LOCAL_UPLOAD_DIR, doc.file_key)
    if not os.path.exists(file_path):
        raise ValueError("File not found on disk")

    async with aiofiles.open(file_path, "rb") as f:
        content = await f.read()

    ext = os.path.splitext(doc.file_key)[1].lower()
    text = None
    images = []
    pdfs = []

    if ext in (".txt", ".md", ".csv"):
        text = content.decode("utf-8", errors="ignore")
    elif ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        mime_map = {
            ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".webp": "image/webp",
        }
        images.append((content, mime_map.get(ext, "image/jpeg")))
    elif ext == ".pdf":
        pdfs.append((content, "application/pdf"))
    else:
        text = content.decode("utf-8", errors="ignore")

    extracted = await process_multimodal(
        text=text,
        images=images,
        pdfs=pdfs,
        user_id=user_id,
        db=db,
        prior_category=doc.document_type if doc.document_type != "auto" else None,
    )

    await delete_document_projections(db, user_id, doc.id)
    doc.extracted_data = extracted
    await db.commit()
    await db.refresh(doc)
    await on_document_created(doc, db)

    return {
        "status": "processed",
        "document_id": str(doc.id),
        "category": extracted.get("document_category") if isinstance(extracted, dict) else None,
    }

DOCUMENTS_HANDLERS = {
    "query_documents": _query_documents,
    "query_document_schema": _query_document_schema,
    "create_document": _create_document,
    "refresh_document": _refresh_document,
}