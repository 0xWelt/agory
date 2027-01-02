"""The nested underlying list and index object follow the documented HTTP examples."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.contract_data import COMPONENTS, CONVERT, UNDERLYING
from agory.market import public_data
from agory.server import create_app

from tests.test_swap import SPOT, SYM, Clock, setup, spot


def test_underlying_and_index_objects_use_only_local_observations():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        clock = Clock(ex.store.clock())
        ex.store.clock = clock
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP')
        ex.add_spot('SOL-USDT')
        assert web.get(UNDERLYING + '?instType=SWAP').json()['data'] == [['BTC-USDT', 'ETH-USDT']]
        url = COMPONENTS + '?index=' + SPOT
        cold = web.get(url).json()['data']
        assert cold['last'] == cold['components'][0]['symPx'] == ''
        for name, asset in [('seller', 'BTC'), ('buyer', 'USDT')]:
            ex.create_account(name)
            ex.credit(name, asset, '2000')
        spot(ex)
        spot(ex, '104')
        seq = ex.store.sequence
        assert web.get(url).json() == {
            'code': '0',
            'msg': '',
            'data': {
                'index': SPOT,
                'ts': str(clock.time),
                'last': '102',
                'components': [
                    {
                        'exch': 'Agory',
                        'symbol': 'BTC/USDT',
                        'symPx': '104',
                        'wgt': '1',
                        'cnvPx': '102',
                    }
                ],
            },
        }
        assert ex.store.sequence == seq
        spot(ex, '150')
        jump = web.get(url).json()['data']
        assert jump['last'] == '102'
        assert jump['components'][0]['symPx'] == '150'
        clock.time += 60001
        expired = web.get(url).json()['data']
        assert expired['last'] == expired['components'][0]['cnvPx'] == ''
        assert web.get(COMPONENTS + '?index=SOL-USDT').json()['code'] == '51001'
        assert web.get(UNDERLYING + '?instType=SPOT').json()['code'] == '51000'


def test_conversion_uses_lot_and_value_not_last_market_price():
    with Exchange() as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SYM, lot_size='0.1')
        before = ex.store.sequence

        def convert(sz: str, **p: str) -> str:
            (row,) = public_data(ex, CONVERT, {'instId': SYM, 'sz': sz, **p})
            assert isinstance(row, dict)
            assert isinstance(row['sz'], str)
            assert row['instId'] == SYM
            assert row['px'] == p.get('px', '')
            assert row['type'] == p.get('type', '1')
            assert row['unit'] == p.get('unit', 'coin')
            return row['sz']

        assert convert('0.14999') == '0.1'
        assert convert('0.15') == '0.2'
        assert convert('0.15', opType='open') == '0.1'
        assert convert('15', unit='usds', px='100') == '0.2'
        assert convert('15', unit='usds', px='100', opType='open') == '0.1'
        assert convert('1.2', unit='usds', px='101.04', type='2') == '121.248'
        assert convert('1.2', unit='coin', px='101.04', type='2') == '1.2'
        assert convert('0.1', unit='usds', px='100.00000001', type='2') == '10.000000001'
        assert ex.store.sequence == before


@pytest.mark.parametrize(
    'payload',
    [
        {'instId': SYM},
        {'sz': '1'},
        {'instId': SPOT, 'sz': '1'},
        *[
            {'instId': SYM, 'sz': '1', **p}
            for p in (
                {'type': '3'},
                {'px': '-1'},
                {'sz': '0'},
                {'unit': 'usds'},
                {'unit': 'USDT'},
                {'opType': 'new'},
                {'rate': '100'},
            )
        ],
    ],
)
def test_invalid_conversion(payload: dict[str, str]):
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError) as error:
            public_data(ex, CONVERT, payload)
        assert error.value.code == '51000'
