import asyncio
import functools
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Callable

from core.config import get_settings

_pool: ProcessPoolExecutor | None = None


def start_process_pool() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        settings = get_settings()
        context = multiprocessing.get_context("spawn")
        _pool = ProcessPoolExecutor(
            max_workers=settings.CPU_PROCESS_WORKERS,
            mp_context=context,
        )
    return _pool


async def run_cpu_bound(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    return await loop.run_in_executor(start_process_pool(), call)


def shutdown_process_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
