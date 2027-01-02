"""Order limits use the submitted price or a direction-specific exchange quote."""

from fastapi.testclient import TestClient

from agory import Exchange, PreQuote
from agory.models import OPEN_WINDOW
from agory.server import create_app
from agory.trading import ACCOUNT, private_data

from tests.test_bands import BID, ORDER
from tests.test_limits import get, post
from tests.test_swap import MAX_AGE, SPOT, SYM, Clock, setup, spot


MAX = ACCOUNT + 'max-size'
FREE = ACCOUNT + 'max-avail-size'
ARGS = {'tdMode': 'isolated', 'instId': SYM}


def test_two_swap_prices_and_an_explicit_override_with_and_without_a_mark():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        before = ex.store.sequence
        assert private_data(ex, 'a', MAX, ARGS) == [
            {'instId': SYM, 'ccy': 'USDT', 'maxBuy': '98.039215', 'maxSell': '102.040816'}
        ]
        explicit = private_data(ex, 'a', MAX, dict(ARGS, px='100'))[0]
        assert explicit['maxBuy'] == explicit['maxSell'] == '100'
        assert ex.store.sequence == before
        clock.time += MAX_AGE + 1
        for args in (ARGS, dict(ARGS, px='100')):
            row = private_data(ex, 'a', MAX, args)[0]
            assert row['maxBuy'] == row['maxSell'] == '0'


def test_bulk_ignores_supplied_price_and_prices_each_contract_independently():
    with Exchange() as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP', initial_limit='0.25', lot_size='0.1')
        ex.credit('seller', 'ETH', '2')
        for side, owner in [('sell', 'seller'), ('buy', 'buyer')]:
            ex.place_order(owner, 'ETH-USDT', side=side, price='40', size='1')
        params = {'tdMode': 'cross', 'instId': 'ETH-USDT-SWAP,' + SYM, 'px': '1'}
        rows = private_data(ex, 'a', MAX, params)
        assert [(r['instId'], r['maxBuy'], r['maxSell']) for r in rows] == [
            ('ETH-USDT-SWAP', '200', '333.3'),
            (SYM, '98.039215', '102.040816'),
        ]
        ex.credit('a', 'BTC', '2')
        ex.credit('a', 'ETH', '3')
        rows = private_data(
            ex, 'a', MAX, {'tdMode': 'cash', 'instId': 'ETH-USDT,' + SPOT, 'px': '1'}
        )
        assert [(r['maxBuy'], r['maxSell']) for r in rows] == [('250', '120'), ('100', '200')]


def test_amount_limit_is_lotted_separately_from_available_balance():
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '4')
        params = {'tdMode': 'cash', 'instId': SPOT, 'px': '30'}
        for symbol in (SPOT, SYM):
            ex.set_order_amounts(symbol, limit='25', market=None)
        assert private_data(ex, 'a', MAX, params) == [
            {'instId': SPOT, 'ccy': 'BTC', 'maxBuy': '0.833333', 'maxSell': '24.99999'}
        ]
        assert private_data(ex, 'a', FREE, {'tdMode': 'cash', 'instId': SPOT}) == [
            {'instId': SPOT, 'availBuy': '10000', 'availSell': '4'}
        ]
        limits = private_data(ex, 'a', MAX, ARGS)[0]
        assert (limits['maxBuy'], limits['maxSell']) == ('0.245098', '0.255102')
        assert private_data(ex, 'a', FREE, ARGS)[0]['availSell'] == '10000'
        ex.set_order_amounts(SYM, limit='0.000001', market=None)
        assert private_data(ex, 'a', MAX, ARGS)[0]['maxBuy'] == '0'


def test_prequote_guard_sets_and_restores_maximum_order():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        ex.add_spot(SPOT, pre_quote=PreQuote(2000, '110', '90'))
        ex.create_account('a')
        ex.credit('a', 'USDT', '50000')
        params = {'instId': SPOT, 'tdMode': 'cash', 'px': '100'}
        for now, expected in [(1999, '500'), (2000, '100'), (2000 + OPEN_WINDOW, '500')]:
            clock.time = now
            ex.tick()
            assert private_data(ex, 'a', MAX, params)[0]['maxBuy'] == expected


def test_signed_capacity_at_the_band_fits_and_one_more_lot_fails():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        for owner in ('a', 'buyer', 'seller'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '1000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        ex.set_order_amounts(SYM, limit='25', market=None)
        key = app.state.identity.new_key('a', 'cap', trade=True)
        row = get(web, key, MAX + '?instId=' + SYM + '&tdMode=isolated')['data'][0]
        assert row['maxBuy'] == '0.245098'
        assert (
            post(web, key, ORDER, dict(BID, px='102', sz='0.245099'))['data'][0]['sCode'] == '51185'
        )
        assert post(web, key, ORDER, dict(BID, px='102', sz=row['maxBuy']))['code'] == '0'
        assert ex.orders('a')[0].active
