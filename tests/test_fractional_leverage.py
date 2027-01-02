"""Sub-unit and fractional leverage use the same precision in storage, orders and estimates."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.models import UNIT
from agory.swap import initial_margin
from agory.trading import ACCOUNT, TRADE, private_data, trade_request

from tests.test_algo import detail, place
from tests.test_leverage_preview import preview
from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

OPTIONS = {'instId': SYM, 'mgnMode': 'isolated'}


@pytest.mark.parametrize(
    ('requested', 'shown', 'margin'),
    [
        ('0.01', '0.01', '10000'),
        ('0.50000000', '0.5', '200'),
        ('2.50', '2.5', '40'),
        ('3.33', '3.33', '30.03003004'),
        ('100.00', '100', '1'),
    ],
)
def test_exact_margin_and_order_history(requested: str, shown: str, margin: str):
    with Exchange() as ex:
        setup(ex)
        data = trade_request(ex, 'a', ACCOUNT + 'set-leverage', dict(OPTIONS, lever=requested))
        assert data['data'][0]['lever'] == shown
        estimates = preview(ex, lever=requested)
        assert estimates['minLever'] == '0.01'
        path = ACCOUNT + 'max-size'
        args = {'instId': SYM, 'tdMode': 'isolated'}
        assert (
            estimates['estMaxAmt'] == private_data(ex, 'a', path, dict(args, px='100'))[0]['maxBuy']
        )
        implicit = private_data(ex, 'a', path, args)[0]
        for name, px in [('maxBuy', '102'), ('maxSell', '98')]:
            assert implicit[name] == private_data(ex, 'a', path, dict(args, px=px))[0][name]
        trade(ex)
        row = private_data(ex, 'a', ACCOUNT + 'positions', {})[0]
        assert (row['lever'], row['margin']) == (shown, margin)
        order = private_data(ex, 'a', TRADE + 'orders-history', {'instType': 'SWAP'})[0]
        assert order['lever'] == shown
        trade(ex, buyer='b', seller='a')
        closed = private_data(ex, 'a', ACCOUNT + 'positions-history', {})[0]
        assert closed['lever'] == shown
        assert ex.balance('a', 'USDT').available == 10000 * UNIT
        check(ex)


def test_legacy_integer_journal_and_fractional_strategies_survive_restart(tmp_path: Path):
    db = tmp_path / 'leverage.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        ex.set_leverage('a', SYM, 2, mode='isolated', pos_side='long')
        trade(ex, pos='long')
        assert ex.positions('a')[0].leverage == 2
        ex.adjust_margin('a', SYM, '3', pos_side='long')
        ex.set_leverage('a', SYM, '2.50', mode='isolated', pos_side='long')
        trigger = place(
            ex,
            instId=SYM,
            tdMode='isolated',
            posSide='long',
            triggerPxType='index',
            triggerPx='101',
            orderPx='99',
        )
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        assert fmt(ex.positions('a')[0].margin) == '43'
        assert detail(ex, trigger)['lever'] == '2.5'
        ex.adjust_margin('a', SYM, '3', pos_side='long', add=False)
        spot(ex, '104')
        rested = ex.orders('a')[0]
        assert rested.leverage == '2.5'
        assert fmt(rested.held) == '79.2'
        ex.cancel_order('a', rested.id)
        ex.set_leverage('a', SYM, 4, mode='isolated', pos_side='long')
        assert ex.positions('a')[0].leverage == 4
        check(ex)


def test_partial_fills_round_up_margin_once_per_position():
    with Exchange() as ex:
        setup(ex)
        ex.set_leverage('a', SYM, '3.33', mode='isolated')
        size = '0.000001'
        for seller in ['b', 'c']:
            ex.place_order(seller, SYM, side='sell', mode='isolated', price='100', size=size)
        ex.place_order('a', SYM, side='buy', mode='isolated', price='100', size='0.000002')
        p = ex.positions('a')[0]
        assert p.margin == initial_margin(p.cost, '3.33') == 6007
        assert ex.balance('a', 'USDT').frozen == p.margin
        check(ex)


@pytest.mark.parametrize(
    ('value', 'code'),
    [('0.009', '59105'), ('100.001', '59102'), ('1e2', '51000'), ('1.000000001', '51000')],
)
def test_invalid_multiples_are_never_rounded_into_range(value: str, code: str):
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError) as err:
            trade_request(ex, 'a', ACCOUNT + 'set-leverage', dict(OPTIONS, lever=value))
        assert err.value.code == code
        assert ex.leverage('a', SYM, 'isolated') == 1
