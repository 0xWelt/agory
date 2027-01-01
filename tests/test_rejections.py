"""Distinguish requests that fail for different reasons on the same instrument."""

import json

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.server import create_app
from agory.trading import ACCOUNT, TRADE, order_event, trade_request

from tests.test_private_http import signed
from tests.test_swap import SYM, Clock, setup, spot, trade
from tests.test_swap_http import LONG, SHORT


def test_reduction_failures_are_not_interchangeable() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        target = TRADE + 'order'
        row = trade_request(ex, 'a', target, dict(SHORT, reduceOnly=True))['data'][0]
        assert row['sCode'] == '51169'
        trade(ex)
        before = ex.store.sequence
        for order, code in [
            (dict(LONG, reduceOnly=True, sz='1'), '51170'),
            (dict(SHORT, reduceOnly=True, sz='2'), '51112'),
        ]:
            row = trade_request(ex, 'a', target, order)['data'][0]
            assert row['sCode'] == code
        assert ex.store.sequence == before
        item = dict(SHORT, sz='0.6', px='104', reduceOnly=True)
        ack = trade_request(ex, 'a', target, item)['data'][0]
        assert ack['sCode'] == '0'
        assert trade_request(ex, 'a', target, item)['data'][0]['sCode'] == '51112'
        assert (
            trade_request(ex, 'a', target, dict(SHORT, sz='0.6', px='103'))['data'][0]['sCode']
            == '51206'
        )
        amend = {'ordId': ack['ordId'], 'instId': SYM, 'newSz': '2'}
        err = trade_request(ex, 'a', TRADE + 'amend-order', amend)['data'][0]
        assert err['sCode'] == '51171'
        assert fmt(ex.orders('a')[0].size) == '0.6'
        assert fmt(ex.positions('a')[0].size) == '1'


def test_spot_cash_and_swap_margin_have_separate_subcodes() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        result = trade_request(ex, 'a', TRADE + 'order', dict(LONG, sz='101'))['data'][0]
        assert (result['sCode'], result['subCode']) == ('51008', '1001')
        ack = trade_request(ex, 'a', TRADE + 'order', LONG)['data'][0]
        assert ack['sCode'] == '0'
        body = {'instId': SYM, 'ordId': ack['ordId'], 'newSz': '101'}
        result = trade_request(ex, 'a', TRADE + 'amend-order', body)['data'][0]
        assert (result['sCode'], result['subCode']) == ('51502', '1031')
        assert fmt(ex.balance('a', 'USDT').frozen) == '200'
        result = trade_request(ex, 'a', TRADE + 'amend-order', dict(body, newPx='1' * 33))['data'][
            0
        ]
        assert result['sCode'] == '51514'
        assert ex.get_order('a', ack['ordId']).active


@pytest.mark.parametrize(('mode', 'code'), [('isolated', '59101'), ('cross', '59107')])
def test_leverage_rejection_reports_pending_margin_mode(mode: str, code: str) -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.place_order('a', SYM, mode=mode, side='buy', price='90', size='1')
        with pytest.raises(ExchangeError) as failure:
            trade_request(
                ex, 'a', ACCOUNT + 'set-leverage', {'instId': SYM, 'mgnMode': mode, 'lever': '5'}
            )
        assert failure.value.code == code
        assert ex.leverage('a', SYM, mode) == 1


def test_close_pending_order_and_leverage_bounds_on_wire() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        for name in ('a', 'b', 'buyer', 'seller'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '5000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        trade(ex)
        key = app.state.identity.new_key('a', 'restricted', trade=True)
        oid = ex.place_order(
            'a', SYM, side='sell', mode='isolated', reduce_only=True, size='1', price='110'
        ).order_id
        fields = {'instId': SYM, 'mgnMode': 'isolated'}
        schema = web.get('/openapi.json').json()['paths']
        assert {'400', '401', '429'} <= schema[TRADE + 'close-position']['post']['responses'].keys()
        assert '429' not in schema[ACCOUNT + 'set-leverage']['post']['responses']
        assert '401' not in schema['/api/v5/public/time']['get']['responses']
        for path, body, status, code in [
            (ACCOUNT + 'set-leverage', dict(fields, lever='0'), 400, '59105'),
            (ACCOUNT + 'set-leverage', dict(fields, lever='101'), 200, '59102'),
            (TRADE + 'close-position', fields, 429, '51115'),
        ]:
            raw = json.dumps(body).encode()
            res = web.post(path, content=raw, headers=signed(key, 'POST', path, raw))
            assert res.json()['code'] == code
            assert res.status_code == status
            assert res.json()['data'] == []
            assert ex.get_order('a', oid).active


@pytest.mark.parametrize('cancel', [False, True])
def test_crossing_post_only_amendment_respects_cancel_on_fail(cancel: bool) -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        bid = ex.place_order('buyer', 'BTC-USDT', side='buy', price='98', size='1')
        ask = ex.place_order(
            'seller', 'BTC-USDT', kind='post_only', side='sell', price='105', size='1'
        )
        data = {
            'instId': 'BTC-USDT',
            'ordId': ask.order_id,
            'newPx': '97',
            'cxlOnFail': cancel,
            'reqId': 'fix1',
        }
        result = trade_request(ex, 'seller', TRADE + 'amend-order', data)['data'][0]
        assert result['sCode'] == '51511'
        assert result['reqId'] == 'fix1'
        original = ex.get_order('seller', ask.order_id)
        assert fmt(original.price) == '105'
        assert original.state == ('canceled' if cancel else 'live')
        assert order_event(original, None)['amendResult'] == ''
        assert fmt(ex.balance('seller', 'BTC').frozen) == ('0' if cancel else '1')
        assert ex.get_order('buyer', bid.order_id).active
