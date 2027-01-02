"""Long/short ratios from signed legs, netted per account within each instrument."""

from heapq import nlargest
from typing import TYPE_CHECKING, NamedTuple

from agory import exposure, interest
from agory.swap import Position


if TYPE_CHECKING:
    from agory import Exchange
    from agory.stats import Window


class Sides(NamedTuple):
    long: int = 0
    short: int = 0

    @property
    def gross(self) -> int:
        return self.long + self.short

    @property
    def vote(self) -> Sides:
        return Sides(int(self.long > self.short), int(self.short > self.long))


def quotient(sides: Sides, places: int) -> str:
    # Fixed-point rounding keeps very large aggregate notionals exact.
    base = 10**places
    amount = (sides.long * base + sides.short // 2) // sides.short
    whole, fraction = divmod(amount, base)
    return f'{whole}.{fraction:0{places}d}'.rstrip('0').rstrip('.')


class Census:
    def __init__(self) -> None:
        self.legs: dict[str, int] = {}
        self.accounts: dict[str, Sides] = {}
        self.count = Sides()
        self.leaders: list[Sides] | None = None

    def set_size(self, leg: str, owner: str, size: int) -> None:
        old = self.legs.pop(leg, 0)
        if size:
            self.legs[leg] = size
        if size == old:
            return
        before = self.accounts.pop(owner, Sides())
        after = Sides(
            before.long - max(old, 0) + max(size, 0), before.short - max(-old, 0) + max(-size, 0)
        )
        if after.gross:
            self.accounts[owner] = after
        prev, now = before.vote, after.vote
        self.count = Sides(
            self.count.long - prev.long + now.long, self.count.short - prev.short + now.short
        )
        self.leaders = None

    def select(self, *, by_position: bool) -> Sides:
        # A single contract has one common price multiplier, so size ranks
        # identically to value. Do not split a tie or invent fractional traders.
        n, partial = divmod(len(self.accounts), 20)
        if not n or partial:
            return Sides()
        if self.leaders is None:
            group = nlargest(n + 1, self.accounts.values(), key=lambda v: v.gross)
            self.leaders = group[:n] if group[n - 1].gross > group[n].gross else []
        sides = self.leaders if by_position else [v.vote for v in self.leaders]
        return Sides(sum(s.long for s in sides), sum(s.short for s in sides))


def rows(
    ex: Exchange, window: Window, *, coin: bool, top: bool, by_position: bool
) -> list[list[str]]:
    if window.first > window.last or not window.limit:
        return []
    (symbol,) = window.symbols
    users = Census()
    for p in ex.store.records(Position, symbol=symbol, active=True):
        users.set_size(p.key, p.owner, p.size)
    changes = exposure.changes(ex.store.db, symbol, window.first)
    change = next(changes, None)
    result = []
    for start, end in interest.intervals(ex, window):
        while change and change[0] >= end:
            _, key, owner, prev = change
            users.set_size(key, owner, prev)
            change = next(changes, None)
        sides = users.select(by_position=by_position) if top else users.count
        if sides.short:
            result.append([str(start), quotient(sides, 2 if coin else 16)])
    return result
