"""Market views for linear swaps, derived from accepted local price samples."""

from itertools import groupby, islice, takewhile
from typing import TYPE_CHECKING

from agory.bars import DAY, OFFSET, interval, number
from agory.models import ExchangeError, Instrument, fmt
from agory.swap import INTERVAL, Funding, Position
from agory.swap_prices import MAX_RATE, PricePoint


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange
    from agory.market import Row


SWAP_PATHS = (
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
    status = ex.swap_status(symbol + '-SWAP')
    now = ex.store.clock()
    points = list(takewhile(lambda p: p.time >= now - DAY, ex.store.samples(PricePoint, symbol)))

    def opening(start: int) -> str:
        return next((fmt(p.price) for p in reversed(points) if p.time >= start), '')

    return {
        'instId': symbol,
        'idxPx': fmt(status.index_price) if status.valid else '',
        'high24h': fmt(max(p.price for p in points)) if points else '',
        'low24h': fmt(min(p.price for p in points)) if points else '',
        'open24h': opening(now - DAY),
        'sodUtc0': opening(now - now % DAY),
        'sodUtc8': opening(now - (now + OFFSET) % DAY),
        'ts': str(status.time),
        'valid': status.valid,
    }


def _reference(ex: Exchange, symbol: str, name: str) -> dict[str, object]:
    status = ex.swap_status(symbol)
    now = ex.store.clock()
    row: dict[str, object] = {'instType': 'SWAP', 'instId': symbol, 'ts': str(now)}
    if name == 'open-interest':
        # One contract is counted once, on the long side of each matched pair.
        oi = sum(max(0, p.size) for p in ex.store.records(Position, symbol=symbol, active=True))
        row.update(oi=fmt(oi), oiCcy=fmt(oi), oiUsd='')
    elif name == 'mark-price':
        row.update(markPx=fmt(status.mark_price) if status.valid else '', valid=status.valid)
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
            valid=status.valid,
        )
    return row


def _history(ex: Exchange, symbol: str, name: str, p: Mapping[str, str]) -> list[Row]:
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -1)
    if name == 'funding-rate-history':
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
        return rates[:limit]
    limit = number(p, 'limit', 100, 100)
    points: list[Row] = list(
        islice(
            (
                {'instId': symbol, 'premium': fmt(point.basis), 'ts': str(point.time)}
                for point in ex.store.samples(PricePoint, symbol)
                if before < point.time < after
            ),
            limit,
        )
    )
    return points


def _candles(ex: Exchange, symbol: str, p: Mapping[str, str], *, history: bool) -> list[Row]:
    bar = p.get('bar', '1m')
    now = ex.store.clock()
    interval(now, bar)
    limit = number(p, 'limit', 100, 100)
    before = number(p, 'before', -DAY * 100)
    after = number(p, 'after', 10**21)
    rows: list[Row] = []
    points = ex.store.samples(PricePoint, symbol)
    for i, ((start, end), group) in enumerate(
        groupby(points, lambda point: interval(point.time, bar))
    ):
        if (not history and i >= 1440) or start <= before:
            break
        if start >= after:
            continue
        prices = [x.price for x in group]
        rows.append(
            [
                str(start),
                fmt(prices[-1]),
                fmt(max(prices)),
                fmt(min(prices)),
                fmt(prices[0]),
                '1' if end <= now else '0',
            ]
        )
        if len(rows) == limit:
            break
    return rows


def swap_data(ex: Exchange, path: str, p: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[-1]
    symbol = p.get('instId', '')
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
        family = p.get('instFamily', p.get('uly', ''))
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
        return _candles(ex, symbol, p, history=name.startswith('history-'))
    if name.endswith('history'):
        return _history(ex, symbol, name, p)
    return [_reference(ex, symbol, name)]
