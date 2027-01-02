"""Signed local requests against both books and the same collateral ledger."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.server import create_app
from agory.trading import ACCOUNT, TRADE, private_data, trade_request

from tests.test_private_http import signed
from tests.test_swap import INTERVAL, MAX_AGE, SPOT, SYM, Clock, check, setup, spot, trade


LONG = {
    'instId': SYM,
    'tdMode': 'isolated',
    'side': 'buy',
    'posSide': 'net',
    'ordType': 'limit',
    'sz': '2',
    'px': '100',
}
SHORT = {**LONG, 'side': 'sell'}
PARAMS = {'instId': SYM, 'instType': 'SWAP'}


class Agent:
    def __init__(self, web: TestClient, credentials: dict[str, str]):
        self.client = web
        self.key = credentials

    def get(self, path: str) -> dict[str, Any]:
        return self.client.get(path, headers=signed(self.key, 'GET', path)).json()

    def post(self, path: str, body: object) -> dict[str, Any]:
        data = json.dumps(body).encode()
        headers = signed(self.key, 'POST', path, data)
        return self.client.post(path, headers=headers, content=data).json()


def test_signed_agents_swap_roundtrip_and_reconciliation():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        auth = app.state.identity
        for who in ('a', 'b'):
            ex.create_account(who)
            ex.credit(who, 'USDT', '1000')
        ex.credit('a', 'BTC', '1')
        a = Agent(web, auth.new_key('a', 'A', trade=True))
        b = Agent(web, auth.new_key('b', 'B', trade=True))
        read = Agent(web, auth.new_key('a', 'observer', trade=False))
        place = TRADE + 'order'
        positions = ACCOUNT + 'positions?instType=SWAP&instId=' + SYM
        assert a.post(place, LONG)['data'][0]['sCode'] == '51008'
        sell = {
            'instId': SPOT,
            'tdMode': 'cash',
            'ordType': 'limit',
            'side': 'sell',
            'px': '100',
            'sz': '1',
        }
        assert a.post(place, sell)['code'] == '0'
        assert b.post(place, {**sell, 'side': 'buy'})['code'] == '0'
        leverage = {'instId': SYM, 'mgnMode': 'isolated', 'lever': '5'}
        assert read.post(ACCOUNT + 'set-leverage', leverage)['code'] == '50120'
        assert a.post(ACCOUNT + 'set-leverage', leverage)['code'] == '0'
        assert (
            a.get(ACCOUNT + 'leverage-info?instId=' + SYM + '&mgnMode=isolated')['data'][0]['lever']
            == '5'
        )
        assert (
            a.get(ACCOUNT + 'max-size?tdMode=isolated&instId=' + SYM)['data'][0]['maxBuy']
            == '53.921568'
        )
        oid = a.post(place, dict(LONG, clOrdId='swap1'))['data'][0]['ordId']
        assert a.get(TRADE + 'order?instId=' + SYM + '&clOrdId=swap1')['data'][0]['ordId'] == oid
        assert b.post(place, dict(SHORT, sz='1'))['code'] == '0'
        assert a.get(positions)['data'][0]['pos'] == '1'
        assert b.get(positions)['data'][0]['pos'] == '-1'
        ref = {'instId': SYM, 'ordId': oid}
        assert b.post(TRADE + 'cancel-order', ref)['data'][0]['sCode'] == '51400'
        assert a.post(TRADE + 'amend-order', dict(ref, newSz='3', newPx='99'))['code'] == '0'
        assert a.get(TRADE + 'orders-pending?instType=SPOT')['data'] == []
        (order,) = a.get(TRADE + 'orders-pending?instType=SWAP')['data']
        assert (order['posSide'], order['tdMode'], order['lever']) == ('net', 'isolated', '5')
        assert order['accFillSz'] == '1'
        assert order['state'] == 'partially_filled'
        (wallet,) = read.get(ACCOUNT + 'balance?ccy=USDT')['data'][0]['details']
        assert wallet['ordFrozen'] == '39.6'
        assert wallet['frozenBal'] == '59.6'
        assert a.post(TRADE + 'cancel-order', ref)['code'] == '0'
        _margin_and_close(a, b, read)
        check(ex)


def _margin_and_close(a: Agent, b: Agent, read: Agent) -> None:
    positions = ACCOUNT + 'positions?instType=SWAP&instId=' + SYM
    place = TRADE + 'order'
    adj = ACCOUNT + 'position/margin-balance'
    margin = {'instId': SYM, 'posSide': 'net', 'amt': '10', 'type': 'add'}
    assert a.post(adj, margin)['code'] == '0'
    (pos,) = read.get(positions)['data']
    assert (pos['pos'], pos['avgPx'], pos['margin'], pos['markPx']) == ('1', '100', '30', '100')
    assert pos['liqPx'] == '70.28112449'
    assert a.post(adj, dict(margin, type='reduce'))['code'] == '0'
    assert a.get(positions)['data'][0]['margin'] == '20'
    assert (
        a.get(ACCOUNT + 'account-position-risk')['data'][0]['posData'][0]['posId'] == pos['posId']
    )
    fills = a.get(TRADE + 'fills?instType=SWAP')['data']
    bills = a.get(ACCOUNT + 'bills?instType=SWAP&type=2')['data']
    assert len(fills) == len(bills) == 1
    assert bills[0]['subType'] == '3'
    assert bills[0]['tradeId'] == fills[0]['tradeId']
    assert bills[0]['balChg'] == '0'
    assert (
        b.post(place, dict(LONG, px='105', sz='1', reduceOnly=True, pxAmendType='1'))['code'] == '0'
    )
    close = {'instId': SYM, 'mgnMode': 'isolated', 'autoCxl': True}
    receipt = a.post(TRADE + 'close-position', close)['data']
    assert receipt == [{'instId': SYM, 'posSide': 'net', 'clOrdId': '', 'tag': ''}]
    assert a.post(TRADE + 'close-position', close)['code'] == '51023'
    assert a.get(positions)['data'][0]['pos'] == '0'
    assert b.get(positions)['data'][0]['pos'] == '0'
    (past,) = a.get(ACCOUNT + 'positions-history?instType=SWAP')['data']
    assert past['closeAvgPx'] == '102'
    assert past['realizedPnl'] == '2'
    assert past['posId'] == pos['posId']
    assert past['type'] == '2'
    assert a.get(ACCOUNT + 'balance?ccy=USDT')['data'][0]['details'][0]['availBal'] == '1102'
    assert a.get(ACCOUNT + 'bills-archive?instType=SWAP&type=2')['data'][0]['subType'] == '5'


def test_mixed_batch_code_hedging_and_close_lock():
    with Exchange() as ex:
        setup(ex)
        switch = ACCOUNT + 'set-position-mode'
        assert trade_request(ex, 'a', switch, {'posMode': 'long_short_mode'})['code'] == '0'
        assert private_data(ex, 'a', ACCOUNT + 'config', {})[0]['posMode'] == 'long_short_mode'
        params = {'instId': SYM, 'mgnMode': 'isolated'}
        trade_request(ex, 'a', ACCOUNT + 'set-leverage', dict(params, posSide='long', lever='4'))
        assert [
            row['lever'] for row in private_data(ex, 'a', ACCOUNT + 'leverage-info', params)
        ] == ['4', '1']
        max_sizes = private_data(
            ex, 'a', ACCOUNT + 'max-avail-size', {'tdMode': 'isolated', 'instId': SYM}
        )[0]
        assert max_sizes['availBuy'] == max_sizes['availSell'] == '10000'
        contracts = private_data(
            ex, 'a', ACCOUNT + 'max-size', {'tdMode': 'isolated', 'instId': SYM}
        )[0]
        assert contracts['maxBuy'] == '392.156862'
        assert contracts['maxSell'] == '102.040816'
        order = dict(LONG, posSide='long')
        items = [
            order,
            dict(SHORT, posSide='long'),
            dict(LONG, tdMode='cash'),
            dict(LONG, instId=SPOT, tdMode='cash'),
        ]
        batch = trade_request(ex, 'a', TRADE + 'batch-orders', items)
        assert [r['sCode'] for r in batch['data']] == ['0', '51169', '51000', '51000']
        assert trade_request(ex, 'b', TRADE + 'order', SHORT)['code'] == '0'
        assert (
            trade_request(
                ex, 'a', TRADE + 'order', dict(SHORT, posSide='long', sz='0.5', px='105')
            )['code']
            == '0'
        )
        (pos,) = private_data(ex, 'a', ACCOUNT + 'positions', PARAMS)
        assert pos['posSide'] == 'long'
        assert pos['availPos'] == ''
        assert private_data(ex, 'a', ACCOUNT + 'positions', {'posId': 'unknown'}) == []
        with pytest.raises(ExchangeError, match='Close positions'):
            trade_request(ex, 'a', switch, {'posMode': 'net_mode'})
        check(ex)


def test_funding_bills_account_marks_and_grouped_history():
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex, '0.001', initial_limit='0.1')
        trade(ex, mode='cross')
        clock.time = INTERVAL
        ex.tick()
        for owner, code in [('a', '173'), ('b', '174')]:
            (payment,) = private_data(ex, owner, ACCOUNT + 'bills', dict(PARAMS, type='8'))
            assert payment['subType'] == code
            assert 'posSide' not in payment
            assert payment['px'] == '100'
            assert payment['mgnMode'] == 'cross'
        spot(ex, '90')

        def wallet() -> dict[str, str]:
            return private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT'})[0]['details'][0]

        row = wallet()
        assert row['upl'] == '-5'
        assert row['availBal'] == '9894.89'
        assert row['eq'] == '9994.89'
        assert row['cashBal'] == '9999.89'
        assert (
            private_data(ex, 'a', ACCOUNT + 'max-avail-size', {'instId': SPOT, 'tdMode': 'cash'})[
                0
            ]['availBuy']
            == row['availBal']
        )
        clock.time += MAX_AGE + 1
        assert wallet()['eq'] == ''
        assert wallet()['availBal'] == '0'
        spot(ex, '95')
        trade(ex, '101', '0.4', buyer='b', seller='a', mode='cross')
        trade(ex, '103', '0.6', buyer='b', seller='a', mode='cross')
        (history,) = private_data(ex, 'a', ACCOUNT + 'positions-history', PARAMS)
        assert history['closeTotalPos'] == '1'
        assert history['closeAvgPx'] == '102.2'
        assert history['realizedPnl'] == '1.9878'
        assert history['fundingFee'] == '-0.01'
        assert (
            private_data(
                ex, 'a', ACCOUNT + 'positions-history', dict(PARAMS, after=history['uTime'])
            )
            == []
        )
        assert private_data(ex, 'a', ACCOUNT + 'instruments', PARAMS)[0]['ctVal'] == '1'
        assert (
            private_data(ex, 'a', ACCOUNT + 'trade-fee', {'instType': 'SWAP', 'instFamily': SPOT})[
                0
            ]['makerU']
            == '-0.001'
        )
        check(ex)


@pytest.mark.parametrize(
    ('path', 'body'),
    [
        (ACCOUNT + 'set-position-mode', []),
        (ACCOUNT + 'set-leverage', {'instId': SYM, 'lever': '0', 'mgnMode': 'cross'}),
        (ACCOUNT + 'set-leverage', {'instId': SYM, 'lever': 5, 'mgnMode': 'cross'}),
        (ACCOUNT + 'position/margin-balance', {'instId': SYM, 'amt': '1', 'type': 'delete'}),
        (TRADE + 'close-position', {'instId': SYM, 'autoCxl': 'yes'}),
        (TRADE + 'close-position', {'instId': SYM, 'ccy': 'BTC'}),
        (TRADE + 'close-position', {'instId': SYM, 'unknown': 'true'}),
    ],
)
def test_invalid_swap_settings(path: str, body: object) -> None:
    with Exchange() as ex:
        setup(ex)
        before = ex.store.sequence
        with pytest.raises(ExchangeError):
            trade_request(ex, 'a', path, body)
        assert ex.store.sequence == before


@pytest.mark.parametrize(('liquidity', 'left'), [('0', '3'), ('1', '2'), ('3', '0')])
def test_close_ack_is_independent_of_fills(liquidity: str, left: str) -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        for user in ('a', 'b', 'buyer', 'seller'):
            ex.create_account(user)
            ex.credit(user, 'USDT', '10000')
        ex.credit('seller', 'BTC', '5')
        spot(ex)
        trade(ex, size='3')
        if liquidity != '0':
            ex.place_order(
                'b', SYM, side='buy', mode='isolated', size=liquidity, price='101', reduce_only=True
            )
        a = Agent(web, app.state.identity.new_key('a', 'close', trade=True))
        body = {
            'instId': SYM,
            'clOrdId': 'close1',
            'tag': 'exit',
            'mgnMode': 'isolated',
            'autoCxl': False,
        }
        close = TRADE + 'close-position'
        for bad in (
            dict(body, autoCxl='true'),
            dict(body, mgnMode='bad'),
            dict(body, posSide='long'),
        ):
            assert a.post(close, bad)['code'] == '51000'
        result = a.post(close, body)
        expected = {'instId': SYM, 'clOrdId': 'close1', 'tag': 'exit', 'posSide': 'net'}
        assert result == {'code': '0', 'msg': '', 'data': [expected]}
        # Reconcile after a lost acknowledgment using the original client ID.
        order = a.get(TRADE + 'order?instId=' + SYM + '&clOrdId=close1')['data'][0]
        assert order['accFillSz'] == liquidity
        assert order['state'] == (
            'filled' if left == '0' else 'live' if liquidity == '0' else 'partially_filled'
        )
        assert order['px'] == '98'
        assert not order['cancelSource']
        assert len(ex.orders('a')) == int(left != '0')
        rows = a.get(TRADE + 'fills?instType=SWAP&instId=' + SYM + '&ordId=' + order['ordId'])[
            'data'
        ]
        assert [r['fillSz'] for r in rows] == ([] if liquidity == '0' else [liquidity])
        positions = a.get(ACCOUNT + 'positions?instType=SWAP&instId=' + SYM)['data']
        assert [p['pos'] for p in positions] == [left]
        check(ex)
