"""Retail price improvement admission, visibility and price-time ordering.

Signed price keys are those of the book. For the maker checks below, a bid
is positive and an ask is negative, so a larger proposal is more aggressive
on either side. Opposing book keys already follow that convention.
"""

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING

from agory.models import UNIT, ExchangeError


if TYPE_CHECKING:
    from agory.book import Order, OrderBook
    from agory.models import Instrument, RpiRules


def visible(book: OrderBook) -> tuple[int, int]:
    """Indices of the first visible bid and ask. Hidden orders stay executable."""
    bids, asks = book.rpi_bids.prices, book.rpi_asks.prices
    start_b = bisect_right(bids, -book.asks.prices[0]) if book.asks.prices else 0
    start_a = bisect_right(asks, -book.bids.prices[0]) if book.bids.prices else 0
    if start_b < len(bids) and start_a < len(asks):
        # Ignore crosses outside the organic spread first. Both sides of a
        # remaining cross are hidden, using the same snapshot for each side.
        return bisect_right(bids, -asks[start_a], start_b), bisect_right(
            asks, -bids[start_b], start_a
        )
    return start_b, start_a


def _spacing(book: OrderBook, buy: bool, ref: int, levels: int, tick: int) -> int | None:
    """Least aggressive price among the closest N organic levels, less one tick."""
    same, other = (book.bids, book.asks) if buy else (book.asks, book.bids)
    # All organic asks above bids. Only the small window immediately on
    # the passive side of ref matters for this side of the spacing test.
    end = bisect_left(other.prices, ref)
    if end >= levels:
        return other.prices[end - levels] - tick
    index = bisect_right(same.prices, -ref) + levels - end - 1
    return -same.prices[index] - tick if index < len(same.prices) else None


def _boundary(book: OrderBook, buy: bool, tick: int, policy: RpiRules) -> int | None:
    other = book.asks if buy else book.bids
    improved = book.rpi_asks if buy else book.rpi_bids
    organic = other.prices[0] if other.prices else None
    first = visible(book)[1 if buy else 0]
    if first == len(improved.prices):
        # With no visible opposite RPI the level test is satisfied.
        return organic - tick if organic is not None else None
    ref = improved.prices[first]
    cap = ref - tick
    if organic is not None:
        cap = min(cap, organic - tick)
    if not policy.levels:
        return cap
    spaced = _spacing(book, buy, ref, policy.levels, tick)
    if organic is not None:
        # Strictly farther than the configured number of basis points.
        band = (organic * 10_000 - abs(organic) * policy.bps - 1) // (tick * 10_000) * tick
        spaced = max(spaced, band) if spaced is not None else band
    if spaced is None:
        return 0
    return min(cap, spaced)


def _notional(market: Instrument, price: int, size: int) -> None:
    # The local USDT markets use a one-for-one USD convention.
    minimum = 5000 if market.swap else 500
    if price * size < minimum * UNIT * UNIT:
        raise ExchangeError('54051', f'RPI orders require at least {minimum} USD')


def price(
    book: OrderBook,
    market: Instrument,
    order: Order,
    *,
    round_price: bool,
    check_size: bool,
    amend: bool = False,
) -> int:
    """A zero result represents an immediate price-verification cancellation."""
    policy = market.rpi
    if not policy:
        raise ExchangeError('54041', 'RPI orders are not enabled for this instrument')
    if order.owner not in policy.makers:
        raise ExchangeError('54042', 'RPI maker permission required')
    if order.reduce_only or (
        order.pos_side != 'net' and (order.pos_side == 'short') == order.buying
    ):
        raise ExchangeError('54039', 'RPI orders cannot be reduce-only')
    if order.attachments:
        raise ExchangeError('54040', 'RPI orders cannot include TP/SL')
    if policy.limit and not amend:
        pending = sum(1 for v in book.orders.values() if v.owner == order.owner and v.kind == 'rpi')
        if pending >= policy.limit:
            raise ExchangeError('54043', 'Too many RPI orders on this instrument')
    market.validate(order.price, order.size)
    if check_size:
        _notional(market, order.price, order.size)
    cap = _boundary(book, order.buying, market.tick, policy)
    sign = 1 if order.buying else -1
    if cap == 0:
        return 0
    if cap is None or sign * order.price <= cap:
        return order.price
    if not round_price or not 0 < sign * cap < 10**24:
        return 0
    if check_size:
        _notional(market, sign * cap, order.size)
    return sign * cap


def access(market: Instrument, owner: str, kind: str, requested: bool) -> bool:
    if not requested or kind not in ('market', 'limit', 'ioc', 'fok'):
        return False
    if not market.rpi:
        raise ExchangeError('54044', 'RPI liquidity is disabled for this instrument')
    if owner in market.rpi.excluded:
        raise ExchangeError('54046', 'RPI taker access is unavailable')
    return True
