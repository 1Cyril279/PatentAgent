"""Bounded offload, cancellation and optional diagnostics outside tool results."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
import os
import threading
import time

MAX_WORKERS = max(1, int(os.getenv("PATENTAGENT_MAX_TOOL_CONCURRENCY", "4")))
_pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="patentagent-cpu")
_slots = threading.BoundedSemaphore(MAX_WORKERS + 8)
_cancel = ContextVar("cpu_cancel", default=None)
observer = ContextVar("phase_observer", default=None)


class ResourceLimitError(ValueError):
    """Permanent for this request. Never ask the model to relax its filters."""


def checkpoint():
    flag = _cancel.get()
    if flag is not None and flag.is_set():
        raise asyncio.CancelledError()


@contextmanager
def phase(name):
    sink = observer.get()
    start = time.perf_counter()
    try:
        yield
    finally:
        if sink:
            sink(name, time.perf_counter() - start)


async def run_cpu(func, *args, **kwargs):
    """Reservations belong to concurrent futures, not their cancellable waiters."""
    if _cancel.get() is not None:
        checkpoint()
        return func(*args, **kwargs)
    with phase("admission"):
        accepted = _slots.acquire(False)
    if not accepted:
        raise ResourceLimitError("计算队列已满，请稍后重试")
    cancel = threading.Event()
    start = time.perf_counter()

    def work():
        _cancel.set(cancel)
        sink = observer.get()
        if sink:
            sink("pool_wait", time.perf_counter() - start)
        checkpoint()
        return func(*args, **kwargs)

    try:
        future = _pool.submit(copy_context().run, work)
    except BaseException:
        _slots.release()
        raise
    future.add_done_callback(lambda _: _slots.release())
    try:
        return await asyncio.wrap_future(future)
    except asyncio.CancelledError:
        cancel.set()
        future.cancel()
        raise

# Shared worker workspace (MiB), excluding the resident dataset and persistent indexes.
_workspace_lock = threading.Lock()
_workspace_limit = 2048
_workspace_in_use = 0.0


@contextmanager
def reserve_workspace(mib):
    global _workspace_in_use
    with _workspace_lock:
        if _workspace_in_use + mib > _workspace_limit:
            raise ResourceLimitError("并发计算内存预算不足，请等待其他任务完成后重试")
        _workspace_in_use += mib
    try:
        yield
    finally:
        with _workspace_lock:
            _workspace_in_use = max(0.0, _workspace_in_use - mib)
