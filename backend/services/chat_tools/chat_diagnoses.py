import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.research_seed import initial_research_service
from services.document_ingest import create_generated_document
from services.research_diagnosis import find_canonical, get_or_research
from services.health_utils import normalise_name, parse_iso_date
from services.tracked_entity import build_manual_extracted_data

from models.health_record import DiagnosisResearch, DiagnosisList
from .helpers import SORT_VALUES, apply_sort

DIAGNOSES_SCHEMAS = [
    {
        "name": "query_diagnoses",
        "cost": "low",
        "description": "List the user's tracked diagnoses/conditions with status, severity, and research data.",
        "parameters": {
            "type": "object",
            "properties": {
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
        "name": "create_diagnosis",
        "cost": "low",
        "description": "Add a new diagnosis/condition to the user's health record.",
        "parameters": {
            "type": "object",
            "properties": {
                "diagnosis_name": {
                    "type": "string",
                    "description": "The medical condition or diagnosis name. Use the standard medical name."
                },
                "diagnosed_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when this was diagnosed."
                },
                "status": {
                    "type": "string",
                    "description": "Current status: active, monitoring, resolved, remission. Default active."
                },
                "severity": {
                    "type": "string",
                    "description": "Severity: mild, moderate, severe."
                },
                "notes": {
                    "type": "string",
                    "description": "Optional notes: treating physician, treatment approach, relevant history."
                }
            },
            "required": ["diagnosis_name"]
        }
    },
    {
        "name": "update_diagnosis",
        "cost": "low",
        "description": "Update an existing diagnosis in the user's record. Match by diagnosis name (fuzzy â€” 'diab' will match 'Diabetes Mellitus'). Use this to update status, severity, notes, or mark a condition as resolved.",
        "parameters": {
            "type": "object",
            "properties": {
                "diagnosis_name": {
                    "type": "string",
                    "description": "Name of the diagnosis to find. Fuzzy-matched."
                },
                "diagnosed_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) for corrected diagnosis date."
                },
                "status": {
                    "type": "string",
                    "description": "Updated status: active, monitoring, resolved, remission."
                },
                "severity": {
                    "type": "string",
                    "description": "Updated severity: mild, moderate, severe."
                },
                "resolved_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when the condition resolved or went into remission."
                },
                "notes": {
                    "type": "string",
                    "description": "Replacement notes. This overwrites existing notes â€” include the FULL text to keep."
                }
            },
            "required": ["diagnosis_name"]
        }
    },
]

_DIAGNOSIS_CREATE_SCHEMA = next(schema for schema in DIAGNOSES_SCHEMAS if schema["name"] == "create_diagnosis")
_DIAGNOSIS_UPDATE_SCHEMA = next(schema for schema in DIAGNOSES_SCHEMAS if schema["name"] == "update_diagnosis")
_DIAGNOSIS_MANAGE_PROPERTIES = {
    "action": {
        "type": "string",
        "enum": ["create", "update"],
        "description": "create adds a diagnosis/condition; update modifies status, severity, dates, or notes."
    },
    **_DIAGNOSIS_CREATE_SCHEMA["parameters"]["properties"],
    **_DIAGNOSIS_UPDATE_SCHEMA["parameters"]["properties"],
}
DIAGNOSES_SCHEMAS = [
    DIAGNOSES_SCHEMAS[0],
    {
        "name": "manage_diagnosis",
        "cost": "low",
        "description": "Create or update a tracked diagnosis/condition. Use action='create' to add a condition. Use action='update' to modify diagnosed_at, status, severity, resolved_at, or notes for an existing diagnosis. Match by diagnosis_name.",
        "parameters": {
            "type": "object",
            "properties": _DIAGNOSIS_MANAGE_PROPERTIES,
            "required": ["action", "diagnosis_name"],
        },
    },
]

async def _query_diagnoses(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(DiagnosisList).where(DiagnosisList.user_id == user_id)
    query = apply_sort(query, args.get("sort", "recent"), DiagnosisList.created_at, DiagnosisList.diagnosis_name)
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "name": r.diagnosis_name,
            "canonical_name": r.canonical_name,
            "diagnosed_at": r.diagnosed_at.isoformat() if r.diagnosed_at else None,
            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
            "status": r.status,
            "severity": r.severity,
            "notes": r.notes,
        }
        for r in rows
    ]

async def _query_diagnosis_research(args: dict, user_id: str, db: AsyncSession) -> dict:
    names = args.get("diagnosis_names") or []

    if not names:
        query = apply_sort(select(DiagnosisResearch), args.get("sort", "name"), DiagnosisResearch.researched_at, DiagnosisResearch.canonical_name)
        result = await db.execute(query)
        rows = result.scalars().all()
        return {
            "mode": "list_all",
            "total": len(rows),
            "diagnoses": [
                {
                    "name": r.canonical_name,
                    "aliases": r.aliases,
                    "scientific_rating": r.scientific_rating,
                    "quick_summary": r.quick_summary,
                }
                for r in rows
            ],
        }

    auto_research = args.get("auto_research", False)
    resolved = await asyncio.gather(*[_research_one_diagnosis(n, auto_research, user_id, db) for n in names])

    if len(resolved) == 1:
        return resolved[0]

    return {
        "mode": "batch",
        "total": len(resolved),
        "results": resolved,
    }

async def _research_one_diagnosis(name: str, auto_research: bool, user_id: str, db: AsyncSession) -> dict:
    result = await find_canonical(db, name)
    if result:
        return _diag_research_to_dict(result, source="local_db")

    ac = await initial_research_service.suggest(name, "diagnoses", db, limit=1)
    ac_suggestions = ac.get("suggestions", [])
    if ac_suggestions:
        top = ac_suggestions[0]
        canonical = top.get("canonical", "")
        ac_result = await find_canonical(db, canonical)
        if ac_result:
            return _diag_research_to_dict(ac_result, source="autocomplete_cache",
                                          matched_query=name, matched_canonical=canonical)
        return {
            "found": True,
            "source": "autocomplete_cache",
            "canonical_name": top.get("canonical"),
            "aliases": top.get("aliases", []),
            "scientific_rating": top.get("scientific_rating"),
            "quick_summary": top.get("quick_summary") or top.get("description"),
            "matched_query": name,
            "in_research_db": top.get("in_research_db", False),
            "note": "Quick match from initial research cache. Not yet in the full research database. Use auto_research=true to trigger a full research run.",
        }

    if auto_research:
        researched = await get_or_research(name, db, user_id)
        if researched:
            return _diag_research_to_dict(researched, source="fresh_research")
        return {
            "found": False,
            "diagnosis_name": name,
            "source": "research_failed",
            "message": "Research for this diagnosis failed or returned no results."
        }

    return {
        "found": False,
        "diagnosis_name": name,
        "source": "not_found",
        "message": "No research found. The name may be misspelled or this condition hasn't been researched yet. Pass auto_research: true to trigger on-demand research."
    }

def _diag_research_to_dict(result: DiagnosisResearch, source: str, **extra) -> dict:
    return {
        "found": True,
        "source": source,
        "canonical_name": result.canonical_name,
        "aliases": result.aliases,
        "scientific_rating": result.scientific_rating,
        "quick_summary": result.quick_summary,
        "benefits": result.benefits,
        "formulations": result.formulations,
        "mechanism": result.mechanism,
        "typical_dosage": result.typical_dosage,
        "safety": result.safety,
        "interactions": result.interactions,
        "research_quality": result.research_quality,
        "summary": result.summary,
        "sources": result.sources,
        "researched_at": result.researched_at.isoformat() if result.researched_at else None,
        **extra,
    }

async def _create_diagnosis(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["diagnosis_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Diagnosis name is too short or invalid")

    norm_key = normalise_name(name)
    existing_result = await db.execute(
        select(DiagnosisList).where(
            DiagnosisList.user_id == user_id,
            DiagnosisList.status != "resolved",
            DiagnosisList.canonical_key == norm_key,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing:
        return {
            "id": str(existing.id),
            "diagnosis_name": existing.diagnosis_name,
            "canonical_name": existing.canonical_name,
            "status": existing.status,
            "severity": existing.severity,
            "duplicate": True,
            "message": f"'{name}' is already in your record as '{existing.diagnosis_name}' (status: {existing.status}). Use manage_diagnosis action='update' to modify it.",
        }

    diagnosed_at = datetime.now(timezone.utc)
    if args.get("diagnosed_at"):
        raw = args["diagnosed_at"].strip()
        try:
            diagnosed_at = parse_iso_date(raw)
        except (ValueError, AttributeError):
            diagnosed_at = datetime.now(timezone.utc)

    diag_id = uuid4()
    doc = await create_generated_document(db,
        user_id=user_id,
        document_type="diagnosis",
        title=f"Chat Diagnosis: {name}",
        extracted_data=build_manual_extracted_data(
            category="diagnosis",
            array_key="diagnoses",
            item={
                "name": name,
                "status": args.get("status", "active"),
                "severity": args.get("severity"),
            },
            recorded_at=diagnosed_at,
            raw_summary=f"Diagnosed: {name}",
            confidence=0.9,
            source="chat",
            extra_meta={"diagnosis_id": str(diag_id)},
        ),
        content_md=f"# Chat Diagnosis: {name}\n\n{args.get('notes', '')}".strip(),
        raw_notes=args.get("notes", f"AI-created: {name}"),
        recorded_at=diagnosed_at,
    )
    await db.flush()

    diag = DiagnosisList(
        id=diag_id,
        user_id=user_id,
        diagnosis_name=name,
        canonical_name=name,
        canonical_key=normalise_name(name),
        source_document_id=doc.id,
        diagnosed_at=diagnosed_at,
        status=args.get("status", "active"),
        severity=args.get("severity"),
        notes=args.get("notes"),
    )
    db.add(diag)
    await db.commit()
    await db.refresh(diag)

    return {
        "id": str(diag.id),
        "diagnosis_name": diag.diagnosis_name,
        "canonical_name": diag.canonical_name,
        "diagnosed_at": diag.diagnosed_at.isoformat() if diag.diagnosed_at else None,
        "status": diag.status,
        "severity": diag.severity,
        "notes": diag.notes,
        "timeline_document_id": str(doc.id),
    }

async def _update_diagnosis(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["diagnosis_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Diagnosis name is too short or invalid")

    norm_name = normalise_name(name)
    result = await db.execute(
        select(DiagnosisList).where(DiagnosisList.user_id == user_id)
    )
    all_rows = result.scalars().all()
    matches = []
    for row in all_rows:
        row_norm = normalise_name(row.diagnosis_name)
        if row_norm == norm_name:
            matches.append(row)
        elif norm_name in row_norm or row_norm in norm_name:
            matches.append(row)

    if len(matches) > 1:
        exact = [m for m in matches if normalise_name(m.diagnosis_name) == norm_name]
        if exact:
            matches = exact

    if not matches:
        active_names = [r.diagnosis_name for r in all_rows if r.status != "resolved"]
        return {
            "found": False,
            "diagnosis_name": name,
            "active_diagnoses": active_names,
            "message": f"'{name}' is not in your record. Your tracked diagnoses: {', '.join(active_names) if active_names else '(none)'}. Re-run query_diagnoses if you need exact names.",
        }

    if len(matches) > 1:
        return {
            "found": True,
            "multiple": True,
            "diagnosis_name": name,
            "matches": [
                {
                    "id": str(m.id),
                    "diagnosis_name": m.diagnosis_name,
                    "status": m.status,
                }
                for m in matches
            ],
            "message": f"Multiple diagnoses match '{name}'. Ask the user which one they mean.",
        }

    diag = matches[0]
    changes = {}

    if "diagnosed_at" in args and args["diagnosed_at"] is not None:
        try:
            diagnosed_at = parse_iso_date(args["diagnosed_at"].strip())
        except (ValueError, AttributeError):
            diagnosed_at = datetime.now(timezone.utc)
        changes["diagnosed_at"] = {
            "from": diag.diagnosed_at.isoformat() if diag.diagnosed_at else None,
            "to": diagnosed_at.isoformat(),
        }
        diag.diagnosed_at = diagnosed_at

    if "resolved_at" in args and args["resolved_at"] is not None:
        try:
            resolved_at = parse_iso_date(args["resolved_at"].strip())
        except (ValueError, AttributeError):
            resolved_at = datetime.now(timezone.utc)
        changes["resolved_at"] = {
            "from": diag.resolved_at.isoformat() if diag.resolved_at else None,
            "to": resolved_at.isoformat(),
        }
        diag.resolved_at = resolved_at

    if "status" in args:
        changes["status"] = {"from": diag.status, "to": args["status"]}
        diag.status = args["status"] if args["status"] else None

    if "severity" in args:
        changes["severity"] = {"from": diag.severity, "to": args["severity"]}
        diag.severity = args["severity"] if args["severity"] else None

    if "notes" in args:
        changes["notes"] = {"from": diag.notes, "to": args["notes"]}
        diag.notes = args["notes"]

    if not changes:
        return {
            "id": str(diag.id),
            "diagnosis_name": diag.diagnosis_name,
            "status": diag.status,
            "message": "No changes provided. The diagnosis is unchanged.",
        }

    await db.commit()
    await db.refresh(diag)

    return {
        "id": str(diag.id),
        "diagnosis_name": diag.diagnosis_name,
        "canonical_name": diag.canonical_name,
        "changes": changes,
        "diagnosed_at": diag.diagnosed_at.isoformat() if diag.diagnosed_at else None,
        "resolved_at": diag.resolved_at.isoformat() if diag.resolved_at else None,
        "status": diag.status,
        "severity": diag.severity,
        "notes": diag.notes,
    }

async def _manage_diagnosis(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    if action == "create":
        return await _create_diagnosis(args, user_id, db)
    if action == "update":
        return await _update_diagnosis(args, user_id, db)
    raise ValueError("action must be create or update")

DIAGNOSES_HANDLERS = {
    "query_diagnoses": _query_diagnoses,
    "manage_diagnosis": _manage_diagnosis,
}


