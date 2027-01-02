"""Rebuildable five-minute totals for each side initiating an order-book trade."""

import json
from typing import TYPE_CHECKING, NamedTuple

from agory.bars import SHORT
from agory.codec import decoder
from agory.models import Trade


if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator


STEP = SHORT['5m']
SCHEMA = """
CREATE TABLE IF NOT EXISTS taker_flow(
    symbol TEXT NOT NULL, bucket INTEGER NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(symbol,bucket)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS flow_tail ON taker_flow(seq);
"""
_TAIL = """FROM events WHERE seq>(SELECT coalesce(max(seq),0) FROM taker_flow)
        AND kind='Trade'"""


class Flow(NamedTuple):
    sell: int = 0
    buy: int = 0
    sell_quote: int = 0
    buy_quote: int = 0

    def add(self, trade: Trade) -> Flow:
        if trade.side == 'buy':
            return Flow(
                self.sell, self.buy + trade.size, self.sell_quote, self.buy_quote + trade.notional
            )
        return Flow(
            self.sell + trade.size, self.buy, self.sell_quote + trade.notional, self.buy_quote
        )


def append(db: sqlite3.Connection, seq: int, trade: Trade) -> None:
    bucket = trade.time - trade.time % STEP
    row = db.execute(
        'SELECT data FROM taker_flow WHERE symbol=? AND bucket=?', (trade.symbol, bucket)
    ).fetchone()
    current = decoder(Flow).decode(row[0]) if row else Flow()
    # Keep fixed-point quantities beyond SQLite's signed integer range exact.
    db.execute(
        'INSERT OR REPLACE INTO taker_flow VALUES(?,?,?,?)',
        (trade.symbol, bucket, seq, json.dumps(current.add(trade))),
    )


def missing(db: sqlite3.Connection) -> bool:
    return db.execute('SELECT 1 ' + _TAIL + ' LIMIT 1').fetchone() is not None


def replay(db: sqlite3.Connection) -> None:
    # Pin the high-water mark before updating the table that defines it.
    since = db.execute('SELECT coalesce(max(seq),0) FROM taker_flow').fetchone()[0]
    sql = "SELECT seq,payload FROM events WHERE seq>? AND kind='Trade' ORDER BY seq"
    for seq, payload in db.execute(sql, (since,)):
        append(db, seq, decoder(Trade).decode(payload))


def samples(
    db: sqlite3.Connection, symbol: str, start: int, end: int
) -> Iterator[tuple[int, Flow]]:
    sql = """SELECT bucket,data FROM taker_flow
      WHERE symbol=? AND bucket>=? AND bucket<=? ORDER BY bucket DESC"""
    for bucket, raw in db.execute(sql, (symbol, start, end)):
        yield bucket, decoder(Flow).decode(raw)
