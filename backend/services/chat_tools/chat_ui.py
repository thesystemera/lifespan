import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.document import HealthDocument
from services.progress_hub import hub

UI_SCHEMAS = [
    {
        "name": "show_app_view",
        "cost": "low",
        "description": "Present a specific app view to the user. Use target='document' to open a document viewer, or target='route' to navigate to a page or dashboard section. This changes UI presentation only; it does not mutate health data.",
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["document", "route"],
                    "description": "document opens the document viewer; route navigates within the app."
                },
                "document_id": {
                    "type": "string",
                    "description": "Document UUID. Required when target='document'."
                },
                "route": {
                    "type": "string",
                    "description": "Route to navigate to when target='route', e.g. '/stack', '/procurement', '/insights', '/'. Valid routes: /, /insights, /stack, /procurement, /reports, /integrations, /correlation, /chat, /settings."
                },
                "section": {
                    "type": "string",
                    "description": "Optional dashboard section ID to scroll to after navigating: section-integrations, section-metrics, section-correlation, section-reports, section-insights, section-stack, section-procurement, section-documents."
                }
            },
            "required": ["target"]
        }
    },
]

async def _show_document(args: dict, user_id: str, db: AsyncSession) -> dict:
    if not args.get("document_id"):
        raise ValueError("document_id is required when target='document'")
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == UUID(args["document_id"]),
            HealthDocument.user_id == user_id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise ValueError("Document not found")

    await hub.emit(user_id, {
        "type": "ui.open_document",
        "timestamp": time.time(),
        "payload": {
            "id": str(doc.id),
            "document_type": doc.document_type,
            "recorded_at": doc.recorded_at.isoformat() if doc.recorded_at else None,
            "extracted_data": doc.extracted_data,
            "raw_notes": doc.raw_notes,
        },
    })

    return {
        "opened": True,
        "document_id": str(doc.id),
        "document_type": doc.document_type,
        "raw_summary": doc.extracted_data.get("raw_summary") if doc.extracted_data else None,
    }

async def _show_route(args: dict, user_id: str, _db: AsyncSession) -> dict:
    if not args.get("route"):
        raise ValueError("route is required when target='route'")
    await hub.emit(user_id, {
        "type": "ui.navigate_to",
        "timestamp": time.time(),
        "payload": {
            "route": args["route"],
            "section": args.get("section"),
        },
    })
    return {"navigated": True, "route": args["route"], "section": args.get("section")}

async def _show_app_view(args: dict, user_id: str, db: AsyncSession) -> dict:
    if args.get("target") == "document":
        return await _show_document(args, user_id, db)
    if args.get("target") == "route":
        return await _show_route(args, user_id, db)
    raise ValueError("target must be 'document' or 'route'")

UI_HANDLERS = {
    "show_app_view": _show_app_view,
}