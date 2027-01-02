"""Transport-independent projections for one OKX public subscription at a time."""

import json
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import groupby
from typing import TYPE_CHECKING, Any

from agory.depth import DepthView
from agory.market import public_data, trade_candles
from agory.models import ExchangeError, Fill, fmt
from agory.swap import Liquidation
from agory.swap_market import reference_candles


if TYPE_CHECKING:
    from agory.depth import Snapshot
    from agory.exchange import Exchange

type Frame = dict[str, Any]
# In the documented delivery order for one symbol on one connection.
FAST_DEPTH = {'books-l2-tbt': 400, 'books50-l2-tbt': 50}
DEPTH = {'bbo-tbt': 1, 'bbo-rpi-tbt': 1, **FAST_DEPTH, 'books': 400, 'books-rpi': 400, 'books5': 5}
DEPTH_PRIORITY = {channel: i for i, channel in enumerate(DEPTH)}
# Milliseconds between pushes, independent of how often the client sends data.
MIN_PERIOD = {
    **dict.fromkeys(FAST_DEPTH, 10),
    'books': 100,
    'books-rpi': 100,
    'bbo-rpi-tbt': 10,
    'books5': 100,
    'bbo-tbt': 10,
    'tickers': 100,
    'price-limit': 200,
    'mark-price': 200,
    'index-tickers': 100,
    'open-interest': 3000,
    'funding-rate': 30000,
}
REPEAT = {
    'mark-price': 10000,
    'index-tickers': 60000,
    'funding-rate': 30000,
    **dict.fromkeys(DEPTH, 60000),
}
PAGE = 256
MARKET = '/api/v5/market/'


@dataclass(slots=True)
class MarketCursor:
    """Use a fresh cursor on resubscribe to request a new snapshot."""

    subscription: dict[str, str] | None = None
    sequence: int = -1
    book: Snapshot | None = None
    candle: list[str] | None = None
    digest: bytes = b''
    instruments: dict[str, dict[str, object]] = field(default_factory=dict)
    last_sent: int = -1

    def ready(self, channel: str, now: int) -> bool:
        if self.last_sent < 0:
            return True
        delay = 1000 if 'candle' in channel else MIN_PERIOD.get(channel, 0)
        return now - self.last_sent >= delay

    def repeat(self, channel: str, now: int) -> bool:
        return channel in REPEAT and now - self.last_sent >= REPEAT[channel]


def _book(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    channel = arg['channel']
    symbol, limit = arg['instId'], DEPTH[channel]
    view = DepthView() if ex.store.writing else ex.depths[symbol, channel]
    book = view.snapshot(ex.store.book(symbol), limit, channel)
    now = ex.store.clock()
    idle = cursor.book == book
    if idle and not cursor.repeat(channel, now):
        return []
    incremental = channel in ('books', 'books-rpi') or channel in FAST_DEPTH
    update = incremental and cursor.book is not None
    seq = cursor.sequence if idle else view.sequence
    row: Frame = {'ts': str(now), 'seqId': seq}
    if incremental:
        row['prevSeqId'] = cursor.sequence
    if channel == 'books' or channel in FAST_DEPTH:
        row['checksum'] = 0
    row.update(view.fields(cursor.book if update else None))
    cursor.book = book
    cursor.sequence = seq
    frame: Frame = {'arg': arg.copy(), 'data': [row]}
    if incremental:
        frame['action'] = 'update' if update else 'snapshot'
    return [frame]


def _trades(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    if cursor.sequence < 0:
        cursor.sequence = ex.store.sequence
        return []
    aggregate = arg['channel'] == 'trades'
    # The taker fill links the public trade ID to its aggressor without changing
    # prior journal entries. The order ID stays internal even for aggregated data.
    fills = (
        fill
        for fill in ex.store.follow(Fill, cursor.sequence, symbol=arg['instId'])
        if fill.maker is False
    )
    frames: list[Frame] = []
    for _, group in groupby(
        fills, lambda f: (f.order_id if aggregate else f.trade_id, f.price, f.rpi)
    ):
        last = None
        size, count = 0, 0
        for fill in group:
            last = fill
            size += fill.size
            count += 1
        assert last is not None
        row: Frame = {
            'instId': last.symbol,
            'tradeId': last.trade_id,
            'px': fmt(last.price),
            'sz': fmt(size),
            'side': last.side,
            'ts': str(last.time),
            'source': '1' if last.rpi else '0',
        }
        if aggregate:
            row.update(count=str(count), seqId=int(last.trade_id))
        frames.append({'arg': arg.copy(), 'data': [row]})
        if len(frames) == PAGE:
            # groupby may have read ahead. Advance only through the last complete group.
            cursor.sequence = int(last.id)
            return frames
    cursor.sequence = ex.store.sequence
    return frames


def _liquidations(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    if arg['instType'] != 'SWAP':
        raise ExchangeError('60012', 'Expected SWAP')
    if cursor.sequence < 0:
        cursor.sequence = ex.store.sequence
        return []
    frames = []
    for item in ex.store.follow(Liquidation, cursor.sequence):
        if not item.filled:
            continue
        detail = {
            'side': 'sell' if item.size > 0 else 'buy',
            'posSide': item.pos_side,
            'sz': fmt(item.filled),
            'ts': str(item.time),
            'bkPx': fmt(item.mark_price),
            'bkLoss': fmt(item.insurance),
            'ccy': '',
        }
        row = {
            'instType': 'SWAP',
            'instId': item.symbol,
            'uly': item.symbol.removesuffix('-SWAP'),
            'details': [detail],
        }
        frames.append({'arg': arg.copy(), 'data': [row]})
        if len(frames) == PAGE:
            cursor.sequence = int(item.id)
            return frames
    cursor.sequence = ex.store.sequence
    return frames


def business_channel(name: str) -> bool:
    return name == 'trades-all' or name.startswith(('candle', 'index-candle', 'mark-price-candle'))


def _candles(ex: Exchange, arg: dict[str, str], cursor: MarketCursor) -> list[Frame]:
    prefix, _, bar = arg['channel'].partition('candle')
    # Business channels have their own periods. Reuse the bar calculation,
    # keeping the REST history request rules out of the subscription.
    symbol = arg['instId']
    if prefix:
        if bar == '1s':
            raise ExchangeError('60018', 'Unsupported reference candle')
        ex.swap_status(symbol + '-SWAP' if prefix == 'index-' else symbol)
    batch = 100 if prefix else 300
    params = {
        'instId': arg['instId'],
        'bar': bar,
        'limit': '1' if cursor.subscription is None else str(batch),
    }
    frames: list[Frame] = []
    while True:
        page = (
            reference_candles(ex, symbol, params, history=True)
            if prefix
            else trade_candles(ex, symbol, params, ex.store.clock(), history=True)
        )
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
        changed = []
        for row in rows:
            if isinstance(row, dict):
                for field_name in (
                    'initPxLmtPct',
                    'floatPxLmtPct',
                    'maxPxLmtPct',
                    'rpiMinLevel',
                    'rpiMinPxBand',
                ):
                    row.pop(field_name, None)
                row.pop('maxLmtAmt', None)
                row.pop('maxMktAmt', None)
                symbol = str(row['instId'])
                if row != cursor.instruments.get(symbol):
                    cursor.instruments[symbol] = row.copy()
                    changed.append(row)
        if cursor.subscription is None or not changed:
            return []
        return [{'arg': arg.copy(), 'data': changed}]
    if not rows and channel in ('mark-price', 'open-interest'):
        raise ExchangeError('60012', 'Expected a swap instrument')
    comparable = [
        {k: v for k, v in row.items() if k != 'ts'} for row in rows if isinstance(row, dict)
    ]
    digest = sha256(json.dumps(comparable, sort_keys=True).encode()).digest()
    if digest == cursor.digest and not cursor.repeat(channel, ex.store.clock()):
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
            'price-limit',
            'funding-rate',
            'open-interest',
            'index-tickers',
        ):
            frames = _snapshot(ex, arg, cursor)
        else:
            raise ExchangeError('60012', 'Unknown channel')
        if frames:
            cursor.last_sent = ex.store.clock()
        cursor.subscription = arg.copy()
        return frames
