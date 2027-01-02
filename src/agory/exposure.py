"""Per-leg sizes at five-minute boundaries, rebuilt from the position journal."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.codec import decoder
from agory.flows import STEP


if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS position_steps(
    seq INTEGER PRIMARY KEY, symbol TEXT NOT NULL, bucket INTEGER NOT NULL,
    leg TEXT NOT NULL, owner TEXT NOT NULL, opening TEXT NOT NULL, closing TEXT NOT NULL,
    UNIQUE(symbol, bucket, leg)
);
CREATE INDEX IF NOT EXISTS position_tail ON position_steps(leg, seq);
"""
_TAIL = """FROM events WHERE seq>(SELECT coalesce(max(seq),0) FROM position_steps)
    AND kind='Position'"""


@dataclass(frozen=True, slots=True)
class _Size:
    # Decode only the two fields needed by the projection.
    updated: int = 0
    size: int = 0


def append(
    db: sqlite3.Connection, seq: int, symbol: str, key: str, owner: str, payload: str
) -> None:
    point = decoder(_Size).decode(payload)
    previous = db.execute(
        'SELECT bucket,closing FROM position_steps WHERE leg=? ORDER BY seq DESC LIMIT 1', (key,)
    ).fetchone()
    bucket = point.updated - point.updated % STEP
    # Balance-only amendments may retain the last position timestamp. Never
    # insert a later revision before a committed revision of the same leg.
    opening = '0'
    if previous:
        bucket = max(bucket, previous[0])
        opening = previous[1]
    db.execute(
        """INSERT INTO position_steps VALUES(?,?,?,?,?,?,?)
         ON CONFLICT(symbol,bucket,leg) DO UPDATE SET seq=excluded.seq,closing=excluded.closing""",
        (seq, symbol, bucket, key, owner, opening, str(point.size)),
    )


def missing(db: sqlite3.Connection) -> bool:
    return db.execute('SELECT 1 ' + _TAIL + ' LIMIT 1').fetchone() is not None


def replay(db: sqlite3.Connection) -> None:
    since = db.execute('SELECT coalesce(max(seq),0) FROM position_steps').fetchone()[0]
    for row in db.execute(
        """SELECT seq,symbol,key,owner,payload FROM events
              WHERE kind='Position' AND seq>? ORDER BY seq""",
        (since,),
    ):
        append(db, *row)


def changes(db: sqlite3.Connection, symbol: str, first: int) -> Iterator[tuple[int, str, str, int]]:
    """Walk opening sizes backwards to undo every leg changed after a boundary."""
    sql = """SELECT bucket,leg,owner,opening FROM position_steps
           WHERE symbol=? AND bucket>=? ORDER BY bucket DESC"""
    for bucket, key, owner, size in db.execute(sql, (symbol, first)):
        yield bucket, key, owner, int(size)
