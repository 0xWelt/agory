"""Rest unfilled perpetual market orders at the band and follow it for ten minutes."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory import bands, swap
from agory.models import ExchangeError


if TYPE_CHECKING:
    from agory.book import Order
    from agory.exchange import Exchange
    from agory.models import Instrument

STEP = 500
DURATION = 10 * 60 * 1000


def price(ex: Exchange, market: Instrument, order: Order) -> Order:
    if market.swap and order.kind == 'market' and not order.price:
        return replace(order, price=bands.aggressive(ex, market, order.side, order.created))
    return order


def _reprice(ex: Exchange, market: Instrument, order: Order, px: int, now: int) -> None:
    db = ex.store.db
    db.execute('SAVEPOINT market_follow')
    first = ex.store.sequence
    try:
        released = swap.release(ex, market, order)
        updated = replace(released, price=px, priority=ex.store.sequence + 1, updated=now)
        matched = ex._match(market, updated, ban_amend=False)
    except ExchangeError:
        # A higher price may require additional collateral. Keep the old,
        # funded quote intact if it is not possible to move.
        db.execute('ROLLBACK TO market_follow')
        return
    finally:
        if db.in_transaction:
            db.execute('RELEASE market_follow')
    if matched.actions:
        ex._check_triggers(first)


def follow(ex: Exchange, market: Instrument, now: int, previous: int) -> int | None:
    """Check each elapsed interval at most once, without replaying missed prices."""
    pending = ex.store.book(market.symbol).markets
    if not pending:
        return None
    limits = bands.limits(ex, market, now)
    due: int | None = None
    # A sweep can close another order or trigger a strategy. Re-read each
    # candidate under the writer lock and preserve the original queue order.
    for candidate in sorted(pending.values(), key=lambda o: o.priority):
        age = now - candidate.created
        if age > DURATION:
            continue
        slot = candidate.created + max(age // STEP, 0) * STEP
        if age < DURATION:
            due = slot + STEP if due is None else min(due, slot + STEP)
        if not limits or slot <= max(previous, candidate.created):
            continue
        px = limits[0] if candidate.buying else limits[1]
        if px == candidate.price:
            continue
        order = ex.get_order(candidate.owner, candidate.id)
        if order.active:
            _reprice(ex, market, order, px, now)
    return due
