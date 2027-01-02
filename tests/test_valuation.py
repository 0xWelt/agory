"""Read-only, wallet-separated estimates at the local market's prices."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, funding
from agory.models import UNIT, fmt
from agory.server import create_app
from agory.swap_prices import MAX_AGE
from agory.trading import private_data
from agory.valuation import PATH

from tests.test_limits import get
from tests.test_swap import SPOT, Clock, setup, spot, trade


def value(ex: Exchange, owner: str = 'a', ccy: str = 'USDT') -> dict[str, Any]:
    return private_data(ex, owner, PATH, {'ccy': ccy})[0]


def test_signed_scope_and_budget_per_user():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        clock = Clock()
        app.state.limits.clock = clock
        for user in ('a', 'b'):
            ex.create_account(user)
        ex.credit('a', 'BTC', '3.75')
        ex.create_account('member01', master='a')
        ex.credit('member01', 'BTC', '9')
        read = app.state.identity.new_key('a', 'reader', trade=False)
        same = app.state.identity.new_key('a', 'other', trade=True)
        other = app.state.identity.new_key('b', 'reader', trade=False)
        sub = app.state.identity.new_key('member01', 'reader', trade=False)
        assert get(web, read, PATH)['data'][0]['totalBal'] == '3.75'
        assert get(web, same, PATH + '?ccy=USDT')['code'] == '50011'
        assert get(web, other, PATH)['data'][0]['totalBal'] == '0'
        assert get(web, sub, PATH)['data'][0]['totalBal'] == '9'
        clock.time += 1000
        assert get(web, same, PATH + '?ccy=USDT')['data'][0]['totalBal'] == ''


def test_cash_hold_transfers_multiple_assets_and_rebuild():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2.5')
        ex.place_order('a', SPOT, side='sell', price='110', size='1')
        ex.place_order('a', SPOT, side='buy', price='98', size='1')
        for code, amount in [('BTC', '0.5'), ('USDT', '3.25')]:
            funding.move(ex, 'a', {'ccy': code, 'from': '18', 'to': '6', 'amt': amount})
        before = ex.store.sequence
        expected = {
            'ts': '1000',
            'totalBal': '10250',
            'details': {'trading': '10196.75', 'funding': '53.25', 'classic': '0', 'earn': '0'},
        }
        assert value(ex) == value(ex, ccy='USD') == expected
        assert private_data(ex, 'a', PATH, {})[0]['totalBal'] == '102.5'
        assert value(ex, ccy='BTC')['details']['funding'] == '0.5325'
        assert ex.store.sequence == before
        ex.store.rebuild()
        assert value(ex) == expected


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_open_positions_count_profit_once_and_stale_mark_preserves_funding(mode: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        funding.move(ex, 'a', {'ccy': 'USDT', 'from': '18', 'to': '6', 'amt': '10'})
        trade(ex, mode=mode)
        spot(ex, '104')
        upl = ex.positions('a')[0].upl
        assert upl > 0
        assert value(ex)['totalBal'] == fmt(10000 * UNIT + upl)
        assert value(ex, 'b')['totalBal'] == fmt(10000 * UNIT - upl)
        clock.time += MAX_AGE + 1
        result = value(ex)
        assert result['totalBal'] == result['details']['trading'] == ''
        assert result['details']['funding'] == '10'
        assert value(ex, 'c')['totalBal'] == '10000'
        spot(ex, '101')
        assert value(ex)['totalBal']


def test_use_filtered_references_and_retain_small_units():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.create_account('tiny')
        ex.credit('tiny', 'BTC', '0.00000001')
        spot(ex, '108')
        assert value(ex, 'tiny')['totalBal'] == '0.00000104'
        # A single jump candidate is not a new index.
        spot(ex, '120')
        assert value(ex, 'tiny')['totalBal'] == '0.00000104'
        ex.credit('tiny', 'USDT', '9999999999999999.00000001')
        assert value(ex, 'tiny')['totalBal'] == '9999999999999999.00000105'


def test_conversion_requires_prices_only_for_nonzero_foreign_exposure():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        assert value(ex, ccy='BTC')['totalBal'] == ''
        ex.credit('a', 'CNY', '2')
        ex.add_spot('CNY-USDT')
        assert value(ex)['totalBal'] == ''
        ex.credit('seller', 'CNY', '5')
        for who, side in [('seller', 'sell'), ('buyer', 'buy')]:
            ex.place_order(who, 'CNY-USDT', side=side, price='0.15', size='1')
        assert value(ex)['totalBal'] == '10000.3'
        assert value(ex, ccy='CNY')['totalBal'] == '66668.66666666'
        clock.time += MAX_AGE
        assert value(ex)['totalBal'] == '10000.3'
        clock.time += 1
        assert value(ex)['totalBal'] == ''


@pytest.mark.parametrize(
    'p', [{'ccy': 'btc'}, {'ccy': 'BTC,USDT'}, {'ccy': ''}, {'subAcct': 'peer01'}]
)
def test_reject_unsupported_query(p: dict[str, str]):
    with Exchange() as ex:
        ex.create_account('a')
        with pytest.raises(ExchangeError) as err:
            private_data(ex, 'a', PATH, p)
        assert err.value.code == '51000'
