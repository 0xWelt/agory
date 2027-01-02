"""Collect limit orders and enter continuous spot trading at a durable deadline."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory import caa, spot, swap
from agory.book import Order, OrderBook
from agory.models import OPEN_WINDOW, UNIT, ExchangeError, Instrument, Movement, multiply


if TYPE_CHECKING:
    from agory.exchange import Exchange


def _maker_hold(ex: Exchange, market: Instrument, order: Order) -> Order:
    if not (order.active and order.quote_fee):
        return order
    principal = multiply(order.price, order.remaining)
    extra = order.held - principal - principal * market.maker // UNIT
    if not extra:
        return order
    if extra < 0:
        raise RuntimeError('Insufficient pre-open reservation')
    ex._post('release', order.id, [Movement(order.owner, market.quote, extra, -extra)])
    adjusted = replace(order, held=order.held - extra)
    ex._save(adjusted)
    return adjusted


def _start(ex: Exchange, market: Instrument) -> None:
    # Replay the displayed quotes in time order against a separate ladder.
    # Each incoming order sees only earlier liquidity. Its existing hold
    # already covers either fee rate and must not be reserved twice.
    first = ex.store.sequence
    book = OrderBook()
    pending = ex.store.records(Order, symbol=market.symbol, active=True)
    for incoming in sorted(pending, key=lambda item: item.priority):
        if incoming.buying:
            try:
                swap.check_collateral(ex, incoming.owner, 0, require_mark=True)
            except ExchangeError:
                ex._cancel(incoming, 'insufficient_margin')
                continue
        _, matched = spot.prepare(ex, market, incoming, book, ban_amend=False)
        changed: list[Order] = []
        removed: list[str] = []
        if matched.actions or matched.cancel_reason:
            ex._sweep(market, incoming, matched)
            for action in matched.actions:
                maker = ex.get_order(action.maker.owner, action.maker.id)
                if maker.active:
                    changed.append(maker)
                else:
                    removed.append(maker.id)
            current = ex.get_order(incoming.owner, incoming.id)
        else:
            current = incoming
        if current.active:
            changed.append(_maker_hold(ex, market, current))
        book.update(ex.store.sequence, changed, removed)
    if ex.store.sequence > first:
        ex._check_triggers(first)


def advance(ex: Exchange, now: int) -> None:
    """Apply elapsed transitions atomically, ordered by listing time."""
    pending = [
        m
        for m in ex.store.records(Instrument)
        if m.opening and m.opening.due is not None and m.opening.due <= now
    ]
    for market in sorted(pending, key=lambda m: (m.continuous_start or 0, m.symbol)):
        terms = market.opening
        assert terms
        # A late wakeup must preserve cancellations due before the opening.
        if market.collecting:
            caa.expire(ex, terms.end)
        stage = 'guard' if now < terms.end + OPEN_WINDOW else 'done'
        updated = replace(market, opening=replace(terms, stage=stage))
        ex.store.put(market.symbol, updated, symbol=market.symbol)
        if market.collecting:
            _start(ex, updated)
