"""Perpetual chase orders maintain a single post-only child on the same side."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory import bands
from agory.book import Order
from agory.conditions import Chase, Trigger
from agory.models import UNIT, ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from agory.book import OrderBook
    from agory.exchange import Exchange
    from agory.models import Instrument

KIND = 'chase'
SOURCE = '34'
STEP = 1000
FIELDS = 'chaseType chaseVal maxChaseType maxChaseVal'
CHANGES = 'newChaseVal newMaxChaseVal'
UNITS = ('distance', 'ratio')


def parse(p: dict[str, Any]) -> Chase:
    unit = p.get('chaseType', 'distance')
    maximum_unit = p.get('maxChaseType', '')
    if (
        unit not in UNITS
        or ('maxChaseType' in p) != ('maxChaseVal' in p)
        or ('maxChaseType' in p and maximum_unit not in UNITS)
    ):
        raise ExchangeError('51000', 'Invalid chase parameters')
    offset = fixed(p.get('chaseVal', '0'), zero=True)
    maximum = fixed(p['maxChaseVal']) if maximum_unit else 0
    return Chase(unit, offset, maximum_unit, maximum)


def _best(book: OrderBook, side: str, exclude: str = '') -> int:
    quotes = book.bids if side == 'buy' else book.asks
    for level in quotes.prices:
        orders = quotes.levels[level].orders
        if len(orders) > 1 or exclude not in orders:
            return abs(level)
    return 0


def _price(settings: Chase, side: str, reference: int, tick: int) -> int:
    # Round away from the opposite side. Do not round a ratio to cash first.
    distance = settings.offset * (reference if settings.unit == 'ratio' else UNIT)
    ticks = -(-distance // (tick * UNIT))
    return reference + (-ticks if side == 'buy' else ticks) * tick


def _past_limit(settings: Chase, reference: int) -> bool:
    if not settings.maximum:
        return False
    difference = abs(reference - settings.initial)
    if settings.maximum_unit == 'ratio':
        return difference * UNIT >= settings.initial * settings.maximum
    return difference >= settings.maximum


def place(
    ex: Exchange,
    owner: str,
    market: Instrument,
    p: dict[str, Any],
    position: str,
    leverage: int | str,
) -> Trigger:
    if not market.swap or p.keys() - set(
        ('instId tdMode ordType side posSide sz tag algoClOrdId reduceOnly ' + FIELDS).split()
    ):
        raise ExchangeError('51000', 'Invalid chase order')
    settings = parse(p)
    side = p['side']
    reducing = (
        p.get('reduceOnly', False)
        if position == 'net'
        else (side == 'buy') == (position == 'short')
    )
    qty = fixed(p.get('sz', ''))
    reference = _best(ex.store.book(market.symbol), side)
    if not reference:
        raise ExchangeError('51109', 'No available offers.')
    px = _price(settings, side, reference, market.tick)
    market.validate(px, qty)
    bands.check(ex, market, side, px, False)
    seq = ex.store.sequence + 1
    now = ex.store.clock()
    trades = ex.trades(market.symbol, limit=1)
    algo = Trigger(
        str(seq),
        owner,
        market.symbol,
        side,
        qty,
        0,
        px,
        trades[0].price if trades else 0,
        False,
        now,
        now,
        client=p.get('algoClOrdId', ''),
        tag=p.get('tag', ''),
        child=str(seq + 1),
        submitted=qty,
        mode=p['tdMode'],
        pos_side=position,
        leverage=leverage,
        kind=KIND,
        reduce_only=reducing,
        chase=replace(settings, initial=px),
    )
    # Save the link first. A rejection rolls both records back together.
    ex.store.put(algo.id, algo, owner=owner, symbol=market.symbol)
    account = ex.account(owner)
    child = Order(
        algo.child,
        owner,
        market.symbol,
        side,
        px,
        qty,
        seq + 1,
        now,
        now,
        kind='post_only',
        mode=algo.mode,
        pos_side=position,
        reduce_only=reducing,
        tag=algo.tag,
        source=SOURCE,
        algo_id=algo.id,
        algo_client=algo.client,
        stp=account.stp_mode,
        master=account.master,
    )
    ex._submit(market, child)
    return algo


def on_child(ex: Exchange, order: Order) -> None:
    parent = ex.store.get(Trigger, order.algo_id)
    if not parent or parent.state != 'live' or parent.child != order.id:
        return
    state = 'live' if order.active else 'effective' if order.state == 'filled' else 'canceled'
    updated = replace(parent, price=order.price, state=state, updated=order.updated)
    if updated != parent:
        ex.store.put(
            parent.id, updated, owner=order.owner, symbol=order.symbol, active=order.active
        )


def _one(items: object, fields: str) -> dict[str, str]:
    if (
        not isinstance(items, list)
        or len(items) != 1
        or not isinstance(items[0], dict)
        or items[0].keys() - set(fields.split())
        or any(not isinstance(item, str) for item in items[0].values())
    ):
        raise ExchangeError('51000', 'Invalid advChaseParams')
    return items[0]


def nested(p: dict[str, Any], market: Instrument) -> Chase | None:
    if p.get('advanceOrdType') != KIND:
        if 'advChaseParams' in p:
            raise ExchangeError('51000', 'Unexpected advChaseParams')
        return None
    if p.get('ordType') != 'trigger' or not market.swap or 'orderPx' in p:
        raise ExchangeError('51000', 'Expected a perpetual trigger without orderPx')
    return parse(_one(p.get('advChaseParams'), FIELDS))


def amend(old: Trigger, p: dict[str, Any]) -> Chase | None:
    settings = old.chase
    if settings is not None and 'newOrdPx' in p:
        raise ExchangeError('51000', 'A chase order has no fixed price')
    if 'advChaseParams' not in p:
        return settings
    changes = _one(p['advChaseParams'], CHANGES)
    if not settings or not changes:
        raise ExchangeError('51000', 'Cannot amend chase parameters')
    if 'newChaseVal' in changes:
        value = fixed(changes['newChaseVal'], zero=True)
        if bool(value) != bool(settings.offset):
            raise ExchangeError('51000', 'Cannot switch the chase price mode')
        settings = replace(settings, offset=value)
    if 'newMaxChaseVal' in changes:
        if not settings.maximum_unit:
            raise ExchangeError('51000', 'Maximum chase distance was not enabled')
        settings = replace(settings, maximum=fixed(changes['newMaxChaseVal']))
    return settings


def parameters(settings: Chase) -> dict[str, str]:
    return {
        'chaseType': settings.unit,
        'chaseVal': fmt(settings.offset),
        'maxChaseType': settings.maximum_unit,
        'maxChaseVal': fmt(settings.maximum) if settings.maximum else '',
    }


def spawn(ex: Exchange, market: Instrument, order: Trigger) -> Trigger:
    assert order.chase
    values: dict[str, Any] = {
        'side': order.side,
        'tdMode': order.mode,
        'sz': fmt(order.size),
        'tag': order.tag,
        **{k: v for k, v in parameters(order.chase).items() if v},
    }
    lever = ex.leverage(order.owner, market.symbol, order.mode, order.pos_side)
    return place(ex, order.owner, market, values, order.pos_side, lever)


def fields(order: Trigger) -> dict[str, str]:
    settings = order.chase
    assert settings
    return {
        **parameters(settings),
        'triggerPx': '',
        'triggerPxType': '',
        'ordPx': '',
        'reduceOnly': 'true' if order.reduce_only else 'false',
    }


def follow(
    ex: Exchange, market: Instrument, now: int, previous: int, book: OrderBook
) -> int | None:
    due = None
    for child in sorted(book.chases.values(), key=lambda item: item.priority):
        slot = child.created + max(0, (now - child.created) // STEP) * STEP
        due = slot + STEP if due is None else min(due, slot + STEP)
        if slot <= max(previous, child.created):
            continue
        order = ex.get_order(child.owner, child.id)
        if not order.active:
            continue
        parent = ex.store.get(Trigger, order.algo_id)
        if not parent or not parent.chase or parent.state != 'live':
            continue
        reference = _best(book, order.side, order.id)
        if not reference:
            continue
        if _past_limit(parent.chase, reference):
            ex._cancel(order, 'chase_limit')
            continue
        px = _price(parent.chase, order.side, reference, market.tick)
        if px > 0 and px != order.price:
            ex._reprice(market, order, px, now)
    return due
