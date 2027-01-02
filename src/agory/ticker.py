"""Per-market ticker values shared across independent REST and WebSocket reads."""

from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING

from agory import rollups
from agory.bars import DAY, OFFSET
from agory.models import Trade, fmt
from agory.rollups import MINUTE, Sample, Summary


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.journal import Journal


@dataclass(slots=True)
class Day:
    """Retain at most one day of minute summaries. No in-memory tape of trades."""

    seq: int = -1
    start: int = 0
    expires: int = 0
    turnover: int = 0
    stats: dict[str, str] = field(default_factory=dict)
    rows: list[Summary] = field(default_factory=list)

    def read(
        self,
        store: Journal,
        model: type[Sample],
        symbol: str,
        now: int,
    ) -> dict[str, str]:
        seq = store.sample_sequence(model, symbol)
        if seq == self.seq and self.start <= now < self.expires:
            return self.stats.copy()

        cold = now < self.start or seq < self.seq or not self.rows
        previous = [] if cold else self.rows
        updates = rollups.minutes(store, model, symbol, 0 if cold else self.seq)
        cutoff = now - DAY
        rows: list[Summary] = []
        for row in chain(updates, previous):
            # The open minute was replaced in place and must count only once.
            if rows and rows[-1].first == row.first:
                continue
            if rows and row.time // MINUTE < cutoff // MINUTE:
                break
            rows.append(row)
            if row.time < cutoff:
                break
        recent = rows.copy()
        if recent and recent[-1].time < cutoff:
            boundary = recent.pop()
            if boundary.time // MINUTE == cutoff // MINUTE:
                after = recent[-1].first if recent else seq + 1
                part = _tail(store, model, symbol, boundary.first, after, cutoff)
                if part:
                    recent.append(part)

        self.stats, self.expires = _stats(recent, now)
        if model is Trade:
            self.turnover = sum(t.quote for t in recent)
            self.stats.update(
                last=fmt(rows[0].close) if rows else '',
                lastSz=fmt(rows[0].last_size) if rows else '',
                vol24h=fmt(sum(t.volume for t in recent)),
                volCcy24h=fmt(self.turnover),
            )
        # Fall back to rereading the projection after anomalous clock jumps.
        self.rows = rows if len(rows) <= DAY // MINUTE + 1 else []
        self.start = now
        self.seq = seq
        return self.stats.copy()


def _tail(
    store: Journal,
    model: type[Sample],
    symbol: str,
    first: int,
    after: int,
    cutoff: int,
) -> Summary | None:
    """Only a minute straddling the exact millisecond cutoff needs raw samples."""
    result = None
    for point in store.samples(model, symbol, after=after, before=first - 1):
        if point.time < cutoff:
            break
        sample = Summary.sample(0, point)
        result = sample.then(result) if result else sample
    return result


def _stats(recent: list[Summary], now: int) -> tuple[dict[str, str], int]:
    utc = now - now % DAY
    local = now - (now + OFFSET) % DAY
    expires = min(utc, local) + DAY
    if recent:
        # A sample exactly 24 hours old still contributes at this millisecond.
        expires = min(expires, min(t.time for t in recent) + DAY + 1)

    def opening(start: int) -> str:
        return next((fmt(t.opening) for t in reversed(recent) if t.time >= start), '')

    stats = {
        'open24h': fmt(recent[-1].opening) if recent else '',
        'high24h': fmt(max(t.high for t in recent)) if recent else '',
        'low24h': fmt(min(t.low for t in recent)) if recent else '',
        'sodUtc0': opening(utc),
        'sodUtc8': opening(local),
    }
    return stats, expires


@dataclass(slots=True)
class Ticker:
    """The journal transaction guards both views."""

    day: Day = field(default_factory=Day)
    book_seq: int = -1
    best: dict[str, str] = field(default_factory=dict)

    def read(self, ex: Exchange, symbol: str, kind: str, now: int) -> dict[str, object]:
        stats = self.day.read(ex.store, Trade, symbol, now)
        if kind == 'SWAP':
            stats['volCcy24h'] = stats['vol24h']
        book_seq = ex.store.book_sequence(symbol)
        if self.book_seq != book_seq:
            book = ex.order_book(symbol, 1)
            for side in ('ask', 'bid'):
                levels = book[side + 's']
                self.best[side + 'Px'] = fmt(levels[0][0]) if levels else ''
                self.best[side + 'Sz'] = fmt(levels[0][1]) if levels else ''
            self.book_seq = book_seq

        return {'instType': kind, 'instId': symbol, 'ts': str(now), **stats, **self.best}
