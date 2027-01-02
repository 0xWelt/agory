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


def open_pair(ex: Exchange, stop: Trigger, px: str, *, client: str = '') -> None:
    """Persist both IDs before matching, so immediate executions see their stop."""
    market = ex.instrument(stop.symbol)
    limit = price(market, px)
    bands.check(ex, market, stop.side, limit, False)
    account = ex.account(stop.owner)
    seq = ex.store.sequence + 2
    stop = replace(stop, linked_take=str(seq))
    ex.store.put(stop.id, stop, owner=stop.owner, symbol=stop.symbol)
    order = Order(
        str(seq),
        stop.owner,
        stop.symbol,
        stop.side,
        limit,
        stop.size,
        seq,
        stop.created,
        stop.created,
        client_id=client,
        mode=stop.mode,
        pos_side=stop.pos_side,
        reduce_only=True,
        stp=account.stp_mode,
        tag=stop.tag,
        tp_limit=True,
        linked_stop=stop.id,
    )
    ex._submit(market, order)


def withdraw(ex: Exchange, stop: Trigger, reason: str) -> None:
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
