from sqlalchemy.ext.asyncio import AsyncSession

from .chat_tracked import tracked_research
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
    return await tracked_research(
        args["kind"],
        {"names": args.get("names") or [], "auto_research": args.get("auto_research", False), "sort": args.get("sort", "name")},
        user_id, db,
    )

ENTITY_RESEARCH_HANDLERS = {
    "query_entity_research": _query_entity_research,
}