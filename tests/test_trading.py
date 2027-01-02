import json

import pytest

from agory import Exchange, ExchangeError
from agory.trading import PRIVATE_GET, PRIVATE_POST, private_data, trade_request

from tests.test_spot import PAIR, setup


T = '/api/v5/trade/'
A = '/api/v5/account/'
SELL = {
    'instId': PAIR,
    'tdMode': 'cash',
    'side': 'sell',
    'ordType': 'limit',
    'px': '100',
    'sz': '5',
    'clOrdId': 'abc',
}
REF = {'instId': PAIR, 'clOrdId': 'abc'}


def test_order_lifecycle_and_ownership():
    with Exchange(clock=lambda: 1234) as ex:
        setup(ex, fees=True)
        assert len(PRIVATE_GET) == 34
        assert len(PRIVATE_POST) == 18
        placed = trade_request(ex, 'A', T + 'order', SELL, command_id='place')
        assert placed['code'] == '0'
        assert trade_request(ex, 'A', T + 'order', SELL, command_id='place') == placed
        oid = placed['data'][0]['ordId']
        ref = {'instId': PAIR, 'ordId': oid}
        with pytest.raises(ExchangeError, match='does not exist'):
            private_data(ex, 'B', T + 'order', ref)
        assert trade_request(ex, 'B', T + 'cancel-order', ref)['data'][0]['sCode'] == '51400'
        assert private_data(ex, 'B', T + 'orders-pending', {}) == []
        buy = {
            'instId': PAIR,
            'tdMode': 'cash',
            'side': 'buy',
            'ordType': 'market',
            'sz': '200',
        }
        assert trade_request(ex, 'B', T + 'order', buy)['code'] == '0'
        assert (
            trade_request(ex, 'A', T + 'amend-order', dict(REF, newSz='3', reqId='change'))['code']
            == '0'
        )
        (row,) = private_data(ex, 'A', T + 'order', REF)
        assert row['ordId'] == oid
        assert row['sz'] == '3'
        assert row['accFillSz'] == '2'
        assert row['avgPx'] == row['fillPx'] == '100'
        assert 'reqId' not in row
        assert row['state'] == 'partially_filled'
        assert row['fee'] == '-0.1'
        assert private_data(ex, 'A', T + 'orders-pending', {'instType': 'SPOT'}) == [row]
        assert trade_request(ex, 'A', T + 'cancel-order', ref)['code'] == '0'
        for name in ('orders-history', 'orders-history-archive'):
            (canceled,) = private_data(ex, 'A', T + name, {'instType': 'SPOT', 'state': 'canceled'})
            assert canceled['ordId'] == oid
        for name in ('fills', 'fills-history'):
            (fill,) = private_data(ex, 'B', T + name, {'instType': 'SPOT'})
            assert fill['execType'] == 'T'
            assert fill['fee'] == '-0.002'
            assert fill['feeCcy'] == 'BTC'
            assert fill['tradeId'] == row['tradeId']
            assert (
                private_data(ex, 'A', T + name, {'instType': 'SPOT', 'ordId': fill['ordId']}) == []
            )
        bills = private_data(ex, 'A', A + 'bills', {'type': '2', 'ccy': 'USDT'})
        assert bills[0]['balChg'] == '199.9'
        assert bills[0]['ordId'] == oid
        json.dumps([row, fill, bills])


def test_batch_replay_and_partial_failure():
    with Exchange() as ex:
        setup(ex)
        batch = [SELL, dict(SELL, clOrdId='def', sz='10'), None]
        for _ in range(2):
            reply = trade_request(ex, 'A', T + 'batch-orders', batch, command_id='batch')
            assert reply['code'] == '2'
            assert [r['sCode'] for r in reply['data']] == ['0', '51008', '51000']
        assert len(ex.orders('A')) == 1
        result = trade_request(
            ex,
            'A',
            T + 'amend-batch-orders',
            [dict(REF, newPx='99'), dict(REF, clOrdId='missing', newSz='20', cxlOnFail=False)],
        )
        assert result['code'] == '2'
        assert private_data(ex, 'A', T + 'order', REF)[0]['px'] == '99'
        result = trade_request(ex, 'A', T + 'cancel-batch-orders', [REF, REF])
        assert result['code'] == '2'
        assert not ex.orders('A')
        for bad in ([], [SELL] * 21, SELL):
            with pytest.raises(ExchangeError) as error:
                trade_request(ex, 'A', T + 'batch-orders', bad)
            assert error.value.code == (
                '51111' if isinstance(bad, list) and len(bad) > 20 else '51000'
            )


def test_reject_unsupported_before_side_effects():
    with Exchange() as ex:
        setup(ex)
        for extra in (
            {'attachAlgoOrds': [{'slTriggerPx': '50'}]},
            {'tpOrdPx': '120'},
            {'reduceOnly': True},
            {'tdMode': 'cross'},
            {'instIdCode': 0},
            {'sz': 1},
            {'px': None},
            {'unknown': ''},
        ):
            assert trade_request(ex, 'A', T + 'order', SELL | extra)['code'] == '1'
        assert not ex.orders('A')
        trade_request(ex, 'A', T + 'order', SELL)
        amend = dict(REF, newSz='100', cxlOnFail=True)
        assert (
            trade_request(ex, 'A', T + 'amend-order', dict(amend, newSlTriggerPx='10'))['code']
            == '1'
        )
        assert ex.orders('A')
        assert trade_request(ex, 'A', T + 'amend-order', amend)['code'] == '1'
        assert not ex.orders('A')


def test_account_queries():
    with Exchange() as ex:
        setup(ex, fees=True)
        trade_request(ex, 'A', T + 'order', SELL)
        (balance,) = private_data(ex, 'A', A + 'balance', {'ccy': 'BTC'})
        (detail,) = balance['details']
        assert detail['availBal'] == detail['frozenBal'] == '5'
        assert detail['cashBal'] == '10'
        params = {'instId': PAIR, 'tdMode': 'cash'}
        with pytest.raises(ExchangeError, match='Price required'):
            private_data(ex, 'B', A + 'max-size', params)
        assert private_data(ex, 'B', A + 'max-size', dict(params, px='100'))[0]['maxBuy'] == '10'
        assert private_data(ex, 'B', A + 'max-size', dict(params, px='30'))[0]['maxBuy'] == '33.33'
        assert private_data(ex, 'A', A + 'max-avail-size', params)[0]['availSell'] == '5'
        assert private_data(ex, 'B', A + 'max-avail-size', params)[0]['availBuy'] == '1000'
        assert private_data(ex, 'B', A + 'config', {})[0]['uid'] == 'B'
        (fee,) = private_data(ex, 'A', A + 'trade-fee', {'instType': 'SPOT', 'instId': PAIR})
        assert fee['maker'] == '-0.0005'
        assert fee['taker'] == '-0.001'
        bills = private_data(ex, 'A', A + 'bills', {})
        assert private_data(ex, 'A', A + 'bills', {'after': bills[0]['billId']}) == bills[1:]
        assert private_data(ex, 'A', A + 'bills', {'before': bills[-1]['billId']}) == bills[:-1]
        for params in ({'limit': '0'}, {'limit': '101'}, {'before': '-1'}, {'uid': 'B'}):
            with pytest.raises(ExchangeError):
                private_data(ex, 'A', A + 'bills', params)
