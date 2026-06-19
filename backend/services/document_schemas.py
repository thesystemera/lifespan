import json
from dataclasses import dataclass
from typing import Any

EXTRACTED_ARRAY_KEYS: tuple[str, ...] = (
    "metrics",
    "medications",
    "supplements",
    "diagnoses",
    "appointments",
    "recommendations",
    "contacts",
    "orders",
)

# Master config for document types — one entry per type, everything below derives from it.
# tier: "base" = uploadable/extraction category; "chat_only" = created only via chat; "display" =
# system-generated document type that only needs render metadata (label/icon/color).
# `arrays` = which extracted arrays this type may contain; `primary` = arrays expected for it.
CATEGORY_REGISTRY: dict[str, dict[str, Any]] = {
    "lab_results": {
        "label": "Lab Results", "icon": "TestTubes", "color": "#8b5cf6", "tier": "base",
        "arrays": ("metrics", "diagnoses"), "primary": ("metrics",),
        "guidance": (
            "Blood work and biomarker panels. Fill `metrics` with each value, including "
            "`reference_range` and `flag` where the document shows them. For every metric also "
            "produce canonicalisation fields so the same biomarker deduplicates across uploads: "
            "`metric_type` is the canonical snake_case name (e.g. 'hemoglobin', 'ldl_cholesterol', "
            "'hba1c'); `aliases` is the lowercase list of ALL names a lab might use — full names, "
            "abbreviations, alternative spellings — and MUST include the raw name from the document "
            "(be generous, this is how we match across labs, e.g. Hemoglobin -> ['hemoglobin','hgb','hb','haemoglobin']); "
            "`panel` is a short snake_case grouping slug (cbc, lipid_panel, liver_function, "
            "kidney_function, electrolytes, thyroid, diabetes, iron_studies, vitamins, inflammation, "
            "coagulation, cardiac, other). For qualitative results ('<5', 'positive') set value=null "
            "and put the raw in `original_value`. Only fill "
            "`diagnoses` when a diagnosis is EXPLICITLY stated by a clinician (e.g. "
            "'Impression: Diabetes', 'Assessment: CKD stage 2'). Never infer a diagnosis "
            "from abnormal lab values alone — abnormal values belong in `metrics.flag`, "
            "not in `diagnoses`."
        ),
    },
    "medication": {
        "label": "Medications", "icon": "Pill", "color": "#6366f1", "tier": "base",
        "arrays": ("medications",), "primary": ("medications",),
        "guidance": (
            "Prescription medications. Fill `medications` with the same supply facts where "
            "available: name, brand, dosage, dose_mg, form, quantity, frequency, purchase_date, "
            "started_at, and stopped_at. `name` is the clean medication identity, not the product "
            "or brand title — put manufacturer/brand names in `brand`. purchase_date is the order/dispense date. Infer "
            "started_at like a human would from pickup/delivery/start instructions or normal "
            "timing when no explicit start date is shown. stopped_at is only for explicit "
            "stop/discontinue/pause/end instructions, never computed run-out. quantity means "
            "the total usable supply count across purchased containers, never the raw number "
            "of items bought in an order line. If the document shows 2 bottles of 60 tablets, "
            "quantity is 120. Also fill "
            "medication-specific facts: prescriber and reason."
        ),
    },
    "supplement": {
        "label": "Supplements", "icon": "Gem", "color": "#10b981", "tier": "base",
        "arrays": ("supplements", "orders"), "primary": ("supplements",),
        "guidance": (
            "Supplement receipts, orders, or self-reported stack entries. If an item is "
            "actually a prescription or OTC medication, put it in `medications` instead. "
            "quantity means the total usable supply count across purchased containers "
            "(capsules, tablets, servings, etc.), never the raw number of bottles/items bought "
            "in an order line. Product titles often contain this as text like "
            "'500 mg, 120 Veg Capsules' or '60 tablets'; extract that count. If the document "
            "shows 2 bottles of 60 capsules, quantity is 120. purchase_date is the "
            "order/receipt/dispense date. Infer started_at like a human would from delivery "
            "estimates, shipping status, document date, or normal delivery time when no explicit "
            "start date is shown. stopped_at is only for explicit stop/discontinue/pause/end "
            "instructions, never computed run-out. If it's a receipt, also fill `orders`."
        ),
    },
    "appointment": {
        "label": "Appointments", "icon": "Calendar", "color": "#06b6d4", "tier": "base",
        "arrays": ("appointments",), "primary": ("appointments",),
        "guidance": (
            "Doctor visits, scans, or scheduled procedures. Fill `appointments` with "
            "type, date, time, provider, and any notes."
        ),
    },
    "imaging": {
        "label": "Imaging", "icon": "XRay", "color": "#3b82f6", "tier": "base",
        "arrays": ("diagnoses", "recommendations"),
        "guidance": (
            "Radiology and scans (MRI, CT, X-ray, ultrasound). Capture modality, body "
            "region, findings, and the radiologist's impression in `recommendations` "
            "or `raw_summary` if no dedicated field fits. Fill `diagnoses` for any "
            "conditions identified."
        ),
    },
    "gp_notes": {
        "label": "GP Notes", "icon": "NotepadText", "color": "#64748b", "tier": "base",
        "arrays": ("diagnoses", "recommendations", "appointments"),
        "guidance": (
            "GP consultation notes. Fill `diagnoses` for EVERY condition discussed or "
            "referenced — capture the diagnosis name even if status/severity aren't stated "
            "(leave those null). Fill `recommendations` for any plan items, and "
            "`appointments` for follow-ups. Symptoms and examination findings go in "
            "`raw_summary`."
        ),
    },
    "discharge_summary": {
        "label": "Discharge Summary", "icon": "Hospital", "color": "#f59e0b", "tier": "base",
        "arrays": ("diagnoses", "medications", "appointments", "metrics", "recommendations"),
        "guidance": (
            "Hospital discharge documents. Fill `diagnoses` (admitting + discharge), "
            "`medications` (started during stay), `appointments` (follow-up), and "
            "`recommendations` (discharge plan). Capture admission/discharge dates "
            "and admitting complaint in `raw_summary`."
        ),
    },
    "vaccination": {
        "label": "Vaccinations", "icon": "Syringe", "color": "#22c55e", "tier": "base",
        "arrays": ("medications",),
        "guidance": (
            "Vaccine records. Fill `medications` with the vaccine name, dose number "
            "in dosage (e.g. '2nd dose'), and date in started_at. Capture lot number "
            "and next-dose-due in `raw_summary`."
        ),
    },
    "correspondence": {
        "label": "Correspondence", "icon": "Mail", "color": "#3b82f6", "tier": "base",
        "arrays": ("diagnoses", "medications", "contacts", "appointments"),
        "guidance": (
            "Health-related emails, letters, messages. Fill `raw_summary` with the "
            "key content. Fill `diagnoses` for EVERY condition referenced — even in passing, "
            "even if it's not the main topic. A GP letter saying 'X has MCAS due to mould "
            "exposure' IS mentioning MCAS — capture it. Set status='active' if ongoing, "
            "'suspected' if uncertain, or null if unknown. Fill `medications` for any "
            "prescriptions referenced. Fill `contacts` if a healthcare provider is "
            "identified. Fill `appointments` if scheduling is involved."
        ),
    },
    "other": {
        "label": "Other", "icon": "FolderOpen", "color": "#64748b", "tier": "base",
        "arrays": EXTRACTED_ARRAY_KEYS,
        "guidance": (
            "Anything health-related that doesn't fit the categories above. Use "
            "`raw_summary` to capture what it is."
        ),
    },
    "integrations": {
        "label": "Integrations", "icon": "Plug", "color": "#06b6d4", "tier": "chat_only",
        "arrays": (),
        "guidance": (
            "Connected-service configurations created via chat (e.g. approving "
            "Gmail senders to sync). Not produced by the upload extractor."
        ),
    },
    "bug_report": {
        "label": "Bug Reports", "icon": "CircleAlert", "color": "#ef4444", "tier": "chat_only",
        "arrays": (),
        "guidance": (
            "Platform bug reports submitted by users. These are shared documents in "
            "`/shared/bug_reports`, readable by authenticated users after submission. "
            "Users can submit new bug reports but cannot edit existing shared reports."
        ),
    },
    "wearable_export": {"label": "Wearable Import", "icon": "Watch", "color": "#f97316", "tier": "display"},
    "wearable_sync": {"label": "Wearable Sync", "icon": "Watch", "color": "#f97316", "tier": "display"},
    "memory_note": {"label": "Memory Note", "icon": "Brain", "color": "#ec4899", "tier": "display"},
    "analysis_insight": {"label": "Analysis Insight", "icon": "Sparkles", "color": "#f59e0b", "tier": "display"},
    "analysis_report": {"label": "Analysis Report", "icon": "ClipboardList", "color": "#64748b", "tier": "display"},
    "manual_metric": {"label": "Manual Metric", "icon": "Activity", "color": "#22c55e", "tier": "display"},
    "diagnosis": {"label": "Diagnosis", "icon": "Stethoscope", "color": "#f59e0b", "tier": "display"},
    "scratchpad": {"label": "Scratch Pad", "icon": "ClipboardList", "color": "#14b8a6", "tier": "display"},
    "legal": {"label": "Legal", "icon": "Scale", "color": "#64748b", "tier": "display"},
}

BASE_CATEGORIES: tuple[str, ...] = tuple(k for k, v in CATEGORY_REGISTRY.items() if v["tier"] == "base")
CHAT_ONLY_CATEGORIES: tuple[str, ...] = tuple(k for k, v in CATEGORY_REGISTRY.items() if v["tier"] == "chat_only")
ALL_CATEGORIES: tuple[str, ...] = BASE_CATEGORIES + CHAT_ONLY_CATEGORIES
DOCUMENT_TYPE_META: dict[str, dict[str, str]] = {
    k: {"label": v["label"], "icon": v["icon"], "color": v["color"]} for k, v in CATEGORY_REGISTRY.items()
}
CATEGORY_GUIDANCE: dict[str, str] = {k: v["guidance"] for k, v in CATEGORY_REGISTRY.items() if v.get("guidance")}
CATEGORY_EXTRACTED_ARRAYS: dict[str, tuple[str, ...]] = {k: v["arrays"] for k, v in CATEGORY_REGISTRY.items() if "arrays" in v}
CATEGORY_PRIMARY_EXTRACTED_ARRAYS: dict[str, tuple[str, ...]] = {k: v["primary"] for k, v in CATEGORY_REGISTRY.items() if "primary" in v}

for _cat in BASE_CATEGORIES + CHAT_ONLY_CATEGORIES:
    if "arrays" not in CATEGORY_REGISTRY[_cat] or not CATEGORY_REGISTRY[_cat].get("guidance"):
        raise RuntimeError(f"CATEGORY_REGISTRY['{_cat}'] (tier {CATEGORY_REGISTRY[_cat]['tier']}) needs both 'arrays' and 'guidance'")

def category_extracted_arrays(category: str) -> tuple[str, ...]:
    return CATEGORY_EXTRACTED_ARRAYS.get(category, EXTRACTED_ARRAY_KEYS)

OFF_SCHEMA_EXTRACTED_KEYS: tuple[str, ...] = (
    "dose",
    "unit",
    "supply_quantity",
    "usable_supply_quantity",
    "quantity_ordered",
    "order_quantity",
    "unit_price",
    "total_amount",
)

EXTRACT, CREATE, UPDATE, TRACKER = "extract", "create", "update", "tracker"
_ALL4 = (EXTRACT, CREATE, UPDATE, TRACKER)
_CUT = (CREATE, UPDATE, TRACKER)
_EX = (EXTRACT,)


@dataclass(frozen=True)
class FieldSpec:
    """One field of one extracted item type, defined exactly once.

    `surfaces` decides where the field appears (extraction prompt, create/update tool
    params + request models, tracker column). `extract_key`/`column` record aliases when
    a surface names the field differently (e.g. supplement_name -> extraction `name`,
    medication prescribed_dose -> extraction `dosage` -> column `prescribed_dose`).
    `extract_hint` is extra guidance appended ONLY in the extraction prompt."""
    type: str = "string"
    desc: str = ""
    nullable: bool = True
    required: bool = False
    enum: tuple[str, ...] | None = None
    item_fields: "dict[str, FieldSpec] | None" = None
    scalar_array: bool = False
    surfaces: frozenset[str] = frozenset(_EX)
    extract_key: str | None = None
    column: str | None = None
    extract_type: str | None = None
    extract_hint: str | None = None
    review: bool = False
    critical: bool = False


@dataclass(frozen=True)
class ItemSchema:
    fields: dict[str, FieldSpec] | None = None
    scalar: FieldSpec | None = None


def _f(
    field_type: str = "string",
    desc: str = "",
    *,
    nullable: bool = True,
    required: bool = False,
    enum: tuple[str, ...] | None = None,
    item_fields: "dict[str, FieldSpec] | None" = None,
    scalar_array: bool = False,
    surfaces: tuple[str, ...] = _EX,
    extract_key: str | None = None,
    column: str | None = None,
    extract_type: str | None = None,
    extract_hint: str | None = None,
    review: bool = False,
    critical: bool = False,
) -> FieldSpec:
    return FieldSpec(
        type=field_type, desc=desc, nullable=nullable, required=required,
        enum=tuple(enum) if enum else None, item_fields=item_fields,
        scalar_array=scalar_array, surfaces=frozenset(surfaces),
        extract_key=extract_key, column=column, extract_type=extract_type,
        extract_hint=extract_hint, review=review, critical=critical,
    )


def _date(desc: str = "", *, surfaces: tuple[str, ...] = _ALL4, extract_key: str | None = None, review: bool = False, critical: bool = False) -> FieldSpec:
    return _f("string", desc, extract_type="YYYY-MM-DD", surfaces=surfaces, extract_key=extract_key, review=review, critical=critical)


_INGREDIENT_FIELDS: dict[str, FieldSpec] = {
    "name": _f(desc="active ingredient as labelled", nullable=False, required=True),
    "dose": _f("number"),
    "unit": _f(desc="mg, mcg, IU, g, billion CFU, etc."),
}

_QUANTITY_HINT = (
    "total usable supply count across purchased containers (capsules/tablets/servings); "
    "never the raw order-line count. 2 bottles of 60 = 120"
)

ITEM_REGISTRY: dict[str, ItemSchema] = {
    "metrics": ItemSchema(fields={
        "name": _f(desc="raw name exactly as printed on the document", nullable=False, required=True),
        "metric_type": _f(desc="canonical snake_case name, e.g. 'hemoglobin', 'ldl_cholesterol', 'hba1c'", nullable=False),
        "aliases": _f(scalar_array=True, nullable=False, desc="lowercase; ALL names/abbreviations/spellings for this biomarker; MUST include the raw name — used to dedupe the same metric across uploads"),
        "panel": _f(desc="snake_case grouping slug, e.g. 'cbc', 'lipid_panel', 'liver_function', 'thyroid', 'iron_studies'"),
        "value": _f("number", extract_type="number or string", nullable=False, review=True, critical=True),
        "original_value": _f(desc="raw value when qualitative, e.g. '<5', 'positive'"),
        "unit": _f(nullable=False, review=True),
        "reference_range": _f(),
        "flag": _f(enum=("normal", "high", "low", "critical")),
        "date": _date(review=True, surfaces=_EX),
    }),
    "medications": ItemSchema(fields={
        "medication_name": _f(desc="generic or product medication name; clean identity, brand goes in `brand`", nullable=False, required=True, surfaces=_ALL4, extract_key="name", column="medication_name"),
        "brand": _f(desc="manufacturer or product brand", surfaces=_ALL4),
        "ingredients": _f("array", desc="every active ingredient with its dose and unit exactly as labelled", item_fields=_INGREDIENT_FIELDS, surfaces=_ALL4),
        "prescribed_dose": _f(desc="prescribed dose as written, e.g. '10mg once daily' (distinct from dose_mg numeric)", surfaces=_ALL4, extract_key="dosage", column="prescribed_dose", review=True, critical=True),
        "dose_mg": _f("number", desc="numeric dose in milligrams", surfaces=_ALL4, review=True),
        "form": _f(desc="route ONLY, e.g. 'Oral', 'IV', 'Topical', 'Inhaled', 'Sublingual' — NOT the physical form (tablet/capsule/etc — that goes in delivery_format)", surfaces=_ALL4, review=True),
        "delivery_format": _f(desc="physical delivery format as printed: 'Tablet', 'Capsule', 'Injection', 'Cream', 'Extended-release capsule', etc", surfaces=_ALL4, review=True),
        "quantity": _f("integer", desc="number of tablets/capsules on hand", surfaces=_ALL4, extract_hint=_QUANTITY_HINT, review=True),
        "frequency": _f(desc="how often taken: daily, twice_daily, weekly, as_needed", surfaces=_ALL4, review=True),
        "purchase_date": _date("order/fill/dispense date", surfaces=_ALL4),
        "started_at": _date("likely first-use date; infer from pickup/delivery/start instructions or normal timing", surfaces=_ALL4),
        "stopped_at": _date("only for explicit stop/discontinue/pause/end; never a computed run-out", surfaces=_ALL4),
        "prescriber": _f(desc="who prescribed this", surfaces=_ALL4),
        "reason": _f(desc="indication — what it was prescribed for", surfaces=_ALL4),
        "notes": _f(desc="free-text notes: pharmacy, side effects, special instructions", surfaces=_CUT),
    }),
    "supplements": ItemSchema(fields={
        "supplement_name": _f(desc="clean common supplement name as sold (keep well-known abbreviations the product is marketed as, e.g. NAC, TMG, NMN, CoQ10); expand only unclear receipt shorthand to that common name (e.g. 'Vit C' -> 'Vitamin C'); never a brand, dose, or quantity, and do NOT convert to the scientific name — the system resolves the scientific canonical name separately", nullable=False, required=True, surfaces=_ALL4, extract_key="name", column="supplement_name"),
        "brand": _f(desc="manufacturer or product brand", surfaces=_ALL4, review=True),
        "ingredients": _f("array", desc="every active ingredient with its dose and unit exactly as labelled", item_fields=_INGREDIENT_FIELDS, surfaces=_ALL4),
        "dosage": _f(desc="human-readable original dose when not fully represented by dose_mg, e.g. IU/mcg mixed units", surfaces=_EX, review=True),
        "dose_mg": _f("number", desc="numeric dose in milligrams", surfaces=_ALL4, review=True, critical=True),
        "form": _f(desc="chemical form/variant ONLY, e.g. 'MK-7', 'glycinate', 'citrate', 'methylcobalamin', 'HCl' — affects research quality; NOT the physical delivery format (capsule/tablet/etc — that goes in delivery_format)", surfaces=_ALL4, review=True, critical=True),
        "delivery_format": _f(desc="physical delivery format exactly as printed: 'Vegetable Capsules', 'Softgel', 'Tablet', 'Powder', 'Liquid', 'Gummy', etc — product metadata, distinct from the chemical form", surfaces=_ALL4, review=True),
        "quantity": _f("integer", desc="number of capsules/tablets/servings on hand", surfaces=_ALL4, extract_hint=_QUANTITY_HINT, review=True),
        "frequency": _f(desc="how often taken, e.g. 'daily', 'twice daily', '1 capsule per day'", surfaces=_ALL4),
        "purchase_date": _date("order/receipt/dispense date", surfaces=_ALL4),
        "started_at": _date("likely first-use date; infer from delivery/shipping timing when no explicit start date", surfaces=_ALL4),
        "stopped_at": _date("only for explicit stop/discontinue/pause/end; never a computed run-out", surfaces=_ALL4),
        "notes": _f(desc="free-text notes: source, reason for taking, side effects", surfaces=_CUT),
    }),
    "diagnoses": ItemSchema(fields={
        "diagnosis_name": _f(desc="medical condition or diagnosis name; use the standard medical name", nullable=False, required=True, surfaces=_ALL4, extract_key="name", column="diagnosis_name"),
        "diagnosed_at": _date("date of diagnosis", surfaces=_ALL4, extract_key="date", review=True, critical=True),
        "resolved_at": _date("date the condition resolved or went into remission", surfaces=_CUT),
        "status": _f(enum=("active", "monitoring", "resolved", "remission", "suspected"), desc="current status", surfaces=_ALL4, review=True),
        "severity": _f(enum=("mild", "moderate", "severe"), surfaces=_ALL4),
        "notes": _f(desc="free-text notes: treating physician, treatment approach, relevant history", surfaces=_CUT),
    }),
    "appointments": ItemSchema(fields={
        "type": _f(desc="appointment type", nullable=False, required=True),
        "date": _date(review=True, surfaces=_EX),
        "time": _f(),
        "provider": _f(review=True),
        "notes": _f(),
    }),
    "recommendations": ItemSchema(scalar=_f(nullable=False)),
    "contacts": ItemSchema(fields={
        "name": _f(nullable=False, required=True),
        "role": _f(nullable=False, review=True),
        "phone": _f(review=True),
        "email": _f(review=True),
    }),
    "orders": ItemSchema(fields={
        "order_id": _f(nullable=False),
        "items": _f("array", item_fields={
            "name": _f(nullable=False, required=True),
            "quantity": _f("integer", desc="order line count / units purchased; not pill or capsule count"),
            "unit_price": _f("number"),
            "currency": _f(),
        }, review=True),
        "total": _f("number", review=True),
        "currency": _f(review=True),
    }),
}

DOCUMENT_TYPE_FIELDS: dict[str, dict[str, FieldSpec]] = {
    "integrations": {
        "gmail_queries": _f(scalar_array=True, nullable=False, desc="one Gmail search string per approved sender, e.g. 'from:iherb.com', 'from:donotage.org'"),
        "gmail_lookback_days": _f("integer", desc="how far back to search; 1825 = 5 years (default), 365 = 1 year"),
    },
    "bug_report": {
        "title": _f(nullable=False, required=True, desc="short bug title"),
        "body": _f(nullable=False, required=True, desc="full description: what happened, steps to reproduce, expected vs actual behaviour"),
        "severity": _f(desc="low, general, high, or critical"),
        "context": _f("object", desc="optional structured context: page, action, relevant ids"),
    },
}

def document_type_fields(category: str) -> dict[str, FieldSpec]:
    return DOCUMENT_TYPE_FIELDS.get(category, {})

def document_type_values(category: str, values: dict[str, Any]) -> dict[str, Any]:
    fields = DOCUMENT_TYPE_FIELDS.get(category, {})
    return {name: values[name] for name in fields if name in values}

def assert_special_request_model(category: str, model_cls) -> None:
    model_fields = set(model_cls.model_fields.keys())
    missing = [name for name in DOCUMENT_TYPE_FIELDS.get(category, {}) if name not in model_fields]
    if missing:
        raise RuntimeError(f"{model_cls.__name__} missing registry {category} fields: {missing}")

def _extract_token(spec: FieldSpec) -> str:
    if spec.extract_type:
        return spec.extract_type + (" or null" if spec.nullable else "")
    if spec.enum:
        return "|".join(spec.enum) + ("|null" if spec.nullable else "")
    tok = {"string": "string", "number": "number", "integer": "number", "boolean": "true|false", "object": "object", "array": "array"}.get(spec.type, "string")
    return tok + (" or null" if spec.nullable else "")

def _extract_scalar(spec: FieldSpec) -> str:
    desc = spec.desc
    if spec.extract_hint:
        desc = f"{desc} — {spec.extract_hint}" if desc else spec.extract_hint
    tok = _extract_token(spec)
    return f"{tok} ({desc})" if desc else tok

def _extract_value(spec: FieldSpec) -> Any:
    if spec.item_fields:
        return [{k: _extract_value(v) for k, v in spec.item_fields.items()}]
    if spec.scalar_array:
        return [_extract_scalar(spec)]
    return _extract_scalar(spec)

def _build_extracted_item_schemas() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in EXTRACTED_ARRAY_KEYS:
        item = ITEM_REGISTRY[key]
        if item.scalar is not None:
            out[key] = _extract_scalar(item.scalar)
        else:
            out[key] = {
                (spec.extract_key or name): _extract_value(spec)
                for name, spec in (item.fields or {}).items()
                if EXTRACT in spec.surfaces
            }
    return out

def _build_review_fields() -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for key in EXTRACTED_ARRAY_KEYS:
        item = ITEM_REGISTRY[key]
        if not item.fields:
            continue
        names = tuple(
            (spec.extract_key or name)
            for name, spec in item.fields.items()
            if spec.review and EXTRACT in spec.surfaces
        )
        if names:
            out[key] = names
    return out

def _build_critical_fields() -> dict[str, tuple[str, ...]]:
    """Per-array fields whose absence marks an extraction as incomplete (Rule 32 completeness checks)."""
    out: dict[str, tuple[str, ...]] = {}
    for key in EXTRACTED_ARRAY_KEYS:
        item = ITEM_REGISTRY[key]
        if not item.fields:
            continue
        names = tuple(
            (spec.extract_key or name)
            for name, spec in item.fields.items()
            if spec.critical and EXTRACT in spec.surfaces
        )
        if names:
            out[key] = names
    return out

_JSON_TYPE = {"string": "string", "number": "number", "integer": "integer", "boolean": "boolean"}

def _chat_property(spec: FieldSpec) -> dict[str, Any]:
    if spec.item_fields:
        return {
            "type": "array",
            "description": spec.desc,
            "items": {
                "type": "object",
                "properties": {k: _chat_property(v) for k, v in spec.item_fields.items()},
                "required": [k for k, v in spec.item_fields.items() if v.required],
            },
        }
    if spec.scalar_array:
        return {"type": "array", "description": spec.desc, "items": {"type": _JSON_TYPE.get(spec.type, "string")}}
    prop: dict[str, Any] = {"type": _JSON_TYPE.get(spec.type, "string"), "description": spec.desc}
    if spec.enum:
        prop["enum"] = list(spec.enum)
    return prop

def chat_tool_properties(item_type: str, action: str) -> tuple[dict[str, Any], list[str]]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    props: dict[str, Any] = {}
    required: list[str] = []
    for name, spec in fields.items():
        if action not in spec.surfaces:
            continue
        props[name] = _chat_property(spec)
        if action == CREATE and spec.required:
            required.append(name)
    return props, required

def _fmt_date(value: Any) -> Any:
    return value.strftime("%Y-%m-%d") if hasattr(value, "strftime") else value

def collect_values(item_type: str, surface: str, source: Any, *, date_parser: Any = None) -> dict[str, Any]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    is_dict = isinstance(source, dict)
    out: dict[str, Any] = {}
    for name, spec in fields.items():
        if surface not in spec.surfaces:
            continue
        if is_dict:
            if name not in source:
                continue
            value = source[name]
        else:
            value = getattr(source, name, None)
        if date_parser and isinstance(value, str) and value and spec.extract_type and spec.extract_type.startswith("YYYY"):
            try:
                value = date_parser(value)
            except (ValueError, AttributeError):
                value = None
        out[name] = value
    return out

def manual_create_item(item_type: str, values: dict[str, Any]) -> dict[str, Any]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    out: dict[str, Any] = {}
    for name, spec in fields.items():
        if EXTRACT not in spec.surfaces or name not in values:
            continue
        value = values[name]
        if spec.extract_type and spec.extract_type.startswith("YYYY"):
            value = _fmt_date(value)
        out[spec.extract_key or name] = value
    return out

def tracker_field_values(item_type: str, values: dict[str, Any]) -> dict[str, Any]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    return {
        (spec.column or name): values[name]
        for name, spec in fields.items()
        if TRACKER in spec.surfaces and name in values
    }

def surface_field_names(item_type: str, surface: str) -> tuple[str, ...]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    return tuple(name for name, spec in fields.items() if surface in spec.surfaces)


def tracker_columns(item_type: str) -> tuple[str, ...]:
    fields = ITEM_REGISTRY[item_type].fields or {}
    return tuple((spec.column or name) for name, spec in fields.items() if TRACKER in spec.surfaces)


def tracker_display_columns(item_type: str) -> tuple[str, ...]:
    """Tracker columns a read surface outputs: every stored column except the identity name and arrays."""
    out: list[str] = []
    for name, spec in (ITEM_REGISTRY[item_type].fields or {}).items():
        if TRACKER not in spec.surfaces or spec.required or spec.type == "array":
            continue
        out.append(spec.column or name)
    return tuple(out)


def tracker_merge_fill_columns(item_type: str) -> tuple[str, ...]:
    """Tracker columns merged by simple fill-if-missing — excludes identity, arrays, dates, and the
    columns with dedicated merge handlers (quantity -> supply merge, notes -> note merge)."""
    out: list[str] = []
    for name, spec in (ITEM_REGISTRY[item_type].fields or {}).items():
        if TRACKER not in spec.surfaces or spec.required or spec.type == "array":
            continue
        if spec.extract_type and spec.extract_type.startswith("YYYY"):
            continue
        col = spec.column or name
        if col in ("notes", "quantity"):
            continue
        out.append(col)
    return tuple(out)


def update_field_plan(item_type: str) -> tuple[tuple[str, str, str], ...]:
    """For the generic update handler: (field_name, column, kind) per update-surface field.
    kind: date (parse) | text | array (blank empty -> None) | scalar (as-is)."""
    out: list[tuple[str, str, str]] = []
    for name, spec in (ITEM_REGISTRY[item_type].fields or {}).items():
        if UPDATE not in spec.surfaces:
            continue
        if spec.extract_type and spec.extract_type.startswith("YYYY"):
            kind = "date"
        elif spec.type == "array":
            kind = "array"
        elif spec.type == "string":
            kind = "text"
        else:
            kind = "scalar"
        out.append((name, spec.column or name, kind))
    return tuple(out)


def tracker_field_plan(item_type: str) -> tuple[tuple[str, str, str], ...]:
    """For promotion (extracted item -> tracker row): (extract_key, column, kind) per tracker field.
    kind drives coercion at the call site: date | number | integer | json | text."""
    out: list[tuple[str, str, str]] = []
    for name, spec in (ITEM_REGISTRY[item_type].fields or {}).items():
        if TRACKER not in spec.surfaces:
            continue
        if spec.extract_type and spec.extract_type.startswith("YYYY"):
            kind = "date"
        elif spec.type == "number":
            kind = "number"
        elif spec.type == "integer":
            kind = "integer"
        elif spec.type in ("array", "object"):
            kind = "json"
        else:
            kind = "text"
        out.append((spec.extract_key or name, spec.column or name, kind))
    return tuple(out)

def update_field_split(item_type: str, *, blankable: set[str] | None = None, skip: set[str] | None = None):
    """Return (direct_fields, blankable_fields) tuples for apply_field_updates.
    Derives direct from the registry's update-surface fields minus blankable and skip sets.
    A new update-surface registry field auto-surfaces as direct; mark it blankable to allow clearing."""
    blankable = blankable or set()
    skip = skip or set()
    direct, bl = [], []
    for field, col, _fkind in update_field_plan(item_type):
        if field in skip:
            continue
        if field in blankable:
            bl.append(col)
        else:
            direct.append(col)
    return tuple(direct), tuple(bl)

def assert_registry_matches_model(item_type: str, model_cls) -> None:
    model_cols = set(model_cls.__table__.columns.keys())
    missing = [c for c in tracker_columns(item_type) if c not in model_cols]
    if missing:
        raise RuntimeError(f"{model_cls.__name__} missing registry tracker columns: {missing}")

def assert_request_model(item_type: str, surface: str, model_cls) -> None:
    model_fields = set(model_cls.model_fields.keys())
    missing = [f for f in surface_field_names(item_type, surface) if f not in model_fields]
    if missing:
        raise RuntimeError(f"{model_cls.__name__} missing registry {surface} fields: {missing}")

EXTRACTED_ITEM_SCHEMAS: dict[str, Any] = _build_extracted_item_schemas()

EXTRACTION_REVIEW_FIELDS: dict[str, tuple[str, ...]] = _build_review_fields()

EXTRACTION_CRITICAL_FIELDS: dict[str, tuple[str, ...]] = _build_critical_fields()

def _format_extracted_schema_text() -> str:
    extracted = {key: [EXTRACTED_ITEM_SCHEMAS[key]] for key in EXTRACTED_ARRAY_KEYS}
    return '"extracted": ' + json.dumps(extracted, indent=2)

_EXTRACTED_SCHEMA_TEXT = _format_extracted_schema_text()

def extracted_item_fields(key: str) -> tuple[str, ...]:
    schema = EXTRACTED_ITEM_SCHEMAS.get(key)
    if isinstance(schema, dict):
        return tuple(schema.keys())
    return ()

def extraction_review_fields(key: str) -> tuple[str, ...]:
    allowed = set(extracted_item_fields(key))
    return tuple(field for field in EXTRACTION_REVIEW_FIELDS.get(key, ()) if field in allowed)

def extraction_critical_fields(key: str) -> tuple[str, ...]:
    return EXTRACTION_CRITICAL_FIELDS.get(key, ())

def normalise_categories(raw: Any, *, allow_chat_only: bool = False) -> list[str]:
    allowed = set(ALL_CATEGORIES if allow_chat_only else BASE_CATEGORIES)
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item in allowed and item not in seen:
            seen.add(item)
            out.append(item)
    return out

def normalise_category(raw: Any, *, allow_chat_only: bool = False) -> str:
    allowed = ALL_CATEGORIES if allow_chat_only else BASE_CATEGORIES
    if isinstance(raw, str) and raw in allowed:
        return raw
    return "other"

def _format_categories(cats: tuple[str, ...]) -> str:
    return "\n".join(f"  - {c}" for c in cats)

def _format_guidance(cats: tuple[str, ...]) -> str:
    parts = []
    for cat in cats:
        text = CATEGORY_GUIDANCE.get(cat)
        if text:
            parts.append(f"### {cat}\n{text}")
    return "\n\n".join(parts)

def build_extraction_contract() -> str:
    cats = _format_categories(BASE_CATEGORIES)
    guidance = _format_guidance(BASE_CATEGORIES)
    return f"""## Base Categories (choose the closest)
{cats}

## CRITICAL - Reject Non-Health Content
If the content is NOT clearly health-related (personal photos, selfies, memes, receipts unrelated to health, random screenshots, landscapes, pets, etc.), you MUST:
- Set document_category to "other"
- Set document_categories to []
- Set document_subcategory to "non_health"
- Set confidence to 0.0
- Set ALL extracted fields to empty arrays / nulls
- Set raw_summary to "This does not appear to be a health-related document."

## For Health-Related Content
1. Pick the BEST primary category for `document_category`.
2. ALSO populate `document_categories` with EVERY category this document touches. A discharge summary commonly has labs + meds + diagnoses + a follow-up appointment, so document_categories should include `discharge_summary`, `lab_results`, `medication`, and `appointment`. Use ONLY values from the Base Categories list above.
3. Set confidence based on how clearly it matches (0.6-1.0 for obvious matches, 0.3-0.6 for ambiguous).
4. Extract ALL health-relevant information into the `extracted` arrays. Fill multiple arrays when the document warrants it. Extract EVERY distinct item/line — never skip, merge, or omit one, even if some fields are unknown; the array counts must match what the document shows. If the document mentions a condition, medication, or supplement — capture it. Set unknown fields to null rather than skipping the item.
4b. Do NOT invent diagnoses from lab values or vital signs alone. High blood sugar is a `metrics.flag`, not an invented diabetes diagnosis. But when the document TEXT discusses a condition — a GP letter stating 'MCAS', a discharge summary listing 'Type 2 Diabetes', a medication prescribed for a specific reason — that IS explicitly stated and MUST be captured.
5. Use ISO 8601 dates (YYYY-MM-DD). Infer when possible — never omit dates entirely.
6. Use null for missing values — never omit keys.
7. Medical shorthand: `?Condition` or `Condition/?Condition` means suspected/query. Extract the base condition name and set status to "suspected" to capture uncertainty.
8. When the document doesn't state a value but a sensible person could reasonably estimate it, fill in your best guess rather than leaving it null. List every field you estimated in an `inferred` array on that item, e.g. `"inferred": ["dose_mg", "frequency", "status"]`. The system tracks where every value came from — guesses are clearly marked and can be corrected later. If you genuinely have no idea, leave it null.

Never invent alternate keys for facts that already fit the schema. For visual documents, labels, screenshots, charts, tables, scans, product photos, handwritten notes, and embedded images can contain core facts. If an important field is missing or uncertain from the text layer, inspect the visual evidence before finalising.
For medications and supplements, `name` is the clean common name the product is sold under — keep well-known abbreviations the product is marketed as (e.g. 'TMG', 'NAC', 'NMN', 'CoQ10'); only expand unclear receipt shorthand or truncations to that common name (e.g. 'Vit C' -> 'Vitamin C'). Do NOT convert a common name to its scientific/chemical name — the system resolves the scientific canonical name separately. For a single-ingredient item `name` is that ingredient's clean common name, never a receipt abbreviation. Put manufacturer/label names in `brand`; put pill/serving/container counts in `quantity`; put route/form words in `form`. Do not pack brand, dose, quantity, or marketing text into `name`. List every active in `ingredients` with its dose and unit exactly as labelled — a combo like Vitamin D3 + K2 gets one entry per active (D3 1000 IU, K2 45 mcg); a single-ingredient item gets one entry mirroring the name.

## Per-Category Guidance
{guidance}

## Output Schema
Return strictly valid JSON:
{{
  "document_category": "string (primary category)",
  "document_categories": ["category", "..."],
  "document_subcategory": "string",
  "document_date": "YYYY-MM-DD or null",
  "provider": "string or null",
  "confidence": 0.0-1.0,
  {_EXTRACTED_SCHEMA_TEXT},
  "follow_up_required": true|false,
  "follow_up_details": "string or null",
  "raw_summary": "2-3 sentence summary of the document"
}}

If the document doesn't fit any health category well, use "other" and still extract anything useful.
"""

def build_extraction_prompt() -> str:
    return (
        "You are a medical document triage system. Your job is to determine whether content is "
        "health-related, categorise it, and extract structured data.\n\n"
        f"{build_extraction_contract()}"
    )

def build_create_document_description() -> str:
    return (
        "Create ONE dated health document — a single diagnosis, symptom onset, procedure, appointment, "
        "test result, or starting/stopping a supplement. It appears on the timeline and correlation chart; "
        "supplements/medications/diagnoses mentioned auto-populate their trackers. For undated personal "
        "context (preferences, goals, family history) use manage_memory(action='save') instead.\n\n"
        "WORKFLOW: first call query_document_schema(document_type) to get the exact arrays and fields valid "
        "for the type you're creating, then fill ONLY those. This keeps each document scoped — a supplement "
        "document carries supplement fields, a lab_results document carries metrics — so fields never spill "
        "into a document that shouldn't hold them.\n\n"
        "extracted_data top level: document_category (= document_type), document_categories (every category "
        "this one document genuinely touches), document_subcategory, document_date (= the date param), provider, "
        "confidence (0.9 clear / 0.7 vague), raw_summary, follow_up_required, follow_up_details, and `extracted` "
        "filled with ONLY the arrays query_document_schema returned for this type. Use null for missing fields, "
        "never omit keys; don't fabricate values the user didn't give.\n\n"
        "Prefer this over manage_memory for ANY dated health event."
    )

def build_create_document_type_help() -> str:
    parts = []
    for cat in ALL_CATEGORIES:
        guide = CATEGORY_GUIDANCE.get(cat, "")
        first_sentence = guide.split(". ")[0]
        parts.append(f"{cat}: {first_sentence}")
    return ". ".join(parts) + "."

def document_type_schema(category: str) -> dict[str, Any]:
    arrays = category_extracted_arrays(category)
    schema: dict[str, Any] = {
        "document_type": category,
        "guidance": CATEGORY_GUIDANCE.get(category, ""),
        "valid_arrays": list(arrays),
        "extracted": {key: EXTRACTED_ITEM_SCHEMAS[key] for key in arrays},
    }
    special = document_type_fields(category)
    if special:
        schema["top_level_fields"] = {name: _extract_value(spec) for name, spec in special.items()}
    return schema

def empty_extracted() -> dict[str, Any]:
    return {key: [] for key in EXTRACTED_ARRAY_KEYS}


# --- Field provenance -------------------------------------------------------
# Every stored field value carries a source describing how it was determined,
# ordered low -> high trust. The precedence IS the merge rule: a value may only
# be overwritten by a source at least as trusted as the one already stored, so
# research can improve a guess but never clobber a user edit or a printed fact.
PROVENANCE_DEFAULT = "default"        # blunt fallback (e.g. frequency = "daily")
PROVENANCE_INFERRED = "inferred"      # AI guessed it, listed in inferred[] by the extractor
PROVENANCE_RESEARCHED = "researched"  # suggest / research filled it
PROVENANCE_EXTRACTED = "extracted"    # read off the document (a real fact)
PROVENANCE_USER = "user"              # the human confirmed / edited it

PROVENANCE_ORDER: tuple[str, ...] = (
    PROVENANCE_DEFAULT, PROVENANCE_INFERRED, PROVENANCE_RESEARCHED, PROVENANCE_EXTRACTED, PROVENANCE_USER,
)
_PROVENANCE_RANK = {name: index for index, name in enumerate(PROVENANCE_ORDER)}


def provenance_rank(source: str | None) -> int:
    return _PROVENANCE_RANK.get(source or PROVENANCE_DEFAULT, 0)


def provenance_outranks(incoming: str | None, existing: str | None) -> bool:
    """True if `incoming` is at least as trusted as `existing` (so it may overwrite)."""
    return provenance_rank(incoming) >= provenance_rank(existing)


def stamp_provenance(values: dict[str, Any], source: str, *, only_set: bool = True) -> dict[str, str]:
    """Provenance map for a dict of column values, all attributed to one source.
    With only_set, skip None/empty values (we don't claim a source for blanks)."""
    out: dict[str, str] = {}
    for key, value in values.items():
        if only_set and value in (None, ""):
            continue
        out[key] = source
    return out