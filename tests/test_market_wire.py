"""Wire fields and time series for an entirely local order book."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.bars import DAY
from agory.market import public_data
from agory.server import create_app
from agory.swap import INTERVAL, MAX_AGE

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


M = '/api/v5/market/'
P = '/api/v5/public/'


def test_public_schema_is_operation_specific() -> None:
    app = create_app()
    clock = Clock()
    with TestClient(app) as web:
        app.state.limits.clock = clock
        for target in (
            M + 'tickers?instType=SPOT&instId=BTC-USDT',
            M + 'tickers?instType=SWAP&uly=BTC-USDT',
            P + 'mark-price?instType=SWAP&uly=BTC-USDT',
            P + 'open-interest?instType=SWAP&uly=BTC-USDT',
            M + 'ticker?instId=BTC-USDT&instId=BTC-USDT',
            P + 'funding-rate?instId=BTC-USDT-SWAP&instType=SWAP',
            '/api/v5/system/status?state=wrong',
        ):
            res = web.get(target)
            assert res.status_code == 400, target
            assert res.json()['code'] == '51000'
        clock.time += 5000
        assert web.get('/api/v5/system/status?state=scheduled').json() == {
            'code': '0',
            'msg': '',
            'data': [],
        }
        row = web.get(M + 'books-full?instId=BTC-USDT').json()['data'][0]
        assert set(row) == {'asks', 'bids', 'ts'}


def test_empty_current_candle_uses_previous_close_without_a_trade() -> None:
    clock = Clock(1704067200000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        first = clock.time
        clock.time += 60000
        target = M + 'candles'
        params = {'instId': SPOT}
        before = ex.store.sequence
        assert public_data(ex, target, params) == [
            [str(clock.time), '100', '100', '100', '100', '0', '0', '0', '0'],
            [str(first), '100', '100', '100', '100', '1', '100', '100', '1'],
        ]
        assert len(public_data(ex, target, params | {'limit': '1'})) == 1
        assert len(public_data(ex, target, params | {'after': str(clock.time)})) == 1
        assert not public_data(ex, target, params | {'before': str(clock.time)})
        assert not public_data(ex, target, {'instId': SYM})
        assert ex.store.sequence == before
        assert len(ex.trades(SPOT)) == 1


def test_reference_prices_are_strings_without_local_flags() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for stale in (False, True):
            if stale:
                clock.time += MAX_AGE + 1
            for path, params, field in [
                (M + 'index-tickers', {'instId': SPOT}, 'idxPx'),
                (P + 'mark-price', {'instId': SYM, 'instType': 'SWAP'}, 'markPx'),
                (P + 'funding-rate', {'instId': SYM}, 'fundingRate'),
            ]:
                row = public_data(ex, path, params)[0]
                assert isinstance(row, dict)
                assert not {'valid', 'stale'} & row.keys()
                assert (row[field] == '') is stale
                assert isinstance(row[field], str)


def test_public_windows_and_product_intervals() -> None:
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, '102')
        clock.time = INTERVAL
        ex.tick()
        swap = {'instId': SYM}
        spot = {'instId': SPOT}
        for endpoint, params, bar in [
            ('mark-price-candles', swap, '2D'),
            ('index-candles', spot, '1s'),
            ('history-index-candles', spot, '3M'),
            ('history-mark-price-candles', swap, '3Mutc'),
        ]:
            with pytest.raises(ExchangeError):
                public_data(ex, M + endpoint, params | {'bar': bar})
        assert public_data(ex, M + 'index-candles', spot | {'bar': '3M'})
        assert public_data(ex, M + 'history-candles', spot | {'bar': '1s'})
        clock.time += 120 * DAY
        assert not public_data(ex, M + 'history-candles', spot | {'bar': '1s'})
        assert not public_data(ex, M + 'history-trades', spot)
        assert not public_data(ex, P + 'funding-rate-history', swap)
        assert public_data(ex, P + 'premium-history', swap)
        clock.time += 100 * DAY
        assert not public_data(ex, P + 'premium-history', swap)
        assert len(ex.trades(SPOT)) == 1


def test_recent_window_counts_wall_clock_intervals_and_allows_archival_lookup() -> None:
    clock = Clock(1704067200000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        first = clock.time
        clock.time += 1439 * 60000
        params = {'instId': SPOT}
        recent = public_data(ex, M + 'candles', params)
        assert len(recent) == 2
        clock.time += 60000
        recent = public_data(ex, M + 'candles', params)
        assert len(recent) == 1
        assert isinstance(recent[0], list)
        assert recent[0][5] == '0'
        archive = public_data(ex, M + 'history-candles', params)
        assert isinstance(archive[0], list)
        assert archive[0][0] == str(first)
        assert public_data(ex, M + 'index-candles', params) == []
        assert public_data(ex, M + 'history-index-candles', params)


def test_before_only_uses_market_data_exceptions_and_default_public_paging() -> None:
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        for n in range(1, 4):
            if n > 1:
                clock.time = n * INTERVAL - 1000
                spot(ex)
            clock.time = n * INTERVAL
            ex.tick()
        query = {'before': '0', 'limit': '1'}
        swap = query | {'instId': SYM}
        for resource, field, first in (
            ('funding-rate-history', 'fundingTime', INTERVAL),
            ('premium-history', 'ts', INTERVAL - 1000),
        ):
            (row,) = public_data(ex, P + resource, swap)
            assert isinstance(row, dict)
            assert row[field] == str(first)
            (row,) = public_data(ex, P + resource, swap | {'after': str(4 * INTERVAL)})
            assert isinstance(row, dict)
            assert row[field] == str(first + 2 * INTERVAL)
        params = query | {'instId': SPOT}
        (last,) = public_data(ex, M + 'history-trades', params)
        assert isinstance(last, dict)
        assert last['ts'] == str(3 * INTERVAL - 1000)
        (bar,) = public_data(ex, M + 'history-index-candles', params)
        assert isinstance(bar, list)
        assert bar[0] == str(3 * INTERVAL - 60000)
