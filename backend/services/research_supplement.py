"""Supplement research — thin re-export shim. All logic lives in research_service.py."""

from services.research_service import (
    find_canonical,
    resolve_name,
    get_or_research,
    research_supplement,
    _research_for_supplement,
    sweep_unresearched_supplements,
    _pending_ids_supplement as _pending_ids,
)
