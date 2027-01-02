"""Transactional index of live strategy conditions derived from the journal."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.book import Attachment  # noqa: TC001 - msgspec resolves this nested type during replay
from agory.codec import decoder


if TYPE_CHECKING:
    import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS armed(
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, rising INTEGER NOT NULL, threshold TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_threshold ON armed(symbol,rising,threshold);
CREATE TABLE IF NOT EXISTS timed (id INTEGER PRIMARY KEY,due INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS timed_deadlines ON timed(due);
CREATE TABLE IF NOT EXISTS iceberg_quotes(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS rsi_waiting(id INTEGER PRIMARY KEY,due INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS rsi_deadlines ON rsi_waiting(due);
CREATE TABLE IF NOT EXISTS rsi_cache(
  symbol TEXT NOT NULL,frame TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(symbol,frame)
);
"""


@dataclass(frozen=True, slots=True)
class Stop:
    name: str
    threshold: int
    price: int
    feed: str
    rising: bool


@dataclass(frozen=True, slots=True)
class Chase:
    unit: str
    offset: int
    maximum_unit: str
    maximum: int
    initial: int = 0


@dataclass(frozen=True, slots=True)
class Slices:
    variable: int
    spread: int
    average: int
    limit: int
    interval: int
    due: int
    filled: int = 0
    value: int = 0
    count: int = 0


@dataclass(frozen=True, slots=True)
class Signal:
    frame: str
    condition: str
    threshold: int


@dataclass(frozen=True, slots=True)
class Ice:
    amount: int
    limit: int
    visible: int
    preference: str
    start: str
    started: bool
    signal: Signal | None = None
    children: tuple[str, ...] = ()
    stopping: bool = False
    count: int = 0
    filled: int = 0
    value: int = 0


@dataclass(frozen=True, slots=True)
class Trigger:
    id: str
    owner: str
    symbol: str
    side: str
    size: int
    threshold: int
    price: int
    last: int
    rising: bool
    created: int
    updated: int
    client: str = ''
    tag: str = ''
    state: str = 'live'
    child: str = ''
    submitted: int = 0
    triggered: int = 0
    failure: str = ''
    advanced: str = ''
    request: str = ''
    amendment: str = ''
    mode: str = 'cash'
    pos_side: str = ''
    feed: str = 'last'
    leverage: int | str = 0
    kind: str = 'trigger'
    stops: tuple[Stop, ...] = ()
    actual_side: str = ''
    reduce_only: bool = False
    target: str = ''
    full_close: bool = False
    cancel_on_close: bool = False
    ratio: int = 0
    spread: int = 0
    activation: int = 0
    extreme: int = 0
    group: str = ''
    entry_price: int = 0
    cost_stop: bool = False
    moved: bool = False
    chase: Chase | None = None
    spawned: str = ''
    slices: Slices | None = None
    ice: Ice | None = None
    cover: Attachment | None = None
    linked_take: str = ''
    limit_group: bool = False

    @property
    def active(self) -> bool:
        return self.state in ('live', 'pause')


def level(price: int) -> str:
    # Unsigned fixed-point prices have up to 16 whole and 8 fractional digits.
    # Keep exact ordering beyond SQLite's signed 64-bit integer range.
    if price >= 10**24:
        return 'z'
    return f'{price:024d}'


def stream(symbol: str, feed: str) -> str:
    # Last trades already use the instrument ID in earlier databases.
    return symbol if feed == 'last' else f'{symbol}/{feed}'


def update(db: sqlite3.Connection, order: Trigger) -> None:
    key = int(order.id)
    if order.slices is not None:
        if order.active:
            db.execute('INSERT OR REPLACE INTO timed VALUES(?,?)', (key, order.slices.due))
        else:
            db.execute('DELETE FROM timed WHERE id=?', (key,))
        return
    # Positive IDs address the ordinary trigger or take-profit level. A negative
    # key is a second, private index entry for the stop-loss of the same order.
    # The journal and all client-facing IDs always use the original positive ID.
    db.execute('DELETE FROM armed WHERE id IN (?,?)', (key, -key))
    if order.ice and order.ice.signal:
        if order.active and not order.ice.started:
            db.execute('INSERT OR REPLACE INTO rsi_waiting VALUES(?,?)', (key, order.created))
            return
        db.execute('DELETE FROM rsi_waiting WHERE id=?', (key,))
    if order.ice and (order.ice.started or not order.active):
        if order.active:
            db.execute('INSERT OR IGNORE INTO iceberg_quotes VALUES(?)', (key,))
        else:
            db.execute('DELETE FROM iceberg_quotes WHERE id=?', (key,))
        return
    if order.state != 'live' or order.kind == 'chase':
        return
    if order.stops:
        rows = [
            (
                key if leg.name == 'tp' else -key,
                stream(order.symbol, leg.feed),
                leg.rising,
                level(leg.threshold),
            )
            for leg in order.stops
        ]
    else:
        rows = [(key, stream(order.symbol, order.feed), order.rising, level(order.threshold))]
    if order.extreme:
        # The adverse direction activates a child. A strictly better price only
        # changes the extreme. Waiting for activation needs one level, not two.
        higher = order.side == 'sell'
        next_price = order.extreme + (1 if higher else -1)
        rows.append((-key, order.symbol, higher, level(next_price)))
    db.executemany('INSERT INTO armed VALUES(?,?,?,?)', rows)


def rebuild(db: sqlite3.Connection) -> None:
    db.execute('DELETE FROM armed')
    db.execute('DELETE FROM timed')
    db.execute('DELETE FROM iceberg_quotes')
    db.execute('DELETE FROM rsi_waiting')
    db.execute('DELETE FROM rsi_cache')
    decode = decoder(Trigger).decode
    for row in db.execute("""SELECT e.payload FROM latest l JOIN events e USING(seq)
            WHERE l.kind='Trigger' AND l.active=1"""):
        update(db, decode(row[0]))


def crossed(db: sqlite3.Connection, symbol: str, price: int) -> list[int]:
    bound = level(price)
    return sorted(
        (
            row[0]
            for row in db.execute(
                """SELECT id FROM armed WHERE symbol=? AND rising=1 AND threshold<=?
           UNION ALL
           SELECT id FROM armed WHERE symbol=? AND rising=0 AND threshold>=?""",
                (symbol, bound, symbol, bound),
            )
        ),
        key=abs,
    )
