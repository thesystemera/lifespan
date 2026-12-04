"""Shared TRACKED_DOMAINS config — the SSOT for per-domain differences across
supplements, medications, and diagnoses. Importable by document_lifecycle, health_data
router, and chat_tracked without circular imports.

Rule 27: supplements, medications, diagnoses are three names for ONE process.
Per-domain differences live here as DATA; handlers read this config and iterate
the schema registry. A function named _supplement_* is a red flag.
"""

from models.health_record import (
    SupplementStack, MedicationStack, DiagnosisList,
    SupplementResearch, MedicationResearch, DiagnosisResearch,
)
from services.document_schemas import PROVENANCE_DEFAULT, PROVENANCE_INFERRED, tracker_display_columns
from services.research_service import (
    find_canonical as find_canonical_supplement,
    get_or_research as research_supplement,
    find_canonical_medication,
    get_or_research_medication as research_medication,
    find_canonical_diagnosis,
    get_or_research_diagnosis as research_diagnosis,
)

# Each domain entry defines everything the generic build/merge/output/promote
# engine needs. The schema registry (document_schemas.ITEM_REGISTRY) defines
# the FIELDS; this config defines the BEHAVIOR.
#
# build_defaults: list of (column, value_source, provenance) applied when the
#   column is empty after registry extraction. value_source is either:
#   "__effective_date__" → the document's effective date
#   "__field:<column>__"  → the value already in cols[column]
#   any literal           → that value
# manual_defaults: same shape, applied on manual create (router + chat) where the
#   effective date is "now"; the literal build_defaults are applied after them.
# event_date_field: the column that dates the manual-create backing document.
# lifecycle: how a record ends/restarts. end_field is the end date; domains with a
#   status_field end when status == ended_status and restart to active_status.
_SUPPLY_MANUAL_DEFAULTS = [
    ("started_at", "__field:purchase_date__", PROVENANCE_INFERRED),
    ("started_at", "__effective_date__", PROVENANCE_DEFAULT),
]

TRACKED_DOMAINS: dict[str, dict] = {
    "supplements": {
        "category": "supplement",
        "noun": "supplement",
        "model": SupplementStack,
        "name_field": "supplement_name",
        "find_fn": find_canonical_supplement,
        "title_prefix": "Supplement",
        "supply": True,
        "has_active": True,
        "default_daily": True,
        "event_date_field": "started_at",
        "stop_creates_doc": True,
        "inactive_prefix": "stopped",
        "active_py": lambda r: r.stopped_at is None,
        "lifecycle": {"end_field": "stopped_at"},
        "build_defaults": [
            ("purchase_date", "__effective_date__", PROVENANCE_INFERRED),
            ("started_at", "__field:purchase_date__", PROVENANCE_INFERRED),
        ],
        "manual_defaults": _SUPPLY_MANUAL_DEFAULTS,
        "update_blankable": {"brand", "form", "delivery_format", "frequency"},
        "gap_fields": ("form", "dose_mg"),
        "research": {
            "model": SupplementResearch,
            "research_fn": research_supplement,
            "notfound_noun": "supplement",
        },
    },
    "medications": {
        "category": "medication",
        "noun": "medication",
        "model": MedicationStack,
        "name_field": "medication_name",
        "find_fn": find_canonical_medication,
        "title_prefix": "Medication",
        "supply": True,
        "has_active": True,
        "default_daily": False,
        "event_date_field": "started_at",
        "stop_creates_doc": True,
        "inactive_prefix": "stopped",
        "active_py": lambda r: r.stopped_at is None,
        "lifecycle": {"end_field": "stopped_at"},
        "build_defaults": [
            ("purchase_date", "__effective_date__", PROVENANCE_INFERRED),
            ("started_at", "__field:purchase_date__", PROVENANCE_INFERRED),
            ("frequency", "daily", PROVENANCE_DEFAULT),
        ],
        "manual_defaults": _SUPPLY_MANUAL_DEFAULTS,
        "update_blankable": {"brand", "form", "delivery_format", "prescriber", "prescribed_dose", "reason"},
        "gap_fields": ("dose_mg", "frequency"),
        "research": {
            "model": MedicationResearch,
            "research_fn": research_medication,
            "notfound_noun": "medication",
        },
    },
    "diagnoses": {
        "category": "diagnosis",
        "noun": "diagnosis",
        "model": DiagnosisList,
        "name_field": "diagnosis_name",
        "find_fn": find_canonical_diagnosis,
        "title_prefix": "Diagnosis",
        "supply": False,
        "has_active": False,
        "default_daily": False,
        "event_date_field": "diagnosed_at",
        "stop_creates_doc": False,
        "inactive_prefix": "resolved",
        "active_py": lambda r: r.status != "resolved",
        "lifecycle": {"end_field": "resolved_at", "status_field": "status", "ended_status": "resolved", "active_status": "active"},
        "build_defaults": [
            ("diagnosed_at", "__effective_date__", PROVENANCE_INFERRED),
            ("status", "active", PROVENANCE_DEFAULT),
        ],
        "manual_defaults": [
            ("diagnosed_at", "__effective_date__", PROVENANCE_DEFAULT),
        ],
        "update_blankable": {"status", "severity"},
        "gap_fields": ("status",),
        "research": {
            "model": DiagnosisResearch,
            "research_fn": research_diagnosis,
            "notfound_noun": "condition",
        },
    },
}

_KIND_BY_SINGULAR = {"supplement": "supplements", "medication": "medications", "diagnosis": "diagnoses"}

for _kind, _domain in TRACKED_DOMAINS.items():
    _domain["output_fields"] = tracker_display_columns(_kind)
