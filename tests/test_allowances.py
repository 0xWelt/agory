"""Read-only order allowance and transferable amounts for the local Lv1 account."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.models import fixed
from agory.server import create_app
from agory.trading import private_data

from tests.test_limits import get
from tests.test_swap import SPOT, Clock, check, setup, spot, trade


CAP = '/api/v5/trade/account-rate-limit'
FUNDS = '/api/v5/account/max-withdrawal'


def test_rate_ceiling_not_remaining_quota_and_no_vip_ratios():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'USDT', '500')
        ex.place_order('a', SPOT, side='buy', size='1', price='100')
        auth = app.state.identity
        a = auth.new_key('a', 'read', trade=False)
        b = auth.new_key('a', 'trade', trade=True)
        limit = Clock()
        app.state.limits.clock = limit
        now = ex.store.clock()
        (row,) = get(web, a, CAP)['data']
        assert now <= int(row.pop('ts')) <= ex.store.clock()
        assert row == {
            'fillRatio': '',
            'mainFillRatio': '',
            'accRateLimit': '1000',
            'nextAccRateLimit': '',
        }
        assert get(web, b, CAP)['code'] == '50011'
        limit.time += 1000
        assert get(web, b, CAP)['code'] == '0'
        assert get(web, a, FUNDS + '?ccy=USDT')['data'][0]['maxWd'] == '400'


def test_withdrawable_balances_respect_currencies_holds_and_order_cancellation():
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '3')
        buy = ex.place_order('a', SPOT, side='buy', price='90', size='1')
        ex.place_order('a', SPOT, side='sell', price='105', size='2')
        seq = ex.store.sequence
        rows = private_data(ex, 'a', FUNDS, {'ccy': 'BTC,USDT,BTC'})
        assert rows == [
            {'ccy': ccy, 'maxWd': x, 'maxWdEx': x, 'spotOffsetMaxWd': '', 'spotOffsetMaxWdEx': ''}
            for ccy, x in [('BTC', '1'), ('USDT', '9910')]
        ]
        assert private_data(ex, 'b', FUNDS, {})[0]['maxWd'] == '10000'
        assert ex.store.sequence == seq
        ex.cancel_order('a', buy.order_id)
        assert private_data(ex, 'a', FUNDS, {'ccy': 'USDT'})[0]['maxWd'] == '10000'
        for path, params in [
            (CAP, {'ccy': 'BTC'}),
            (FUNDS, {'instId': SPOT}),
            (FUNDS, {'ccy': 'btc'}),
            (FUNDS, {'ccy': ','.join(['BTC'] * 21)}),
        ]:
            with pytest.raises(ExchangeError) as err:
                private_data(ex, 'a', path, params)
            assert err.value.code == '51000'
        check(ex)


def test_transfer_estimate_reserves_mark_losses_and_isolates_other_assets():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '1')
        trade(ex, mode='cross')
        spot(ex, '96')
        data = private_data(ex, 'a', FUNDS, {'ccy': 'USDT'})[0]
        assert 0 < fixed(data['maxWd']) < ex.balance('a', 'USDT').available
        assert fixed(data['maxWd']) == ex.balance('a', 'USDT').available + ex.positions('a')[0].upl
        before = ex.store.sequence
        clock.time += 60001
        assert private_data(ex, 'a', FUNDS, {'ccy': 'USDT'})[0]['maxWd'] == '0'
        assert private_data(ex, 'a', FUNDS, {'ccy': 'BTC'})[0]['maxWd'] == fmt(
            ex.balance('a', 'BTC').available
        )
        assert ex.store.sequence == before
