"""Build historical public CSV files directly from a local journal snapshot."""

import csv
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import reduce
from io import TextIOWrapper
from itertools import groupby
from typing import TYPE_CHECKING
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from agory.bars import OFFSET, interval
from agory.codec import decoder
from agory.models import Trade, fmt
from agory.rollups import MINUTE, Summary


if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import BinaryIO

    from agory.exchange import Exchange

HEADERS = {
    '1': 'instrument_name trade_id side price size created_time',
    '2': 'instrument_name open high low close vol vol_ccy vol_quote open_time confirm',
    '3': 'instrument_name funding_rate funding_time',
}
NAMES = {'1': 'trades', '2': 'candlesticks', '3': 'fundingrates'}
DIRECTORIES = {**NAMES, '3': 'swaprates'}
# Use the partial market_time index. Sequence breaks ties within one millisecond.
_RANGE = """SELECT payload FROM events WHERE kind='Trade' AND symbol=?
    AND json_extract(payload,'$.time')>=? AND json_extract(payload,'$.time')<?
    ORDER BY json_extract(payload,'$.time'),seq"""
_PRIOR = """SELECT payload FROM events WHERE kind='Trade' AND symbol=?
    AND json_extract(payload,'$.time')<? ORDER BY json_extract(payload,'$.time') DESC,seq DESC LIMIT 1"""
type Row = tuple[str, ...]


def _ticks(ex: Exchange, symbol: str, start: int, end: int) -> Iterator[Trade]:
    read = decoder(Trade).decode
    for (payload,) in ex.store.db.execute(_RANGE, (symbol, start, end)):
        yield read(payload)


def _candles(ex: Exchange, symbol: str, start: int, end: int) -> Iterator[Row]:
    previous = ex.store.db.execute(_PRIOR, (symbol, start)).fetchone()
    close = fmt(decoder(Trade).decode(previous[0]).price) if previous else ''
    minute = start
    swap = symbol.endswith('-SWAP')
    for opening, group in groupby(
        _ticks(ex, symbol, start, end), lambda tick: tick.time - tick.time % MINUTE
    ):
        # A previously traded market carries its close through empty minutes.
        # A new market has no price until its first execution.
        while close and minute < opening:
            yield symbol, close, close, close, close, '0', '0', '0', str(minute), '1'
            minute += MINUTE
        bar = reduce(Summary.then, (Summary.sample(0, tick) for tick in group))
        close = fmt(bar.close)
        volume = fmt(bar.volume)
        quote = fmt(bar.quote)
        yield (
            symbol,
            fmt(bar.opening),
            fmt(bar.high),
            fmt(bar.low),
            close,
            volume,
            volume if swap else quote,
            quote,
            str(opening),
            '1',
        )
        minute = opening + MINUTE
    while close and minute < end:
        yield symbol, close, close, close, close, '0', '0', '0', str(minute), '1'
        minute += MINUTE


@dataclass(frozen=True, slots=True)
class Archive:
    """One UTC+8 date partition. Symbols come from the exchange's instrument list."""

    module: str
    start: int
    monthly: bool
    symbols: tuple[str, ...]
    all_type: str = ''

    @property
    def end(self) -> int:
        return interval(self.start, '1M' if self.monthly else '1D')[1]

    @property
    def date(self) -> str:
        day = datetime.fromtimestamp((self.start + OFFSET) // 1000, UTC)
        return day.strftime('%Y-%m' if self.monthly else '%Y-%m-%d')

    @property
    def name(self) -> str:
        prefix = 'all' + self.all_type.lower() if self.all_type else self.symbols[0]
        return f'{prefix}-{NAMES[self.module]}-{self.date}'

    @property
    def path(self) -> str:
        folder = DIRECTORIES[self.module]
        frequency = 'monthly' if self.monthly else 'daily'
        compact = self.date.replace('-', '')
        return f'/cdn/okex/traderecords/{folder}/{frequency}/{compact}/{self.name}.zip'

    def rows(self, ex: Exchange) -> Iterator[Row]:
        end = self.end
        for symbol in self.symbols:
            if self.module == '1':
                for t in _ticks(ex, symbol, self.start, end):
                    yield symbol, t.id, t.side, fmt(t.price), fmt(t.size), str(t.time)
            elif self.module == '2':
                yield from _candles(ex, symbol, self.start, end)
            else:
                for rate in reversed(ex.funding_history(symbol, limit=-1)):
                    if self.start <= rate.time < end:
                        yield symbol, fmt(rate.funding_rate), str(rate.time)

    def write(self, ex: Exchange, dest: BinaryIO) -> int:
        """Write one deterministic ZIP without collecting the CSV or the trades in memory."""
        with ex.store.transaction():
            rows = self.rows(ex)
            first = next(rows, None)
            if first is None:
                return 0
            entry = ZipInfo(self.name + '.csv')
            entry.compress_type = ZIP_DEFLATED
            with (
                ZipFile(dest, 'w') as archive,
                archive.open(entry, 'w', force_zip64=True) as member,
                TextIOWrapper(member, encoding='utf-8', newline='') as text,
            ):
                writer = csv.writer(text)
                writer.writerow(HEADERS[self.module].split())
                writer.writerow(first)
                writer.writerows(rows)
        return dest.tell()
