BOSS_SCHEMAS = [
    {
        "name": "complete_boss_task",
        "cost": "low",
        "description": "Mark the current Boss task as complete to let the routing brain resume. Call when you have fully addressed the [Boss] request.",
        "parameters": {
            "type": "object",
            "properties": {
                "outcome": {
                    "type": "string",
                    "enum": ["success", "partial", "blocked"],
                    "description": "success = fully done. partial = done but there is more to do later. blocked = could not proceed.",
                },
                "summary": {
                    "type": "string",
                    "description": "One-line summary of what was accomplished for the Boss.",
                },
                "notes": {
                    "type": "string",
                    "description": "Follow-up needed, blocking reason, or anything the Boss should know.",
                },
            },
            "required": ["outcome"],
        },
    },
]


async def _boss_task_complete(args: dict, _user_id: str, _db) -> dict:
    return {
        "outcome": args.get("outcome", "success"),
        "summary": args.get("summary", ""),
        "notes": args.get("notes", ""),
    }


BOSS_HANDLERS = {
    "complete_boss_task": _boss_task_complete,
}
