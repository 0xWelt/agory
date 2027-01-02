"""Resting perpetual take profits and their independently addressable stop loss."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory import bands
from agory.book import Order
from agory.conditions import Trigger
from agory.models import ExchangeError, fixed


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.models import Instrument


def price(market: Instrument, px: str) -> int:
    if not market.swap:
        raise ExchangeError('51094', 'TP limit orders require a perpetual')
    if px == '-1':
        raise ExchangeError('51093', 'A TP limit order cannot use the market price')
    value = fixed(px)
    market.validate(value, market.minimum)
    return value


def submit(
    ex: Exchange,
    parent: Trigger | Order,
    px: str,
    *,
    stop: Trigger | None = None,
    client: str = '',
    part: int = 0,
) -> None:
    """Persist both IDs before matching, so immediate executions see their stop."""
    if isinstance(parent, Order):
        side = 'sell' if parent.buying else 'buy'
        qty = part or parent.filled
        if client and (existing := ex.store.client_order(parent.owner, client)) and existing.active:
            raise ExchangeError('51016', 'Client ID already in use')
    else:
        stop, side, qty = parent, parent.side, parent.size
    market = ex.instrument(parent.symbol)
    limit = price(market, px)
    bands.check(ex, market, side, limit, False)
    account = ex.account(parent.owner)
    seq = ex.store.sequence + (2 if stop else 1)
    if stop:
        stop = replace(stop, linked_take=str(seq))
        ex.store.put(stop.id, stop, owner=stop.owner, symbol=stop.symbol)
    now = ex.store.clock()
    order = Order(
        str(seq),
        parent.owner,
        parent.symbol,
        side,
        limit,
        qty,
        seq,
        now,
        now,
        client_id=client,
        mode=parent.mode,
        pos_side=parent.pos_side,
        reduce_only=True,
        stp=account.stp_mode,
        master=account.master,
        tag=parent.tag,
        tp_limit=True,
        tp_group=parent.id if part else '',
        linked_stop=stop.id if stop else '',
    )
    ex._submit(market, order)


def withdraw(ex: Exchange, stop: Trigger, reason: str) -> None:
    if stop.limit_group:
        for order in ex.orders(stop.owner, stop.symbol):
            if order.tp_group == stop.group:
                ex._cancel(order, reason)
        return
    take = ex.get_order(stop.owner, stop.linked_take, symbol=stop.symbol)
    if take.active:
        ex._cancel(take, reason)


def on_take(ex: Exchange, order: Order) -> None:
    # A stop withdrawing its own take is already being finalized by the caller.
    if order.reason in ('sl_triggered', 'sl_canceled'):
        return
    stop = ex.store.get(Trigger, order.linked_stop)
    if not stop or not stop.active or (order.active and order.remaining == stop.size):
        return
    updated = replace(
        stop,
        state='live' if order.active else 'canceled',
        size=order.remaining if order.active else stop.size,
        updated=order.updated,
        request='',
        amendment='',
    )
    ex.store.put(
        updated.id, updated, owner=updated.owner, symbol=updated.symbol, active=updated.active
    )
