import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.research_seed import initial_research_service
from services.document_ingest import create_generated_document
from services.document_sync import find_active_duplicate
from services.health_utils import compute_supply_status, normalise_name, parse_iso_date
from services.research_supplement import find_canonical, get_or_research
from services.tracked_entity import build_manual_extracted_data

from models.health_record import SupplementResearch
from .helpers import SupplementStack, SORT_VALUES, apply_sort

SUPPLEMENTS_SCHEMAS = [
    {
        "name": "query_supplements",
        "cost": "low",
        "description": "List the user's current supplement stack with document facts, dose, quantity, frequency, purchase date, start date, notes, and supply status.",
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
        "name": "create_supplement",
        "cost": "low",
        "description": "Add a new supplement to the user's stack.",
        "parameters": {
            "type": "object",
            "properties": {
                "supplement_name": {
                    "type": "string",
                    "description": "Name of the supplement. Normalise: strip brand fluff like 'Premium', 'Veggie Capsules'. Keep the core name."
                },
                "brand": {
                    "type": "string",
                    "description": "Product brand if provided."
                },
                "form": {
                    "type": "string",
                    "description": "Form/variant of the supplement, e.g. 'MK-7', 'MK-4', 'glycinate', 'citrate', 'oxide', 'methylcobalamin', 'cyanocobalamin'. Critical for research quality â€” different forms have different bioavailability and evidence profiles."
                },
                "dose_mg": {
                    "type": "number",
                    "description": "Dose in milligrams. Omit if unknown."
                },
                "quantity": {
                    "type": "number",
                    "description": "Number of capsules/tablets/servings purchased or currently on hand, if the user provides it."
                },
                "frequency": {
                    "type": "string",
                    "description": "How often it is taken, e.g. daily, twice daily, weekly, 1 capsule per day."
                },
                "purchase_date": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when this supply was ordered, purchased, or dispensed."
                },
                "started_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when the user likely started taking this supply. Infer from delivery/shipping timing when possible."
                },
                "notes": {
                    "type": "string",
                    "description": "Optional notes: brand, source, reason for taking."
                }
            },
            "required": ["supplement_name"]
        }
    },
    {
        "name": "update_supplement",
        "cost": "low",
        "description": "Update an existing supplement in the user's stack. Match by supplement name (fuzzy â€” 'mag' will match 'Magnesium Glycinate', 'vit d' matches 'Vitamin D3'). If stopped_at is set, the supplement becomes inactive and a timeline marker is created.",
        "parameters": {
            "type": "object",
            "properties": {
                "supplement_name": {
                    "type": "string",
                    "description": "Name of the supplement to find. Fuzzy-matched â€” 'vit D' matches 'Vitamin D3', 'mag' matches 'Magnesium Glycinate'."
                },
                "brand": {
                    "type": "string",
                    "description": "New product brand. Only include if changing."
                },
                "form": {
                    "type": "string",
                    "description": "New form/variant. Only include if changing, e.g. switching from oxide to glycinate."
                },
                "dose_mg": {
                    "type": "number",
                    "description": "New dose in milligrams. Only include if changing the dose."
                },
                "quantity": {
                    "type": "number",
                    "description": "New count of capsules/tablets/servings on hand. Only include if changing supply details."
                },
                "frequency": {
                    "type": "string",
                    "description": "New frequency. Only include if changing."
                },
                "purchase_date": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) for when this supply was ordered, purchased, or dispensed."
                },
                "started_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) for when this supply started."
                },
                "notes": {
                    "type": "string",
                    "description": "Replacement notes. Include the FULL text you want to keep â€” this overwrites existing notes, it does not append."
                },
                "stopped_at": {
                    "type": "string",
                    "description": "ISO date string (YYYY-MM-DD) when the user stopped."
                }
            },
            "required": ["supplement_name"]
        }
    },
]

_SUPPLEMENT_CREATE_SCHEMA = next(schema for schema in SUPPLEMENTS_SCHEMAS if schema["name"] == "create_supplement")
_SUPPLEMENT_UPDATE_SCHEMA = next(schema for schema in SUPPLEMENTS_SCHEMAS if schema["name"] == "update_supplement")
_SUPPLEMENT_MANAGE_PROPERTIES = {
    "action": {
        "type": "string",
        "enum": ["create", "update"],
        "description": "create adds a supplement; update modifies or stops an existing supplement."
    },
    **_SUPPLEMENT_CREATE_SCHEMA["parameters"]["properties"],
    **_SUPPLEMENT_UPDATE_SCHEMA["parameters"]["properties"],
}
SUPPLEMENTS_SCHEMAS = [
    SUPPLEMENTS_SCHEMAS[0],
    {
        "name": "manage_supplement",
        "cost": "low",
        "description": "Create or update a supplement in the user's stack. Use action='create' to add a new supplement. Use action='update' to modify dose, form, supply details, notes, or stopped_at for an existing supplement. Match by supplement_name.",
        "parameters": {
            "type": "object",
            "properties": _SUPPLEMENT_MANAGE_PROPERTIES,
            "required": ["action", "supplement_name"],
        },
    },
]

async def _query_supplements(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(SupplementStack).where(SupplementStack.user_id == user_id)
    query = apply_sort(query, args.get("sort", "recent"), SupplementStack.created_at, SupplementStack.supplement_name)
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "name": r.supplement_name,
            "canonical_name": r.canonical_name,
            "brand": r.brand,
            "form": r.form,
            "dose_mg": float(r.dose_mg) if r.dose_mg is not None else None,
            "frequency": r.frequency,
            "quantity": r.quantity,
            "purchase_date": r.purchase_date.isoformat() if r.purchase_date else None,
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

async def _query_supplement_research(args: dict, user_id: str, db: AsyncSession) -> dict:
    names = args.get("supplement_names") or []

    if not names:
        query = apply_sort(select(SupplementResearch), args.get("sort", "name"), SupplementResearch.researched_at, SupplementResearch.canonical_name)
        result = await db.execute(query)
        rows = result.scalars().all()
        return {
            "mode": "list_all",
            "total": len(rows),
            "supplements": [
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
    resolved = await asyncio.gather(*[_research_one_supplement(n, auto_research, user_id, db) for n in names])

    if len(resolved) == 1:
        return resolved[0]

    return {
        "mode": "batch",
        "total": len(resolved),
        "results": resolved,
    }

async def _research_one_supplement(name: str, auto_research: bool, user_id: str, db: AsyncSession) -> dict:
    result = await find_canonical(db, name)
    if result:
        return _research_to_dict(result, source="local_db")

    ac = await initial_research_service.suggest(name, "supplements", db, limit=1)
    ac_suggestions = ac.get("suggestions", [])
    if ac_suggestions:
        top = ac_suggestions[0]
        canonical = top.get("canonical", "")
        ac_result = await find_canonical(db, canonical)
        if ac_result:
            return _research_to_dict(ac_result, source="autocomplete_cache",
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
            return _research_to_dict(researched, source="fresh_research")
        return {
            "found": False,
            "supplement_name": name,
            "source": "research_failed",
            "message": "Research for this supplement failed or returned no results."
        }

    return {
        "found": False,
        "supplement_name": name,
        "source": "not_found",
        "message": "No research found. The name may be misspelled or this supplement hasn't been researched yet. Pass auto_research: true to trigger on-demand research."
    }

def _research_to_dict(result: SupplementResearch, source: str, **extra) -> dict:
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
        "dosage_tiers": result.dosage_tiers,
        "practical_protocol": result.practical_protocol,
        "safety": result.safety,
        "interactions": result.interactions,
        "research_quality": result.research_quality,
        "summary": result.summary,
        "sources": result.sources,
        "researched_at": result.researched_at.isoformat() if result.researched_at else None,
        **extra,
    }

async def _create_supplement(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["supplement_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Supplement name is too short or invalid")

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
            started_at = datetime.now(timezone.utc)
    existing = await find_active_duplicate(db, user_id, name)
    if existing:
        return {
            "id": str(existing.id),
            "supplement_name": existing.supplement_name,
            "canonical_name": existing.canonical_name,
            "brand": existing.brand,
            "form": existing.form,
            "dose_mg": float(existing.dose_mg) if existing.dose_mg is not None else None,
            "frequency": existing.frequency,
            "quantity": existing.quantity,
            "purchase_date": existing.purchase_date.isoformat() if existing.purchase_date else None,
            "supply": compute_supply_status(
                quantity=existing.quantity,
                purchase_date=existing.purchase_date,
                started_at=existing.started_at,
                frequency=existing.frequency,
            ),
            "started_at": existing.started_at.isoformat() if existing.started_at else None,
            "notes": existing.notes,
            "duplicate": True,
            "message": f"'{name}' is already in your active stack as '{existing.supplement_name}'. Use manage_supplement action='update' to modify it, or admin_records on supplement_stack if you need to change a specific field.",
        }

    supp_id = uuid4()
    doc = await create_generated_document(db,
        user_id=user_id,
        document_type="supplement",
        title=f"Chat Supplement: {name}",
        extracted_data=build_manual_extracted_data(
            category="supplement",
            array_key="supplements",
            item={
                "name": name,
                "brand": args.get("brand"),
                "dose_mg": args.get("dose_mg"),
                "form": args.get("form"),
                "quantity": args.get("quantity"),
                "frequency": args.get("frequency"),
                "purchase_date": purchase_date.strftime("%Y-%m-%d") if purchase_date else None,
                "started_at": started_at.strftime("%Y-%m-%d"),
            },
            recorded_at=started_at,
            raw_summary=f"Started {name}" + (f" {args['dose_mg']}mg" if args.get("dose_mg") else ""),
            confidence=0.9,
            source="chat",
            extra_meta={"supplement_id": str(supp_id)},
        ),
        content_md=f"# Chat Supplement: {name}\n\n{args.get('notes', '')}".strip(),
        raw_notes=args.get("notes", f"AI-created: {name}"),
        recorded_at=started_at,
    )
    await db.flush()

    supp = SupplementStack(
        id=supp_id,
        user_id=user_id,
        supplement_name=name,
        canonical_name=name,
        canonical_key=normalise_name(name),
        source_document_id=doc.id,
        brand=args.get("brand"),
        form=args.get("form"),
        dose_mg=args.get("dose_mg"),
        frequency=args.get("frequency"),
        quantity=args.get("quantity"),
        purchase_date=purchase_date,
        started_at=started_at,
        notes=args.get("notes"),
    )
    db.add(supp)
    await db.commit()
    await db.refresh(supp)

    return {
        "id": str(supp.id),
        "supplement_name": supp.supplement_name,
        "canonical_name": supp.canonical_name,
        "brand": supp.brand,
        "form": supp.form,
        "dose_mg": float(supp.dose_mg) if supp.dose_mg is not None else None,
        "frequency": supp.frequency,
        "quantity": supp.quantity,
        "purchase_date": supp.purchase_date.isoformat() if supp.purchase_date else None,
        "supply": compute_supply_status(
            quantity=supp.quantity,
            purchase_date=supp.purchase_date,
            started_at=supp.started_at,
            frequency=supp.frequency,
        ),
        "started_at": supp.started_at.isoformat() if supp.started_at else None,
        "notes": supp.notes,
        "timeline_document_id": str(doc.id),
    }

async def _update_supplement(args: dict, user_id: str, db: AsyncSession) -> dict:
    name = args["supplement_name"].strip()
    if not name or len(name) < 2:
        raise ValueError("Supplement name is too short or invalid")

    norm_name = normalise_name(name)
    result = await db.execute(
        select(SupplementStack).where(SupplementStack.user_id == user_id)
    )
    all_rows = result.scalars().all()
    matches = []
    for row in all_rows:
        row_norm = normalise_name(row.supplement_name)
        if row_norm == norm_name:
            matches.append(row)
        elif norm_name in row_norm or row_norm in norm_name:
            matches.append(row)

    if len(matches) > 1:
        exact = [m for m in matches if normalise_name(m.supplement_name) == norm_name]
        if exact:
            matches = exact

    if not matches:
        active_names = [r.supplement_name for r in all_rows if r.stopped_at is None]
        return {
            "found": False,
            "supplement_name": name,
            "active_supplements": active_names,
            "message": f"'{name}' is not in your stack. Your active supplements: {', '.join(active_names) if active_names else '(none)'}. Re-run query_supplements if you need exact names.",
        }

    if len(matches) > 1:
        return {
            "found": True,
            "multiple": True,
            "supplement_name": name,
            "matches": [
                {
                    "id": str(m.id),
                    "supplement_name": m.supplement_name,
                    "dose_mg": float(m.dose_mg) if m.dose_mg is not None else None,
                    "active": m.stopped_at is None,
                }
                for m in matches
            ],
            "message": f"Multiple supplements match '{name}'. Ask the user which one they mean, or specify the supplement ID explicitly.",
        }

    supp = matches[0]
    changes = {}

    if "form" in args:
        changes["form"] = {"from": supp.form, "to": args["form"]}
        supp.form = args["form"] if args["form"] else None

    if "dose_mg" in args:
        old_val = float(supp.dose_mg) if supp.dose_mg is not None else None
        changes["dose_mg"] = {"from": old_val, "to": args["dose_mg"]}
        supp.dose_mg = args["dose_mg"]

    if "quantity" in args:
        changes["quantity"] = {"from": supp.quantity, "to": args["quantity"]}
        supp.quantity = args["quantity"]

    if "brand" in args:
        changes["brand"] = {"from": supp.brand, "to": args["brand"]}
        supp.brand = args["brand"] if args["brand"] else None

    if "frequency" in args:
        changes["frequency"] = {"from": supp.frequency, "to": args["frequency"]}
        supp.frequency = args["frequency"] if args["frequency"] else None

    if "purchase_date" in args and args["purchase_date"] is not None:
        try:
            purchase_date = parse_iso_date(args["purchase_date"].strip())
        except (ValueError, AttributeError):
            purchase_date = datetime.now(timezone.utc)
        changes["purchase_date"] = {
            "from": supp.purchase_date.isoformat() if supp.purchase_date else None,
            "to": purchase_date.isoformat(),
        }
        supp.purchase_date = purchase_date

    if "started_at" in args and args["started_at"] is not None:
        try:
            started_at = parse_iso_date(args["started_at"].strip())
        except (ValueError, AttributeError):
            started_at = datetime.now(timezone.utc)
        changes["started_at"] = {
            "from": supp.started_at.isoformat() if supp.started_at else None,
            "to": started_at.isoformat(),
        }
        supp.started_at = started_at

    if "notes" in args:
        changes["notes"] = {"from": supp.notes, "to": args["notes"]}
        supp.notes = args["notes"]

    if "stopped_at" in args and args["stopped_at"] is not None:
        raw = args["stopped_at"]
        try:
            stopped = parse_iso_date(raw)
        except (ValueError, AttributeError):
            stopped = datetime.now(timezone.utc)
        changes["stopped_at"] = {
            "from": supp.stopped_at.isoformat() if supp.stopped_at else None,
            "to": stopped.isoformat(),
        }
        supp.stopped_at = stopped

        await create_generated_document(db,
            user_id=user_id,
            document_type="supplement",
            title=f"Stopped Supplement: {supp.supplement_name}",
            extracted_data=build_manual_extracted_data(
                category="supplement",
                array_key="supplements",
                item={"name": supp.supplement_name, "dose_mg": float(supp.dose_mg) if supp.dose_mg else None},
                recorded_at=stopped,
                raw_summary=f"Stopped {supp.supplement_name}",
                confidence=0.9,
                source="chat",
                extra_meta={"action": "stopped", "supplement_id": str(supp.id)},
            ),
            content_md=f"# Stopped Supplement: {supp.supplement_name}",
            raw_notes=f"AI-updated: stopped {supp.supplement_name}",
            recorded_at=stopped,
        )

    if not changes:
        return {
            "id": str(supp.id),
            "supplement_name": supp.supplement_name,
            "active": supp.stopped_at is None,
            "message": "No changes provided. The supplement is unchanged.",
        }

    await db.commit()
    await db.refresh(supp)

    return {
        "id": str(supp.id),
        "supplement_name": supp.supplement_name,
        "canonical_name": supp.canonical_name,
        "brand": supp.brand,
        "form": supp.form,
        "changes": changes,
        "active": supp.stopped_at is None,
        "dose_mg": float(supp.dose_mg) if supp.dose_mg is not None else None,
        "frequency": supp.frequency,
        "quantity": supp.quantity,
        "purchase_date": supp.purchase_date.isoformat() if supp.purchase_date else None,
        "supply": compute_supply_status(
            quantity=supp.quantity,
            purchase_date=supp.purchase_date,
            started_at=supp.started_at,
            frequency=supp.frequency,
        ),
        "started_at": supp.started_at.isoformat() if supp.started_at else None,
        "stopped_at": supp.stopped_at.isoformat() if supp.stopped_at else None,
        "notes": supp.notes,
    }

async def _manage_supplement(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    if action == "create":
        return await _create_supplement(args, user_id, db)
    if action == "update":
        return await _update_supplement(args, user_id, db)
    raise ValueError("action must be create or update")

SUPPLEMENTS_HANDLERS = {
    "query_supplements": _query_supplements,
    "manage_supplement": _manage_supplement,
}
