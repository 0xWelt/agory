"""Bounded admission to the server's single trading command executor."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from typing import TYPE_CHECKING, Self


if TYPE_CHECKING:
    from collections.abc import Callable


class CommandWriter:
    """Admit commands in order without tying up the shared request thread pool."""

    def __init__(self, capacity: int = 64):
        if capacity < 1:
            raise ValueError('Command capacity must be positive')
        self._slots = asyncio.BoundedSemaphore(capacity)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='agory-writer')
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._closed = True
        # Lifespan must drain accepted writes before closing the journal.
        self._pool.shutdown()

    def _finished(self, job: asyncio.Future[object]) -> None:
        self._slots.release()
        if not job.cancelled():
            # The requesting client may have disconnected after admission.
            job.exception()

    async def submit[T, **P](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        await self._slots.acquire()
        try:
            if self._closed:
                raise RuntimeError('Command writer is closed')
            work = partial(fn, *args, **kwargs)
            job = asyncio.get_running_loop().run_in_executor(self._pool, copy_context().run, work)
        except BaseException:
            self._slots.release()
            raise
        job.add_done_callback(self._finished)
        # Cancellation before admission drops the command. After admission it
        # must run once and retain its slot until it really finishes.
        return await asyncio.shield(job)
