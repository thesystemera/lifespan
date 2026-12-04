import asyncio
from collections.abc import Coroutine
from typing import Any

_tasks: set[asyncio.Task] = set()

def spawn(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task:
    task = asyncio.create_task(coro, name=name)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task

async def cancel_background_tasks(timeout: float = 5.0) -> None:
    pending = [task for task in _tasks if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.wait(pending, timeout=timeout)
