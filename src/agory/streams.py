"""Transport-independent projections for one OKX public subscription at a time."""

import json
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import zip_longest
from typing import TYPE_CHECKING, Any
from zlib import crc32

from agory.market import public_data
from agory.models import UNIT, ExchangeError, Trade, fmt
from agory.swap import Liquidation


if TYPE_CHECKING:
    from agory.exchange import Exchange

type Frame = dict[str, Any]
type Levels = dict[int, tuple[int, int]]
DEPTH = {'books': 400, 'books5': 5, 'bbo-tbt': 1}
MARKET = '/api/v5/market/'


@dataclass(slots=True)
class MarketCursor:
    """Use a fresh cursor on resubscribe to request a new snapshot."""

    subscription: dict[str, str] | None = None
    sequence: int = -1
    book: dict[str, Levels] = field(default_factory=dict)
    candle: list[str] | None = None
    digest: bytes = b''


def _checksum(book: dict[str, Levels]) -> int:
    # Legacy signed CRC over the interleaved top 25, including unmatched levels.
    sides = [list(book[side].items())[:25] for side in ('bids', 'asks')]
    parts = []
    for pair in zip_longest(*sides):
        for level in pair:
            if level is not None:
                price, (size, _) = level
                parts.extend((fmt(price), fmt(size)))
    value = crc32(':'.join(parts).encode())
    return value if value < 2**31 else value - 2**32


def _book(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    channel = arg['channel']
    depth = ex.order_book(arg['instId'], DEPTH[channel])
    book = {side: {px: (sz, count) for px, sz, count in levels} for side, levels in depth.items()}
    if cursor.book == book:
        return []
    update = channel == 'books' and bool(cursor.book)
    seq = ex.store.sequence
    row: Frame = {'ts': str(ex.store.clock()), 'seqId': seq}
    if channel == 'books':
        row.update(prevSeqId=cursor.sequence, checksum=_checksum(book))
    for side, current in book.items():
        old = cursor.book[side] if update else {}
        prices = sorted(current.keys() | old.keys(), reverse=side == 'bids')
        row[side] = [
            [fmt(px), fmt(size), '0', str(count)]
            for px in prices
            if current.get(px) != old.get(px)
            for size, count in [current.get(px, (0, 0))]
        ]
    cursor.book = book
    cursor.sequence = seq
    return [{'arg': arg.copy(), 'action': 'update' if update else 'snapshot', 'data': [row]}]


def _trades(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    seq = ex.store.sequence
    previous = cursor.sequence
    cursor.sequence = seq
    if previous < 0:
        return []
    trades = ex.store.records(Trade, symbol=arg['instId'], since=previous, limit=2001)
    if len(trades) > 2000:
        raise ExchangeError('60014', 'Resubscribe and reconcile trades')
    return [
        {
            'arg': arg.copy(),
            'data': [
                {
                    'instId': t.symbol,
                    'tradeId': t.id,
                    'px': fmt(t.price),
                    'sz': fmt(t.size),
                    'side': t.side,
                    'ts': str(t.time),
                    'count': '1',
                    'seqId': int(t.id),
                    'source': '0',
                }
            ],
        }
        for t in reversed(trades)
    ]


def _liquidations(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    if arg['instType'] != 'SWAP':
        raise ExchangeError('60012', 'Expected SWAP')
    previous = cursor.sequence
    cursor.sequence = ex.store.sequence
    if previous < 0:
        return []
    events = ex.store.records(Liquidation, since=previous, limit=2001)
    if len(events) > 2000:
        raise ExchangeError('60014', 'Resubscribe to liquidations')
    frames = []
    for item in reversed(events):
        if not item.filled:
            continue
        family = item.symbol.removesuffix('-SWAP')
        order = ex.get_order(item.owner, item.order_id)
        detail = {
            'side': order.side,
            'posSide': 'long' if item.size > 0 else 'short',
            'sz': fmt(item.filled),
            'ts': str(item.time),
            'bkPx': '',
            'bkLoss': fmt(item.insurance),
            'ccy': 'USDT',
            'fillPx': fmt(order.value * UNIT // order.filled),
        }
        row = {
            'instType': 'SWAP',
            'instId': item.symbol,
            'uly': family,
            'instFamily': family,
            'details': [detail],
        }
        frames.append({'arg': arg.copy(), 'data': [row]})
    return frames


def business_channel(name: str) -> bool:
    return name == 'trades-all' or name.startswith(('candle', 'index-candle', 'mark-price-candle'))


def _candles(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    prefix, _, bar = arg['channel'].partition('candle')
    path = MARKET + 'history-' + prefix + 'candles'
    batch = 100 if prefix else 300
    params = {
        'instId': arg['instId'],
        'bar': bar,
        'limit': '1' if cursor.subscription is None else str(batch),
    }
    frames: list[Frame] = []
    while True:
        page = public_data(ex, path, params)
        for bar in page:
            assert isinstance(bar, list)
            if cursor.candle and (int(bar[0]) < int(cursor.candle[0]) or bar == cursor.candle):
                break
            frames.append({'arg': arg.copy(), 'data': [bar]})
            params['after'] = bar[0]
        else:
            if len(page) == batch:
                continue
        break
    if frames:
        cursor.candle = frames[0]['data'][0].copy()
    frames.reverse()
    return frames


def _snapshot(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    channel = arg['channel']
    if channel in ('tickers', 'index-tickers'):
        path = MARKET + ('ticker' if channel == 'tickers' else channel)
    else:
        path = '/api/v5/public/' + channel
    params = {k: v for k, v in arg.items() if k != 'channel'}
    if channel in ('mark-price', 'open-interest'):
        params['instType'] = 'SWAP'
    rows = public_data(ex, path, params)
    if channel == 'instruments':
        for row in rows:
            if isinstance(row, dict):
                row.pop('maxLmtAmt', None)
                row.pop('maxMktAmt', None)
    if not rows and channel in ('mark-price', 'open-interest'):
        raise ExchangeError('60012', 'Expected a swap instrument')
    comparable = [
        {k: v for k, v in row.items() if k != 'ts'} for row in rows if isinstance(row, dict)
    ]
    digest = sha256(json.dumps(comparable, sort_keys=True).encode()).digest()
    if digest == cursor.digest:
        return []
    cursor.digest = digest
    return [{'arg': arg.copy(), 'data': rows}]


def market_update(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    """Return zero or more JSON-ready pushes in delivery order, without network I/O."""
    if not isinstance(arg, dict) or not all(isinstance(v, str) and v for v in arg.values()):
        raise ExchangeError('60012', 'Invalid subscription')
    channel = arg.get('channel', '')
    key = 'instType' if channel in ('instruments', 'liquidation-orders') else 'instId'
    if set(arg) != {'channel', key} or (
        cursor.subscription is not None and cursor.subscription != arg
    ):
        raise ExchangeError('60012', 'Invalid subscription or reused cursor')
    with ex.store.transaction():
        if key == 'instId':
            ex.instrument(arg[key])
        if channel in DEPTH:
            frames = _book(ex, arg, cursor)
        elif channel == 'liquidation-orders':
            frames = _liquidations(ex, arg, cursor)
        elif channel in ('trades', 'trades-all'):
            frames = _trades(ex, arg, cursor)
        elif business_channel(channel):
            frames = _candles(ex, arg, cursor)
        elif channel in (
            'tickers',
            'instruments',
            'mark-price',
            'funding-rate',
            'open-interest',
            'index-tickers',
        ):
            frames = _snapshot(ex, arg, cursor)
        else:
            raise ExchangeError('60012', 'Unknown channel')
        cursor.subscription = arg.copy()
        return frames
