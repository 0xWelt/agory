"""Transactional, rebuildable minute summaries of immutable market samples."""

import json
from functools import reduce
from itertools import groupby
from typing import TYPE_CHECKING, NamedTuple

from agory.bars import SHORT, interval
from agory.codec import decoder
from agory.models import Trade, multiply
from agory.swap_prices import PricePoint


if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator

    from agory.journal import Journal


type Sample = Trade | PricePoint
MINUTE = SHORT['1m']
SCHEMA = """
CREATE TABLE IF NOT EXISTS minutes(
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, symbol TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS series ON minutes(kind,symbol,seq);
"""


class Summary(NamedTuple):
    first: int
    time: int
    opening: int
    high: int
    low: int
    close: int
    volume: int
    quote: int
    last_size: int

    @classmethod
    def sample(cls, seq: int, point: Sample) -> Summary:
        size = point.size if isinstance(point, Trade) else 0
        px = point.price
        return cls(seq, point.time, px, px, px, px, size, multiply(px, size), size)

    def then(self, newer: Summary) -> Summary:
        return Summary(
            self.first,
            min(self.time, newer.time),
            self.opening,
            max(self.high, newer.high),
            min(self.low, newer.low),
            newer.close,
            self.volume + newer.volume,
            self.quote + newer.quote,
            newer.last_size,
        )


def append(db: sqlite3.Connection, seq: int, symbol: str, point: Sample) -> None:
    """Keep contiguous runs in sequence order, even when the clock moves backwards."""
    kind = type(point).__name__
    row = db.execute(
        'SELECT seq,data FROM minutes WHERE kind=? AND symbol=? ORDER BY seq DESC LIMIT 1',
        (kind, symbol),
    ).fetchone()
    new = Summary.sample(seq, point)
    if row:
        old = decoder(Summary).decode(row[1])
        if old.time // MINUTE == point.time // MINUTE:
            # Python JSON integers preserve exact values beyond SQLite's int64.
            db.execute(
                'UPDATE minutes SET seq=?,data=? WHERE seq=?',
                (seq, json.dumps(old.then(new)), row[0]),
            )
            return
    db.execute('INSERT INTO minutes VALUES(?,?,?,?)', (seq, kind, symbol, json.dumps(new)))


_UNPROJECTED = """FROM events WHERE seq > (SELECT coalesce(max(seq), 0) FROM minutes)
                  AND kind IN ('Trade','PricePoint')"""


def missing(db: sqlite3.Connection) -> bool:
    return db.execute('SELECT 1 ' + _UNPROJECTED + ' LIMIT 1').fetchone() is not None


def replay(db: sqlite3.Connection) -> None:
    """Run inside the same write transaction as migration or index reconstruction."""
    for seq, kind, symbol, payload in db.execute(
        'SELECT seq,kind,symbol,payload ' + _UNPROJECTED + ' ORDER BY seq'
    ):
        model = Trade if kind == 'Trade' else PricePoint
        append(db, seq, symbol, decoder(model).decode(payload))


def minutes(store: Journal, model: type[Sample], symbol: str, since: int = 0) -> Iterator[Summary]:
    top = 2**63 - 1
    sql = """SELECT seq,data FROM minutes WHERE kind=? AND symbol=? AND seq>? AND seq<?
             ORDER BY seq DESC LIMIT 128"""
    while top > since:
        with store.lock:
            page = store.db.execute(sql, (model.__name__, symbol, since, top)).fetchall()
        for row in page:
            yield decoder(Summary).decode(row[1])
        if len(page) < 128:
            break
        top = page[-1][0]


def candles(
    store: Journal, model: type[Sample], symbol: str, bar: str, before: int, after: int
) -> Iterator[tuple[int, int, Summary]]:
    """All supported intervals except 1s are unions of whole UTC minutes."""
    if bar == '1s':
        points = (Summary.sample(0, p) for p in store.samples(model, symbol))
    else:
        points = minutes(store, model, symbol)
    for (start, end), group in groupby(points, lambda p: interval(p.time, bar)):
        if start <= before:
            return
        if start >= after:
            continue
        yield start, end, reduce(lambda newer, older: older.then(newer), group)
