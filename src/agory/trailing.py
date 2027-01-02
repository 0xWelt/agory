"""Last-trade trailing stops. An immutable revision records each change of extreme."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory.conditions import Trigger
from agory.models import UNIT, ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.models import Instrument


KIND = 'move_order_stop'
FIELDS = 'callbackRatio callbackSpread activePx'
type Row = dict[str, Any]


def update(item: Trigger, price: int, now: int) -> Trigger:
    """The first activating print counts as the first extreme, including gaps."""
    buy = item.side == 'buy'
    offset = item.spread or (price * item.ratio + UNIT - 1) // UNIT
    threshold = price + offset if buy else max(0, price - offset)
    return replace(item, extreme=price, threshold=threshold, rising=buy, updated=now)


def place(
    ex: Exchange, owner: str, market: Instrument, p: Row, pos: str, lever: int | str
) -> Trigger:
    if ('callbackRatio' in p) == ('callbackSpread' in p):
        raise ExchangeError('51000', 'Specify one trailing distance')
    ratio = fixed(p['callbackRatio']) if 'callbackRatio' in p else 0
    spread = fixed(p['callbackSpread']) if 'callbackSpread' in p else 0
    if ratio >= UNIT:
        raise ExchangeError('51257', 'Invalid callback ratio')
    activation = fixed(p['activePx']) if 'activePx' in p else 0
    qty = fixed(p.get('sz', ''))
    buy = p['side'] == 'buy'
    market.validate(activation or market.tick, market.minimum if buy and not market.swap else qty)
    if spread:
        market.validate(spread, market.minimum)
    latest = ex.trades(market.symbol, limit=1)
    if not latest:
        raise ExchangeError('51000', 'Missing last trade')
    current = ex.store.records(Trigger, owner=owner, active=True)
    if sum(o.kind == KIND for o in current) >= 50:
        raise ExchangeError('51260', 'Too many pending trailing stops')
    last = latest[0].price
    now = ex.store.clock()
    item = Trigger(
        str(ex.store.sequence + 1),
        owner,
        market.symbol,
        p['side'],
        qty,
        activation,
        0,
        last,
        activation > last,
        now,
        now,
        client=p.get('algoClOrdId', ''),
        tag=p.get('tag', ''),
        mode=p['tdMode'],
        pos_side=pos,
        leverage=lever,
        kind=KIND,
        ratio=ratio,
        spread=spread,
        activation=activation,
        reduce_only=pos == 'net' and p.get('reduceOnly', False),
    )
    return update(item, last, now) if activation in (0, last) else item


def fields(order: Trigger) -> Row:
    return {
        'callbackRatio': fmt(order.ratio) if order.ratio else '',
        'callbackSpread': fmt(order.spread) if order.spread else '',
        'activePx': fmt(order.activation) if order.activation else '',
        'moveTriggerPx': fmt(order.threshold) if order.extreme else '',
        'reduceOnly': 'true' if order.reduce_only else 'false',
        'tgtCcy': order.target or ('quote_ccy' if order.side == 'buy' else 'base_ccy')
        if order.mode == 'cash'
        else '',
        'triggerPx': '',
        'ordPx': '',
    }
