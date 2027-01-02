"""Standalone OKX conditional and one-cancels-the-other price instructions."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory import pending, take_profit
from agory.conditions import Stop, Trigger
from agory.models import ExchangeError, fixed, fmt
from agory.swap import Position, key
from agory.trigger import reference


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.models import Instrument

type Row = dict[str, Any]
KINDS = ('conditional', 'oco')
FIELDS = 'closeFraction cxlOnClosePos tpTriggerPx tpOrdPx tpTriggerPxType tpOrdKind slTriggerPx slOrdPx slTriggerPxType'
CHANGES = (
    'newTpTriggerPx newTpOrdPx newTpTriggerPxType newSlTriggerPx newSlOrdPx newSlTriggerPxType'
)
_DIRECTIONS = {
    'last': ('51277', '51278', '51279', '51280'),
    'mark': ('51300', '51302', '51303', '51304'),
    'index': ('51305', '51306', '51307', '51308'),
}


def _leg(ex: Exchange, market: Instrument, name: str, p: Row, *, buy: bool) -> Stop | None:
    trigger = p.get(name + 'TriggerPx', '')
    price = p.get(name + 'OrdPx', '')
    feed = p.get(name + 'TriggerPxType', 'last')
    if not trigger and not price and name + 'TriggerPxType' not in p:
        return None
    threshold = fixed(trigger)
    limit = 0 if price == '-1' else fixed(price)
    market.validate(threshold, market.minimum)
    if limit:
        market.validate(limit, market.minimum)
    _, ref = reference(ex, market, feed)
    rising = (name == 'sl') == buy
    if threshold != ref and (threshold > ref) != rising:
        code = _DIRECTIONS[feed][(0 if buy else 2) + int(name == 'sl')]
        raise ExchangeError(code, 'Trigger price is on the wrong side of the reference')
    return Stop(name, threshold, limit, feed, rising)


def legs(ex: Exchange, market: Instrument, p: Row) -> tuple[Stop, ...]:
    if p.get('tpOrdKind', 'condition') != 'condition':
        raise ExchangeError('51000', 'Invalid tpOrdKind')
    stop = _leg(ex, market, 'sl', p, buy=p['side'] == 'buy')
    if stop and p['ordType'] == 'conditional' and p.get('posSide', 'net') == 'net':
        return (stop,)
    take = _leg(ex, market, 'tp', p, buy=p['side'] == 'buy')
    if p['ordType'] == 'oco':
        if not take or not stop:
            raise ExchangeError('51000', 'OCO requires both TP and SL')
        return take, stop
    if take and stop:
        raise ExchangeError('51000', 'Use oco for two independent conditions')
    if stop:
        return (stop,)
    if take:
        return (take,)
    raise ExchangeError('51531', 'TP or SL is required')


def amount(market: Instrument, side: str, target: str, parts: tuple[Stop, ...], qty: int) -> None:
    spend = not market.swap and side == 'buy' and all(not leg.price for leg in parts)
    if target and (not spend or target not in ('base_ccy', 'quote_ccy')):
        raise ExchangeError('51000', 'Invalid tgtCcy')
    if not spend or target == 'base_ccy':
        market.validate(market.tick, qty)


def mode_for(ex: Exchange, owner: str, market: Instrument, p: Row) -> tuple[str, int | str]:
    if not market.swap:
        if (
            p.get('tdMode') != 'cash'
            or p.get('tradeQuoteCcy', market.quote) != market.quote
            or 'posSide' in p
            or 'reduceOnly' in p
        ):
            raise ExchangeError('51000', 'Invalid spot order')
        return '', 0
    mode = p.get('tdMode', '')
    pos = p.get('posSide', 'net')
    hedge = ex.position_mode(owner) == 'long_short_mode'
    valid = ('long', 'short') if hedge else ('net',)
    if mode not in ('cross', 'isolated') or pos not in valid or 'tradeQuoteCcy' in p:
        raise ExchangeError('51000', 'Invalid margin or position mode')
    if (
        p.get('reduceOnly')
        and p['ordType'] in KINDS
        and hedge
        and (p['side'] == 'buy') != (pos == 'short')
    ):
        raise ExchangeError('51170', 'Reduce-only order would increase the position')
    return pos, ex.leverage(owner, market.symbol, mode, pos)


def _close_size(
    ex: Exchange,
    market: Instrument,
    owner: str,
    p: Row,
    pos: str,
    parts: tuple[Stop, ...],
    current: list[Trigger],
) -> int:
    """Validate close-only linkage against the same leg used at activation."""
    full = 'closeFraction' in p
    linked = p.get('cxlOnClosePos', False)
    if not full and not linked:
        return fixed(p.get('sz', ''))
    if not market.swap:
        raise ExchangeError('51327' if full else '51000', 'Expected a perpetual instrument')
    if (linked or pos == 'net') and not p.get('reduceOnly'):
        raise ExchangeError('51328' if full else '51000', 'Expected reduceOnly')
    if full:
        if p['closeFraction'] != '1' or 'sz' in p:
            raise ExchangeError('51000', 'Expected closeFraction of 1 without sz')
        if any(leg.price for leg in parts):
            raise ExchangeError('51330', 'Full close requires market execution')
        if any(
            item.full_close and item.mode == p['tdMode'] and item.pos_side == pos
            for item in current
        ):
            raise ExchangeError('51088', 'Only one full-position TP/SL is allowed')
    position = ex.store.get(Position, key(owner, market.symbol, p['tdMode'], pos))
    if not position or not position.size:
        raise ExchangeError('51058', 'No position available for this algo order')
    if (position.size < 0) != (p['side'] == 'buy'):
        raise ExchangeError('51331' if full else '51170', 'Expected closing side')
    return abs(position.size) if full else fixed(p.get('sz', ''))


def place(ex: Exchange, owner: str, market: Instrument, p: Row, *, completing: str = '') -> Trigger:
    if p.keys() & {'triggerPx', 'triggerPxType', 'advanceOrdType', 'orderPx'}:
        raise ExchangeError('51000', 'Invalid stop parameters')
    if p.get('tpOrdKind') == 'limit':
        take_profit.price(market, p.get('tpOrdPx', ''))
        if p.get('ordType') != 'oco' or not p.get('slTriggerPx') or not p.get('slOrdPx'):
            raise ExchangeError('51095', 'An independent TP limit requires a linked SL')
        if not p.get('cxlOnClosePos'):
            raise ExchangeError('51096', 'A TP limit requires cxlOnClosePos')
        if 'closeFraction' in p:
            raise ExchangeError('51330', 'Full close requires market execution')
        # The limit is submitted to the book. Only the SL waits for a trigger.
        p = {k: v for k, v in p.items() if not k.startswith('tp')}
        p['ordType'] = 'conditional'
    pos, lever = mode_for(ex, owner, market, p)
    parts = legs(ex, market, p)
    current = ex.store.records(Trigger, owner=owner, symbol=market.symbol, active=True)
    qty = _close_size(ex, market, owner, p, pos, parts, current)
    target = p.get('tgtCcy', '')
    if target and p['ordType'] != 'conditional':
        raise ExchangeError('51000', 'Invalid tgtCcy')
    amount(market, p['side'], target, parts, qty)
    if sum(bool(item.stops) for item in current) >= 100:
        raise ExchangeError('51261', 'Too many pending stop orders')
    pending.admit(ex, owner, market.symbol, completing=completing)
    recent = ex.trades(market.symbol, limit=1)
    now = ex.store.clock()
    return Trigger(
        str(ex.store.sequence + 1),
        owner,
        market.symbol,
        p['side'],
        qty,
        0,
        0,
        recent[0].price if recent else 0,
        False,
        now,
        now,
        client=p.get('algoClOrdId', ''),
        tag=p.get('tag', ''),
        mode=p['tdMode'],
        pos_side=pos,
        leverage=lever,
        target=target,
        kind=p['ordType'],
        stops=parts,
        full_close='closeFraction' in p,
        cancel_on_close=p.get('cxlOnClosePos', False),
        reduce_only=p.get('reduceOnly', False),
    )


def target_currency(order: Trigger) -> str:
    if order.mode != 'cash' or not order.stops or any(part.price for part in order.stops):
        return ''
    return order.target or ('quote_ccy' if order.side == 'buy' else 'base_ccy')


def fields(order: Trigger) -> Row:
    out: Row = {}
    for side in ('tp', 'sl'):
        leg = next((item for item in order.stops if item.name == side), None)
        out[side + 'TriggerPx'] = fmt(leg.threshold) if leg else ''
        out[side + 'OrdPx'] = (fmt(leg.price) if leg.price else '-1') if leg else ''
        out[side + 'TriggerPxType'] = leg.feed if leg else ''
    return out


def _change(ex: Exchange, market: Instrument, old: Trigger, p: Row, name: str) -> Stop | None:
    prefix = 'new' + name.capitalize()
    previous = next((leg for leg in old.stops if leg.name == name), None)
    if not any(key.startswith(prefix) for key in p):
        return previous
    if '0' in (p.get(prefix + 'TriggerPx'), p.get(prefix + 'OrdPx')):
        return None
    values = fields(old)
    for suffix in ('TriggerPx', 'OrdPx', 'TriggerPxType'):
        if prefix + suffix in p:
            values[name + suffix] = p[prefix + suffix]
    if not values[name + 'TriggerPxType']:
        values[name + 'TriggerPxType'] = 'last'
    return _leg(ex, market, name, values, buy=old.side == 'buy')


def amend(ex: Exchange, old: Trigger, p: Row) -> Trigger:
    if p.keys() & {'newTriggerPx', 'newOrdPx', 'newTriggerPxType'}:
        raise ExchangeError('51000', 'Invalid stop amendment')
    if (old.linked_take or old.limit_group) and 'newSz' in p:
        raise ExchangeError('51090', 'Change the linked TP order size instead')
    if (old.linked_take or old.limit_group) and any(key.startswith('newTp') for key in p):
        raise ExchangeError('51098', 'This stop loss already has a linked TP limit')
    if old.full_close and 'newSz' in p:
        raise ExchangeError('51524', 'Cannot change size for a full position stop')
    if old.full_close and {'newTpOrdPx', 'newSlOrdPx'} & p.keys():
        raise ExchangeError('51523', 'Cannot change order price for a full position stop')
    if not p.keys() & set(CHANGES.split() + ['newSz']):
        raise ExchangeError('51500', 'Expected a new quantity or TP/SL')
    market = ex.instrument(old.symbol)
    parts = tuple(leg for name in ('tp', 'sl') if (leg := _change(ex, market, old, p, name)))
    if not parts:
        raise ExchangeError('51531', 'TP or SL is required')
    if len(parts) > 1 and old.kind == 'conditional':
        raise ExchangeError('51526', 'Cannot add a second condition')
    qty = fixed(p['newSz']) if 'newSz' in p else old.size
    target = old.target if all(not leg.price for leg in parts) else ''
    amount(market, old.side, target, parts, qty)
    return replace(
        old,
        stops=parts,
        size=qty,
        updated=ex.store.clock(),
        request=p.get('reqId', ''),
        amendment='0',
    )
