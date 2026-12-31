"""OKX public snapshots derived solely from the local exchange journal."""

from datetime import UTC, datetime
from itertools import groupby
from typing import TYPE_CHECKING
from zlib import crc32

from agory.models import ExchangeError, Instrument, Trade, fmt, multiply


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange


PUBLIC_PATHS = (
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
DAY = 86_400_000
OFFSET = DAY // 3
SHORT = {
    '1s': 1000,
    '1m': 60000,
    '3m': 180000,
    '5m': 300000,
    '15m': 900000,
    '30m': 1800000,
    '1H': 3600000,
    '2H': 7200000,
    '4H': 14400000,
}
LONG = {'6H': DAY // 4, '12H': DAY // 2, '1D': DAY, '2D': 2 * DAY, '3D': 3 * DAY, '1W': 7 * DAY}


def inst_type(symbol: str) -> str:
    return 'SWAP' if symbol.endswith('-SWAP') else 'SPOT'


def inst_id_code(symbol: str) -> int:
    """Stable local code independent of registration order and process hash seed."""
    return crc32(symbol.encode()) & 0x7FFFFFFF or 1


def _instrument(m: Instrument) -> dict[str, object]:
    swap = inst_type(m.symbol) == 'SWAP'
    family = m.symbol.removesuffix('-SWAP') if swap else ''
    return {
        'instId': m.symbol,
        'instIdCode': inst_id_code(m.symbol),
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
        'ctVal': '',
        'ctMult': '',
        'ctValCcy': '',
        'ctType': '',
        'listTime': '',
        'expTime': '',
        'lever': '',
        'ruleType': 'normal',
        'maxLmtSz': '',
        'maxMktSz': '',
        'maxLmtAmt': '',
        'maxMktAmt': '',
    }


def _number(p: Mapping[str, str], key: str, default: int, maximum: int | None = None) -> int:
    if key not in p:
        return default
    raw = p[key]
    if not (len(raw) <= 20 and raw.isascii() and raw.isdecimal()):
        raise ExchangeError('51000', f'Invalid {key}')
    n = int(raw)
    if maximum is not None and not 1 <= n <= maximum:
        raise ExchangeError('51000', f'Invalid {key}')
    return n


def _ticker(ex: Exchange, symbol: str, now: int) -> dict[str, object]:
    trades = ex.trades(symbol, limit=-1)
    recent = [t for t in trades if t.time >= now - DAY]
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
        'volCcy24h': fmt(sum(multiply(t.price, t.size) for t in recent)),
        'sodUtc0': opening(now - now % DAY),
        'sodUtc8': opening(now - (now + OFFSET) % DAY),
    }
    for side in ('ask', 'bid'):
        levels = book[side + 's']
        result[side + 'Px'] = fmt(levels[0][0]) if levels else ''
        result[side + 'Sz'] = fmt(levels[0][1]) if levels else ''
    return result


def _trades(ex: Exchange, symbol: str, p: Mapping[str, str], *, history: bool) -> list[Row]:
    limit = _number(p, 'limit', 100, 100 if history else 500)
    mode = p.get('type', '1') if history else '1'
    if mode not in ('1', '2') or (mode == '2' and 'before' in p):
        raise ExchangeError('51000', 'Invalid trade pagination')
    after = _number(p, 'after', 10**21)
    before = _number(p, 'before', -1)
    rows: list[Row] = []
    for t in ex.trades(symbol, limit=-1 if history else limit):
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


def _interval(ts: int, bar: str) -> tuple[int, int]:
    if bar in SHORT:
        return ts - ts % SHORT[bar], ts - ts % SHORT[bar] + SHORT[bar]
    unit = bar.removesuffix('utc')
    shift = OFFSET if unit == bar else 0
    if unit in LONG:
        # Epoch was Thursday. Week bars start on Monday.
        anchor = 4 * DAY if unit == '1W' else 0
        start = ts - (ts + shift - anchor) % LONG[unit]
        return start, start + LONG[unit]
    if unit not in ('1M', '3M'):
        raise ExchangeError('51000', 'Invalid bar')
    dt = datetime.fromtimestamp((ts + shift) // 1000, UTC)
    months = int(unit[0])
    month = dt.month - 1 - (dt.month - 1) % months

    def boundary(index: int) -> int:
        return (
            int(datetime(dt.year + index // 12, index % 12 + 1, 1, tzinfo=UTC).timestamp()) * 1000
            - shift
        )

    return boundary(month), boundary(month + months)


def _candles(
    ex: Exchange, symbol: str, p: Mapping[str, str], now: int, *, history: bool
) -> list[Row]:
    bar = p.get('bar', '1m')
    if bar == '1s' and not history:
        raise ExchangeError('51000', '1s requires history-candles')
    _interval(now, bar)
    limit = _number(p, 'limit', 100, 300)
    after = _number(p, 'after', 10**21)
    before = _number(p, 'before', -DAY * 100)
    rows: list[Row] = []

    def bucket(t: Trade) -> tuple[int, int]:
        return _interval(t.time, bar)

    for i, ((start, end), group) in enumerate(groupby(ex.trades(symbol, limit=-1), bucket)):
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
                quote,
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
    name = path.rsplit('/', 1)[1]
    now = ex.store.clock()
    if name in ('time', 'status'):
        return [{'ts': str(now)}] if name == 'time' else []
    symbol = params.get('instId', '')
    if name in ('instruments', 'tickers'):
        kind = params.get('instType')
        if kind not in ('SPOT', 'SWAP'):
            raise ExchangeError('51000', 'Expected instType')
        markets = [ex.instrument(symbol)] if symbol else ex.store.records(Instrument)
        return [
            _instrument(m) if name == 'instruments' else _ticker(ex, m.symbol, now)
            for m in markets
            if inst_type(m.symbol) == kind
        ]
    if not symbol:
        raise ExchangeError('51000', 'Expected instId')
    ex.instrument(symbol)
    if name == 'ticker':
        return [_ticker(ex, symbol, now)]
    if name in ('books', 'books-full'):
        size = _number(params, 'sz', 1, 400 if name == 'books' else 5000)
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
