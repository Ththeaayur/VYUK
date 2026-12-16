"""Executor boundary for sync tools on async loops
(fifth audit F03, Phase 2).

The Groq brain runs on an async event loop, but the tool
registry's dispatch is synchronous. Calling it directly from
the loop blocks every concurrent task (heartbeat, progress,
cancel) for the tool's whole duration. run_blocking() makes
the boundary explicit: sync tool work runs in the loop's
default executor, and the awaiting coroutine stays
responsive.

Cancellation policy (pinned by tests): cancelling the
awaiting coroutine propagates CancelledError — a
BaseException, so no except-Exception handler on the turn
path can swallow it — and its result is DISCARDED, never
applied after the turn moved on. The worker thread cannot be
killed, but callers may pass a cooperative cancellation token
so token-aware work can stop at safe points; token-unaware
work may still run to completion.

Concurrency bound: the Groq tool loop dispatches one tool
at a time, so at most one run_blocking call is in flight
per turn — the bound is the loop's own sequential shape,
stated here so a future parallel dispatch knows it must
add an explicit semaphore rather than assuming one.
Callers whose cancelled work must not overlap the next
dispatch pass serialize_key: the worker holds that key's
lock for the whole call, so a successor queued behind a
cancelled-but-still-running call starts only after it
finishes, and a successor cancelled while queued behind
the lock never runs at all. The waiter stays responsive
to cancellation either way.

Stdlib-only.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from typing import Any, Callable, TypeVar

T = TypeVar("T")

LOCAL_TOOL_SERIALIZE_KEY = "local-tool-dispatch"

_SERIAL_LOCKS = {}
_SERIAL_LOCKS_GUARD = threading.Lock()


def _serial_lock(key):
    with _SERIAL_LOCKS_GUARD:
        lock = _SERIAL_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SERIAL_LOCKS[key] = lock
        return lock


async def _run_serialized(loop, invoke, serialize_key):
    if serialize_key is None:
        return await loop.run_in_executor(None, invoke)
    lock = _serial_lock(serialize_key)
    abandoned = threading.Event()

    def worker():
        with lock:
            if abandoned.is_set():
                return None
            return invoke()

    try:
        return await loop.run_in_executor(None, worker)
    except asyncio.CancelledError:
        abandoned.set()
        raise


async def run_blocking(func: Callable[..., T], *args: Any,
                       serialize_key: Any = None,
                       **kwargs: Any) -> T:
    """Run a sync callable on the running loop's default
    executor and await its result. Cancellation of the waiter
    propagates CancelledError; the worker thread cannot be
    killed and its result is discarded (never applied late).
    A caller may use a cooperative token to stop token-aware
    work early."""
    loop = asyncio.get_running_loop()
    return await _run_serialized(
        loop, lambda: func(*args, **kwargs), serialize_key)


async def run_blocking_in_context(func: Callable[..., T], *args: Any,
                                  serialize_key: Any = None,
                                  **kwargs: Any) -> T:
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await _run_serialized(
        loop, lambda: ctx.run(func, *args, **kwargs), serialize_key)
