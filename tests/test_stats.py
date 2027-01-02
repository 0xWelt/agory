"""Local Rubik projections, time boundaries, and wire arrays."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, flows, stats
from agory.bars import DAY, interval
from agory.market import Row, public_data
from agory.models import Trade, fixed
from agory.server import create_app

from tests.test_swap import SPOT, SYM, Clock, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

START = DAY * 20780
COIN = {'ccy': 'BTC', 'instType': 'SPOT'}


def sample(ex: Exchange, ts: int, buy: bool, *, symbol: str = SYM, px: str = '100', sz: str = '1'):
    uid = str(ex.store.sequence + 1)
    ex.store.put(
        uid, Trade(uid, symbol, ts, fixed(px), fixed(sz), 'buy' if buy else 'sell'), symbol=symbol
    )


def contracts(ex: Exchange, **params: str) -> list[Row]:
    return public_data(ex, stats.CONTRACT, {'instId': SYM, **params})


def coins(ex: Exchange, **params: str) -> list[Row]:
    return public_data(ex, stats.TAKER, COIN | params)


def test_match_direction_and_local_unit_conversion():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex)
        assert coins(ex) == [[str(START), '0', '1']]
        assert not contracts(ex)
        trade(ex, size='2')
        ex.place_order('a', SYM, side='buy', size='0.5', price='100', mode='cross')
        ex.place_order('c', SYM, side='sell', size='0.5', price='100', mode='cross')
        assert contracts(ex) == contracts(ex, unit='0') == [[str(START), '0.5', '2']]
        assert (
            contracts(ex, unit='2')
            == coins(ex, instType='CONTRACTS')
            == [[str(START), '50', '200']]
        )
        ex.add_spot('BTC-ETH')
        with ex.store.transaction(write=True):
            sample(ex, START, False, symbol='BTC-ETH', px='30', sz='0.1')
        assert coins(ex) == [[str(START), '0.1', '1']]
        with pytest.raises(RuntimeError, match='abort'), ex.store.transaction(write=True):
            sample(ex, START, True)
            assert contracts(ex) == [[str(START), '0.5', '3']]
            raise RuntimeError('abort')
        assert contracts(ex) == [[str(START), '0.5', '2']]


def test_coin_inclusive_contract_exclusive_and_trading_days():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        with ex.store.transaction(write=True):
            for i in (0, 1, 2, 3):
                clock.time = START + i * flows.STEP
                sample(ex, clock.time, i % 2 == 0)
        bounds = {'begin': str(START), 'end': str(clock.time)}
        assert len(coins(ex, instType='CONTRACTS', **bounds)) == 4
        assert contracts(ex, **bounds) == [
            [str(START + 2 * flows.STEP), '0', '1'],
            [str(START + flows.STEP), '1', '0'],
        ]
        assert contracts(ex, limit='1') == [[str(clock.time), '1', '0']]
        assert not contracts(ex, limit='0')
        assert contracts(ex, period='1Dutc') == [[str(START), '2', '2']]
        assert contracts(ex, period='1D') == [[str(START - DAY // 3), '2', '2']]
        for period in stats.PERIODS:
            row = contracts(ex, period=period)[0]
            assert isinstance(row, list)
            assert row[0] == str(interval(clock.time, period)[0])


def test_retention_paging_and_large_integer_turnover():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        with ex.store.transaction(write=True):
            for i in range(1442):
                now = START - i * flows.STEP
                sample(ex, now, True)
                sample(ex, now, False, symbol=SPOT)
            sample(ex, START, False, px='9999999999999999.99999999', sz='2')
        assert contracts(ex, limit='1', unit='2') == [
            [str(START), '19999999999999999.99999998', '100']
        ]
        assert len(coins(ex)) == 576
        assert len(coins(ex, instType='CONTRACTS')) == 72
        assert len(contracts(ex, limit='120')) == 100
        assert len(contracts(ex, end=str(START - 1438 * flows.STEP))) == 1
        assert not contracts(ex, end=str(START - 1439 * flows.STEP))


def test_legacy_stream_reopen_and_rebuild(tmp_path: Path):
    db = tmp_path / 'legacy.db'
    with Exchange(db, clock=Clock(START)) as ex:
        setup(ex)
        trade(ex)
        seq = ex.store.sequence
        ex.store.db.execute('DROP TABLE taker_flow')
    for _ in range(2):
        with Exchange(db, clock=Clock(START)) as ex:
            assert contracts(ex) == coins(ex) == [[str(START), '0', '1']]
            ex.store.rebuild()
            assert ex.store.sequence == seq
            assert contracts(ex) == coins(ex) == [[str(START), '0', '1']]


def test_statistics_shapes_and_errors():
    app = create_app()
    with TestClient(app) as web:
        limit = Clock()
        app.state.market_limits.clock = limit
        coins_response = web.get(stats.COINS).json()
        assert coins_response['data'] == {'spot': ['BTC'], 'contract': ['BTC'], 'option': []}
        for path, params, status, code in (
            (stats.CONTRACT, {}, 400, '50014'),
            (stats.CONTRACT, {'instId': SPOT}, 200, '51001'),
            (stats.CONTRACT, {'instId': SYM, 'period': '1m'}, 200, '51000'),
            (stats.CONTRACT, {'instId': SYM, 'unit': '3'}, 200, '51000'),
            (stats.CONTRACT, {'instId': SYM, 'begin': 'bad'}, 200, '51000'),
            (stats.TAKER, COIN | {'instType': 'SWAP'}, 400, '51000'),
            (stats.TAKER, COIN | {'period': '2H'}, 400, '51000'),
            (stats.TAKER, COIN | {'begin': 'bad'}, 400, '50029'),
            (stats.TAKER, COIN | {'ccy': 'UNKNOWN'}, 200, '51012'),
        ):
            limit.time += 2000
            reply = web.get(path, params=params)
            assert (reply.status_code, reply.json()['code'], reply.json()['data']) == (
                status,
                code,
                [],
            )
