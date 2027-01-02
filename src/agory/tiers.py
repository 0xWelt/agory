"""Local contract risk schedules, measured in contracts, never fetched by the server."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.models import UNIT, ExchangeError, fmt


if TYPE_CHECKING:
    from agory.book import Order
    from agory.models import Instrument
    from agory.swap import Position


@dataclass(frozen=True, slots=True)
class Tier:
    cap: int
    initial: int
    maintenance: int
    leverage: int


def _schedule(first: int, second: int, stride: int) -> tuple[Tier, ...]:
    # BTC-USDT and ETH-USDT linear SWAP position-tiers, checked 2027-01-02.
    # After tier two, the size increment is constant and both ratios rise by 50 bp.
    rows = []
    for index in range(1, 100):
        cap = first if index == 1 else second if index == 2 else (index - 2) * stride
        initial = (index + 1) * UNIT // 200
        maintenance = (
            UNIT // 250 if index == 1 else UNIT // 200 if index == 2 else initial - UNIT // 80
        )
        leverage = (100 * UNIT // initial) * (UNIT // 100)
        rows.append(Tier(cap * UNIT, initial, maintenance, leverage))
    return tuple(rows)


_BTC = _schedule(1000, 5000, 20000)
_ETH = _schedule(5000, 10000, 25000)
_NEGATIVE_LEVERAGE = tuple(-row.leverage for row in _BTC)


def schedule(symbol: str) -> tuple[Tier, ...]:
    return _ETH if symbol == 'ETH-USDT-SWAP' else _BTC


def current(symbol: str, size: int) -> Tier:
    rows = schedule(symbol)
    size = abs(size)
    if size <= rows[0].cap:
        return rows[0]
    index = bisect_left(rows, size, key=lambda row: row.cap)
    return rows[min(index, len(rows) - 1)]


def reduction(market: Instrument, size: int) -> int:
    """Close to the previous tier's largest executable lot, or fully at tier one."""
    rows = schedule(market.symbol)
    size = abs(size)
    index = bisect_left(rows, size, key=lambda row: row.cap)
    cap = rows[index - 1].cap if index else 0
    return size - cap // market.lot * market.lot


def ceiling(symbol: str, leverage: int) -> int:
    index = bisect_right(_NEGATIVE_LEVERAGE, -leverage) - 1
    return schedule(symbol)[index].cap if index >= 0 else 0


def response(m: Instrument, tier: int) -> list[dict[str, object]]:
    family = m.symbol.removesuffix('-SWAP')
    rows: list[dict[str, object]] = []
    low = 0
    for number, row in enumerate(schedule(m.symbol), 1):
        cap = row.cap - row.cap % m.lot
        if (not tier or number == tier) and cap and cap >= low:
            rows.append(
                {
                    'instFamily': family,
                    'uly': family,
                    'instId': '',
                    'tier': str(number),
                    'minSz': fmt(low),
                    'maxSz': fmt(cap),
                    'imr': fmt(row.initial),
                    'mmr': fmt(row.maintenance),
                    'maxLever': fmt(row.leverage),
                    'optMgnFactor': '0',
                    'baseMaxLoan': '',
                    'quoteMaxLoan': '',
                }
            )
        low = cap + m.lot
    return rows


def exposure(legs: list[Position], orders: list[Order], mode: str, side: str, buying: bool) -> int:
    """Outstanding opening orders and positions that consume the applicable limit."""
    if side == 'net':
        net = sum(v.size for v in legs if v.mode == mode and v.pos_side == side)
        return (net if buying else -net) + sum(
            o.remaining
            for o in orders
            if o.mode == mode and o.buying == buying and not o.reduce_only
        )
    both = mode == 'cross'
    held = sum(abs(v.size) for v in legs if v.mode == mode and (both or v.pos_side == side))
    return held + sum(
        o.remaining
        for o in orders
        if o.mode == mode and (both or o.pos_side == side) and o.buying == (o.pos_side == 'long')
    )


def reject(order: Order) -> None:
    if order.pos_side != 'net':
        sub = 1102 if order.mode == 'cross' else 1101
    else:
        sub = 1104 if order.buying else 1105
    if order.amend_result == '0':
        sub += 10
    raise ExchangeError(
        '51004', 'Order exceeds the position limit at this leverage', sub_code=str(sub)
    )
