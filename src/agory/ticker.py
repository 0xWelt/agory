"""Per-market ticker values shared across independent REST and WebSocket reads."""

from dataclasses import dataclass, field
from itertools import chain, takewhile
from typing import TYPE_CHECKING

from agory.bars import DAY, OFFSET
from agory.models import Trade, fmt, multiply


if TYPE_CHECKING:
    from agory.exchange import Exchange


@dataclass(slots=True)
class Ticker:
    """Keep only the latest formatted values. The journal transaction guards access."""

    trade_seq: int = -1
    book_seq: int = -1
    start: int = 0
    expires: int = 0
    stats: dict[str, str] = field(default_factory=dict)
    best: dict[str, str] = field(default_factory=dict)

    def read(self, ex: Exchange, symbol: str, kind: str, now: int) -> dict[str, object]:
        seq = ex.store.trade_sequence(symbol)
        if self.trade_seq != seq or not self.start <= now < self.expires:
            self.stats, self.expires = _stats(ex, symbol, kind, now)
            self.start = now
            self.trade_seq = seq

        book_seq = ex.store.book_sequence(symbol)
        if self.book_seq != book_seq:
            book = ex.order_book(symbol, 1)
            for side in ('ask', 'bid'):
                levels = book[side + 's']
                self.best[side + 'Px'] = fmt(levels[0][0]) if levels else ''
                self.best[side + 'Sz'] = fmt(levels[0][1]) if levels else ''
            self.book_seq = book_seq

        return {'instType': kind, 'instId': symbol, 'ts': str(now), **self.stats, **self.best}


def _stats(ex: Exchange, symbol: str, kind: str, now: int) -> tuple[dict[str, str], int]:
    trades = ex.store.samples(Trade, symbol)
    last = next(trades, None)
    rows = chain((last,), trades) if last else iter(())
    recent = list(takewhile(lambda t: t.time >= now - DAY, rows))
    utc = now - now % DAY
    local = now - (now + OFFSET) % DAY
    expires = min(utc, local) + DAY
    if recent:
        # A trade exactly 24 hours old still contributes at this millisecond.
        expires = min(expires, recent[-1].time + DAY + 1)

    def opening(start: int) -> str:
        return next((fmt(t.price) for t in reversed(recent) if t.time >= start), '')

    stats = {
        'last': fmt(last.price) if last else '',
        'lastSz': fmt(last.size) if last else '',
        'open24h': opening(now - DAY),
        'high24h': fmt(max(t.price for t in recent)) if recent else '',
        'low24h': fmt(min(t.price for t in recent)) if recent else '',
        'vol24h': fmt(sum(t.size for t in recent)),
        'volCcy24h': fmt(
            sum(t.size if kind == 'SWAP' else multiply(t.price, t.size) for t in recent)
        ),
        'sodUtc0': opening(utc),
        'sodUtc8': opening(local),
    }
    return stats, expires
