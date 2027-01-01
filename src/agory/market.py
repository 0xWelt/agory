"""OKX public snapshots derived solely from the local exchange journal."""

from itertools import groupby, takewhile
from typing import TYPE_CHECKING
from zlib import crc32

from agory.bars import DAY, OFFSET, interval, number
from agory.models import ExchangeError, Instrument, Trade, fmt, multiply
from agory.swap_market import SWAP_PATHS, swap_data


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange


PUBLIC_PATHS = (
    *SWAP_PATHS,
    '/api/v5/public/time',
    '/api/v5/public/instruments',
    '/api/v5/system/status',
    '/api/v5/market/ticker',
    '/api/v5/market/tickers',
    '/api/v5/market/books',
    '/api/v5/market/books-full',
    '/api/v5/market/trades',
    '/api/v5/market/history-trades',
    '/api/v5/market/candles',
    '/api/v5/market/history-candles',
)
type Row = dict[str, object] | list[str]


def inst_type(symbol: str) -> str:
    return 'SWAP' if symbol.endswith('-SWAP') and symbol.count('-') == 2 else 'SPOT'


def inst_id_code(symbol: str) -> int:
    """Stable local code independent of registration order and process hash seed."""
    return crc32(symbol.encode()) & 0x7FFFFFFF or 1


def fee_groups(ex: Exchange) -> dict[str, str]:
    """Map distinct local schedules to ordinary v5 groups in listing order.

    Never assign a special product tier to represent another fee schedule.
    An ungrouped schedule remains queryable by instrument or family.
    """
    slots = {False: iter(('12', '13', '14')), True: iter(('4', '5'))}
    rates: dict[tuple[bool, int, int], str] = {(False, 0, 0): '11'}
    groups = {}
    with ex.store.lock:
        instruments = {m.symbol: m for m in ex.store.records(Instrument)}
        for row in ex.store.db.execute(
            "SELECT key FROM events WHERE kind='Instrument' GROUP BY key ORDER BY MIN(seq)"
        ):
            m = instruments[row[0]]
            rate = (m.swap, m.maker, m.taker)
            if rate not in rates:
                rates[rate] = next(slots[m.swap], '')
            groups[m.symbol] = rates[rate]
    return groups


def _instrument(m: Instrument, group: str) -> dict[str, object]:
    swap = m.swap
    family = m.symbol.removesuffix('-SWAP') if swap else ''
    return {
        'instId': m.symbol,
        'instIdCode': inst_id_code(m.symbol),
        'groupId': group,
        'instType': inst_type(m.symbol),
        'baseCcy': '' if swap else m.base,
        'quoteCcy': '' if swap else m.quote,
        'uly': family,
        'instFamily': family,
        'settleCcy': m.quote if swap else '',
        'tickSz': fmt(m.tick),
        'lotSz': fmt(m.lot),
        'minSz': fmt(m.minimum),
        'state': 'live' if m.enabled else 'suspend',
        'ctVal': '1' if swap else '',
        'ctMult': '1' if swap else '',
        'ctValCcy': m.base if swap else '',
        'ctType': 'linear' if swap else '',
        'listTime': '',
        'expTime': '',
        'lever': '100' if swap else '',
        'ruleType': 'normal',
        'maxLmtSz': '',
        'maxMktSz': '',
        'maxLmtAmt': '',
        'maxMktAmt': '',
    }


def _ticker(ex: Exchange, symbol: str, now: int) -> dict[str, object]:
    trades = ex.trades(symbol, limit=1)
    recent = list(takewhile(lambda t: t.time >= now - DAY, ex.store.samples(Trade, symbol)))
    book = ex.order_book(symbol, 1)

    def opening(start: int) -> str:
        return next((fmt(t.price) for t in reversed(recent) if t.time >= start), '')

    result: dict[str, object] = {
        'instType': inst_type(symbol),
        'instId': symbol,
        'ts': str(now),
        'last': fmt(trades[0].price) if trades else '',
        'lastSz': fmt(trades[0].size) if trades else '',
        'open24h': opening(now - DAY),
        'high24h': fmt(max(t.price for t in recent)) if recent else '',
        'low24h': fmt(min(t.price for t in recent)) if recent else '',
        'vol24h': fmt(sum(t.size for t in recent)),
        'volCcy24h': fmt(
            sum(
                t.size if inst_type(symbol) == 'SWAP' else multiply(t.price, t.size) for t in recent
            )
        ),
        'sodUtc0': opening(now - now % DAY),
        'sodUtc8': opening(now - (now + OFFSET) % DAY),
    }
    for side in ('ask', 'bid'):
        levels = book[side + 's']
        result[side + 'Px'] = fmt(levels[0][0]) if levels else ''
        result[side + 'Sz'] = fmt(levels[0][1]) if levels else ''
    return result


def _trades(ex: Exchange, symbol: str, p: Mapping[str, str], *, history: bool) -> list[Row]:
    limit = number(p, 'limit', 100, 100 if history else 500)
    mode = p.get('type', '1') if history else '1'
    if mode not in ('1', '2') or (mode == '2' and 'before' in p):
        raise ExchangeError('51000', 'Invalid trade pagination')
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -1)
    rows: list[Row] = []
    trades = (
        ex.store.samples(Trade, symbol, after=after, before=before)
        if history and mode == '1'
        else ex.store.samples(Trade, symbol)
    )
    for t in trades:
        if history and not before < (int(t.id) if mode == '1' else t.time) < after:
            continue
        rows.append(
            {
                'instId': symbol,
                'tradeId': t.id,
                'px': fmt(t.price),
                'sz': fmt(t.size),
                'side': t.side,
                'ts': str(t.time),
                'source': '0',
            }
        )
        if len(rows) == limit:
            break
    return rows


def _candles(
    ex: Exchange, symbol: str, p: Mapping[str, str], now: int, *, history: bool
) -> list[Row]:
    bar = p.get('bar', '1m')
    if bar == '1s' and not history:
        raise ExchangeError('51000', '1s requires history-candles')
    interval(now, bar)
    limit = number(p, 'limit', 100, 300)
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -DAY * 100)
    rows: list[Row] = []

    def bucket(t: Trade) -> tuple[int, int]:
        return interval(t.time, bar)

    for i, ((start, end), group) in enumerate(groupby(ex.store.samples(Trade, symbol), bucket)):
        if (not history and i >= 1440) or start <= before:
            break
        if start >= after:
            continue
        trades = list(group)
        prices = [t.price for t in trades]
        quote = fmt(sum(multiply(t.price, t.size) for t in trades))
        rows.append(
            [
                str(start),
                fmt(prices[-1]),
                fmt(max(prices)),
                fmt(min(prices)),
                fmt(prices[0]),
                fmt(sum(t.size for t in trades)),
                fmt(sum(t.size for t in trades)) if inst_type(symbol) == 'SWAP' else quote,
                quote,
                '1' if end <= now else '0',
            ]
        )
        if len(rows) == limit:
            break
    return rows


def public_data(ex: Exchange, path: str, params: Mapping[str, str]) -> list[Row]:
    """Return the OKX data array. The transport owns the response envelope."""
    if path not in PUBLIC_PATHS:
        raise ExchangeError('50115', 'Unknown public endpoint')
    if path in SWAP_PATHS:
        return swap_data(ex, path, params)
    return _snapshot(ex, path, params)


def _snapshot(ex: Exchange, path: str, params: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[1]
    now = ex.store.clock()
    if name in ('time', 'status'):
        return [{'ts': str(now)}] if name == 'time' else []
    symbol = params.get('instId', '')
    if name in ('instruments', 'tickers'):
        kind = params.get('instType')
        if kind not in ('SPOT', 'SWAP'):
            raise ExchangeError('51000', 'Expected instType')
        if name == 'instruments' and params.keys() - {'instType', 'instFamily', 'instId'}:
            raise ExchangeError('51000', 'Unsupported instrument parameter')
        groups = fee_groups(ex) if name == 'instruments' else {}
        family = params.get('instFamily', params.get('uly', ''))
        markets = [ex.instrument(symbol)] if symbol else ex.store.records(Instrument)
        return [
            _instrument(m, groups[m.symbol])
            if name == 'instruments'
            else _ticker(ex, m.symbol, now)
            for m in markets
            if inst_type(m.symbol) == kind
            and (not family or m.symbol.removesuffix('-SWAP') == family)
        ]
    if not symbol:
        raise ExchangeError('51000', 'Expected instId')
    ex.instrument(symbol)
    if name == 'ticker':
        return [_ticker(ex, symbol, now)]
    if name in ('books', 'books-full'):
        size = number(params, 'sz', 1, 400 if name == 'books' else 5000)
        book = ex.order_book(symbol, size)
        padding = ['0'] if name == 'books' else []
        return [
            {
                'ts': str(now),
                **({'seqId': ex.store.sequence} if name == 'books' else {}),
                **{
                    side: [[fmt(px), fmt(sz), *padding, str(count)] for px, sz, count in levels]
                    for side, levels in book.items()
                },
            }
        ]
    if name.endswith('trades'):
        return _trades(ex, symbol, params, history=name == 'history-trades')
    return _candles(ex, symbol, params, now, history=name == 'history-candles')
