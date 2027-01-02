"""Validation and price linkage for multiple take profits on one perpetual entry."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory.conditions import Trigger
from agory.models import UNIT, ExchangeError, fixed
from agory.protection import ratio


if TYPE_CHECKING:
    from agory.book import Attachment, Order
    from agory.exchange import Exchange
    from agory.models import Instrument


def check(market: Instrument, order: Order, items: tuple[Attachment, ...]) -> None:
    rows = [dict(item.fields) for item in items]
    if len(rows) < 2:
        if rows and rows[0].get('amendPxOnTriggerType') == '1':
            raise ExchangeError('51085', 'Expected multiple take profits for cost-price SL')
        if rows and {'sz', 'amendPxOnTriggerType'} & rows[0].keys():
            raise ExchangeError('51000', 'Expected a split instruction')
        return
    if not market.swap:
        raise ExchangeError('51077', 'Split take profits require a perpetual')
    tp = [
        row
        for row in rows
        if 'tpTriggerPx' in row or 'tpTriggerRatio' in row or row.get('tpOrdKind') == 'limit'
    ]
    sl = [row for row in rows if 'slTriggerPx' in row or 'slTriggerRatio' in row]
    if any(row in sl for row in tp):
        raise ExchangeError('51076', 'Separate take profit and stop loss instructions')
    if len(sl) > 1:
        raise ExchangeError('51084', 'At most one split stop loss')
    if len(tp) > 10:
        raise ExchangeError('51079', 'At most ten take profits')
    if any(row.get('amendPxOnTriggerType', '0') not in ('0', '1') or 'sz' in row for row in sl):
        raise ExchangeError('51000', 'Invalid stop loss parameters')
    if len(tp) < 2 and sl and sl[0].get('amendPxOnTriggerType') == '1':
        raise ExchangeError('51085', 'Expected at least two take profits')
    if len(tp) < 2 or len(tp) + len(sl) != len(rows):
        raise ExchangeError('51000', 'Expected multiple take profits')
    _prices(tp)
    _sizes(market, order, tp)


def _sizes(market: Instrument, order: Order, tp: list[dict[str, str]]) -> None:
    total = 0
    for row in tp:
        if not row.get('sz'):
            raise ExchangeError('51089', 'Missing take profit size')
        if 'amendPxOnTriggerType' in row:
            raise ExchangeError('51000', 'Only the SL can move to cost price')
        quantity = fixed(row['sz'])
        market.validate(market.tick, quantity)
        total += quantity
    if total != order.size:
        raise ExchangeError('51083', 'TP quantities must add up to the entry size')


def _prices(rows: list[dict[str, str]]) -> None:
    if len({r.get('tpTriggerPxType', 'last') for r in rows}) != 1:
        raise ExchangeError('51080', 'Use one price source for all take profits')
    if len({r.get('tpOrdKind', 'condition') for r in rows}) != 1:
        raise ExchangeError('51091', 'Use one kind of take profit')
    if rows[0].get('tpOrdKind') == 'limit':
        if any(r.get('tpOrdPx') == '-1' for r in rows):
            raise ExchangeError('51093', 'A TP limit cannot use the market price')
        if len({fixed(r.get('tpOrdPx', '')) for r in rows}) != len(rows):
            raise ExchangeError('51092', 'TP limit prices must be different')
        return
    levels = {
        ('px', fixed(r['tpTriggerPx']))
        if 'tpTriggerPx' in r
        else ('ratio', ratio(r['tpTriggerRatio']))
        for r in rows
    }
    if len(levels) != len(rows):
        raise ExchangeError('51081', 'Duplicate trigger price')
    if any(r.get('tpOrdPx') != '-1' for r in rows):
        raise ExchangeError('51082', 'Split trigger orders require market execution')


def protect(strategy: Trigger, order: Order, params: dict[str, str]) -> Trigger:
    return replace(
        strategy,
        group=order.id,
        limit_group=any(('tpOrdKind', 'limit') in item.fields for item in order.attachments),
        entry_price=order.value * UNIT // order.filled,
        cost_stop=params.get('amendPxOnTriggerType') == '1',
        cancel_on_close=True,
    )


def filled(ex: Exchange, order: Order, qty: int) -> None:
    """A split TP fill consumes only this entry's protective quantity."""
    for item in ex.store.records(Trigger, owner=order.owner, symbol=order.symbol, active=True):
        if item.group != order.tp_group or not item.limit_group:
            continue
        remaining = item.size - qty
        move = item.cost_stop and not item.moved and remaining > 0
        changed = replace(
            item,
            size=remaining if remaining > 0 else item.size,
            state='live' if remaining > 0 else 'canceled',
            updated=ex.store.clock(),
            request='',
            amendment='',
            moved=item.moved or move,
            stops=(replace(item.stops[0], threshold=item.entry_price),) if move else item.stops,
        )
        ex.store.put(
            changed.id, changed, owner=changed.owner, symbol=changed.symbol, active=changed.active
        )
        return


def move_stop(ex: Exchange, activated: Trigger) -> None:
    """The first TP activation resets its own group's cost-price SL once."""
    orders = ex.store.records(Trigger, owner=activated.owner, symbol=activated.symbol, active=True)
    for pending in orders:
        if pending.group != activated.group or not pending.cost_stop or pending.moved:
            continue
        stop = pending.stops[0]
        at_cost = replace(stop, threshold=pending.entry_price)
        changed = replace(
            pending,
            stops=(at_cost,),
            updated=ex.store.clock(),
            moved=True,
            request='',
            amendment='',
        )
        ex.store.put(changed.id, changed, owner=changed.owner, symbol=changed.symbol)
