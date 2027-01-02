"""Admission delay for opt-in RPI order instructions on one local service."""

import asyncio
from asyncio import sleep
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agory.models import ExchangeError
from agory.trading import order_result


if TYPE_CHECKING:
    from collections.abc import Callable

    from agory.identity import Identity, Principal
    from agory.writer import CommandWriter

type Row = dict[str, Any]
type Key = tuple[str, str, str, str]


@dataclass(slots=True)
class _Ticket:
    actor: Principal
    deadline: int | None
    keys: set[Key]
    run: Callable[[], Row]
    done: Future[Row] = field(default_factory=Future)


class SpeedBump:
    """Reserve identities on the writer. Only the timer runs outside it."""

    def __init__(self, auth: Identity, writer: CommandWriter, tasks: asyncio.TaskGroup):
        self.auth = auth
        self.writer = writer
        self.tasks = tasks
        self.loop = asyncio.get_running_loop()
        self.keys: set[Key] = set()
        self.used = 0
        self.capacity = 64

    def check(self, owner: str, action: str, p: dict[str, str]) -> None:
        if not self.keys:
            return
        name = 'ordId' if p.get('ordId') else 'clOrdId'
        value = p.get(name)
        if not value:
            return
        if action == 'order' and (owner, '', name, value) in self.keys:
            raise ExchangeError('51016', 'Client ID already in use')
        if (owner, p['instId'], name, value) in self.keys:
            if action == 'cancel-order':
                raise ExchangeError('54048', 'Cannot cancel an order in speed bump')
            if action == 'amend-order':
                raise ExchangeError('54047', 'Cannot amend an order in speed bump')

    def reserve(self, delay_ms: int, ticket: _Ticket) -> None:
        if self.used >= self.capacity:
            raise ExchangeError('54049', 'RPI is busy. Set rpiTakerAccess to false to proceed')
        self.used += 1
        self.keys.update(ticket.keys)
        # The service owns accepted orders, including after client disconnect.
        self.loop.call_soon_threadsafe(self._start, delay_ms, ticket)

    def _start(self, delay_ms: int, ticket: _Ticket) -> None:
        self.tasks.create_task(self._deliver(delay_ms, ticket))

    async def _deliver(self, delay_ms: int, ticket: _Ticket) -> None:
        try:
            await sleep(delay_ms / 1000)
            result = await self.writer.submit(self._dispatch, ticket)
        except Exception as exc:
            ticket.done.set_exception(exc)
        else:
            ticket.done.set_result(result)

    def _dispatch(self, ticket: _Ticket) -> Row:
        with self.auth.store.lock:
            self.used -= 1
            self.keys.difference_update(ticket.keys)
            current = self.auth.active_key(ticket.actor.key)
            if current.owner != ticket.actor.owner or not current.trade:
                raise ExchangeError('50120', 'Trading permission required')
            if ticket.deadline is not None and ticket.deadline < self.auth.store.clock():
                raise ExchangeError('50037', 'Order expired')
            return ticket.run()


class Admission:
    """One request, with independently admitted rows and ordered receipts."""

    def __init__(self, queue: SpeedBump, actor: Principal, deadline: object):
        self.queue = queue
        self.actor = actor
        self.deadline = int(deadline) if isinstance(deadline, str) else None
        self.waiting: list[tuple[Row, Future[Row]]] = []

    @classmethod
    def for_order(
        cls, queue: SpeedBump, actor: Principal, deadline: object, payload: object
    ) -> Admission | None:
        if (
            not queue.used
            and isinstance(payload, dict)
            and payload.get('rpiTakerAccess') is not True
        ):
            return None
        return cls(queue, actor, deadline)

    def hold(
        self,
        action: str,
        p: dict[str, str],
        row: Row,
        execute: Callable[[str], Row],
    ) -> bool:
        owner, symbol = self.actor.owner, p['instId']
        self.queue.check(owner, action, p)
        if p.get('rpiTakerAccess') != 'true':
            return False
        ex = self.queue.auth.ex
        policy = ex.instrument(symbol).rpi
        if not policy or not policy.delay_ms or owner in policy.excluded:
            return False
        oid, client = '', p.get('clOrdId', '')
        if action == 'amend-order':
            # Resolve once. A fill followed by client-ID reuse during the
            # delay must never redirect an amendment to another order.
            if not (p.get('ordId') or client):
                return False
            order = ex.get_order(owner, p.get('ordId', ''), client_id=client, symbol=symbol)
            if not order.active:
                return False
            oid, client = order.id, order.client_id
            row.update(ordId=oid, clOrdId=client)
        elif client:
            existing = ex.store.client_order(owner, client)
            if existing and existing.active:
                raise ExchangeError('51016', 'Client ID already in use')
        keys = {
            (owner, symbol, name, value)
            for name, value in (('ordId', oid), ('clOrdId', client))
            if value
        }
        if client:
            # clOrdId uniqueness for live orders spans all markets of one owner.
            keys.add((owner, '', 'clOrdId', client))
        ticket = _Ticket(self.actor, self.deadline, keys, lambda: execute(oid))
        self.queue.reserve(policy.delay_ms, ticket)
        self.waiting.append((row, ticket.done))
        return True

    def ready(self) -> bool:
        return all(job.done() for _, job in self.waiting)

    async def wait(self) -> None:
        # A disconnect cannot cancel admitted tickets or leak an exception.
        await asyncio.shield(
            asyncio.gather(
                *(asyncio.wrap_future(job) for _, job in self.waiting),
                return_exceptions=True,
            )
        )

    def finish(self, frame: Row) -> None:
        for target, job in self.waiting:
            try:
                target.update(job.result())
            except ExchangeError as exc:
                if len(frame['data']) == 1:
                    frame.update(code=exc.code, msg=str(exc), data=[])
                    return
                target.update(sCode=exc.code, sMsg=str(exc))
        frame.update(order_result(frame['data']))
