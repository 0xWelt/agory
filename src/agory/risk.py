"""Drive funding and liquidation from the same clock as incoming commands."""

import asyncio
import logging
from typing import TYPE_CHECKING

from agory import bands, caa
from agory.models import ExchangeError
from agory.swap import Funding
from agory.swap_prices import MAX_AGE, Premium


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.writer import CommandWriter


class RiskDriver:
    def __init__(self, ex: Exchange):
        self.ex = ex
        self.cursor = -1
        self.due = 0

    def step(self) -> None:
        store = self.ex.store
        now = store.clock()
        if now < self.due and store.sequence == self.cursor:
            return
        receipt = self.ex.tick()
        # A liquidation may have changed a previously visited account.
        self.cursor = receipt.first_seq - 1
        with store.transaction():
            due = [f.next_time for f in store.records(Funding)]
            if self.ex.next_reprice is not None:
                due.append(self.ex.next_reprice)
            if store.next_opening is not None:
                due.append(store.next_opening)
            due.extend(timer.deadline for timer in caa.active(self.ex))
            due.extend(
                p.time + MAX_AGE + 1 for p in store.records(Premium) if p.time + MAX_AGE >= now
            )
            self.due = min(due, default=now + MAX_AGE)

    async def run(self, stop: asyncio.Event, writer: CommandWriter) -> None:
        while not stop.is_set():
            wait = bands.STEP
            try:
                await writer.submit(self.step)
            except ExchangeError:
                logging.getLogger(__name__).exception('Risk calculation rolled back')
            else:
                if self.ex.next_reprice is not None:
                    wait = min(wait, max(1, self.ex.next_reprice - self.ex.store.clock()))
            if self.ex.store.next_opening is not None:
                wait = min(wait, max(1, self.ex.store.next_opening - self.ex.store.clock()))
            try:
                await asyncio.wait_for(stop.wait(), timeout=wait / 1000)
            except TimeoutError:
                pass
