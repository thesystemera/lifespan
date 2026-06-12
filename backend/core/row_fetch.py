import asyncio
from typing import Any

def fetch_tuples(result: Any) -> list[tuple]:
    return [tuple(row) for row in result.fetchall()]

async def fetch_all_tuples(result: Any) -> list[tuple]:
    return await asyncio.to_thread(fetch_tuples, result)