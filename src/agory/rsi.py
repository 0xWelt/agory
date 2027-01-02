"""RSI-14 activation from closed, nonempty local candles."""

from collections import deque
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from itertools import groupby
from typing import TYPE_CHECKING

from agory.bars import interval
from agory.codec import decoder, encode_record
from agory.conditions import Signal, Trigger
from agory.models import ExchangeError
from agory.rollups import Summary


if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator

    from agory.exchange import Exchange


FRAMES = ('3m', '5m', '15m', '30m', '1H', '4H', '1D')
CONDITIONS = ('cross_up', 'cross_down', 'above', 'below', 'cross')
PARAMS = 'triggerCond timeframe thold timePeriod'
PERIOD = 14


def parse(entry: dict[str, str]) -> Signal:
    frame = entry.get('timeframe', '')
    condition = entry.get('triggerCond', '')
    threshold = entry.get('thold', '')
    if (
        frame not in FRAMES
        or condition not in CONDITIONS
        or entry.get('timePeriod', '14') != '14'
        or not 1 <= len(threshold) <= 3
        or not threshold.isascii()
        or not threshold.isdecimal()
        or not 1 <= int(threshold) <= 100
        or 'triggerPx' in entry
    ):
        raise ExchangeError('51000', 'Invalid RSI parameters')
    return Signal(frame, condition, int(threshold))


@dataclass(frozen=True, slots=True)
class Reading:
    seq: int = 0
    end: int = 0
    close: int = 0
    changes: int = 0
    gain: Decimal = Decimal(0)
    loss: Decimal = Decimal(0)
    previous: Decimal | None = None
    current: Decimal | None = None

    def add(self, seq: int, end: int, close: int) -> Reading:
        if not self.close:
            return Reading(seq, end, close)
        # Keep PERIOD times the smoothed averages. Their ratio is identical.
        with localcontext() as ctx:
            ctx.prec = 56
            gain, loss = self.gain, self.loss
            if self.changes >= PERIOD:
                gain = gain * (PERIOD - 1) / PERIOD
                loss = loss * (PERIOD - 1) / PERIOD
            gain += max(close - self.close, 0)
            loss += max(self.close - close, 0)
            changes = self.changes + 1
            current = None
            if changes >= PERIOD and gain + loss:
                current = round(100 * gain / (gain + loss), 24)
            return Reading(seq, end, close, changes, gain, loss, self.current, current)

    def matches(self, rule: Signal, created: int) -> bool:
        now, prev = self.current, self.previous
        if now is None:
            return False
        level = rule.threshold
        if rule.condition == 'above':
            return now > level
        if rule.condition == 'below':
            return now < level
        if prev is None or self.end <= created:
            return False
        up, down = prev <= level < now, prev >= level > now
        if rule.condition == 'cross':
            return up or down
        return up if rule.condition == 'cross_up' else down


def _closed(
    db: sqlite3.Connection, key: tuple[str, str], since: int, now: int
) -> Iterator[tuple[int, int, int]]:
    symbol, frame = key
    decode = decoder(Summary).decode
    rows = db.execute(
        "SELECT seq,data FROM minutes WHERE kind='Trade' AND symbol=? AND seq>? ORDER BY seq",
        (symbol, since),
    )
    for seq, raw in rows:
        bar = decode(raw)
        end = interval(bar.time, frame)[1]
        if end > now:
            break
        yield seq, end, bar.close


def _reading(db: sqlite3.Connection, key: tuple[str, str], now: int) -> Reading:
    row = db.execute('SELECT data FROM rsi_cache WHERE symbol=? AND frame=?', key).fetchone()
    cached = decoder(Reading).decode(row[0]) if row else Reading()
    result = cached if cached.end <= now else Reading()
    for _, bars in groupby(_closed(db, key, result.seq, now), key=lambda x: x[1]):
        result = result.add(*deque(bars, maxlen=1)[0])
    if result is not cached:
        db.execute('INSERT OR REPLACE INTO rsi_cache VALUES(?,?,?)', (*key, encode_record(result)))
    return result


def activate(ex: Exchange, now: int) -> None:
    db = ex.store.db
    due = db.execute('SELECT id FROM rsi_waiting WHERE due<=? ORDER BY due,id', (now,)).fetchall()
    readings: dict[tuple[str, str], Reading] = {}
    for (oid,) in due:
        parent = ex.store.get(Trigger, str(oid))
        if not parent or not parent.ice or not parent.ice.signal:
            continue
        rule = parent.ice.signal
        key = (parent.symbol, rule.frame)
        if key not in readings:
            readings[key] = _reading(db, key, now)
        if readings[key].matches(rule, parent.created):
            live = replace(
                parent, ice=replace(parent.ice, started=True), triggered=now, updated=now
            )
            ex.store.put(parent.id, live, owner=parent.owner, symbol=parent.symbol, active=True)
        else:
            deadline = interval(now, rule.frame)[1]
            db.execute('UPDATE rsi_waiting SET due=? WHERE id=?', (deadline, oid))
