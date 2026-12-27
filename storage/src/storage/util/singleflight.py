"""Coalesce concurrent identical async reads within one process."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Hashable

MAX_INFLIGHT = 1024

_inflight: dict[Hashable, asyncio.Future] = {}


def _drop(key: Hashable, task: asyncio.Future) -> None:
    if _inflight.get(key) is task:
        _inflight.pop(key, None)


async def coalesce(key: Hashable, coro_factory: Callable[[], Awaitable[Any]]) -> Any:
    """Run one in-flight call per key; failures propagate and are not cached."""
    if len(_inflight) >= MAX_INFLIGHT:
        return await coro_factory()
    task = _inflight.get(key)
    if task is None:
        task = asyncio.ensure_future(coro_factory())
        _inflight[key] = task
        # The done callback is registered before any shield waiter, so the entry
        # is removed before awaiting callers resume and a later call never reuses
        # the completed task/result. Keep this registration order.
        task.add_done_callback(lambda finished, key=key: _drop(key, finished))
    return await asyncio.shield(task)
