"""OKX public snapshots derived solely from the local exchange journal."""

from itertools import islice
from typing import TYPE_CHECKING, NamedTuple
from zlib import crc32

from agory import archive_index, bands, contract_data, fund, stats, valuation
from agory.bars import DAY, interval, number, recent_start
from agory.depth import DepthView
from agory.history import months_ago
from agory.models import ExchangeError, Instrument, Trade, fmt
from agory.rollups import candles
from agory.swap_market import SWAP_PATHS, swap_data
from agory.ticker import Ticker


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange


PUBLIC_PATHS = (
    archive_index.PATH,
    *SWAP_PATHS,
    *stats.PATHS,
    bands.PATH,
    *contract_data.PATHS,
    fund.PATH,
    '/api/v5/public/time',
    '/api/v5/public/instruments',
    '/api/v5/system/status',
    '/api/v5/market/platform-24-volume',
    '/api/v5/market/call-auction-details',
    '/api/v5/market/ticker',
    '/api/v5/market/tickers',
    '/api/v5/market/books',
    '/api/v5/market/books-full',
    '/api/v5/market/books-rpi',
    '/api/v5/market/trades',
    '/api/v5/market/history-trades',
    '/api/v5/market/candles',
    '/api/v5/market/history-candles',
)
type Row = dict[str, object] | list[str]


_BARS = '!instId bar after before limit'
PUBLIC_PARAMS = {
    'market-data-history': archive_index.PARAMS,
    **stats.PARAMS,
    'time': '',
    'insurance-fund': '!instType !instFamily type before after limit',
    'price-limit': '!instId',
    'underlying': '!instType',
    'convert-contract-coin': '!instId !sz type px unit opType',
    'index-components': '!index',
    'status': 'state',
    'instruments': '!instType instId instFamily',
    'platform-24-volume': '',
    'tickers': '!instType instFamily',
    'call-auction-details': '!instId',
    'ticker': '!instId',
    'books': '!instId sz',
    'books-full': '!instId sz',
    'books-rpi': '!instId sz',
    'trades': '!instId limit',
    'history-trades': '!instId type after before limit',
    'index-tickers': 'instId quoteCcy',
    'mark-price': '!instType instId instFamily',
    'position-tiers': '!instType !tdMode !instFamily instId ccy tier',
    'open-interest': '!instType instId instFamily',
    'funding-rate': '!instId',
    'funding-rate-history': '!instId after before limit',
    'premium-history': '!instId after before limit',
    **{
        prefix + kind + 'candles': _BARS
        for prefix in ('', 'history-')
        for kind in ('', 'mark-price-', 'index-')
    },
}


_FIELDS = {
    key: (
        {part.removeprefix('!') for part in spec.split()},
        tuple(part[1:] for part in spec.split() if part.startswith('!')),
    )
    for key, spec in PUBLIC_PARAMS.items()
}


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
    rates: dict[tuple[bool, int, int, bool], str] = {(False, 0, 0, False): '11'}
    groups = {}
    with ex.store.lock:
        instruments = {m.symbol: m for m in ex.store.records(Instrument)}
        for row in ex.store.db.execute(
            "SELECT key FROM events WHERE kind='Instrument' GROUP BY key ORDER BY MIN(seq)"
        ):
            m = instruments[row[0]]
            rate = (m.swap, m.maker, m.taker, m.rpi is not None)
            if rate not in rates:
                rates[rate] = next(slots[m.swap], '')
            groups[m.symbol] = rates[rate]
    return groups


def _instrument(m: Instrument, group: str) -> dict[str, object]:
    swap = m.swap
    family = m.symbol.removesuffix('-SWAP') if swap else ''
    limit_cap = m.amount_cap(market=False)
    market_cap = m.amount_cap(market=True)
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
        'rpiMinLevel': str(m.rpi.levels) if m.rpi else '',
        'rpiMinPxBand': str(m.rpi.bps) if m.rpi else '',
        'state': 'post_only' if m.depth_protection else 'live' if m.enabled else 'suspend',
        'ctVal': '1' if swap else '',
        'ctMult': '1' if swap else '',
        'ctValCcy': m.base if swap else '',
        'ctType': 'linear' if swap else '',
        'listTime': str(m.listed) if m.listed is not None else '',
        'auctionEndTime': '',
        'contTdSwTime': str(m.opening.end) if m.opening else '',
        'openType': 'pre_quote' if m.opening else '',
        'initPxLmtPct': fmt(m.initial_limit) if m.swap else '',
        'floatPxLmtPct': fmt(bands.Y) if m.quote == 'USDT' else '',
        'maxPxLmtPct': fmt(bands.Z) if m.quote == 'USDT' else '',
        'expTime': '',
        'lever': '100' if swap else '',
        'ruleType': 'normal',
        'maxLmtSz': '',
        'maxMktSz': '',
        'maxLmtAmt': fmt(limit_cap) if limit_cap else '',
        'maxMktAmt': fmt(market_cap) if market_cap else '',
    }


def _ticker(ex: Exchange, symbol: str, now: int) -> dict[str, object]:
    with ex.store.transaction():
        # A rolled-back savepoint can reuse a sequence number. Never publish
        # values derived from an in-flight command into the shared view.
        view = Ticker() if ex.store.writing else ex.tickers[symbol]
        return view.read(ex, symbol, inst_type(symbol), now)


def _total_volume(ex: Exchange) -> Row:
    """Sum matched quote turnover once per book, before SWAP ticker unit conversion."""
    with ex.store.transaction():
        now = ex.store.clock()
        amounts: dict[str, int] = {}
        for market in ex.store.records(Instrument):
            day = (Ticker() if ex.store.writing else ex.tickers[market.symbol]).day
            day.read(ex.store, Trade, market.symbol, now)
            if day.turnover:
                amounts[market.quote] = amounts.get(market.quote, 0) + day.turnover
        usd = valuation.convert(ex, amounts, 'USD', now)
        cny = valuation.convert(ex, amounts, 'CNY', now)
        return {
            'ts': str(now),
            'volUsd': fmt(usd) if usd is not None else '',
            'volCny': fmt(cny) if cny is not None else '',
        }


class RecentTrades(NamedTuple):
    sequence: int
    limit: int
    rows: tuple[Trade, ...]


def _recent(ex: Exchange, symbol: str, limit: int) -> tuple[Trade, ...]:
    # At most one immutable page per instrument. History has time-dependent
    # cutoffs and cursors, so only the uncursored recent endpoint uses it.
    with ex.store.transaction():
        seq = ex.store.sample_sequence(Trade, symbol)
        page = ex.recent.get(symbol)
        if not ex.store.writing and page and page.sequence == seq and page.limit >= limit:
            return page.rows[:limit]
        rows = tuple(islice(ex.store.samples(Trade, symbol), limit))
        if not ex.store.writing:
            ex.recent[symbol] = RecentTrades(seq, limit, rows)
        return rows


def _trades(ex: Exchange, symbol: str, p: Mapping[str, str], *, history: bool) -> list[Row]:
    limit = number(p, 'limit', 100, 100 if history else 500)
    mode = p.get('type', '1') if history else '1'
    if mode not in ('1', '2') or (mode == '2' and 'before' in p):
        raise ExchangeError('51000', 'Invalid trade pagination')
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -1)
    rows: list[Row] = []
    if not history:
        trades = _recent(ex, symbol, limit)
    elif mode == '1':
        trades = ex.store.samples(Trade, symbol, after=after, before=before)
    else:
        trades = ex.store.samples(Trade, symbol)
    first = months_ago(ex.store.clock()) if history else 0
    for t in trades:
        if t.time < first:
            break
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
                'source': '1' if t.rpi else '0',
            }
        )
        if len(rows) == limit:
            break
    return rows


def trade_candles(
    ex: Exchange, symbol: str, p: Mapping[str, str], now: int, *, history: bool
) -> list[Row]:
    bar = p.get('bar', '1m')
    if bar == '1s' and not history:
        raise ExchangeError('51000', '1s requires history-candles')
    current, _ = interval(now, bar)
    limit = number(p, 'limit', 100, 300)
    after = number(p, 'after', 10**21)
    before = number(p, 'before', -DAY * 100)
    rows: list[Row] = []

    if not history:
        before = max(before, recent_start(now, bar) - 1)
        last = ex.trades(symbol, limit=1)
        if last and last[0].time < current and before < current < after:
            close = fmt(last[0].price)
            rows.append([str(current), close, close, close, close, '0', '0', '0', '0'])
            if limit == 1:
                return rows
    elif bar == '1s':
        before = max(before, months_ago(now) - 1)
    for start, end, candle in candles(ex.store, Trade, symbol, bar, before, after):
        volume, quote = fmt(candle.volume), fmt(candle.quote)
        rows.append(
            [
                str(start),
                fmt(candle.opening),
                fmt(candle.high),
                fmt(candle.low),
                fmt(candle.close),
                volume,
                volume if inst_type(symbol) == 'SWAP' else quote,
                quote,
                '1' if end <= now else '0',
            ]
        )
        if len(rows) == limit:
            break
    return rows


def _validate(path: str, params: Mapping[str, str]) -> None:
    if path not in PUBLIC_PATHS:
        raise ExchangeError('50115', 'Unknown public endpoint')
    fields, required = _FIELDS[path.rsplit('/', 1)[-1]]
    if params.keys() - fields:
        raise ExchangeError('51000', 'Unsupported market parameter')
    if path in (fund.PATH, '/api/v5/market/call-auction-details'):
        for key in required:
            if not params.get(key):
                raise ExchangeError('50014', f'Parameter {key} can not be empty.')
    if path in stats.PATHS:
        for key in required:
            if not params.get(key):
                raise ExchangeError('50014', f'{key} can\u2019t be empty')
    if any(not params.get(k) for k in required):
        raise ExchangeError('51000', 'Missing required market parameter')
    if params.get('bar', '').removesuffix('utc') == '5D':
        raise ExchangeError('51000', 'Invalid bar')


def rpi_query(ex: Exchange, params: Mapping[str, str]) -> tuple[str, int]:
    _validate('/api/v5/market/books-rpi', params)
    symbol = params['instId']
    ex.instrument(symbol)
    return symbol, number(params, 'sz', 1, 400)


def public_data(ex: Exchange, path: str, params: Mapping[str, str]) -> list[Row]:
    """Return market rows. The transport owns the response envelope."""
    if path == archive_index.PATH:
        return [archive_index.Catalog(ex).listing(params)]
    _validate(path, params)
    if path in stats.PATHS:
        return stats.snapshot(ex, path, params)
    if path == '/api/v5/market/platform-24-volume':
        return [_total_volume(ex)]
    if path == fund.PATH:
        return [fund.snapshot(ex, params)]
    if path == bands.PATH:
        return [bands.quote(ex, ex.instrument(params['instId']), ex.store.clock())]
    if path in contract_data.PATHS:
        handler = contract_data.reference_data
    else:
        handler = swap_data if path in SWAP_PATHS else _snapshot
    return handler(ex, path, params)


def _snapshot(ex: Exchange, path: str, params: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[1]
    now = ex.store.clock()
    if name == 'status' and params.get('state', 'scheduled') not in (
        'scheduled',
        'ongoing',
        'pre_open',
        'completed',
        'canceled',
    ):
        raise ExchangeError('51000', 'Invalid state')
    if name in ('time', 'status'):
        return [{'ts': str(now)}] if name == 'time' else []
    symbol = params.get('instId', '')
    if name in ('instruments', 'tickers'):
        kind = params.get('instType')
        if kind not in ('SPOT', 'SWAP'):
            raise ExchangeError('51000', 'Expected instType')
        groups = fee_groups(ex) if name == 'instruments' else {}
        family = params.get('instFamily', '')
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
    return _by_symbol(ex, ex.instrument(symbol), name, params, now)


def _by_symbol(
    ex: Exchange, market: Instrument, name: str, params: Mapping[str, str], now: int
) -> list[Row]:
    symbol = market.symbol
    if name == 'call-auction-details':
        # Direct listings have no uncross. Never infer an opening price
        # from continuous trades or report the continuous book as imbalance.
        return [
            {
                'instId': market.symbol,
                'eqPx': '',
                'matchedSz': '0',
                'unmatchedSz': '0',
                'auctionEndTime': '',
                'state': 'continuous_trading',
                'ts': str(now),
            }
        ]
    if name == 'ticker':
        return [_ticker(ex, symbol, now)]
    if name in ('books', 'books-full', 'books-rpi'):
        return _book(ex, symbol, name, params, now)
    if name.endswith('trades'):
        return _trades(ex, symbol, params, history=name == 'history-trades')
    return trade_candles(ex, symbol, params, now, history=name == 'history-candles')


def _book(ex: Exchange, symbol: str, name: str, params: Mapping[str, str], now: int) -> list[Row]:
    if name == 'books-rpi':
        size = number(params, 'sz', 1, 400)
        with ex.store.transaction():
            view = DepthView()
            view.snapshot(ex.store.book(symbol), size, name)
            return [{'ts': str(now), 'seqId': view.sequence, **view.fields(None)}]
    size = number(params, 'sz', 1, 400 if name == 'books' else 5000)
    book = ex.order_book(symbol, size)
    padding = ['0'] if name == 'books' else []
    return [
        {
            'ts': str(now),
            **({'seqId': ex.store.book_sequence(symbol)} if name == 'books' else {}),
            **{
                side: [[fmt(px), fmt(sz), *padding, str(count)] for px, sz, count in levels]
                for side, levels in book.items()
            },
        }
    ]
