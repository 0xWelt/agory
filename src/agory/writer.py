"""Bounded admission to the server's single trading command executor."""

import asyncio
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import partial
from threading import Lock
from typing import TYPE_CHECKING, Any, Self


if TYPE_CHECKING:
    from collections.abc import Callable

    from agory.journal import Journal

_MAX_GROUP = 8


@dataclass(slots=True)
class _Order[T]:
    work: Callable[[], T]
    reply: Future[T] = field(default_factory=Future)

    def run(self) -> Callable[[], None]:
        # Defer both a successful response and a rejection until COMMIT.
        try:
            return partial(self.reply.set_result, self.work())
        except sqlite3.Error:
            # A storage error can invalidate the outer transaction or a savepoint.
            raise
        except Exception as error:
            return partial(self.reply.set_exception, error)


class CommandWriter:
    """Admit commands in order without tying up the shared request thread pool."""

    def __init__(self, capacity: int = 64, *, journal: Journal | None = None):
        if capacity < 1:
            raise ValueError('Command capacity must be positive')
        self._slots = asyncio.BoundedSemaphore(capacity)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='agory-writer')
        self._closed = False
        self._journal = journal
        self._guard = Lock()
        self._tail: list[_Order[Any]] | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._closed = True
        # Lifespan must drain accepted writes before closing the journal.
        self._pool.shutdown()

    def _finished[T](self, job: asyncio.Future[T]) -> None:
        self._slots.release()
        if not job.cancelled():
            # The requesting client may have disconnected after admission.
            job.exception()

    def _commit(self, store: Journal, batch: list[_Order[Any]]) -> None:
        with self._guard:
            if self._tail is batch:
                self._tail = None
        try:
            if len(batch) == 1:
                replies = [batch[0].run()]
            else:
                with store.order_group():
                    replies = [order.run() for order in batch]
        except BaseException as error:
            for order in batch:
                order.reply.set_exception(error)
        else:
            for reply in replies:
                reply()

    def _schedule[T](self, work: Callable[[], T], store: Journal | None) -> asyncio.Future[T]:
        loop = asyncio.get_running_loop()
        with self._guard:
            if store is None:
                # A risk pass, administration or explicit batch is a FIFO barrier.
                self._tail = None
                return loop.run_in_executor(self._pool, work)
            order = _Order(work)
            # Append only until the worker starts. Never wait for a group to fill.
            if self._tail is None or len(self._tail) >= _MAX_GROUP:
                group = [order]
                self._pool.submit(copy_context().run, self._commit, store, group)
                self._tail = group
            else:
                self._tail.append(order)
            return asyncio.wrap_future(order.reply)

    async def submit[T, **P](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        return await self._dispatch(partial(fn, *args, **kwargs), None)

    async def order[T, **P](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        if self._journal is None:
            return await self.submit(fn, *args, **kwargs)
        return await self._dispatch(partial(fn, *args, **kwargs), self._journal)

    async def _dispatch[T](self, work: Callable[[], T], store: Journal | None) -> T:
        await self._slots.acquire()
        try:
            if self._closed:
                raise RuntimeError('Command writer is closed')
            job = self._schedule(partial(copy_context().run, work), store)
        except BaseException:
            self._slots.release()
            raise
        job.add_done_callback(self._finished)
        # Cancellation before admission drops the command. After admission it
        # must run once and retain its slot until it really finishes.
        return await asyncio.shield(job)
