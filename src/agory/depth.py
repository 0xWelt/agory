"""Immutable public depth snapshots, shared without sharing any client cursor."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from agory.models import fmt


if TYPE_CHECKING:
    from agory.book import OrderBook

type Levels = tuple[tuple[int, int, int], ...]
type Encoded = tuple[tuple[str, str, str, str], ...]


class Snapshot(NamedTuple):
    bids: Levels
    asks: Levels


def _levels(current: Levels, prior: Levels, *, bids: bool) -> Encoded:
    if not prior:
        return tuple((fmt(px), fmt(size), '0', str(count)) for px, size, count in current)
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
            result.append((fmt(price), fmt(row[1]), '0', str(row[2])))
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

    def snapshot(self, book: OrderBook, limit: int) -> Snapshot:
        if book.sequence != self.sequence or self.current is None:
            depth = book.depth(limit)
            newest = Snapshot(tuple(depth['bids']), tuple(depth['asks']))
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
