from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.document import HealthDocument
from services.document_ingest import create_generated_document
from services.storage_service import delete_file

from .helpers import SORT_VALUES

MEMORY_DOC_TYPE = "memory_note"
MEMORY_CONTENT_KEY = "content"
MEMORY_FILENAME_KEY = "_memory_filename"

def _memory_filename(doc: HealthDocument) -> str | None:
    ed = doc.extracted_data or {}
    return ed.get(MEMORY_FILENAME_KEY)

def _memory_content(doc: HealthDocument) -> str:
    ed = doc.extracted_data or {}
    return ed.get(MEMORY_CONTENT_KEY) or ""

def _select_user_memories(user_id: str):
    return select(HealthDocument).where(
        HealthDocument.user_id == user_id,
        HealthDocument.document_type == MEMORY_DOC_TYPE,
    )

async def _fetch_memories(db: AsyncSession, user_id: str, filename: str) -> list[HealthDocument]:
    stmt = _select_user_memories(user_id).where(
        HealthDocument.extracted_data[MEMORY_FILENAME_KEY].astext == filename
    ).order_by(HealthDocument.recorded_at.desc())
    result = await db.execute(stmt)
    return list(result.scalars().all())

async def _remove_memories(db: AsyncSession, docs: list[HealthDocument]) -> None:
    for doc in docs:
        await delete_file(doc.file_key)
        await db.delete(doc)

MEMORY_SCHEMAS = [
    {
        "name": "query_memories",
        "cost": "low",
        "description": "List all memory notes stored for the user, or read one memory note by filename. Memory notes are documents holding UNDATED personal context: demographics, conditions, family history, preferences, and goals.",
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Optional filename to read. Omit to list memory notes."
                },
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order for list mode. Default 'name' (alphabetical by filename)."
                }
            },
            "required": []
        }
    },
    {
        "name": "manage_memory",
        "cost": "low",
        "description": "Save or delete a memory note. Memory notes hold UNDATED personal context: demographics, preferences, goals, family history, and lifestyle. Use markdown for content. Save age/sex to filename 'context' so get_user_profile can find them.\n\naction='save' creates or overwrites a note. If the file already exists, query_memories first, merge, then save. For dated health events, use create_document instead.\naction='delete' removes the note by filename.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["save", "delete"],
                    "description": "save = create-or-overwrite. delete = remove by filename."
                },
                "filename": {
                    "type": "string",
                    "description": "Filename for the memory note. Use descriptive names like context, family_history, preferences."
                },
                "content": {
                    "type": "string",
                    "description": "Markdown content. Required when action='save'."
                }
            },
            "required": ["action", "filename"]
        }
    },
]

async def _list_memories(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    sort = args.get("sort", "name")
    stmt = _select_user_memories(user_id)
    result = await db.execute(stmt)
    docs = result.scalars().all()
    rows = []
    for doc in docs:
        filename = _memory_filename(doc)
        if not filename:
            continue
        content = _memory_content(doc)
        rows.append({
            "filename": filename,
            "size_bytes": len(content.encode("utf-8")),
            "updated_at": doc.recorded_at.isoformat() if doc.recorded_at else None,
        })
    if sort == "recent":
        rows.sort(key=lambda r: r["updated_at"] or "", reverse=True)
    elif sort == "oldest":
        rows.sort(key=lambda r: r["updated_at"] or "")
    else:
        rows.sort(key=lambda r: r["filename"].lower())
    return rows

async def _read_memory(args: dict, user_id: str, db: AsyncSession) -> dict:
    filename = args["filename"]
    docs = await _fetch_memories(db, user_id, filename)
    if not docs:
        return {"filename": filename, "found": False, "content": None}
    return {"filename": filename, "content": _memory_content(docs[0])}

async def _query_memories(args: dict, user_id: str, db: AsyncSession):
    if args.get("filename"):
        return await _read_memory(args, user_id, db)
    return await _list_memories(args, user_id, db)

async def _save_memory(args: dict, user_id: str, db: AsyncSession) -> dict:
    filename = args["filename"]
    content = args.get("content") or ""

    existing = await _fetch_memories(db, user_id, filename)
    if existing:
        await _remove_memories(db, existing)
        await db.flush()

    await create_generated_document(
        db,
        user_id=user_id,
        document_type=MEMORY_DOC_TYPE,
        title=f"Memory: {filename}",
        extracted_data={
            "document_category": MEMORY_DOC_TYPE,
            MEMORY_FILENAME_KEY: filename,
            MEMORY_CONTENT_KEY: content,
            "raw_summary": content[:500],
            "_meta": {"source": "ai_memory"},
        },
        content_md=content,
        raw_notes="AI-generated memory note",
        recorded_at=datetime.now(timezone.utc),
        storage_prefix=f"{user_id}/memories",
    )
    await db.commit()
    return {"filename": filename, "saved": True}

async def _delete_memory(args: dict, user_id: str, db: AsyncSession) -> dict:
    filename = args["filename"]
    docs = await _fetch_memories(db, user_id, filename)
    if docs:
        await _remove_memories(db, docs)
        await db.commit()
    return {"deleted": True, "filename": filename}

async def _manage_memory(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = (args.get("action") or "").strip().lower()
    if action == "save":
        if not args.get("content"):
            raise ValueError("manage_memory action='save' requires 'content'")
        return await _save_memory(args, user_id, db)
    if action == "delete":
        return await _delete_memory(args, user_id, db)
    raise ValueError(f"Unknown manage_memory action: {action!r}. Expected 'save' or 'delete'.")

MEMORY_HANDLERS = {
    "query_memories": _query_memories,
    "manage_memory": _manage_memory,
}