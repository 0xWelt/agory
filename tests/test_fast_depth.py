"""Public authentication only adds eligible tick depth. Never send private projections."""

from typing import Any

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from agory import Exchange
from agory.server import create_app
from agory.ws import Subscription

from tests.test_spot import PAIR, setup
from tests.test_swap import SYM, Clock
from tests.test_ws import BOOK, PUBLIC, login


FAST = dict(BOOK, channel='books-l2-tbt')
SHORT = dict(BOOK, channel='books50-l2-tbt')


def send(ws: Any, *args: dict[str, str], op: str = 'subscribe') -> dict[str, Any]:
    ws.send_json({'id': 'test', 'op': op, 'args': list(args)})
    first = ws.receive_json()
    assert first['id'] == 'test'
    return first


@pytest.mark.parametrize(('arg', 'n'), [(FAST, 400), (SHORT, 50)])
def test_exact_ten_ms_depth_boundary_and_heartbeat(arg: dict[str, str], n: int):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for i in range(n + 1):
            ex.place_order('A', PAIR, side='sell', price=str(10 + i), size='0.01')
        sub = Subscription(arg)
        snap = sub.read(ex, '')[0]
        assert snap['action'] == 'snapshot'
        first = snap['data'][0]
        assert first['checksum'] == 0
        assert first['prevSeqId'] == -1
        assert len(first['asks']) == n
        assert first['bids'] == []
        ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        clock.time += 9
        assert sub.read(ex, '') == []
        clock.time += 1
        row = sub.read(ex, '')[0]
        assert row['action'] == 'update'
        update = row['data'][0]
        assert update['asks'] == [['10', '0', '0', '0'], [str(10 + n), '0.01', '0', '1']]
        assert update['prevSeqId'] == first['seqId']
        assert update['checksum'] == 0
        clock.time += 59999
        assert sub.read(ex, '') == []
        clock.time += 1
        repeat = sub.read(ex, '')[0]['data'][0]
        assert repeat['asks'] == repeat['bids'] == []
        assert repeat['seqId'] == repeat['prevSeqId'] == update['seqId']


@pytest.mark.parametrize('arg', [FAST, SHORT])
def test_public_login_gate_and_existing_public_subscriptions(arg: dict[str, str]):
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PUBLIC) as ws:
        ex = app.state.exchange
        ex.create_account('reader', vip=3)
        assert send(ws, arg)['code'] == '64003'
        assert send(ws, BOOK)['event'] == 'subscribe'
        assert ws.receive_json()['action'] == 'snapshot'
        login(ws, app.state.identity.new_key('reader', 'normal', trade=False), ex.store.clock())
        assert send(ws, arg)['code'] == '64003'
        assert send(ws, {'channel': 'account'})['code'] == '60018'
        ex.credit('reader', 'BTC', '1')
        ex.place_order('reader', PAIR, side='sell', size='1', price='100')
        update = ws.receive_json()
        assert update['arg'] == BOOK
        assert update['action'] == 'update'
        assert update['data'][0]['asks'] == [['100', '1', '0', '1']]


def test_depth_priority_with_multiple_symbols_and_no_private_access():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PUBLIC) as ws:
        ex = app.state.exchange
        ex.create_account('stream', vip=4)
        key = app.state.identity.new_key('stream', 'tester', trade=True)
        login(ws, key, ex.store.clock())
        for invalid in (
            {'channel': 'fills'},
            {'channel': 'account', 'ccy': 'USDT'},
            {'channel': 'orders', 'instType': 'SPOT'},
        ):
            assert send(ws, invalid)['code'] == '60018'
        ws.send_json({'op': 'order', 'id': 'tried', 'args': [{}]})
        assert ws.receive_json()['code'] == '60028'
        other = dict(BOOK, instId=SYM)
        assert send(ws, BOOK, SHORT, other)['arg'] == SHORT
        assert ws.receive_json()['arg'] == SHORT
        for arg in (BOOK, other):
            assert ws.receive_json()['event'] == 'subscribe'
            assert ws.receive_json()['arg'] == arg
        assert send(ws, FAST)['arg'] == FAST
        for arg in (SHORT, BOOK):
            frame = ws.receive_json()
            assert frame['event'] == 'unsubscribe'
            assert frame['arg'] == arg
        assert ws.receive_json()['action'] == 'snapshot'
        for low in (BOOK, SHORT):
            assert send(ws, low)['event'] == 'subscribe'
            error = ws.receive_json()
            assert error['code'] == '64004'
            assert error['id'] == 'test'
            assert low['channel'] in error['msg']
            assert PAIR in error['msg']
        assert send(ws, other, op='unsubscribe')['event'] == 'unsubscribe'
        ex.credit('stream', 'BTC', '5')
        ex.place_order('stream', PAIR, side='sell', price='14', size='1')
        frame = ws.receive_json()
        assert frame['arg'] == FAST
        assert frame['action'] == 'update'
        assert send(ws, FAST, op='unsubscribe')['event'] == 'unsubscribe'
        assert send(ws, SHORT)['event'] == 'subscribe'
        assert ws.receive_json()['data'][0]['prevSeqId'] == -1
        app.state.identity.revoke('stream', key['apiKey'])
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4007
