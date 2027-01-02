"""Atomic, same-master transfers of linear perpetual exposure, outside the public book."""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agory import bands, rollups, subaccounts, swap
from agory.book import Order, Plan
from agory.history import DAY
from agory.models import Account, ExchangeError, Fill, MoveContext, Trade
from agory.swap import CCY, Position
from agory.swap_prices import PricePoint


if TYPE_CHECKING:
    from agory import Exchange
    from agory.models import Instrument


MINUTE = 60_000
WINDOW = 60
DAILY = 15
MAX_LEGS = 30
CLIENT = re.compile('[a-zA-Z0-9]{1,32}')


@dataclass(frozen=True, slots=True)
class Leg:
    position_id: str
    side: str
    size: int
    mode: str = 'cross'
    pos_side: str = ''
    currency: str = ''


@dataclass(frozen=True, slots=True)
class Moved:
    leg: Leg
    symbol: str
    price: int
    trade_id: str


@dataclass(frozen=True, slots=True)
class PositionTransfer:
    id: str
    client: str
    time: int
    source: str
    destination: str
    legs: tuple[Moved, ...]


def require_master(ex: Exchange, owner: str) -> None:
    subaccounts.master_only(ex, owner)
    if ex.vip_tier(owner) < 6:
        raise ExchangeError('50030', "You don't have permission to use this API endpoint")


def _account(ex: Exchange, owner: str, alias: str) -> str:
    name = owner if alias == '0' else alias
    account = ex.store.get(Account, name)
    if not account or (alias != '0' and account.master != owner):
        raise ExchangeError('70060', 'Source and destination must be under the same main account.')
    if not account.enabled:
        raise ExchangeError('59508', f'The sub account of {name} is suspended.')
    if account.level == '1':
        raise ExchangeError('70066', "Moving positions isn't supported in spot mode.")
    return name


def _quota(ex: Exchange, master: str, source: str, now: int) -> None:
    recent = ex.store.records(PositionTransfer, owner=master, symbol=source, limit=DAILY)
    if len(recent) == DAILY and recent[-1].time > now - DAY:
        raise ExchangeError(
            '70062',
            f'{source} has reached the maximum number of position transfers allowed per day.',
        )


def move_price(ex: Exchange, market: Instrument, now: int) -> int:
    """Use every closed minute exactly once, without filling missing candles."""
    end = now // MINUTE * MINUTE
    start = end - WINDOW * MINUTE
    series = rollups.candles(ex.store, PricePoint, market.symbol, '1m', start - 1, end)
    # Rollups preserve commit order, so a clock rollback can repeat a
    # minute and mask a missing one even when there are exactly 60 bars.
    missing = set(range(start, end, MINUTE))
    total = 0
    for minute, _, bar in series:
        if minute not in missing:
            raise ExchangeError('70065', 'Could not determine the execution price.')
        missing.remove(minute)
        total += bar.close
    if missing:
        raise ExchangeError('70065', 'Could not determine the execution price.')
    # Local matches settle on the instrument grid. Round the TWAP only once.
    denominator = WINDOW * market.tick
    price = (total + denominator // 2) // denominator * market.tick
    if not price:
        raise ExchangeError('70065', 'Could not determine the execution price.')
    for side in ('buy', 'sell'):
        bands.check(ex, market, side, price, False)
    return price


def _target_leg(ex: Exchange, account: str, leg: Leg) -> Leg:
    if leg.mode not in ('cross', 'isolated') or (
        leg.currency and (leg.currency != CCY or leg.mode != 'cross')
    ):
        raise ExchangeError('51000', 'Invalid destination margin configuration')
    if ex.position_mode(account) == 'net_mode':
        if leg.pos_side not in ('', 'net'):
            raise ExchangeError('51000', 'Incorrect type of posSide')
        return replace(leg, pos_side='net')
    if leg.pos_side not in ('', 'long', 'short'):
        raise ExchangeError('51000', 'Incorrect type of posSide')
    return replace(leg, pos_side=leg.pos_side or ('long' if leg.side == 'sell' else 'short'))


def _post(ex: Exchange, market: Instrument, trade: Trade, order: Order) -> None:
    """Reuse risk and journal postings without placing an order or observing a print."""
    held = swap.reserve(ex, market, order, Plan(()))
    closing = swap.closing(swap.position(ex, held), held)
    paid = swap.settle_side(ex, market, held, trade, 0)
    if closing:
        subtype = '329' if order.buying else '328'
    else:
        subtype = '326' if order.buying else '327'
    fill = Fill(
        str(ex.store.sequence + 1),
        trade.id,
        '',
        order.owner,
        market.symbol,
        order.side,
        trade.price,
        trade.size,
        trade.time,
        None,
        0,
        CCY,
        paid.pnl,
        move=MoveContext(order.mode, order.pos_side, subtype),
    )
    ex.store.put(fill.id, fill, owner=order.owner, symbol=market.symbol)


def _leg(ex: Exchange, source: str, target: str, request: Leg, now: int) -> Moved:
    position = next(
        (
            p
            for p in ex.store.records(Position, owner=source, active=True)
            if p.id == request.position_id
        ),
        None,
    )
    if not position:
        raise ExchangeError('70064', 'Position does not exist.')
    side = 'sell' if position.size > 0 else 'buy'
    if request.side != side or not 0 < request.size <= abs(position.size):
        raise ExchangeError('70061', 'A move must reduce the current position.')
    leg = _target_leg(ex, target, request)
    market = replace(ex.instrument(position.symbol), maker=0, taker=0)
    market.require_trading()
    price = move_price(ex, market, now)
    market.validate(price, leg.size)
    other = 'buy' if side == 'sell' else 'sell'
    index = ex.store.sequence + 1
    trade = Trade(str(index), market.symbol, now, price, leg.size, side)
    for name, direction, mode, pos_side in (
        (source, side, position.mode, position.pos_side),
        (target, other, leg.mode, leg.pos_side),
    ):
        key = ex.store.sequence + 1
        order = Order(
            str(key),
            name,
            market.symbol,
            direction,
            price,
            leg.size,
            key,
            now,
            now,
            mode=mode,
            pos_side=pos_side,
            reduce_only=name == source,
            master=ex.account(name).master,
        )
        _post(ex, market, trade, order)
    return Moved(leg, market.symbol, price, trade.id)


def transfer(
    ex: Exchange, owner: str, source: str, destination: str, legs: tuple[Leg, ...], client: str
) -> PositionTransfer:
    with ex.store.transaction(write=True):
        require_master(ex, owner)
        if not CLIENT.fullmatch(client) or not 1 <= len(legs) <= MAX_LEGS:
            raise ExchangeError('51000', 'Invalid clientId or legs')
        sender = _account(ex, owner, source)
        recipient = _account(ex, owner, destination)
        if sender == recipient:
            raise ExchangeError('70060', 'Source and destination must differ.')
        now = ex.store.clock()
        _quota(ex, owner, sender, now)
        moved = tuple(_leg(ex, sender, recipient, item, now) for item in legs)
        batch = PositionTransfer(
            str(ex.store.sequence + 1), client, now, source, destination, moved
        )
        ex.store.put(batch.id, batch, owner=owner, symbol=sender)
        return batch
