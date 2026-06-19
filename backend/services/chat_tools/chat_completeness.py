from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from models.document import HealthDocument
from services.document_schemas import EXTRACTION_CRITICAL_FIELDS
from services.tracked_domains import TRACKED_DOMAINS

_TRACKED_KINDS = list(TRACKED_DOMAINS.keys())  # ["supplements", "medications", "diagnoses"]

COMPLETENESS_SCHEMAS = [
    {
        "name": "query_profile_gaps",
        "cost": "low",
        "description": (
            "Scan the user's database for missing or incomplete data across supplements, "
            "medications, diagnoses, and documents. Returns items with null critical fields "
            "plus documents with top-level flags (follow_up_required, low confidence) or "
            "entries in extracted data with missing critical fields."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "focus": {
                    "type": "string",
                    "enum": _TRACKED_KINDS + ["documents", "all"],
                    "description": "Which gap type to check. Default 'all' for everything."
                }
            },
            "required": []
        }
    },
]

async def _tracked_gaps(kind: str, user_id: str, db: AsyncSession) -> list[dict]:
    """Find active rows of a tracked kind with null gap_fields. Enriches results
    with known formulations from research when available."""
    domain = TRACKED_DOMAINS[kind]
    model = domain["model"]
    name_field = domain["name_field"]
    gap_fields = domain.get("gap_fields", ())

    if not gap_fields:
        return []

    # Query all rows, filter active in Python (small N — a user has tens, not thousands)
    null_checks = [getattr(model, f).is_(None) for f in gap_fields]
    result = await db.execute(
        select(model).where(
            model.user_id == user_id,
            or_(*null_checks),
        ).order_by(getattr(model, name_field))
    )
    rows = [r for r in result.scalars().all() if domain["active_py"](r)]

    if not rows:
        return []

    gaps = []
    for row in rows:
        missing = [f for f in gap_fields if getattr(row, f) is None]

        gap = {
            "name": getattr(row, name_field),
            "id": str(row.id),
            "kind": kind,
            "missing_fields": missing,
            "current": {f: _serialize_gap(getattr(row, f)) for f in gap_fields},
        }

        # Enrich with research formulations if available
        research = await domain["find_fn"](db, getattr(row, name_field))
        if research and research.formulations:
            forms = []
            for f in research.formulations:
                if isinstance(f, dict):
                    forms.append({
                        "form": f.get("form"),
                        "rating": f.get("rating"),
                        "bioavailability": f.get("bioavailability"),
                    })
            if forms:
                gap["known_forms"] = forms

        gaps.append(gap)

    return gaps

def _serialize_gap(value):
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, float):
        return float(value)
    return value

async def _query_missing_data(args: dict, user_id: str, db: AsyncSession) -> dict:
    focus = args.get("focus", "all")
    result = {}

    for kind in _TRACKED_KINDS:
        if focus in (kind, "all"):
            result[f"{kind}_with_gaps"] = await _tracked_gaps(kind, user_id, db)

    if focus in ("documents", "all"):
        result["documents_needing_review"] = await _document_gaps(user_id, db)

    parts = []
    total = 0
    for kind in _TRACKED_KINDS:
        count = len(result.get(f"{kind}_with_gaps", []))
        if count:
            domain = TRACKED_DOMAINS[kind]
            parts.append(f"{count} {domain['noun']}{'s' if count > 1 else ''} with missing details")
            total += count
    doc_gaps = len(result.get("documents_needing_review", []))
    if doc_gaps:
        parts.append(f"{doc_gaps} document{'s' if doc_gaps > 1 else ''} needing review")
        total += doc_gaps

    result["summary"] = ", ".join(parts) if parts else "No gaps found — everything looks complete."
    result["total_gaps"] = total

    return result

async def _document_gaps(user_id: str, db: AsyncSession) -> list[dict]:
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == user_id,
            HealthDocument.extracted_data.isnot(None),
        ).order_by(HealthDocument.recorded_at.desc()).limit(30)
    )
    rows = result.scalars().all()

    gaps = []
    for r in rows:
        ed = r.extracted_data
        if not ed:
            continue

        doc_gap = {
            "id": str(r.id),
            "document_type": r.document_type,
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "raw_summary": ed.get("raw_summary"),
        }

        top_flags = _top_level_flags(ed)
        if top_flags:
            doc_gap["flags"] = top_flags

        extracted = ed.get("extracted") or {}
        array_gaps = _scan_arrays(extracted)
        if array_gaps:
            doc_gap["extraction_gaps"] = array_gaps

        if doc_gap.get("flags") or doc_gap.get("extraction_gaps"):
            gaps.append(doc_gap)

    return gaps

def _top_level_flags(ed: dict) -> list[str]:
    flags = []
    if ed.get("follow_up_required"):
        flags.append("follow_up_required")
    conf = ed.get("confidence")
    if isinstance(conf, (int, float)) and conf < 0.5:
        flags.append(f"low_confidence ({conf})")
    return flags

def _scan_arrays(extracted: dict) -> list[dict]:
    gaps = []
    for array_key, critical_fields in EXTRACTION_CRITICAL_FIELDS.items():
        entries = extracted.get(array_key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            missing = [f for f in critical_fields if entry.get(f) is None]
            if missing:
                gaps.append({
                    "array": array_key,
                    "name": entry.get("name"),
                    "missing_fields": missing,
                })
    return gaps

COMPLETENESS_HANDLERS = {
    "query_profile_gaps": _query_missing_data,
}
