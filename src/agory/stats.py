"""Local Rubik trading statistics, derived only from exchange events."""

from heapq import merge
from itertools import groupby
from typing import TYPE_CHECKING, NamedTuple

from agory import flows, interest, ratios
from agory.bars import DAY, interval, number, recent_start
from agory.models import ExchangeError, Instrument, fmt


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory import Exchange

ROOT = '/api/v5/rubik/stat/'
COINS = ROOT + 'trading-data/support-coin'
TAKER = ROOT + 'taker-volume'
CONTRACT = TAKER + '-contract'
OI = ROOT + 'contracts/open-interest-history'
VOLUME = ROOT + 'contracts/open-interest-volume'
COIN_RATIO = ROOT + 'contracts/long-short-account-ratio'
ALL_RATIO = COIN_RATIO + '-contract'
TOP_ACCOUNTS = ALL_RATIO + '-top-trader'
TOP_POSITIONS = ROOT + 'contracts/long-short-position-ratio-contract-top-trader'
RATIOS = (COIN_RATIO, ALL_RATIO, TOP_ACCOUNTS, TOP_POSITIONS)
SERIES = {
    COIN_RATIO: 'ts ratio',
    ALL_RATIO: 'ts longShortAcctRatio',
    TOP_ACCOUNTS: 'ts longShortAcctRatio',
    TOP_POSITIONS: 'ts longShortPosRatio',
    TAKER: 'ts sellVol buyVol',
    CONTRACT: 'ts sellVol buyVol',
    OI: 'ts oi oiCcy oiUsd',
    VOLUME: 'ts oi vol',
}
PATHS = (COINS, *SERIES)
FILTERS = '!instId period end begin limit'
PARAMS = {
    'support-coin': '',
    **{path.rsplit('/', 1)[1]: FILTERS for path in (ALL_RATIO, TOP_ACCOUNTS, TOP_POSITIONS)},
    'long-short-account-ratio': '!ccy begin end period',
    'open-interest-history': FILTERS,
    'open-interest-volume': '!ccy begin end period',
    'taker-volume': '!ccy !instType begin end period',
    'taker-volume-contract': FILTERS + ' unit',
}

_WINDOWS = {'5m': 2 * DAY, '1H': 30 * DAY, '1D': 180 * DAY}
COIN_PERIODS = tuple(_WINDOWS)
_LONG = ('6H', '12H', '1D', '2D', '3D', '5D', '1W', '1M', '3M')
PERIODS = ('5m', '15m', '30m', '1H', '2H', '4H', *_LONG, *(p + 'utc' for p in _LONG))


class SelectionError(ExchangeError):
    """Contract series parameter errors are returned in a successful HTTP response."""

    def __init__(self, field: str):
        super().__init__('51000', f'Parameter {field} error')


class Window(NamedTuple):
    symbols: list[str]
    period: str
    first: int
    last: int
    limit: int


def _number(p: Mapping[str, str], field: str, default: int, *, contract: bool) -> int:
    try:
        return number(p, field, default)
    except ExchangeError:
        if contract:
            raise SelectionError(field) from None
        raise ExchangeError('50029', 'Parameter format error') from None


def contract_window(ex: Exchange, p: Mapping[str, str]) -> Window:
    symbol = p['instId']
    if not ex.instrument(symbol).swap:
        raise ExchangeError('51001', 'Instrument ID doesn\u2019t exist.')
    period = p.get('period', '5m')
    if period not in PERIODS:
        raise SelectionError('period')
    now = ex.store.clock()
    start = max(recent_start(now, period), _number(p, 'begin', -1, contract=True) + 1)
    end = min(now, _number(p, 'end', now + 1, contract=True) - 1)
    limit = (
        0
        if p.get('limit', '').startswith('-') and p['limit'][1:].isdecimal()
        else min(100, _number(p, 'limit', 100, contract=True))
    )
    return Window([symbol], period, start, end, limit)


def coin_window(
    ex: Exchange, p: Mapping[str, str], *, spot: bool = False, taker: bool = False
) -> Window:
    symbols = [
        m.symbol for m in ex.store.records(Instrument) if m.swap != spot and m.base == p['ccy']
    ]
    if not symbols:
        raise ExchangeError('51012', 'Token does not exist')
    period = p.get('period', '5m')
    if period not in COIN_PERIODS:
        raise ExchangeError('51000', 'Parameter Parameter period error，support [5m,1H,1D] error')
    now = ex.store.clock()
    first = max(interval(now - _WINDOWS[period], period)[1], _number(p, 'begin', 0, contract=False))
    last = min(now, _number(p, 'end', now, contract=False))
    start, end = interval(now, period)
    return Window(
        symbols,
        period,
        first,
        last,
        72 if taker and not spot else _WINDOWS[period] // (end - start),
    )


def _totals(ex: Exchange, window: Window, *, quote: bool) -> list[list[str]]:
    symbols, period, first, last, limit = window
    if first > last or not limit:
        return []
    end = interval(last, period)[1] - 1
    streams = (flows.samples(ex.store.db, symbol, first, end) for symbol in symbols)
    rows = []
    for ts, points in groupby(
        merge(*streams, reverse=True), key=lambda item: interval(item[0], period)[0]
    ):
        if ts < first:
            break
        sell = buy = 0
        for _, flow in points:
            sell += flow.sell_quote if quote else flow.sell
            buy += flow.buy_quote if quote else flow.buy
        rows.append([str(ts), fmt(sell), fmt(buy)])
        if len(rows) == limit:
            break
    return rows


def snapshot(ex: Exchange, path: str, p: Mapping[str, str]) -> list[dict[str, object] | list[str]]:
    with ex.store.transaction():
        if path == COINS:
            markets = ex.store.records(Instrument)
            return [
                {
                    'contract': sorted({m.base for m in markets if m.swap}),
                    'spot': sorted({m.base for m in markets if not m.swap}),
                    'option': [],
                }
            ]
        if path in RATIOS:
            coin = path == COIN_RATIO
            window = coin_window(ex, p) if coin else contract_window(ex, p)
            return [
                *ratios.rows(
                    ex,
                    window,
                    coin=coin,
                    top=path in (TOP_ACCOUNTS, TOP_POSITIONS),
                    by_position=path == TOP_POSITIONS,
                )
            ]
        if path in (OI, VOLUME):
            window = contract_window(ex, p) if path == OI else coin_window(ex, p)
            return [*interest.rows(ex, window, contract=path == OI)]
        if path == CONTRACT:
            window = contract_window(ex, p)
            if p.get('unit', '1') not in ('0', '1', '2'):
                raise SelectionError('unit')
            return [*_totals(ex, window, quote=p.get('unit') == '2')]
        if p['instType'] not in ('SPOT', 'CONTRACTS'):
            raise ExchangeError(
                '51000', 'Parameter Parameter instType error，support [SPOT,CONTRACTS] error'
            )
        spot = p['instType'] == 'SPOT'
        return [*_totals(ex, coin_window(ex, p, spot=spot, taker=True), quote=not spot)]
