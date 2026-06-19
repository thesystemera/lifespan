"""Medication research — thin re-export shim. All logic lives in research_service.py."""

from services.research_service import (
    find_canonical_medication as find_canonical,
    get_or_research_medication as get_or_research,
    research_medication,
    _research_for_medication,
    sweep_unresearched_medications,
    _pending_ids_medication as _pending_ids,
)
