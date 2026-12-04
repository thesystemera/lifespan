import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.document_filesystem import document_write_filter
from models.document import HealthDocument
from services import logger
from services.document_ingest import create_generated_document
from services.metric_lens import get_series_category
from services.progress_hub import hub
from services.storage_service import delete_file

_settings = get_settings()
_RECENT_VISUALS: dict[tuple[str, str, str], float] = {}

VISUAL_SCHEMAS = [
    {
        "name": "show_visual",
        "cost": "low",
        "description": "Display or clear content in the scratchpad panel. Displayed charts, tables, and notes are saved as temporary scratchpad documents that the user can reopen in the document viewer until they expire. Use action='display' for charts, tables, or notes, and action='clear' to clear scratchpad visuals and their temporary documents. Do not call show_visual twice with the same type and title in the same answer; repeated display calls are ignored for a short window.\n\nCHART: type='chart', title, series=[{label, series_key, data:[{date, value}]}]. Map date->date and value->raw (or value->normalized when working with normalized scores) from each query_metrics series' data array, and set series_key to that series' key (e.g. 'hr_resting', 'sleep_total_minutes', 'steps', 'weight') so the chart inherits the app's category colour and icon automatically. For a series that isn't a tracked metric, omit series_key and optionally set category to one of: heart, sleep, activity, body, oxygen, labs, supplements, medications, diagnoses. Never pick raw colours. Optionally add annotations=[{date, label}].\n\nTABLE: type='table', title, columns=[{key, label}], rows=[{key: value, ...}].\n\nNOTE: type='note', title, content (markdown).",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["display", "clear"],
                    "description": "display pushes a visual; clear removes scratchpad visuals."
                },
                "type": {
                    "type": "string",
                    "enum": ["chart", "table", "note"],
                    "description": "chart, table, or note. Required when action='display'."
                },
                "title": {
                    "type": "string",
                    "description": "Card title. Required when action='display'."
                },
                "series": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string", "description": "Line label, e.g. 'Resting HR'."},
                            "series_key": {"type": "string", "description": "The query_metrics series key (e.g. 'hr_resting', 'steps'). The chart resolves colour and icon from this. Omit for non-metric series."},
                            "category": {"type": "string", "description": "Fallback category when no series_key applies: heart, sleep, activity, body, oxygen, labs, supplements, medications, diagnoses."},
                            "data": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "date": {"type": "string", "description": "YYYY-MM-DD"},
                                        "value": {"type": "number"}
                                    }
                                },
                                "description": "Data points (~15 max)."
                            }
                        }
                    },
                    "description": "Chart series. Only for type='chart'."
                },
                "annotations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "date": {"type": "string", "description": "YYYY-MM-DD"},
                            "label": {"type": "string", "description": "Annotation text."}
                        }
                    },
                    "description": "Vertical markers. Only for type='chart'."
                },
                "columns": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string", "description": "Column key used in row data."},
                            "label": {"type": "string", "description": "Column header label."}
                        }
                    },
                    "description": "Column definitions. Only for type='table'."
                },
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "description": "Row object where keys match column keys."
                    },
                    "description": "Row data. Only for type='table'."
                },
                "content": {
                    "type": "string",
                    "description": "Markdown content. Only for type='note'."
                }
            },
            "required": ["action"]
        }
    },
]

def _resolve_series_category(series: dict) -> dict:
    series_key = series.get("series_key")
    category = get_series_category(series_key) if series_key else "other"
    if category == "other":
        category = series.get("category") or "other"
    return {**series, "category": category}

def _visual_key(user_id: str, visual_type: str, title: str) -> tuple[str, str, str]:
    return (user_id, visual_type, title.strip().lower())

def _is_duplicate_visual(user_id: str, visual_type: str, title: str) -> bool:
    now = time.time()
    expired = [key for key, ts in _RECENT_VISUALS.items() if now - ts > _settings.VISUAL_DEDUPE_SECONDS]
    for key in expired:
        _RECENT_VISUALS.pop(key, None)
    return _visual_key(user_id, visual_type, title) in _RECENT_VISUALS

def _mark_visual_shown(user_id: str, visual_type: str, title: str) -> None:
    _RECENT_VISUALS[_visual_key(user_id, visual_type, title)] = time.time()

def _escape_table_cell(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")

def _markdown_table(columns: list[dict], rows: list[dict]) -> list[str]:
    if not columns:
        return []
    labels = [_escape_table_cell(col.get("label") or col.get("key") or "") for col in columns]
    keys = [col.get("key") for col in columns]
    lines = [
        "| " + " | ".join(labels) + " |",
        "| " + " | ".join("---" for _ in labels) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_escape_table_cell(row.get(key)) for key in keys) + " |")
    return lines

def _scratchpad_markdown(visual: dict, expires_at: datetime) -> str:
    title = visual.get("title") or "Scratch Pad"
    visual_type = visual.get("type") or "note"
    lines = [
        f"# {title}",
        "",
        f"Type: {visual_type}",
        f"Expires: {expires_at.strftime('%Y-%m-%d')}",
    ]

    if visual_type == "note":
        content = visual.get("content") or ""
        if content:
            lines.extend(["", content])
    elif visual_type == "table":
        columns = visual.get("columns") or []
        rows = visual.get("rows") or []
        lines.extend(["", *(_markdown_table(columns, rows) or ["No rows."])])
    elif visual_type == "chart":
        series = visual.get("series") or []
        for item in series:
            label = item.get("label") or "Series"
            data = item.get("data") or []
            lines.extend(["", f"## {label}", ""])
            lines.extend(_markdown_table(
                [{"key": "date", "label": "Date"}, {"key": "value", "label": "Value"}],
                data,
            ) or ["No data points."])

    return "\n".join(lines)

def _scratchpad_extracted_data(visual: dict, now: datetime, expires_at: datetime, content_md: str) -> dict:
    visual_type = visual.get("type") or "note"
    extracted = {
        "document_category": "scratchpad",
        "document_categories": ["scratchpad"],
        "document_subcategory": visual_type,
        "document_date": now.strftime("%Y-%m-%d"),
        "provider": "lifespan",
        "confidence": 1.0,
        "title": visual.get("title") or "Scratch Pad",
        "raw_summary": f"Temporary scratch pad {visual_type}.",
        "content_md": content_md,
        "scratchpad_visual": visual,
        "_expires_at": expires_at.isoformat(),
        "_meta": {
            "source": "chat",
            "created_via": "show_visual",
            "ttl_days": _settings.SCRATCHPAD_DOCUMENT_TTL_DAYS,
        },
    }
    if visual_type == "chart":
        extracted["_charts"] = [visual]
    if visual_type == "table":
        extracted["_tables"] = [{
            "title": visual.get("title"),
            "columns": visual.get("columns") or [],
            "rows": visual.get("rows") or [],
        }]
    return extracted

async def _create_scratchpad_document(visual: dict, user_id: str, db: AsyncSession) -> dict:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=_settings.SCRATCHPAD_DOCUMENT_TTL_DAYS)
    content_md = _scratchpad_markdown(visual, expires_at)
    extracted_data = _scratchpad_extracted_data(visual, now, expires_at, content_md)
    doc = await create_generated_document(
        db,
        user_id=user_id,
        document_type="scratchpad",
        title=visual.get("title") or "Scratch Pad",
        extracted_data=extracted_data,
        content_md=content_md,
        recorded_at=now,
        directory="scratchpad",
        storage_prefix=f"{user_id}/scratchpad",
    )
    await db.commit()
    await db.refresh(doc)
    return {
        "id": str(doc.id),
        "document_space": doc.document_space,
        "directory": doc.directory,
        "title": doc.title,
        "document_type": doc.document_type,
        "file_key": doc.file_key,
        "extracted_data": doc.extracted_data,
        "raw_notes": doc.raw_notes,
        "recorded_at": doc.recorded_at.isoformat() if doc.recorded_at else None,
        "thumbnail_url": f"/documents/{doc.id}/thumbnail",
    }

async def _display_visual(args: dict, user_id: str, db: AsyncSession) -> dict:
    visual_type = args.get("type")
    title = args.get("title")
    if not visual_type or not title:
        raise ValueError("type and title are required when action='display'")
    if _is_duplicate_visual(user_id, visual_type, title):
        return {"pushed": False, "duplicate": True, "visual_type": visual_type, "title": title}

    visual = {
        "type": visual_type,
        "title": title,
        "timestamp": time.time(),
    }

    if visual_type == "chart":
        visual["series"] = [_resolve_series_category(s) for s in args.get("series", [])]
        visual["annotations"] = args.get("annotations", [])
    elif visual_type == "table":
        visual["columns"] = args.get("columns", [])
        visual["rows"] = args.get("rows", [])
    elif visual_type == "note":
        visual["content"] = args.get("content", "")

    document = await _create_scratchpad_document(visual, user_id, db)
    visual["document_id"] = document["id"]
    visual["document_type"] = document["document_type"]
    visual["expires_at"] = document["extracted_data"].get("_expires_at")
    visual["document"] = document

    try:
        await hub.emit(user_id, {
            "type": "visual.push",
            "timestamp": time.time(),
            "payload": visual,
        })
    except (OSError, RuntimeError) as e:
        logger.warning("show_visual display emit failed: %s", e)
        return {"pushed": False, "error": f"Failed to push visual: {e}"}

    _mark_visual_shown(user_id, visual_type, title)
    return {
        "pushed": True,
        "visual_type": visual["type"],
        "title": visual["title"],
        "document_id": document["id"],
        "expires_at": visual["expires_at"],
    }

async def _delete_scratchpad_documents(user_id: str, db: AsyncSession) -> int:
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.document_type == "scratchpad",
            document_write_filter(HealthDocument, user_id),
        )
    )
    docs = result.scalars().all()
    deleted = 0
    for doc in docs:
        try:
            await delete_file(doc.file_key)
        except (OSError, RuntimeError):
            logger.warning("Scratchpad file delete failed for %s", doc.id)
        await db.delete(doc)
        deleted += 1
    if deleted:
        await db.commit()
    return deleted

async def _clear_scratchpad(_args: dict, user_id: str, db: AsyncSession) -> dict:
    deleted = await _delete_scratchpad_documents(user_id, db)
    try:
        await hub.emit(user_id, {
            "type": "visual.clear",
            "timestamp": time.time(),
            "payload": {},
        })
    except (OSError, RuntimeError) as e:
        logger.warning("show_visual clear emit failed: %s", e)
        return {"cleared": False, "error": f"Failed to clear scratchpad: {e}"}
    return {"cleared": True, "documents_deleted": deleted}

async def _show_visual(args: dict, user_id: str, db: AsyncSession) -> dict:
    if args.get("action") == "clear":
        return await _clear_scratchpad(args, user_id, db)
    return await _display_visual(args, user_id, db)

VISUAL_HANDLERS = {
    "show_visual": _show_visual,
}