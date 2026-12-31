"""Transport-independent projections for one OKX public subscription at a time."""

import json
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import zip_longest
from typing import TYPE_CHECKING, Any
from zlib import crc32

from agory.market import public_data
from agory.models import ExchangeError, fmt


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
    # Trades are event-only. Do not replay pre-subscription trades.
    seq = ex.store.sequence
    if cursor.sequence < 0:
        cursor.sequence = seq
    params = {'instId': arg['instId'], 'before': str(cursor.sequence)}
    frames: list[Frame] = []
    while seq > cursor.sequence:
        page = public_data(ex, MARKET + 'history-trades', params)
        for trade in page:
            assert isinstance(trade, dict)
            params['after'] = str(trade['tradeId'])
            frames.append(
                {
                    'arg': arg.copy(),
                    'data': [{**trade, 'count': '1', 'seqId': int(params['after'])}],
                }
            )
        if len(page) < 100:
            break
    cursor.sequence = seq
    frames.reverse()
    return frames


def _candles(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    params = {
        'instId': arg['instId'],
        'bar': arg['channel'][6:],
        'limit': '1' if cursor.subscription is None else '300',
    }
    frames: list[Frame] = []
    while True:
        page = public_data(ex, MARKET + 'history-candles', params)
        for bar in page:
            assert isinstance(bar, list)
            if cursor.candle and (int(bar[0]) < int(cursor.candle[0]) or bar == cursor.candle):
                break
            frames.append({'arg': arg.copy(), 'data': [bar]})
            params['after'] = bar[0]
        else:
            if len(page) == 300:
                continue
        break
    if frames:
        cursor.candle = frames[0]['data'][0].copy()
    frames.reverse()
    return frames


def _snapshot(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    instruments = arg['channel'] == 'instruments'
    path = '/api/v5/public/instruments' if instruments else MARKET + 'ticker'
    rows = public_data(ex, path, arg)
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
    key = 'instType' if channel == 'instruments' else 'instId'
    if set(arg) != {'channel', key} or (
        cursor.subscription is not None and cursor.subscription != arg
    ):
        raise ExchangeError('60012', 'Invalid subscription or reused cursor')
    with ex.store.transaction():
        if key == 'instId':
            ex.instrument(arg[key])
        if channel in DEPTH:
            frames = _book(ex, arg, cursor)
        elif channel == 'trades':
            frames = _trades(ex, arg, cursor)
        elif channel.startswith('candle'):
            frames = _candles(ex, arg, cursor)
        elif channel in ('tickers', 'instruments'):
            frames = _snapshot(ex, arg, cursor)
        else:
            raise ExchangeError('60012', 'Unknown channel')
        cursor.subscription = arg.copy()
        return frames
