"""Published date partitions for the historical market data resource."""

import re
from collections import OrderedDict
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, NamedTuple

from agory.archive import DIRECTORIES, NAMES, Archive
from agory.bars import DAY, OFFSET, interval
from agory.models import ExchangeError, Instrument


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import BinaryIO

    from agory.exchange import Exchange

PATH = '/api/v5/public/market-data-history'
PARAMS = '!module !instType instIdList instFamilyList !dateAggrType !begin !end'
# Leave room for computing the next UTC+8 month boundary in datetime.
_END = int(datetime(9999, 12, 1, tzinfo=UTC).timestamp()) * 1000 - OFFSET
MODULES = ('1', '2', '3', '4', '5', '6', '11')
_REQUIRED = [part[1:] for part in PARAMS.split() if part.startswith('!')]
type Row = dict[str, object]


class QueryError(ExchangeError):
    """HTTP 400 on the historical data endpoint."""


def _number(p: Mapping[str, str], name: str) -> int:
    raw = p[name]
    if not (len(raw) <= 15 and raw.isascii() and raw.isdecimal() and int(raw) < _END):
        raise QueryError('51000', f'Parameter {name} error')
    return int(raw)


def _periods(p: Mapping[str, str], now: int) -> list[int]:
    monthly = p['dateAggrType'] == 'monthly'
    depth = p['module'] in ('4', '5', '6')
    bar = ('1M' if monthly else '1D') + ('utc' if depth else '')
    first = interval(_number(p, 'begin'), bar)[0]
    last = interval(_number(p, 'end'), bar)[0]
    days = []
    count = 0
    while last >= first:
        count += 1
        if count > 10:
            unit = 'months' if monthly else 'days'
            raise QueryError(
                '50077' if monthly else '50076',
                f'The time interval between the start date and end date cannot exceed 10 {unit}.',
            )
        # T+2 (T+3 for depth), measured from the last day included.
        if interval(last, bar)[1] + (2 if depth else 1) * DAY <= now:
            days.append(last)
        last = interval(last - 1, bar)[0]
    return days


def _selection(p: Mapping[str, str]) -> set[str]:
    for key in _REQUIRED:
        if not p.get(key):
            raise QueryError('50014', f'Parameter {key} can not be empty')
    for key, options in (
        ('module', MODULES),
        ('instType', ('SPOT', 'SWAP')),
        ('dateAggrType', ('daily', 'monthly')),
    ):
        if p[key] not in options:
            raise QueryError('51000', f'Parameter {key} error')
    spot = p['instType'] == 'SPOT'
    module = p['module']
    if (module == '3' and spot) or (module == '11' and not spot):
        raise QueryError('50016', "Parameter instType doesn't match parameter module")
    if p['dateAggrType'] == 'monthly':
        if module == '6':
            raise QueryError('50016', "Parameter dateAggrType doesn't match parameter module")
        if module == '11':
            raise QueryError('50016', "Parameter ccyList doesn't match parameter dateAggrType")
    name = 'instIdList' if spot else 'instFamilyList'
    ids = (p.get(name) or 'ANY').split(',')
    # The table says 10. A public query for six returns 50025 with this limit.
    if len(ids) > 5:
        raise ExchangeError('50025', f'Number of {name} values exceeds the maximum limit of 5')
    return set(ids)


def partitions(ex: Exchange, p: Mapping[str, str], now: int) -> Iterator[tuple[str, list[Archive]]]:
    ids = _selection(p)
    starts = _periods(p, now)
    module = p['module']
    monthly = p['dateAggrType'] == 'monthly'
    kind = p['instType']
    if not starts or module not in NAMES:
        return
    swap = kind == 'SWAP'
    instruments = sorted(m.symbol for m in ex.store.records(Instrument) if m.swap == swap)
    if 'ANY' in ids:
        if instruments and not monthly:
            symbols = tuple(instruments)
            yield '', [Archive(module, start, False, symbols, kind) for start in starts]
    elif module != '3' or monthly:
        for symbol in instruments:
            key = symbol.removesuffix('-SWAP') if swap else symbol
            if key in ids:
                yield key, [Archive(module, start, monthly, (symbol,)) for start in starts]


def megabytes(size: int) -> str:
    mb = Decimal(size) / 1048576
    return str(mb.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)).rstrip('0').rstrip('.')


class Cached(NamedTuple):
    size: int
    body: bytes | None


MAX_CACHED_SIZE = 524288


class Catalog:
    """One reader, at most 64 small in-memory files. Large exports stream from disk."""

    def __init__(self, ex: Exchange):
        self.ex = ex
        self._seq = 0
        self._cache: OrderedDict[Archive, Cached] = OrderedDict()

    def refresh(self) -> None:
        # An operator can rewind simulation time. A late execution may affect
        # subsequent candles, even if they have no trades in their own interval.
        store = self.ex.store
        seq = store.sequence
        if self._cache and self._seq != seq:
            if seq < self._seq:
                self._cache.clear()
            else:
                (first,) = store.db.execute(
                    """SELECT min(json_extract(payload,'$.time')) FROM events
                    WHERE seq>? AND kind IN ('Trade','FundingRate')""",
                    (self._seq,),
                ).fetchone()
                if first is not None:
                    for spec in list(self._cache):
                        if spec.end > first:
                            del self._cache[spec]
        self._seq = seq

    def _size(self, spec: Archive) -> int:
        if spec in self._cache:
            self._cache.move_to_end(spec)
            return self._cache[spec].size
        with TemporaryFile('w+b') as stream:
            size = spec.write(self.ex, stream)
            stream.seek(0)
            body = stream.read() if size <= MAX_CACHED_SIZE else None
        self._cache[spec] = Cached(size, body)
        if len(self._cache) > 64:
            self._cache.popitem(last=False)
        return size

    def listing(self, p: Mapping[str, str], origin: str = '') -> Row:
        with self.ex.store.transaction():
            self.refresh()
            now = self.ex.store.clock()
            details = []
            total = 0
            for key, files in partitions(self.ex, p, now):
                amount = 0
                group = []
                for spec in files:
                    size = self._size(spec)
                    if size:
                        amount += size
                        group.append(
                            {
                                'filename': spec.name + '.zip',
                                'dateTs': str(spec.start),
                                'sizeMB': megabytes(size),
                                'url': origin + spec.path,
                            }
                        )
                if group:
                    total += amount
                    spot = p['instType'] == 'SPOT'
                    details.append(
                        {
                            'instId': key if spot else '',
                            'instFamily': '' if spot else key,
                            'instType': p['instType'],
                            'dateRangeStart': group[-1]['dateTs'],
                            'dateRangeEnd': group[0]['dateTs'],
                            'groupSizeMB': megabytes(amount),
                            'groupDetails': group,
                        }
                    )
            return {
                'ts': str(now),
                'totalSizeMB': megabytes(total),
                'dateAggrType': p['dateAggrType'],
                'details': details,
            }

    def download(self, path: str) -> bytes | BinaryIO | None:
        with self.ex.store.transaction():
            params = _decode(path)
            if not params:
                return None
            self.refresh()
            for _, files in partitions(self.ex, params, self.ex.store.clock()):
                for spec in files:
                    if spec.path == path:
                        cached = self._cache.get(spec)
                        if cached and cached.body is not None:
                            return cached.body or None
                        with ExitStack() as resources:
                            stream = resources.enter_context(TemporaryFile('w+b'))
                            if not spec.write(self.ex, stream):
                                return None
                            stream.seek(0)
                            resources.pop_all()
                            return stream
        return None


# Never resolve a user-supplied string on disk. Recompute the canonical resource
# from the market list and the publication date, even after process restart.
def _decode(path: str) -> dict[str, str] | None:
    matched = re.fullmatch(
        r'/cdn/okex/traderecords/([a-z]+)/(daily|monthly)/([0-9]{6,8})/([A-Z0-9-]+|allspot|allswap)-[a-z]+-[0-9-]+\.zip',
        path,
    )
    if not matched:
        return None
    folder, freq, stamp, prefix = matched.groups()
    module = next((n for n, dir_name in DIRECTORIES.items() if folder == dir_name), None)
    if not module:
        return None
    try:
        time = datetime.strptime(stamp, '%Y%m' if freq == 'monthly' else '%Y%m%d').replace(
            tzinfo=UTC
        )
    except ValueError:
        return None
    ts = str(max(0, int(time.timestamp()) * 1000 - OFFSET))
    if int(ts) >= _END:
        return None
    swap = prefix == 'allswap' or (prefix.endswith('-SWAP') and prefix.count('-') == 2)
    if prefix in ('allspot', 'allswap'):
        key = 'ANY'
    else:
        key = prefix.removesuffix('-SWAP') if swap else prefix
    if (module == '3' and not swap) or not key:
        return None
    return {
        'module': module,
        'dateAggrType': freq,
        'begin': ts,
        'end': ts,
        'instType': 'SWAP' if swap else 'SPOT',
        'instFamilyList' if swap else 'instIdList': key,
    }
