from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import SupplementStack
from models.document import HealthDocument
from services.research_supplement import find_canonical as find_supplement_canonical

COMPLETENESS_SCHEMAS = [
    {
        "name": "query_profile_gaps",
        "cost": "low",
        "description": (
            "Scan the user's database for missing or incomplete data. "
            "Returns supplements with gaps (null form or dose) and documents "
            "that have top-level flags (follow_up_required, low confidence) or entries in their "
            "extracted data with null critical fields."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "focus": {
                    "type": "string",
                    "enum": ["supplements", "documents", "all"],
                    "description": "Which gap type to check. Default 'all' for both."
                }
            },
            "required": []
        }
    },
]

async def _query_missing_data(args: dict, user_id: str, db: AsyncSession) -> dict:
    focus = args.get("focus", "all")
    result = {}

    if focus in ("supplements", "all"):
        result["supplements_with_gaps"] = await _supplement_gaps(user_id, db)

    if focus in ("documents", "all"):
        result["documents_needing_review"] = await _document_gaps(user_id, db)

    supplement_gaps = len(result.get("supplements_with_gaps", []))
    document_gaps = len(result.get("documents_needing_review", []))

    parts = []
    if supplement_gaps:
        parts.append(f"{supplement_gaps} supplement{'s' if supplement_gaps > 1 else ''} with missing details")
    if document_gaps:
        parts.append(f"{document_gaps} document{'s' if document_gaps > 1 else ''} needing review")
    result["summary"] = ", ".join(parts) if parts else "No gaps found — everything looks complete."
    result["total_gaps"] = supplement_gaps + document_gaps

    return result

async def _supplement_gaps(user_id: str, db: AsyncSession) -> list[dict]:
    result = await db.execute(
        select(SupplementStack).where(
            SupplementStack.user_id == user_id,
            SupplementStack.stopped_at.is_(None),
            or_(
                SupplementStack.form.is_(None),
                SupplementStack.dose_mg.is_(None),
            )
        ).order_by(SupplementStack.supplement_name)
    )
    rows = result.scalars().all()

    if not rows:
        return []

    gaps = []
    for row in rows:
        missing = []
        if row.form is None:
            missing.append("form")
        if row.dose_mg is None:
            missing.append("dose_mg")

        gap = {
            "supplement_name": row.supplement_name,
            "id": str(row.id),
            "missing_fields": missing,
            "current": {
                "form": row.form,
                "dose_mg": float(row.dose_mg) if row.dose_mg is not None else None,
            },
        }

        research = await find_supplement_canonical(db, row.supplement_name)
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

_ARRAY_CRITICAL_FIELDS = {
    "metrics":      ["value"],
    "medications":  ["dosage"],
    "supplements":  ["dose_mg", "form"],
    "diagnoses":    ["date"],
}

_ARRAY_NAME_FIELDS = {
    "metrics":      "name",
    "medications":  "name",
    "supplements":  "name",
    "diagnoses":    "name",
}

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
    for array_key, critical_fields in _ARRAY_CRITICAL_FIELDS.items():
        entries = extracted.get(array_key)
        if not isinstance(entries, list):
            continue
        name_field = _ARRAY_NAME_FIELDS[array_key]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            missing = [f for f in critical_fields if entry.get(f) is None]
            if missing:
                gaps.append({
                    "array": array_key,
                    "name": entry.get(name_field),
                    "missing_fields": missing,
                })
    return gaps

COMPLETENESS_HANDLERS = {
    "query_profile_gaps": _query_missing_data,
}
