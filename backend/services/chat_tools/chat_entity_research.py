from sqlalchemy.ext.asyncio import AsyncSession

from .chat_diagnoses import _query_diagnosis_research
from .chat_medications import _query_medication_research
from .chat_supplements import _query_supplement_research
from .helpers import SORT_VALUES

ENTITY_RESEARCH_SCHEMAS = [
    {
        "name": "query_entity_research",
        "cost": "medium",
        "description": "Look up cached or fresh research for supplements, medications, or diagnoses. Fuzzy-matched: handles misspellings, partial names, aliases, brand names, and abbreviations. Omit names to list all cached research for the selected kind. When auto_research is true and no cached research exists, triggers a full LLM research run with web search.",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["supplement", "medication", "diagnosis"],
                    "description": "Entity kind to research."
                },
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Entity names to look up. Omit to list all researched entities of this kind."
                },
                "auto_research": {
                    "type": "boolean",
                    "description": "If true, trigger on-demand research when no cached result exists. Default false."
                },
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order for list_all mode. Default 'name'."
                }
            },
            "required": ["kind"]
        }
    },
]

async def _query_entity_research(args: dict, user_id: str, db: AsyncSession) -> dict:
    kind = args["kind"]
    shared = {
        "auto_research": args.get("auto_research", False),
        "sort": args.get("sort", "name"),
    }
    if kind == "supplement":
        return await _query_supplement_research({**shared, "supplement_names": args.get("names") or []}, user_id, db)
    if kind == "medication":
        return await _query_medication_research({**shared, "medication_names": args.get("names") or []}, user_id, db)
    if kind == "diagnosis":
        return await _query_diagnosis_research({**shared, "diagnosis_names": args.get("names") or []}, user_id, db)
    raise ValueError("kind must be supplement, medication, or diagnosis")

ENTITY_RESEARCH_HANDLERS = {
    "query_entity_research": _query_entity_research,
}
