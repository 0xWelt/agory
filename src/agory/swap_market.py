"""Market views for linear swaps, derived from accepted local price samples."""

from collections import deque
from itertools import islice, takewhile
from typing import TYPE_CHECKING

from agory import interest, tiers
from agory.bars import DAY, interval, number, recent_start
from agory.history import months_ago, nearest_newer
from agory.models import ExchangeError, Instrument, fmt
from agory.rollups import candles
from agory.swap import INTERVAL, Funding, Position
from agory.swap_prices import MAX_RATE, PricePoint
from agory.ticker import Day


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange
    from agory.market import Row


SWAP_PATHS = (
    '/api/v5/public/position-tiers',
    '/api/v5/public/mark-price',
    '/api/v5/public/funding-rate',
    '/api/v5/public/funding-rate-history',
    '/api/v5/public/open-interest',
    '/api/v5/public/premium-history',
    '/api/v5/market/index-tickers',
    '/api/v5/market/index-candles',
    '/api/v5/market/history-index-candles',
    '/api/v5/market/mark-price-candles',
    '/api/v5/market/history-mark-price-candles',
)


def _index(ex: Exchange, symbol: str) -> dict[str, object]:
    with ex.store.transaction():
        status = ex.swap_status(symbol + '-SWAP')
        view = Day() if ex.store.writing else ex.indices[symbol]
        stats = view.read(ex.store, PricePoint, symbol, ex.store.clock())
        return {
            'instId': symbol,
            'idxPx': fmt(status.index_price) if status.valid else '',
            **stats,
            'ts': str(status.time),
        }


def _reference(ex: Exchange, symbol: str, name: str) -> dict[str, object]:
    status = ex.swap_status(symbol)
    now = ex.store.clock()
    row: dict[str, object] = {'instType': 'SWAP', 'instId': symbol, 'ts': str(now)}
    if name == 'open-interest':
        # One contract is counted once, on the long side of each matched pair.
        oi = sum(max(0, p.size) for p in ex.store.records(Position, symbol=symbol, active=True))
        trades = ex.trades(symbol, limit=1)
        row.update(
            oi=fmt(oi), oiCcy=fmt(oi), oiUsd=interest.usd(oi, trades[0].price if trades else 0)
        )
    elif name == 'mark-price':
        row.update(markPx=fmt(status.mark_price) if status.valid else '')
    else:
        schedule = ex.store.get(Funding, symbol)
        if not schedule:
            raise ExchangeError('51001', 'Unknown swap')
        last = ex.funding_history(symbol, limit=1)
        row.update(
            fundingRate=fmt(status.funding_rate) if status.valid else '',
            fundingTime=str(status.next_funding_time),
            nextFundingTime=str(status.next_funding_time + INTERVAL),
            nextFundingRate='',
            minFundingRate=fmt(-MAX_RATE),
            maxFundingRate=fmt(MAX_RATE),
            premium=fmt(status.basis) if status.valid else '',
            interestRate=fmt(schedule.interest),
            settState='settled',
            settFundingRate=fmt(last[0].funding_rate) if last else '',
        )
    return row


def _history(ex: Exchange, symbol: str, name: str, p: Mapping[str, str]) -> list[Row]:
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -1)
    nearest = nearest_newer(name, p)
    if name == 'funding-rate-history':
        before = max(before, months_ago(ex.store.clock()) - 1)
        limit = number(p, 'limit', 400, 400)
        rates: list[Row] = [
            {
                'instId': symbol,
                'instType': 'SWAP',
                'fundingTime': str(h.time),
                'fundingRate': fmt(h.funding_rate),
                'realizedRate': fmt(h.funding_rate),
            }
            for h in ex.funding_history(symbol, limit=-1)
            if before < h.time < after
        ]
        return rates[-limit:] if nearest else rates[:limit]
    limit = number(p, 'limit', 100, 100)
    before = max(before, months_ago(ex.store.clock(), 6) - 1)
    samples = (
        point
        for point in takewhile(
            lambda point: before < point.time, ex.store.samples(PricePoint, symbol)
        )
        if point.time < after
    )
    return [
        {'instId': symbol, 'premium': fmt(point.basis), 'ts': str(point.time)}
        for point in (deque(samples, limit) if nearest else islice(samples, limit))
    ]


def reference_candles(
    ex: Exchange, symbol: str, p: Mapping[str, str], *, history: bool
) -> list[Row]:
    bar = p.get('bar', '1m')
    now = ex.store.clock()
    interval(now, bar)
    limit = number(p, 'limit', 100, 100)
    before = number(p, 'before', -DAY * 100)
    after = number(p, 'after', 10**21)
    rows: list[Row] = []
    if not history:
        before = max(before, recent_start(now, bar) - 1)
    for start, end, candle in candles(ex.store, PricePoint, symbol, bar, before, after):
        rows.append(
            [
                str(start),
                fmt(candle.opening),
                fmt(candle.high),
                fmt(candle.low),
                fmt(candle.close),
                '1' if end <= now else '0',
            ]
        )
        if len(rows) == limit:
            break
    return rows


def swap_data(ex: Exchange, path: str, p: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[-1]
    symbol = p.get('instId', '')
    if name == 'position-tiers':
        families = p.get('instFamily', '').split(',')
        if p.get('instType') != 'SWAP' or p.get('tdMode') not in ('cross', 'isolated'):
            raise ExchangeError('51000', 'Expected SWAP and tdMode')
        if not all(families) or len(families) > 5:
            raise ExchangeError('51000', 'Expected up to five instrument families')
        tier = number(p, 'tier', 0)
        return [
            row
            for family in dict.fromkeys(families)
            for row in tiers.response(ex.instrument(family + '-SWAP'), tier)
        ]
    if name == 'index-tickers':
        quote = p.get('quoteCcy', '')
        if not symbol and not quote:
            raise ExchangeError('51000', 'Expected instId or quoteCcy')
        if symbol:
            ex.swap_status(symbol + '-SWAP')
        return [
            _index(ex, m.symbol.removesuffix('-SWAP'))
            for m in ex.store.records(Instrument)
            if m.swap
            and (not symbol or m.symbol == symbol + '-SWAP')
            and (not quote or m.quote == quote)
        ]
    if name in ('mark-price', 'open-interest'):
        if p.get('instType') != 'SWAP':
            raise ExchangeError('51000', 'Expected SWAP instType')
        family = p.get('instFamily', '')
        markets = [ex.instrument(symbol)] if symbol else ex.store.records(Instrument)
        return [
            _reference(ex, m.symbol, name)
            for m in markets
            if m.swap and (not family or family + '-SWAP' == m.symbol)
        ]
    if not symbol:
        raise ExchangeError('51000', 'Expected instId')
    ex.swap_status(symbol + '-SWAP' if 'index-' in name else symbol)
    if name.endswith('candles'):
        history = name.startswith('history-')
        unit = p.get('bar', '1m').removesuffix('utc')
        if unit in ('1s', '2D', '3D') or (history and unit == '3M'):
            raise ExchangeError('51000', 'Invalid reference price interval')
        return reference_candles(ex, symbol, p, history=history)
    if name.endswith('history'):
        return _history(ex, symbol, name, p)
    return [_reference(ex, symbol, name)]
