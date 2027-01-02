"""Compare read-only leverage projections with the committed risk and collateral state."""

from typing import Any

import pytest

from agory import Exchange, ExchangeError
from agory.models import fmt
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data

from tests.test_swap import SYM, Clock, check, setup, trade


def preview(ex: Exchange, **updates: str) -> dict[str, Any]:
    params = {'instType': 'SWAP', 'instId': SYM, 'mgnMode': 'isolated', 'lever': '5'}
    return private_data(ex, 'a', ACCOUNT + 'adjust-leverage-info', params | updates)[0]


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_preview_matches_real_change_and_retains_extra_isolated_collateral(mode: str):
    with Exchange() as ex:
        setup(ex, fee='0.0005')
        ex.set_leverage('a', SYM, 10, mode=mode)
        trade(ex, size='3', mode=mode)
        if mode == 'isolated':
            ex.adjust_margin('a', SYM, '4')
        before = ex.store.sequence, ex.balance('a', 'USDT'), ex.positions('a')
        row = preview(ex, mgnMode=mode)
        assert not row['existOrd']
        assert row['estMgn'] == '60'
        assert before == (ex.store.sequence, ex.balance('a', 'USDT'), ex.positions('a'))
        ex.set_leverage('a', SYM, 5, mode=mode)
        pos = private_data(ex, 'a', ACCOUNT + 'positions', {'instId': SYM})[0]
        sizes = private_data(
            ex, 'a', ACCOUNT + 'max-size', {'instId': SYM, 'tdMode': mode, 'px': '100'}
        )[0]
        assert row['estLiqPx'] == pos['liqPx']
        assert row['estMaxAmt'] == sizes['maxBuy']
        if mode == 'isolated':
            assert row['estAvailTrans'] == '4'
            assert pos['margin'] == '64'
            assert preview(ex, lever='10')['estAvailTrans'] == ''
        else:
            assert row['estAvailTrans'] == fmt(ex.balance('a', 'USDT').available)
            assert row['estMgn'] == pos['imr']
        check(ex)


def test_hedged_isolated_estimate_scopes_both_margin_and_pending_order():
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, size='2', pos='long')
        ex.place_order(
            'a', SYM, mode='isolated', pos_side='short', side='sell', size='1', price='101'
        )
        long = preview(ex, posSide='long')
        short = preview(ex, posSide='short')
        assert long['estMgn'] == '40'
        assert not long['existOrd']
        assert short['estMgn'] == '0'
        assert short['existOrd']
        assert short['estLiqPx'] == ''
        assert preview(ex, mgnMode='cross', posSide='short')['existOrd'] is False
        ex.set_leverage('a', SYM, 5, mode='isolated', pos_side='long')
        assert ex.leverage('a', SYM, 'isolated', 'short') == 1
        check(ex)


def test_cross_hedge_reprices_both_sides_but_reports_one_direction():
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, size='2', mode='cross', pos='long')
        ex.place_order('a', SYM, mode='cross', pos_side='short', side='sell', size='1', price='100')
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='100')
        short = preview(ex, mgnMode='cross', posSide='short')
        assert short['estMgn'] == '20'
        assert preview(ex, mgnMode='cross', posSide='long')['estMgn'] == '40'
        assert preview(ex, mgnMode='cross')['estLiqPx'] == ''
        ex.set_leverage('a', SYM, 5, mode='cross')
        assert short['estAvailTrans'] == fmt(ex.balance('a', 'USDT').available) == '9940'
        sizes = private_data(
            ex, 'a', ACCOUNT + 'max-size', {'instId': SYM, 'tdMode': 'cross', 'px': '100'}
        )[0]
        assert sizes['maxSell'] == short['estMaxAmt']
        check(ex)


def test_estimates_do_not_assume_a_price_after_expiry():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode='cross')
        clock.time += MAX_AGE + 1
        row = preview(ex, mgnMode='cross')
        assert row['estLiqPx'] == ''
        assert row['estMaxAmt'] == row['estAvailTrans'] == '0'
        assert row['estMgn'] == '20'


@pytest.mark.parametrize(
    ('field', 'value', 'code'),
    [
        ('instId', '', '51000'),
        ('mgnMode', 'cash', '51000'),
        ('lever', 'x', '51000'),
        ('instType', 'SPOT', '51000'),
        ('posSide', 'long', '51000'),
        ('posSide', 'x', '51000'),
        ('ccy', 'USD', '51000'),
        ('lever', '101', '59102'),
        ('lever', '0', '59105'),
        ('instId', 'ETH-USDT-SWAP', '51001'),
    ],
)
def test_invalid_estimates(field: str, value: str, code: str):
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError) as err:
            preview(ex, **{field: value})
        assert err.value.code == code
