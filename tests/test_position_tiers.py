"""Exercise tier boundaries via the public table, risk state, admission and amendments."""

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.market import public_data
from agory.models import UNIT, fixed
from agory.tiers import ceiling, current, schedule
from agory.trading import ACCOUNT, TRADE, private_data, trade_request

from tests.test_leverage_preview import preview
from tests.test_swap import SPOT, SYM, Clock, check, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

PATH = '/api/v5/public/position-tiers'
BANDS = {'instType': 'SWAP', 'tdMode': 'isolated', 'instFamily': SPOT}
LIMIT = {
    'instId': SYM,
    'tdMode': 'isolated',
    'ordType': 'limit',
    'px': '100',
    'sz': '1000',
    'side': 'buy',
}


def test_public_schedule_filters_and_lot_alignment():
    with Exchange() as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP', lot_size='0.01')
        p = dict(BANDS, instFamily='BTC-USDT,ETH-USDT', instId='ignored', tier='2')
        rows = public_data(ex, PATH, p)
        assert rows == [
            {
                'uly': 'BTC-USDT',
                'instFamily': 'BTC-USDT',
                'instId': '',
                'tier': '2',
                'minSz': '1000.000001',
                'maxSz': '5000',
                'mmr': '0.005',
                'imr': '0.015',
                'maxLever': '66.66',
                'optMgnFactor': '0',
                'baseMaxLoan': '',
                'quoteMaxLoan': '',
            },
            {
                'uly': 'ETH-USDT',
                'instFamily': 'ETH-USDT',
                'instId': '',
                'tier': '2',
                'minSz': '5000.01',
                'maxSz': '10000',
                'mmr': '0.005',
                'imr': '0.015',
                'maxLever': '66.66',
                'optMgnFactor': '0',
                'baseMaxLoan': '',
                'quoteMaxLoan': '',
            },
        ]
        assert len(public_data(ex, PATH, dict(BANDS, tdMode='cross'))) == 99
        assert not public_data(ex, PATH, dict(BANDS, tier='100'))
        for field, value in [
            ('instType', 'SPOT'),
            ('tdMode', 'cash'),
            ('instFamily', 'A,B,C,D,E,F'),
            ('instFamily', ''),
            ('tier', 'invalid'),
        ]:
            with pytest.raises(ExchangeError):
                public_data(ex, PATH, BANDS | {field: value})


@pytest.mark.parametrize('symbol', [SYM, 'ETH-USDT-SWAP'])
def test_all_tier_edges_and_fractional_rate_inversion(symbol: str):
    previous = 0
    for band in schedule(symbol):
        assert current(symbol, previous + 1) == current(symbol, -band.cap) == band
        assert ceiling(symbol, band.leverage) == band.cap
        assert ceiling(symbol, band.leverage + 1) == previous
        assert band.maintenance < band.initial
        previous = band.cap
    assert ceiling(symbol, fixed('0.01')) == previous
    assert current(symbol, previous + 1) == schedule(symbol)[-1]


@pytest.mark.parametrize(('side', 'sub'), [('buy', '1104'), ('sell', '1105')])
def test_net_limits_include_pending_and_amendment_does_not_double_count(side: str, sub: str):
    with Exchange() as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 100, mode='isolated')
        order = dict(LIMIT, side=side)
        target = TRADE + 'order'
        amend = TRADE + 'amend-order'
        r = trade_request(ex, 'a', target, order)['data'][0]
        assert r['sCode'] == '0'
        oid = r['ordId']
        before = ex.balance('a', 'USDT')
        denied = trade_request(ex, 'a', target, dict(order, sz='0.000001'))['data'][0]
        assert (denied['sCode'], denied['subCode']) == ('51004', sub)
        ref = {'instId': SYM, 'ordId': oid}
        failed = trade_request(ex, 'a', amend, dict(ref, newSz='1000.000001'))['data'][0]
        assert (failed['sCode'], failed['subCode']) == ('51004', str(int(sub) + 10))
        assert ex.get_order('a', oid).size == 1000 * UNIT
        assert ex.balance('a', 'USDT') == before
        assert trade_request(ex, 'a', amend, dict(ref, newSz='999'))['code'] == '0'
        assert trade_request(ex, 'a', target, dict(order, sz='1'))['code'] == '0'
        sizes = private_data(ex, 'a', ACCOUNT + 'max-size', {'instId': SYM, 'tdMode': 'isolated'})[
            0
        ]
        assert {sizes['maxBuy'], sizes['maxSell']} == {'0', '1000'}
        check(ex)


def test_position_tier_controls_maintenance_and_repricing_across_restart(tmp_path: Path):
    path = tmp_path / 'tier.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex)
        for owner in ('a', 'b'):
            ex.set_leverage(owner, SYM, '66.66', mode='isolated')
        trade(ex, size='1001')
        assert ex.positions('a')[0].mmr == fixed('500.5')
        assert preview(ex, lever='100')['maxLever'] == '66.66'
        assert preview(ex, lever='100')['estMaxAmt'] == '0'
        assert preview(ex, lever='66.66')['estMaxAmt'] == '3999'
        with pytest.raises(ExchangeError) as err:
            ex.set_leverage('a', SYM, 100, mode='isolated')
        assert err.value.code == '59102'
        assert ex.leverage('a', SYM, 'isolated') == '66.66'
        ex.store.rebuild()
    with Exchange(path, clock=clock) as ex:
        trade(ex, buyer='b', seller='a', size='1')
        assert fmt(ex.positions('a')[0].mmr) == '400'
        ex.set_leverage('a', SYM, 100, mode='isolated')
        ex.place_order(
            'b', SYM, side='buy', size='1000', price='100', mode='isolated', reduce_only=True
        )
        ex.close_position('a', SYM, 'isolated')
        assert not ex.positions('a')
        assert not ex.positions('b')
        check(ex)


@pytest.mark.parametrize(('mode', 'sub'), [('isolated', '1101'), ('cross', '1102')])
def test_hedge_limits_apply_to_opening_orders_and_leave_close_available(mode: str, sub: str):
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        for pos in ['long', 'short'] if mode == 'isolated' else ['net']:
            ex.set_leverage('a', SYM, 100, mode=mode, pos_side=pos)
        ex.set_leverage('b', SYM, 100, mode=mode)
        trade(ex, mode=mode, size='900', pos='long')
        assert preview(ex, mgnMode=mode, posSide='long', lever='100')['estMaxAmt'] == '100'
        short = preview(ex, mgnMode=mode, posSide='short', lever='100')['estMaxAmt']
        assert short == ('1000' if mode == 'isolated' else '100')
        r = trade_request(
            ex, 'a', TRADE + 'order', dict(LIMIT, tdMode=mode, posSide='long', sz='101')
        )['data'][0]
        assert (r['sCode'], r['subCode']) == ('51004', sub)
        ex.place_order('a', SYM, side='sell', price='101', mode=mode, pos_side='long', size='900')
        assert preview(ex, mgnMode=mode, posSide='long', lever='100')['estMaxAmt'] == '100'
        check(ex)


def test_resting_order_from_before_tiers_cannot_exceed_limit_on_execution():
    with Exchange() as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 100, mode='isolated')
        ex.set_leverage('b', SYM, 50, mode='isolated')
        with patch('agory.tiers.ceiling', return_value=2000 * UNIT):
            old = ex.place_order('a', SYM, side='buy', size='1001', price='100', mode='isolated')
        ex.place_order('b', SYM, side='sell', size='1001', price='100', mode='isolated')
        assert ex.get_order('a', old.order_id).state == 'canceled'
        assert not ex.trades(SYM)
        assert ex.balance('a', 'USDT').frozen == 0
        check(ex)


def test_net_reversal_counts_new_exposure_without_blocking_reductions():
    with Exchange() as ex:
        setup(ex)
        for actor in ('a', 'b'):
            ex.set_leverage(actor, SYM, 100, mode='isolated')
        trade(ex, size='1000')
        with pytest.raises(ExchangeError) as err:
            ex.place_order('a', SYM, side='sell', mode='isolated', price='100', size='2000.000001')
        assert (err.value.code, err.value.sub_code) == ('51004', '1105')
        trade(ex, size='2000', buyer='b', seller='a')
        assert ex.positions('a')[0].size == -1000 * UNIT
        check(ex)
