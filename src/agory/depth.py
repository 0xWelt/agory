"""Immutable public depth snapshots, shared without sharing any client cursor."""

from dataclasses import dataclass
from heapq import merge
from typing import TYPE_CHECKING, NamedTuple

from agory.models import fmt
from agory.rpi import visible


if TYPE_CHECKING:
    from agory.book import OrderBook, _Side

# Price, quantity, order count, and (only on books-rpi) organic quantity.
type Level = tuple[int, int, int] | tuple[int, int, int, int]
type Levels = tuple[Level, ...]
type Encoded = tuple[tuple[str, str, str, str], ...]


class Snapshot(NamedTuple):
    bids: Levels
    asks: Levels


def _combine(organic: _Side, rpi: _Side, start: int, limit: int) -> Levels:
    # Bound the work by the requested depth even with a long hidden prefix.
    quotes = rpi.prices[start : start + limit]
    result: list[Level] = []
    previous = None
    for key in merge(organic.prices, quotes):
        if key == previous:
            continue
        previous = key
        regular = organic.levels.get(key)
        # An organic order can share a price with a *hidden* RPI order.
        extra = rpi.levels.get(key) if quotes and key >= quotes[0] else None
        base = regular.size if regular else 0
        total = base + (extra.size if extra else 0)
        count = (len(regular.orders) if regular else 0) + (len(extra.orders) if extra else 0)
        result.append((abs(key), total, count, base))
        if len(result) == limit:
            break
    return tuple(result)


def _snapshot(book: OrderBook, limit: int, channel: str) -> Snapshot:
    if channel == 'books-rpi':
        bids, asks = visible(book)
        return Snapshot(
            _combine(book.bids, book.rpi_bids, bids, limit),
            _combine(book.asks, book.rpi_asks, asks, limit),
        )
    if channel == 'bbo-rpi-tbt':
        return Snapshot(tuple(book.rpi_bids.depth(1)), tuple(book.rpi_asks.depth(1)))
    depth = book.depth(limit)
    return Snapshot(tuple(depth['bids']), tuple(depth['asks']))


def _row(level: Level) -> tuple[str, str, str, str]:
    return (fmt(level[0]), fmt(level[1]), fmt(level[3]) if len(level) == 4 else '0', str(level[2]))


def _levels(current: Levels, prior: Levels, *, bids: bool) -> Encoded:
    if not prior:
        return tuple(_row(level) for level in current)
    if current == prior:
        return ()

    # Both sides already arrive best price first. Walk the old side once,
    # emitting removals in order, including levels pushed beyond the depth cap.
    result = []
    old = iter(prior)
    before = next(old, None)
    for row in current:
        price = row[0]
        while before is not None and (before[0] > price if bids else before[0] < price):
            result.append((fmt(before[0]), '0', '0', '0'))
            before = next(old, None)
        if row != before:
            result.append(_row(row))
        if before is not None and before[0] == price:
            before = next(old, None)
    while before is not None:
        result.append((fmt(before[0]), '0', '0', '0'))
        before = next(old, None)
    return tuple(result)


def _encode(current: Snapshot, prior: Snapshot | None) -> tuple[Encoded, Encoded]:
    return (
        _levels(current.bids, prior.bids if prior else (), bids=True),
        _levels(current.asks, prior.asks if prior else (), bids=False),
    )


@dataclass(slots=True)
class DepthView:
    sequence: int = -1
    current: Snapshot | None = None
    previous: Snapshot | None = None
    full: tuple[Encoded, Encoded] | None = None
    delta: tuple[Encoded, Encoded] | None = None

    def snapshot(self, book: OrderBook, limit: int, channel: str = 'books') -> Snapshot:
        if book.sequence != self.sequence or self.current is None:
            newest = _snapshot(book, limit, channel)
            # A revision outside the visible depth need not invalidate the data.
            if self.current != newest:
                self.previous, self.current = self.current, newest
                self.full = self.delta = None
            self.sequence = book.sequence
        assert self.current is not None
        return self.current

    def fields(self, prior: Snapshot | None) -> dict[str, list[list[str]]]:
        assert self.current is not None
        if prior is None:
            if self.full is None:
                self.full = _encode(self.current, None)
            bids, asks = self.full
        elif prior == self.current:
            bids, asks = (), ()
        elif prior is self.previous:
            if self.delta is None:
                self.delta = _encode(self.current, prior)
            bids, asks = self.delta
        else:
            # Delayed readers need a diff against their actual last snapshot.
            bids, asks = _encode(self.current, prior)
        return {'bids': [list(row) for row in bids], 'asks': [list(row) for row in asks]}
