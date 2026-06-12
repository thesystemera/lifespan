import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.research_seed import initial_research_service
from services.document_ingest import create_generated_document
from services.research_medication import find_canonical, get_or_research
from services.health_utils import normalise_name, parse_iso_date, compute_supply_status
from services.tracked_entity import build_manual_extracted_data

from models.health_record import MedicationResearch, MedicationStack
from .helpers import SORT_VALUES, apply_sort

MEDICATIONS_SCHEMAS = [
    {
        "name": "query_medications",
        "cost": "low",
        "description": "List the user's current medications with doses, frequency, prescriber, reason, and supply status.",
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
        "name": "create_medication",
        "cost": "low",
        "description": "Add a new medication to the user's stack.",
        "parameters": {
            "type": "object",
            "properties": {
                "medication_name": {
                    "type": "string",
                    "description": "Generic or product name of the medication."
                },
                "brand": {
                    "type": "string",
                    "description": "Product brand if provided."
                },
                "form": {
                    "type": "string",
                    "description": "Route and form, e.g. 'Oral tablet', 'IV', 'Topical cream', 'Extended-release capsule'. Important for research quality."
                },
                "dose_mg": {
                    "type": "number",
                    "description": "Dose in milligrams. Omit if unknown."
                },
                "frequency": {
                    "type": "string",
                    "description": "How often taken: daily, twice_daily, weekly, as_needed. Default daily."
                },
                "quantity": {
                    "type": "number",
                    "description": "Number of tablets/capsules on hand, if the user provides it."
                },
                "purchase_date": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when this prescription was filled or supply obtained."
                },
                "prescriber": {
                    "type": "string",
                    "description": "Who prescribed this, if the user mentions it."
                },
                "prescribed_dose": {
                    "type": "string",
                    "description": "The prescribed dose as written, e.g. '10mg once daily'. Different from dose_mg which is just the number."
                },
                "reason": {
                    "type": "string",
                    "description": "Why this was prescribed â€” the condition or indication."
                },
                "started_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when the user likely started taking this supply. If omitted, use purchase_date when present, otherwise today."
                },
                "notes": {
                    "type": "string",
                    "description": "Optional notes: brand, pharmacy, side effects, special instructions."
                }
            },
            "required": ["medication_name"]
        }
    },
    {
        "name": "update_medication",
        "cost": "low",
        "description": "Update an existing medication in the user's stack. Match by medication name (fuzzy â€” 'met' will match 'Metformin').",
        "parameters": {
            "type": "object",
            "properties": {
                "medication_name": {
                    "type": "string",
                    "description": "Name of the medication to find. Fuzzy-matched."
                },
                "form": {
                    "type": "string",
                    "description": "New route/form. Only include if changing."
                },
                "brand": {
                    "type": "string",
                    "description": "New product brand. Only include if changing."
                },
                "dose_mg": {
                    "type": "number",
                    "description": "New dose in milligrams. Only include if changing."
                },
                "frequency": {
                    "type": "string",
                    "description": "New frequency: daily, twice_daily, weekly, as_needed. Only include if changing."
                },
                "quantity": {
                    "type": "number",
                    "description": "New count on hand. Only include if changing."
                },
                "purchase_date": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) for new fill date."
                },
                "started_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) for when this supply started."
                },
                "prescriber": {
                    "type": "string",
                    "description": "Updated prescriber. Only include if changing."
                },
                "prescribed_dose": {
                    "type": "string",
                    "description": "Updated prescribed dose string. Only include if changing."
                },
                "reason": {
                    "type": "string",
                    "description": "Updated reason/indication. Only include if changing."
                },
                "notes": {
                    "type": "string",
                    "description": "Replacement notes. This overwrites existing notes â€” include the FULL text to keep."
                },
                "stopped_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when the user stopped."
                }
            },
            "required": ["medication_name"]
        }
    },
]

_MEDICATION_CREATE_SCHEMA = next(schema for schema in MEDICATIONS_SCHEMAS if schema["name"] == "create_medication")
_MEDICATION_UPDATE_SCHEMA = next(schema for schema in MEDICATIONS_SCHEMAS if schema["name"] == "update_medication")
_MEDICATION_MANAGE_PROPERTIES = {
    "action": {
        "type": "string",
        "enum": ["create", "update"],
        "description": "create adds a medication; update modifies or stops an existing medication."
    },
    **_MEDICATION_CREATE_SCHEMA["parameters"]["properties"],
    **_MEDICATION_UPDATE_SCHEMA["parameters"]["properties"],
}
MEDICATIONS_SCHEMAS = [
    MEDICATIONS_SCHEMAS[0],
    {
        "name": "manage_medication",
        "cost": "low",
        "description": "Create or update a medication in the user's list. Use action='create' to add a new medication. Use action='update' to modify dose, route/form, frequency, supply details, prescriber, reason, notes, or stopped_at for an existing medication. Match by medication_name.",
        "parameters": {
            "type": "object",
            "properties": _MEDICATION_MANAGE_PROPERTIES,
            "required": ["action", "medication_name"],
        },
    },
]

async def _query_medications(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(MedicationStack).where(MedicationStack.user_id == user_id)
    query = apply_sort(query, args.get("sort", "recent"), MedicationStack.created_at, MedicationStack.medication_name)
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "name": r.medication_name,
            "canonical_name": r.canonical_name,
            "brand": r.brand,
            "form": r.form,
            "dose_mg": float(r.dose_mg) if r.dose_mg is not None else None,
            "frequency": r.frequency,
            "quantity": r.quantity,
            "purchase_date": r.purchase_date.isoformat() if r.purchase_date else None,
            "prescriber": r.prescriber,
            "prescribed_dose": r.prescribed_dose,
            "reason": r.reason,
            "supply": compute_supply_status(
                quantity=r.quantity,
                purchase_date=r.purchase_date,
                started_at=r.started_at,
                frequency=r.frequency,
            ),
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "stopped_at": r.stopped_at.isoformat() if r.stopped_at else None,
            "notes": r.notes,
            "active": r.stopped_at is None,
        }
        for r in rows
    ]

async def _query_medication_research(args: dict, user_id: str, db: AsyncSession) -> dict:
    names = args.get("medication_names") or []

    if not names:
        query = apply_sort(select(MedicationResearch), args.get("sort", "name"), MedicationResearch.researched_at, MedicationResearch.canonical_name)
        result = await db.execute(query)
        rows = result.scalars().all()
        return {
            "mode": "list_all",
            "total": len(rows),
            "medications": [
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
    resolved = await asyncio.gather(*[_research_one_medication(n, auto_research, user_id, db) for n in names])

    if len(resolved) == 1:
        return resolved[0]

    return {
        "mode": "batch",
        "total": len(resolved),
        "results": resolved,
    }

async def _research_one_medication(name: str, auto_research: bool, user_id: str, db: AsyncSession) -> dict:
    result = await find_canonical(db, name)
    if result:
        return _med_research_to_dict(result, source="local_db")

    ac = await initial_research_service.suggest(name, "medications", db, limit=1)
    ac_suggestions = ac.get("suggestions", [])
    if ac_suggestions:
        top = ac_suggestions[0]
        canonical = top.get("canonical", "")
        ac_result = await find_canonical(db, canonical)
        if ac_result:
            return _med_research_to_dict(ac_result, source="autocomplete_cache",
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
            return _med_research_to_dict(researched, source="fresh_research")
        return {
            "found": False,
            "medication_name": name,
            "source": "research_failed",
            "message": "Research for this medication failed or returned no results."
        }

    return {
        "found": False,
        "medication_name": name,
        "source": "not_found",
        "message": "No research found. The name may be misspelled or this medication hasn't been researched yet. Pass auto_research: true to trigger on-demand research."
    }

def _med_research_to_dict(result: MedicationResearch, source: str, **extra) -> dict:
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

async def _create_medication(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["medication_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Medication name is too short or invalid")

    norm_key = normalise_name(name)
    existing_result = await db.execute(
        select(MedicationStack).where(
            MedicationStack.user_id == user_id,
            MedicationStack.stopped_at.is_(None),
            MedicationStack.canonical_key == norm_key,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing:
        return {
            "id": str(existing.id),
            "medication_name": existing.medication_name,
            "canonical_name": existing.canonical_name,
            "brand": existing.brand,
            "dose_mg": float(existing.dose_mg) if existing.dose_mg is not None else None,
            "frequency": existing.frequency,
            "active": existing.stopped_at is None,
            "duplicate": True,
            "message": f"'{name}' is already in your active stack as '{existing.medication_name}'. Use manage_medication action='update' to modify it.",
        }

    purchase_date = None
    if args.get("purchase_date"):
        try:
            purchase_date = parse_iso_date(args["purchase_date"].strip())
        except (ValueError, AttributeError):
            purchase_date = None
    started_at = purchase_date or datetime.now(timezone.utc)
    if args.get("started_at"):
        raw = args["started_at"].strip()
        try:
            started_at = parse_iso_date(raw)
        except (ValueError, AttributeError):
            started_at = purchase_date or datetime.now(timezone.utc)

    med_id = uuid4()
    doc = await create_generated_document(db,
        user_id=user_id,
        document_type="medication",
        title=f"Chat Medication: {name}",
        extracted_data=build_manual_extracted_data(
            category="medication",
            array_key="medications",
            item={
                "name": name,
                "brand": args.get("brand"),
                "dose_mg": args.get("dose_mg"),
                "form": args.get("form"),
                "quantity": args.get("quantity"),
                "purchase_date": purchase_date.strftime("%Y-%m-%d") if purchase_date else None,
                "started_at": started_at.strftime("%Y-%m-%d"),
            },
            recorded_at=started_at,
            raw_summary=f"Started {name}" + (f" {args['dose_mg']}mg" if args.get("dose_mg") else ""),
            confidence=0.9,
            source="chat",
            extra_meta={"medication_id": str(med_id)},
        ),
        content_md=f"# Chat Medication: {name}\n\n{args.get('notes', '')}".strip(),
        raw_notes=args.get("notes", f"AI-created: {name}"),
        recorded_at=started_at,
    )
    await db.flush()

    med = MedicationStack(
        id=med_id,
        user_id=user_id,
        medication_name=name,
        canonical_name=name,
        canonical_key=normalise_name(name),
        source_document_id=doc.id,
        brand=args.get("brand"),
        form=args.get("form"),
        dose_mg=args.get("dose_mg"),
        frequency=args.get("frequency", "daily"),
        quantity=args.get("quantity"),
        purchase_date=purchase_date,
        prescriber=args.get("prescriber"),
        prescribed_dose=args.get("prescribed_dose"),
        reason=args.get("reason"),
        started_at=started_at,
        notes=args.get("notes"),
    )
    db.add(med)
    await db.commit()
    await db.refresh(med)

    return {
        "id": str(med.id),
        "medication_name": med.medication_name,
        "canonical_name": med.canonical_name,
        "brand": med.brand,
        "form": med.form,
        "dose_mg": float(med.dose_mg) if med.dose_mg is not None else None,
        "frequency": med.frequency,
        "quantity": med.quantity,
        "purchase_date": med.purchase_date.isoformat() if med.purchase_date else None,
        "prescriber": med.prescriber,
        "prescribed_dose": med.prescribed_dose,
        "reason": med.reason,
        "supply": compute_supply_status(
            quantity=med.quantity,
            purchase_date=med.purchase_date,
            started_at=med.started_at,
            frequency=med.frequency,
        ),
        "started_at": med.started_at.isoformat() if med.started_at else None,
        "notes": med.notes,
        "timeline_document_id": str(doc.id),
    }

async def _update_medication(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["medication_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Medication name is too short or invalid")

    norm_name = normalise_name(name)
    result = await db.execute(
        select(MedicationStack).where(MedicationStack.user_id == user_id)
    )
    all_rows = result.scalars().all()
    matches = []
    for row in all_rows:
        row_norm = normalise_name(row.medication_name)
        if row_norm == norm_name:
            matches.append(row)
        elif norm_name in row_norm or row_norm in norm_name:
            matches.append(row)

    if len(matches) > 1:
        exact = [m for m in matches if normalise_name(m.medication_name) == norm_name]
        if exact:
            matches = exact

    if not matches:
        active_names = [r.medication_name for r in all_rows if r.stopped_at is None]
        return {
            "found": False,
            "medication_name": name,
            "active_medications": active_names,
            "message": f"'{name}' is not in your stack. Your active medications: {', '.join(active_names) if active_names else '(none)'}. Re-run query_medications if you need exact names.",
        }

    if len(matches) > 1:
        return {
            "found": True,
            "multiple": True,
            "medication_name": name,
            "matches": [
                {
                    "id": str(m.id),
                    "medication_name": m.medication_name,
                    "dose_mg": float(m.dose_mg) if m.dose_mg is not None else None,
                    "active": m.stopped_at is None,
                }
                for m in matches
            ],
            "message": f"Multiple medications match '{name}'. Ask the user which one they mean.",
        }

    med = matches[0]
    changes = {}

    if "form" in args:
        changes["form"] = {"from": med.form, "to": args["form"]}
        med.form = args["form"] if args["form"] else None

    if "brand" in args:
        changes["brand"] = {"from": med.brand, "to": args["brand"]}
        med.brand = args["brand"] if args["brand"] else None

    if "dose_mg" in args:
        old_val = float(med.dose_mg) if med.dose_mg is not None else None
        changes["dose_mg"] = {"from": old_val, "to": args["dose_mg"]}
        med.dose_mg = args["dose_mg"]

    if "frequency" in args and args["frequency"] is not None:
        changes["frequency"] = {"from": med.frequency, "to": args["frequency"]}
        med.frequency = args["frequency"]

    if "quantity" in args:
        changes["quantity"] = {"from": med.quantity, "to": args["quantity"]}
        med.quantity = args["quantity"]

    if "purchase_date" in args and args["purchase_date"] is not None:
        try:
            purchase_date = parse_iso_date(args["purchase_date"].strip())
        except (ValueError, AttributeError):
            purchase_date = datetime.now(timezone.utc)
        changes["purchase_date"] = {
            "from": med.purchase_date.isoformat() if med.purchase_date else None,
            "to": purchase_date.isoformat(),
        }
        med.purchase_date = purchase_date

    if "started_at" in args and args["started_at"] is not None:
        try:
            started_at = parse_iso_date(args["started_at"].strip())
        except (ValueError, AttributeError):
            started_at = datetime.now(timezone.utc)
        changes["started_at"] = {
            "from": med.started_at.isoformat() if med.started_at else None,
            "to": started_at.isoformat(),
        }
        med.started_at = started_at

    if "prescriber" in args:
        changes["prescriber"] = {"from": med.prescriber, "to": args["prescriber"]}
        med.prescriber = args["prescriber"] if args["prescriber"] else None

    if "prescribed_dose" in args:
        changes["prescribed_dose"] = {"from": med.prescribed_dose, "to": args["prescribed_dose"]}
        med.prescribed_dose = args["prescribed_dose"] if args["prescribed_dose"] else None

    if "reason" in args:
        changes["reason"] = {"from": med.reason, "to": args["reason"]}
        med.reason = args["reason"] if args["reason"] else None

    if "notes" in args:
        changes["notes"] = {"from": med.notes, "to": args["notes"]}
        med.notes = args["notes"]

    if "stopped_at" in args and args["stopped_at"] is not None:
        raw = args["stopped_at"]
        try:
            stopped = parse_iso_date(raw)
        except (ValueError, AttributeError):
            stopped = datetime.now(timezone.utc)
        changes["stopped_at"] = {
            "from": med.stopped_at.isoformat() if med.stopped_at else None,
            "to": stopped.isoformat(),
        }
        med.stopped_at = stopped

        await create_generated_document(db,
            user_id=user_id,
            document_type="medication",
            title=f"Stopped Medication: {med.medication_name}",
            extracted_data=build_manual_extracted_data(
                category="medication",
                array_key="medications",
                item={"name": med.medication_name, "dose_mg": float(med.dose_mg) if med.dose_mg else None},
                recorded_at=stopped,
                raw_summary=f"Stopped {med.medication_name}",
                confidence=0.9,
                source="chat",
                extra_meta={"action": "stopped", "medication_id": str(med.id)},
            ),
            content_md=f"# Stopped Medication: {med.medication_name}",
            raw_notes=f"AI-updated: stopped {med.medication_name}",
            recorded_at=stopped,
        )

    if not changes:
        return {
            "id": str(med.id),
            "medication_name": med.medication_name,
            "active": med.stopped_at is None,
            "message": "No changes provided. The medication is unchanged.",
        }

    await db.commit()
    await db.refresh(med)

    return {
        "id": str(med.id),
        "medication_name": med.medication_name,
        "canonical_name": med.canonical_name,
        "brand": med.brand,
        "form": med.form,
        "changes": changes,
        "active": med.stopped_at is None,
        "dose_mg": float(med.dose_mg) if med.dose_mg is not None else None,
        "frequency": med.frequency,
        "quantity": med.quantity,
        "purchase_date": med.purchase_date.isoformat() if med.purchase_date else None,
        "prescriber": med.prescriber,
        "prescribed_dose": med.prescribed_dose,
        "reason": med.reason,
        "supply": compute_supply_status(
            quantity=med.quantity,
            purchase_date=med.purchase_date,
            started_at=med.started_at,
            frequency=med.frequency,
        ),
        "started_at": med.started_at.isoformat() if med.started_at else None,
        "stopped_at": med.stopped_at.isoformat() if med.stopped_at else None,
        "notes": med.notes,
    }

async def _manage_medication(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    if action == "create":
        return await _create_medication(args, user_id, db)
    if action == "update":
        return await _update_medication(args, user_id, db)
    raise ValueError("action must be create or update")


MEDICATIONS_HANDLERS = {
    "query_medications": _query_medications,
    "manage_medication": _manage_medication,
}
