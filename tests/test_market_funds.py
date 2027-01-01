"""SPOT market sizing against the available balance and the local order book."""

import json

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.server import create_app
from agory.trading import order_row, trade_request

from tests.test_private_http import LIMIT, ORDER, TRADE, signed
from tests.test_spot import PAIR, audit, setup
from tests.test_swap import MAX_AGE, Clock, check, spot, trade
from tests.test_swap import setup as swap_setup
from tests.test_ws import PRIVATE, login


MARKET = {'instId': PAIR, 'tdMode': 'cash', 'ordType': 'market'}


@pytest.mark.parametrize(
    ('side', 'unit', 'requested', 'amended'),
    [
        ('buy', 'quote_ccy', '500', '300'),
        ('buy', 'base_ccy', '5', '3'),
        ('sell', 'base_ccy', '5', '3'),
        ('sell', 'quote_ccy', '500', '300'),
    ],
)
def test_cash_market_order_fits_wallet(side: str, unit: str, requested: str, amended: str) -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.create_account('client')
        buying = side == 'buy'
        ex.credit('client', 'USDT' if buying else 'BTC', '300' if buying else '3')
        ex.credit('maker', 'BTC' if buying else 'USDT', '5' if buying else '500')
        ex.place_order('maker', PAIR, side='sell' if buying else 'buy', price='100', size='5')
        key = app.state.identity.new_key('client', 'test', trade=True)
        body = dict(MARKET, side=side, tgtCcy=unit, sz=requested)
        before = ex.store.sequence
        # The first order refuses resizing. The second uses the documented default.
        target = TRADE + 'batch-orders'
        raw = json.dumps([dict(body, banAmend=True), body]).encode()
        reply = web.post(target, content=raw, headers=signed(key, 'POST', target, raw)).json()
        assert reply['code'] == '2'
        rejected, placed = reply['data']
        assert (rejected['sCode'], rejected['subCode']) == ('51008', '1000')
        assert placed['sCode'] == '0'
        assert int(placed['ordId']) == before + 1
        query = ORDER + '?instId=' + PAIR + '&ordId=' + placed['ordId']
        row = web.get(query, headers=signed(key, 'GET', query)).json()['data'][0]
        assert row['tgtCcy'] == unit
        assert row['sz'] == amended
        assert row['state'] == 'filled'
        assert row['accFillSz'] == '3'
        assert row['tradeQuoteCcy'] == 'USDT'
        assert fmt(ex.balance('client', 'USDT' if buying else 'BTC').total) == '0'
        assert fmt(ex.orders('maker')[0].remaining) == '2'
        audit(ex)


@pytest.mark.parametrize('op', ['order', 'batch-orders'])
def test_ws_market_buy_uses_the_listed_quote_currency(op: str) -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.create_account('client')
        ex.credit('maker', 'BTC', '1')
        ex.credit('client', 'USDT', '40')
        ex.place_order('maker', PAIR, side='sell', price='100', size='1')
        key = app.state.identity.new_key('client', 'test', trade=True)
        login(ws, key, ex.store.clock())
        listing = web.get('/api/v5/public/instruments?instType=SPOT').json()['data'][0]
        request = {
            'instIdCode': listing['instIdCode'],
            'tdMode': 'cash',
            'ordType': 'market',
            'tradeQuoteCcy': 'USDT',
            'side': 'buy',
            'sz': '50',
            'banAmend': False,
        }
        ws.send_json({'id': 'take', 'op': op, 'args': [request]})
        ack = ws.receive_json()
        assert ack['code'] == '0'
        order = ex.get_order('client', ack['data'][0]['ordId'])
        assert fmt(order.budget) == '40'
        assert fmt(order.filled) == '0.4'
        audit(ex)


def test_quote_limit_and_insufficient_depth_are_different() -> None:
    with Exchange() as ex:
        setup(ex, fees=True)
        ex.place_order('A', PAIR, side='sell', price='100', size='2')
        ex.place_order('A', PAIR, side='sell', price='300', size='6')
        # Only two BTC at the first price are available. The second level must
        # use the remaining quote funds rounded down to the 0.01 BTC step.
        body = dict(MARKET, side='buy', tgtCcy='base_ccy', sz='7')
        reply = trade_request(ex, 'B', ORDER, body)
        order = ex.get_order('B', reply['data'][0]['ordId'])
        assert fmt(order.filled) == fmt(order.size) == '4.66'
        assert fmt(ex.balance('B', 'USDT').available) == '2'
        assert fmt(ex.balance('B', 'BTC').available) == '4.65534'
        assert len(ex.trades(PAIR)) == 2
        ex.credit('B', 'USDT', '2000')
        receipt = trade_request(ex, 'B', ORDER, body)
        row = order_row(ex, ex.get_order('B', receipt['data'][0]['ordId']))
        assert (row['state'], row['sz'], row['accFillSz']) == ('canceled', '7', '3.34')
        audit(ex)


def test_off_step_invalid_flags_and_no_funds_do_not_change_the_book() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('B', PAIR, side='buy', price='100', size='10')
        sell = dict(MARKET, side='sell', sz='11')
        seq = ex.store.sequence
        for invalid, error in [
            (dict(sell, banAmend='false'), '51000'),
            (dict(sell, tradeQuoteCcy='EUR'), '51000'),
            (dict(LIMIT, banAmend=True), '51000'),
            (dict(sell, sz='11.001'), '51121'),
        ]:
            assert trade_request(ex, 'A', ORDER, invalid)['data'][0]['sCode'] == error
        assert trade_request(ex, 'B', ORDER, sell)['data'][0]['sCode'] == '51008'
        assert ex.store.sequence == seq
        audit(ex)


def test_auto_reduction_respects_cross_losses_and_resting_holds() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        swap_setup(ex)
        ex.add_spot('ETH-USDT')
        ex.credit('seller', 'ETH', '110')
        trade(ex, mode='cross')
        spot(ex, '90')
        ex.place_order('a', 'ETH-USDT', side='buy', price='95', size='1')
        ex.place_order('seller', 'ETH-USDT', side='sell', price='100', size='110')
        # 10000 - 100 margin - 95 bid hold - 5 unrealized loss.
        request = dict(MARKET, instId='ETH-USDT', side='buy', sz='9900')
        result = trade_request(ex, 'a', ORDER, request)
        row = order_row(ex, ex.get_order('a', result['data'][0]['ordId']))
        assert (row['sz'], row['accFillSz']) == ('9800', '98')
        assert fmt(ex.balance('a', 'USDT').available) == '5'
        assert fmt(ex.balance('a', 'USDT').frozen) == '195'
        clock.time += MAX_AGE + 1
        ex.credit('a', 'USDT', '100')
        with pytest.raises(ExchangeError, match='fresh'):
            ex.place_order('a', 'ETH-USDT', side='buy', kind='market', size='10')
        check(ex)


def test_market_order_replay_is_not_a_second_resize() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('A', PAIR, side='sell', price='100', size='10')

        def buy(*, ban_amend: bool = False) -> str:
            return ex.place_order(
                'B',
                PAIR,
                side='buy',
                kind='market',
                size='1100',
                command_id='original',
                ban_amend=ban_amend,
            ).order_id

        first = buy()
        seq = ex.store.sequence
        assert buy() == first
        with pytest.raises(ExchangeError) as changed:
            buy(ban_amend=True)
        assert changed.value.code == '51011'
        assert ex.store.sequence == seq
        audit(ex)
