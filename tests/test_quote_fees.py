"""Verify fee currency and held funds at the order, fill, bill and wallet boundaries."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.account_mode import FEE_TYPE, SWITCH
from agory.ledger import FEES
from agory.market import inst_id_code
from agory.models import UNIT, fixed
from agory.server import create_app
from agory.spot import spending_limit
from agory.trading import order_row, private_data, trade_request

from tests.test_algo import detail, place
from tests.test_limits import post
from tests.test_private_http import ACCOUNT, ORDER, TRADE
from tests.test_swap import SPOT, check
from tests.test_ws import ORDERS, PRIVATE, login, subscribed


if TYPE_CHECKING:
    from pathlib import Path


def set_quote(ex: Exchange, owner: str = 'a') -> None:
    trade_request(ex, owner, SWITCH, {'acctLv': '1'})
    trade_request(ex, owner, FEE_TYPE, {'feeType': '1'})


def seed(ex: Exchange, funds: str = '1000') -> None:
    ex.add_spot(SPOT, maker_fee='0.005', taker_fee='0.01')
    ex.create_account('a')
    ex.create_account('b')
    ex.credit('b', 'BTC', '25')
    ex.credit('a', 'USDT', funds)
    set_quote(ex)


def test_taker_to_maker_different_prices_and_restart_preserve_fee_holds(tmp_path: Path):
    path = tmp_path / 'fees.db'
    with Exchange(path) as ex:
        seed(ex)
        ex.place_order('b', SPOT, side='sell', size='1', price='100')
        order_id = ex.place_order('a', SPOT, side='buy', size='3', price='101').order_id
        assert ex.balance('a', 'BTC').total == UNIT
        assert ex.balance('a', 'USDT').total == fixed('899')
        assert ex.balance('a', 'USDT').frozen == fixed('203.01')
        assert ex.balance('a', 'USDT').available == fixed('695.99')
        assert ex.balance('b', 'USDT').available == fixed('99.5')
        assert ex.balance(FEES, 'USDT').available == fixed('1.5')
        with pytest.raises(ExchangeError) as err:
            trade_request(ex, 'a', FEE_TYPE, {'feeType': '0'})
        assert err.value.code == '59678'
        ex.store.rebuild()
        check(ex)
    with Exchange(path) as ex:
        assert private_data(ex, 'a', ACCOUNT + 'config', {})[0]['feeType'] == '1'
        ex.place_order('b', SPOT, side='sell', size='1', price='101')
        row = order_row(ex, ex.get_order('a', order_id))
        assert (row['fee'], row['feeCcy']) == ('-1.505', 'USDT')
        assert ex.balance('a', 'USDT').frozen == fixed('101.505')
        assert ex.balance('a', 'BTC').total == 2 * UNIT
        fills = private_data(ex, 'a', TRADE + 'fills', {'instType': 'SPOT'})
        assert {(r['fee'], r['feeCcy']) for r in fills} == {('-0.505', 'USDT'), ('-1', 'USDT')}
        bills = private_data(ex, 'a', ACCOUNT + 'bills', {'type': '2'})
        assert {(r['ccy'], r['fee']) for r in bills} == {
            ('BTC', '0'),
            ('USDT', '-0.505'),
            ('USDT', '-1'),
        }
        ex.amend_order('a', order_id, price='95')
        assert ex.balance('a', 'USDT').frozen == fixed('95.475')
        ex.cancel_order('a', order_id)
        assert ex.balance('a', 'USDT').available == fixed('797.495')
        assert ex.balance('a', 'USDT').frozen == 0
        check(ex)


def test_atomic_fee_shortfall_and_market_size_adjustment():
    with Exchange() as ex:
        seed(ex, '100')
        ex.place_order('b', SPOT, side='sell', size='5', price='100')
        order = {
            'instId': SPOT,
            'side': 'buy',
            'tdMode': 'cash',
            'sz': '1',
            'ordType': 'limit',
            'px': '100',
        }
        for body in [
            order,
            {
                'instId': SPOT,
                'side': 'buy',
                'tdMode': 'cash',
                'sz': '100',
                'ordType': 'market',
                'banAmend': True,
            },
        ]:
            result = trade_request(ex, 'a', ORDER, body)['data'][0]
            assert (result['sCode'], result['subCode']) == ('51008', '1020')
            assert not ex.trades(SPOT)
            assert ex.balance('a', 'USDT').available == 100 * UNIT
        max_buy = private_data(
            ex, 'a', ACCOUNT + 'max-size', {'instId': SPOT, 'tdMode': 'cash', 'px': '100'}
        )[0]['maxBuy']
        oid = ex.place_order('a', SPOT, side='buy', size='100', kind='market').order_id
        assert ex.get_order('a', oid).filled == fixed(max_buy) == fixed('0.990099')
        assert ex.balance('a', 'USDT').frozen == 0
        assert ex.balance('a', 'USDT').available == fixed('0.000001')
        check(ex)


def test_rounding_residue_released_on_successive_maker_fills():
    with Exchange() as ex:
        seed(ex)
        oid = ex.place_order('a', SPOT, side='buy', price='1', size='0.000003').order_id
        assert ex.get_order('a', oid).held == 301
        for held in [201, 100, 0]:
            ex.place_order('b', SPOT, side='sell', price='1', size='0.000001')
            assert ex.get_order('a', oid).held == held
            assert ex.balance('a', 'USDT').frozen == held
        assert ex.get_order('a', oid).fee == 0
        check(ex)


def test_fee_preference_account_isolation_mode_round_trip_and_child_execution():
    with Exchange() as ex:
        seed(ex)
        ex.create_account('c')
        ex.credit('c', 'USDT', '10000')
        assert private_data(ex, 'b', ACCOUNT + 'config', {})[0]['feeType'] == '0'
        with pytest.raises(ExchangeError) as err:
            trade_request(ex, 'b', FEE_TYPE, {'feeType': '1'})
        assert err.value.code == '59679'
        for value in ('-1', '', True, 1):
            with pytest.raises(ExchangeError) as err:
                trade_request(ex, 'a', FEE_TYPE, {'feeType': value})
            assert err.value.code == '51000'
        trade_request(ex, 'a', SWITCH, {'acctLv': '2'})
        assert ex.account('a').fee_type == '0'
        trade_request(ex, 'a', SWITCH, {'acctLv': '1'})
        assert ex.account('a').fee_type == '1'
        for px in ('100', '105'):
            if px == '105':
                parent = place(ex, triggerPx='105', orderPx='106', sz='1')
            ex.place_order('b', SPOT, side='sell', price=px, size='2')
            ex.place_order('c', SPOT, side='buy', price=px, size='1')
            if px == '100':
                ex.place_order('c', SPOT, side='buy', price=px, size='1')
        child = ex.get_order('a', detail(ex, parent)['ordId'])
        assert (child.fee_ccy, child.fee) == ('USDT', fixed('1.05'))
        assert ex.balance('a', 'BTC').total == UNIT
        check(ex)


@pytest.mark.parametrize('rate', [0, 50000, 1000000, UNIT - 1])
def test_maximum_gross_amount_includes_truncated_fee(rate: int):
    for available in (1, 10, 201, 100 * UNIT, 1234567891234567890123):
        amount = spending_limit(available, rate)
        assert amount + amount * rate // UNIT <= available
        amount += 1
        assert amount + amount * rate // UNIT > available


def test_signed_setting_and_execution_in_private_stream():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.add_spot('ETH-USDT', taker_fee='0.01')
        for actor in ('a', 'b'):
            ex.create_account(actor)
        ex.credit('a', 'USDT', '200')
        ex.credit('b', 'ETH', '1')
        key = app.state.identity.new_key('a', 'trade', trade=True)
        readonly = app.state.identity.new_key('a', 'reader', trade=False)
        assert post(web, readonly, FEE_TYPE, {'feeType': '1'})['code'] == '50120'
        assert post(web, key, SWITCH, {'acctLv': '1'})['code'] == '0'
        assert post(web, key, FEE_TYPE, {'feeType': '1'})['data'] == [{'feeType': '1'}]
        login(ws, key, ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        subscribed(ws)
        ex.place_order('b', 'ETH-USDT', side='sell', size='1', price='100')
        ws.send_json(
            {
                'op': 'order',
                'id': 'x',
                'args': [
                    {
                        'instIdCode': inst_id_code('ETH-USDT'),
                        'tdMode': 'cash',
                        'side': 'buy',
                        'ordType': 'limit',
                        'px': '100',
                        'sz': '1',
                    }
                ],
            }
        )
        assert ws.receive_json()['code'] == '0'
        assert ws.receive_json()['data'][0]['state'] == 'live'
        filled = ws.receive_json()['data'][0]
        assert (filled['fillFee'], filled['fillFeeCcy']) == ('-1', 'USDT')
        assert ex.balance('a', 'ETH').available == UNIT
        assert ex.balance('a', 'USDT').available == 99 * UNIT
