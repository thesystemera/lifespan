"""Diagnosis research — thin re-export shim. All logic lives in research_service.py."""

from services.research_service import (
    find_canonical_diagnosis as find_canonical,
    get_or_research_diagnosis as get_or_research,
    research_diagnosis,
    _research_for_diagnosis,
    sweep_unresearched_diagnoses,
    _pending_ids_diagnosis as _pending_ids,
)
