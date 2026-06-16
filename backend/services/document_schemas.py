import json
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict

BASE_CATEGORIES: tuple[str, ...] = (
    "lab_results",
    "medication",
    "supplement",
    "appointment",
    "imaging",
    "gp_notes",
    "discharge_summary",
    "vaccination",
    "correspondence",
    "other",
)

CHAT_ONLY_CATEGORIES: tuple[str, ...] = ("integrations", "bug_report")

ALL_CATEGORIES: tuple[str, ...] = BASE_CATEGORIES + CHAT_ONLY_CATEGORIES

DOCUMENT_TYPE_META: dict[str, dict[str, str]] = {
    "lab_results": {"label": "Lab Results", "icon": "TestTubes", "color": "#8b5cf6"},
    "medication": {"label": "Medications", "icon": "Pill", "color": "#6366f1"},
    "supplement": {"label": "Supplements", "icon": "Gem", "color": "#10b981"},
    "appointment": {"label": "Appointments", "icon": "Calendar", "color": "#06b6d4"},
    "imaging": {"label": "Imaging", "icon": "XRay", "color": "#3b82f6"},
    "gp_notes": {"label": "GP Notes", "icon": "NotepadText", "color": "#64748b"},
    "discharge_summary": {"label": "Discharge Summary", "icon": "Hospital", "color": "#f59e0b"},
    "vaccination": {"label": "Vaccinations", "icon": "Syringe", "color": "#22c55e"},
    "correspondence": {"label": "Correspondence", "icon": "Mail", "color": "#3b82f6"},
    "other": {"label": "Other", "icon": "FolderOpen", "color": "#64748b"},
    "integrations": {"label": "Integrations", "icon": "Plug", "color": "#06b6d4"},
    "bug_report": {"label": "Bug Reports", "icon": "CircleAlert", "color": "#ef4444"},
    "wearable_export": {"label": "Wearable Import", "icon": "Watch", "color": "#f97316"},
    "wearable_sync": {"label": "Wearable Sync", "icon": "Watch", "color": "#f97316"},
    "memory_note": {"label": "Memory Note", "icon": "Brain", "color": "#ec4899"},
    "analysis_insight": {"label": "Analysis Insight", "icon": "Sparkles", "color": "#f59e0b"},
    "analysis_report": {"label": "Analysis Report", "icon": "ClipboardList", "color": "#64748b"},
    "manual_metric": {"label": "Manual Metric", "icon": "Activity", "color": "#22c55e"},
    "diagnosis": {"label": "Diagnosis", "icon": "Stethoscope", "color": "#f59e0b"},
    "scratchpad": {"label": "Scratch Pad", "icon": "ClipboardList", "color": "#14b8a6"},
    "legal": {"label": "Legal", "icon": "Scale", "color": "#64748b"},
}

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

CATEGORY_PRIMARY_EXTRACTED_ARRAYS: dict[str, tuple[str, ...]] = {
    "lab_results": ("metrics",),
    "medication": ("medications",),
    "supplement": ("supplements",),
    "appointment": ("appointments",),
}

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

EXTRACTION_REVIEW_FIELDS: dict[str, tuple[str, ...]] = {
    "metrics": ("value", "unit", "date"),
    "medications": ("dosage", "dose_mg", "form", "quantity", "frequency"),
    "supplements": ("brand", "dosage", "dose_mg", "form", "quantity"),
    "diagnoses": ("date", "status"),
    "appointments": ("date", "provider"),
    "contacts": ("role", "phone", "email"),
    "orders": ("items", "total", "currency"),
}

class _Soft(BaseModel):
    model_config = ConfigDict(extra="allow")

class MetricEntry(_Soft):
    name: str
    value: float | str | None = None
    unit: str | None = None
    reference_range: str | None = None
    flag: Literal["normal", "high", "low", "critical"] | None = None
    date: str | None = None

class MedicationEntry(_Soft):
    name: str
    brand: str | None = None
    dosage: str | None = None
    dose_mg: float | None = None
    form: str | None = None
    frequency: str | None = None
    quantity: int | None = None
    purchase_date: str | None = None
    started_at: str | None = None
    stopped_at: str | None = None
    prescriber: str | None = None
    reason: str | None = None

class SupplementEntry(_Soft):
    name: str
    brand: str | None = None
    dosage: str | None = None
    dose_mg: float | None = None
    form: str | None = None
    quantity: int | None = None
    frequency: str | None = None
    purchase_date: str | None = None
    started_at: str | None = None
    stopped_at: str | None = None

class DiagnosisEntry(_Soft):
    name: str
    date: str | None = None
    status: Literal["active", "monitoring", "resolved", "remission"] | None = None
    severity: Literal["mild", "moderate", "severe"] | None = None

class AppointmentEntry(_Soft):
    type: str
    date: str | None = None
    time: str | None = None
    provider: str | None = None
    notes: str | None = None

class ContactEntry(_Soft):
    name: str
    role: str | None = None
    phone: str | None = None
    email: str | None = None

class OrderItemEntry(_Soft):
    name: str
    quantity: int | None = None
    unit_price: float | None = None
    currency: str | None = None

class OrderEntry(_Soft):
    order_id: str | None = None
    items: list[OrderItemEntry] = []
    total: float | None = None
    currency: str | None = None

class ExtractedData(_Soft):
    metrics: list[MetricEntry] = []
    medications: list[MedicationEntry] = []
    supplements: list[SupplementEntry] = []
    diagnoses: list[DiagnosisEntry] = []
    appointments: list[AppointmentEntry] = []
    recommendations: list[str] = []
    contacts: list[ContactEntry] = []
    orders: list[OrderEntry] = []

class DocumentExtraction(_Soft):
    document_category: str
    document_categories: list[str] = []
    document_subcategory: str | None = None
    document_date: str | None = None
    provider: str | None = None
    confidence: float = 0.0
    extracted: ExtractedData = ExtractedData()
    follow_up_required: bool = False
    follow_up_details: str | None = None
    raw_summary: str | None = None

EXTRACTED_ITEM_SCHEMAS: dict[str, Any] = {
    "metrics": {
        "name": "string (raw name exactly as printed on the document)",
        "metric_type": "string (canonical snake_case name, e.g. 'hemoglobin', 'ldl_cholesterol', 'hba1c')",
        "aliases": ["string (lowercase; ALL names/abbreviations/spellings for this biomarker; MUST include the raw name — used to dedupe the same metric across uploads)"],
        "panel": "string or null (snake_case grouping slug, e.g. 'cbc', 'lipid_panel', 'liver_function', 'thyroid', 'iron_studies')",
        "value": "number or string",
        "original_value": "string or null (raw value when qualitative, e.g. '<5', 'positive')",
        "unit": "string",
        "reference_range": "string or null",
        "flag": "normal|high|low|critical|null",
        "date": "YYYY-MM-DD or null",
    },
    "medications": {
        "name": "string",
        "brand": "string or null",
        "ingredients": [{"name": "string (active ingredient as labelled)", "dose": "number or null", "unit": "string or null (mg, mcg, IU, g, etc.)"}],
        "dosage": "string or null (human-readable, e.g. '10mg once daily')",
        "dose_mg": "number or null (numeric dose in milligrams)",
        "form": "string or null (route, e.g. 'Oral tablet', 'IV', 'Topical')",
        "quantity": "number or null (total usable supply count, e.g. capsules/tablets/servings across all purchased containers; never raw order line count)",
        "frequency": "string or null",
        "purchase_date": "YYYY-MM-DD or null",
        "started_at": "YYYY-MM-DD or null",
        "stopped_at": "YYYY-MM-DD or null",
        "prescriber": "string or null",
        "reason": "string or null (indication - what it was prescribed for)",
    },
    "supplements": {
        "name": "string",
        "brand": "string or null",
        "ingredients": [{"name": "string (active ingredient as labelled)", "dose": "number or null", "unit": "string or null (mg, mcg, IU, g, billion CFU, etc.)"}],
        "dosage": "string or null (human-readable original dose when not fully represented by dose_mg, e.g. IU/mcg mixed units)",
        "dose_mg": "number or null",
        "form": "string or null",
        "quantity": "number or null (total usable supply count, e.g. capsules/tablets/servings across all purchased containers; never raw order line count)",
        "frequency": "string or null (e.g. 'daily', 'twice daily', '1 capsule per day')",
        "purchase_date": "YYYY-MM-DD or null",
        "started_at": "YYYY-MM-DD or null",
        "stopped_at": "YYYY-MM-DD or null",
    },
    "diagnoses": {
        "name": "string",
        "date": "YYYY-MM-DD or null",
        "status": "active|monitoring|resolved|remission|null",
        "severity": "mild|moderate|severe|null",
    },
    "appointments": {
        "type": "string",
        "date": "YYYY-MM-DD or null",
        "time": "string or null",
        "provider": "string or null",
        "notes": "string or null",
    },
    "recommendations": "string",
    "contacts": {
        "name": "string",
        "role": "string",
        "phone": "string or null",
        "email": "string or null",
    },
    "orders": {
        "order_id": "string",
        "items": [{
            "name": "string",
            "quantity": "number (order line count / units purchased; not pill or capsule count)",
            "unit_price": "number or null",
            "currency": "string or null",
        }],
        "total": "number or null",
        "currency": "string or null",
    },
}

def _format_extracted_schema_text() -> str:
    extracted = {key: [EXTRACTED_ITEM_SCHEMAS[key]] for key in EXTRACTED_ARRAY_KEYS}
    return '"extracted": ' + json.dumps(extracted, indent=2)

def _format_item_summary(key: str) -> str:
    schema = EXTRACTED_ITEM_SCHEMAS[key]
    if isinstance(schema, dict):
        return f"- Each {key.removesuffix('s')}: {{ {', '.join(schema.keys())} }}"
    return f"- Each {key.removesuffix('s')}: {schema}"

_EXTRACTED_SCHEMA_TEXT = _format_extracted_schema_text()

def extracted_item_fields(key: str) -> tuple[str, ...]:
    schema = EXTRACTED_ITEM_SCHEMAS.get(key)
    if isinstance(schema, dict):
        return tuple(schema.keys())
    return ()

def extraction_review_fields(key: str) -> tuple[str, ...]:
    allowed = set(extracted_item_fields(key))
    return tuple(field for field in EXTRACTION_REVIEW_FIELDS.get(key, ()) if field in allowed)

CATEGORY_GUIDANCE: dict[str, str] = {
    "lab_results": (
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
    "medication": (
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
    "supplement": (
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
    "appointment": (
        "Doctor visits, scans, or scheduled procedures. Fill `appointments` with "
        "type, date, time, provider, and any notes."
    ),
    "imaging": (
        "Radiology and scans (MRI, CT, X-ray, ultrasound). Capture modality, body "
        "region, findings, and the radiologist's impression in `recommendations` "
        "or `raw_summary` if no dedicated field fits. Fill `diagnoses` for any "
        "conditions identified."
    ),
    "gp_notes": (
        "GP consultation notes. Fill `diagnoses` for conditions discussed, "
        "`recommendations` for any plan items, and `appointments` for follow-ups. "
        "Symptoms and examination findings go in `raw_summary`."
    ),
    "discharge_summary": (
        "Hospital discharge documents. Fill `diagnoses` (admitting + discharge), "
        "`medications` (started during stay), `appointments` (follow-up), and "
        "`recommendations` (discharge plan). Capture admission/discharge dates "
        "and admitting complaint in `raw_summary`."
    ),
    "vaccination": (
        "Vaccine records. Fill `medications` with the vaccine name, dose number "
        "in dosage (e.g. '2nd dose'), and date in started_at. Capture lot number "
        "and next-dose-due in `raw_summary`."
    ),
    "correspondence": (
        "Health-related emails, letters, messages. Fill `raw_summary` with the "
        "key content. Fill `diagnoses` for any conditions mentioned, `medications` "
        "for any prescriptions referenced. Fill `contacts` if a healthcare provider "
        "is identified. Fill `appointments` if scheduling is involved."
    ),
    "other": (
        "Anything health-related that doesn't fit the categories above. Use "
        "`raw_summary` to capture what it is."
    ),
    "integrations": (
        "Connected-service configurations created via chat (e.g. approving "
        "Gmail senders to sync). Not produced by the upload extractor."
    ),
    "bug_report": (
        "Platform bug reports submitted by users. These are shared documents in "
        "`/shared/bug_reports`, readable by authenticated users after submission. "
        "Users can submit new bug reports but cannot edit existing shared reports."
    ),
}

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
4. Extract ALL health-relevant information into the `extracted` arrays — fill multiple arrays when the document warrants it. Extract EVERY distinct item/line — never skip, merge, or omit one, even if some fields are unknown; the array counts must match what the document shows. Only extract what is explicitly stated — never infer diagnoses, conditions, or medications from other data points like lab values or vital signs. Abnormal values belong in `metrics.flag`, not in inferred diagnoses.
5. Use ISO 8601 dates (YYYY-MM-DD). Infer when possible — never omit dates entirely.
6. Use null for missing values — never omit keys.
7. Medical shorthand: `?Condition` or `Condition/?Condition` means suspected/query. Extract the base condition name and set status to "suspected" to capture uncertainty.

Never invent alternate keys for facts that already fit the schema. For visual documents, labels, screenshots, charts, tables, scans, product photos, handwritten notes, and embedded images can contain core facts. If an important field is missing or uncertain from the text layer, inspect the visual evidence before finalising.
For medications and supplements, `name` is the clean health item identity — expand abbreviations to the full canonical name (e.g. 'NAC' -> 'N-Acetyl Cysteine', 'TMG' -> 'Trimethylglycine'); for a single-ingredient item `name` is that ingredient's full clean name, never a receipt abbreviation. Put manufacturer/label names in `brand`; put pill/serving/container counts in `quantity`; put route/form words in `form`. Do not pack brand, dose, quantity, or marketing text into `name`. List every active in `ingredients` with its dose and unit exactly as labelled — a combo like Vitamin D3 + K2 gets one entry per active (D3 1000 IU, K2 45 mcg); a single-ingredient item gets one entry mirroring the name.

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
    cat_list = ", ".join(ALL_CATEGORIES)
    array_list = ", ".join(f"{k}[]" for k in EXTRACTED_ARRAY_KEYS)
    return (
        "Create a health document record for DATED health events — diagnosis, symptom onset, procedure, "
        "appointment, starting/stopping a supplement, test result. The document appears on their timeline "
        "and correlation chart, and any supplements mentioned are auto-populated to their stack. "
        "For undated personal context (preferences, goals, family history), use manage_memory(action='save') instead.\n\n"
        "This is the SAME document format as file uploads — the only difference is the source is 'chat' "
        "instead of a file.\n\n"
        f"Document types: {cat_list}.\n\n"
        "For extracted_data, follow the same schema as the document processor:\n"
        "- Top level: document_category (primary, same as document_type), document_categories (list of "
        "EVERY category this doc touches — for a discharge summary that includes labs and meds, list "
        "all of them), document_subcategory, document_date (same as the date param), provider, "
        "confidence (use 0.9 for clear user statements, 0.7 for vague ones), raw_summary (2-3 sentence "
        "summary)\n"
        f"- extracted: {{ {array_list} }}\n"
        f"{_format_item_summary('metrics')}\n"
        f"{_format_item_summary('medications')}\n"
        f"{_format_item_summary('supplements')}\n"
        f"{_format_item_summary('diagnoses')}\n"
        f"{_format_item_summary('appointments')}\n"
        "- follow_up_required: boolean, follow_up_details: string or null\n\n"
        "IMPORTANT: Only include data the user actually told you. Don't fabricate metrics or details "
        "they didn't mention. If they just said 'I was diagnosed with X in June', only fill the "
        "diagnoses array — leave other extracted arrays empty.\n\n"
        "Prefer this over manage_memory for ANY health event with a date — memories are for preferences "
        "and context, documents are for the health timeline."
    )

def build_create_document_type_help() -> str:
    parts = []
    for cat in ALL_CATEGORIES:
        guide = CATEGORY_GUIDANCE.get(cat, "")
        first_sentence = guide.split(". ")[0]
        parts.append(f"{cat}: {first_sentence}")
    return ". ".join(parts) + "."

def empty_extracted() -> dict[str, Any]:
    return {key: [] for key in EXTRACTED_ARRAY_KEYS}
