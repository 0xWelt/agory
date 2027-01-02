"""Quarterly trading account statements pinned to the bill sequence at application."""

import csv
from dataclasses import dataclass
from datetime import UTC, datetime
from io import TextIOWrapper
from typing import TYPE_CHECKING
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from agory.history import DAY
from agory.models import Bill, ExchangeError
from agory.trading import bill_details


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import BinaryIO

    from agory.exchange import Exchange


COLUMNS = [
    'instType',
    'billId',
    'subType',
    'ts',
    'balChg',
    'posBalChg',
    'bal',
    'posBal',
    'sz',
    'px',
    'ccy',
    'pnl',
    'fee',
    'mgnMode',
    'instId',
    'ordId',
    'execType',
    'interest',
    'tag',
    'fillTime',
    'tradeId',
    'clOrdId',
    'fillIdxPx',
    'fillMarkPx',
    'fillPxVol',
    'fillPxUsd',
    'fillMarkVol',
    'fillFwdPx',
]

PROCESSING = 2 * 3600000
RETAIN = 30 * DAY
QUARTERS = ('Q1', 'Q2', 'Q3', 'Q4')
EARLIEST = 1612137600000  # 2021-02-01, UTC.


def _invalid(field: str) -> ExchangeError:
    return ExchangeError('51000', f'Parameter {field} error')


@dataclass(frozen=True, slots=True)
class Selection:
    owner: str
    year: str
    quarter: str
    types: tuple[str, ...]
    start: int
    end: int

    @property
    def key(self) -> str:
        return ':'.join((self.owner, self.year, self.quarter, ','.join(self.types)))


@dataclass(frozen=True, slots=True)
class Statement:
    selection: Selection
    seq: int
    time: int

    def ready(self, now: int) -> bool:
        return self.time + PROCESSING <= now


def selection(owner: str, p: Mapping[str, object], now: int) -> Selection:
    for field in ('year', 'quarter'):
        if field not in p or p[field] == '':
            raise ExchangeError('50014', f'Parameter {field} can not be empty.')
    year = p['year']
    quarter = p['quarter']
    if not isinstance(year, str) or len(year) != 4 or not year.isascii() or not year.isdecimal():
        raise _invalid('year')
    if not isinstance(quarter, str) or quarter not in QUARTERS:
        raise _invalid('quarter')
    if int(year) < 2021:
        # The Chinese error table distinguishes the lower bound from 51611.
        raise ExchangeError('51610', '只允许下载 2021 年第一季度以来的历史账单流水')
    if int(year) > datetime.fromtimestamp(now // 1000, UTC).year:
        raise _invalid('year')
    month = 1 + 3 * QUARTERS.index(quarter)
    start = int(datetime(int(year), month, 1, tzinfo=UTC).timestamp()) * 1000
    if start > now:
        raise _invalid('quarter')
    end = (
        int(datetime(int(year) + (month == 10), (month + 2) % 12 + 1, 1, tzinfo=UTC).timestamp())
        * 1000
    )
    if end > now:
        raise ExchangeError(
            '51611', "You can't download billing statements for the current quarter."
        )
    types: tuple[str, ...] = ()
    if 'type' in p:
        raw = p['type']
        if not isinstance(raw, str) or not all(
            v.isascii() and v.isdecimal() for v in raw.split(',')
        ):
            raise _invalid('type')
        types = tuple(sorted(set(raw.split(','))))
    return Selection(owner, year, quarter, types, max(EARLIEST, start), end)


def _current(ex: Exchange, q: Selection, now: int) -> Statement | None:
    old = ex.store.get(Statement, q.key)
    return old if old and old.time <= now < old.time + RETAIN else None


def apply(ex: Exchange, owner: str, p: Mapping[str, object]) -> dict[str, str]:
    store = ex.store
    with store.transaction(write=True):
        ex.account(owner)
        now = store.clock()
        q = selection(owner, p, now)
        previous = _current(ex, q, now)
        if previous:
            if not previous.ready(now):
                raise ExchangeError(
                    '51607', 'Your previous download request is still being processed'
                )
            return {'ts': str(previous.time), 'result': 'true'}
        statement = Statement(q, store.sequence + 1, now)
        store.put(q.key, statement, owner=owner)
        return {'ts': str(now), 'result': 'false'}


def lookup(ex: Exchange, owner: str, p: Mapping[str, object]) -> Statement:
    with ex.store.transaction():
        ex.account(owner)
        now = ex.store.clock()
        result = _current(ex, selection(owner, p, now), now)
        if not result:
            raise ExchangeError(
                '51604', 'Initiate a download request before obtaining the hyperlink'
            )
        return result


def _rows(ex: Exchange, statement: Statement) -> Iterator[list[str]]:
    q = statement.selection
    for b in ex.store.by_id(Bill, q.owner, after=statement.seq):
        if (
            q.start <= b.time < q.end
            and (row := bill_details(ex, b))
            and (not q.types or row['type'] in q.types)
        ):
            yield [row.get(name, '') for name in COLUMNS]


def write(ex: Exchange, statement: Statement, dest: BinaryIO) -> int:
    """Serialize directly into a private file. No account identifiers appear in its name."""
    q = statement.selection
    entry = ZipInfo(f'bills-{q.year}-{q.quarter}.csv')
    entry.compress_type = ZIP_DEFLATED
    with ex.store.transaction():
        ex.account(q.owner)
        with (
            ZipFile(dest, 'w') as archive,
            archive.open(entry, 'w', force_zip64=True) as member,
            TextIOWrapper(member, encoding='utf-8', newline='') as text,
        ):
            writer = csv.writer(text)
            writer.writerow(COLUMNS)
            writer.writerows(_rows(ex, statement))
    return dest.tell()
