"""Connection, request and per-channel limits on real ASGI connections."""

from contextlib import ExitStack
from typing import Any

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from agory.server import create_app

from tests.test_swap import Clock
from tests.test_ws import BUSINESS, ORDERS, PRIVATE, PUBLIC, login


def test_open_connection_limit_crosses_urls_but_not_ips() -> None:
    app = create_app()
    clock = Clock()
    with TestClient(app, client=('192.0.2.7', 1)) as web:
        app.state.limits.clock = clock
        for url in (PUBLIC, PRIVATE, BUSINESS):
            with web.websocket_connect(url) as ws:
                ws.send_text('ping')
                assert ws.receive_text() == 'pong'
        clock.time += 999
        with pytest.raises(WebSocketDisconnect), web.websocket_connect(PUBLIC):
            pass
        alt = TestClient(app, client=('192.0.2.8', 1))
        try:
            with alt.websocket_connect(PRIVATE) as ws:
                ws.send_text('ping')
                assert ws.receive_text() == 'pong'
        finally:
            alt.close()
        clock.time += 1
        with web.websocket_connect(PUBLIC) as ws:
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'


def test_no_more_local_32_channel_cap_and_reject_oversize_subscription() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PUBLIC) as ws:
        ex = app.state.exchange
        args = []
        for n in range(33):
            symbol = f'COIN{n}-USDT'
            ex.add_spot(symbol)
            args.append({'channel': 'tickers', 'instId': symbol})
        ws.send_json({'op': 'subscribe', 'args': args})
        for arg in args:
            assert ws.receive_json()['event'] == 'subscribe'
            assert ws.receive_json()['arg'] == arg
        ws.send_json({'op': 'subscribe', 'args': args * 45})
        assert ws.receive_json()['code'] == '60012'
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'


def test_login_subscribe_and_unsubscribe_share_one_hourly_allowance() -> None:
    app = create_app()
    clock = Clock()
    with TestClient(app) as web:
        app.state.limits.clock = clock
        ex = app.state.exchange
        ex.create_account('alice')
        key = app.state.identity.new_key('alice', 'wire', trade=True)
        with web.websocket_connect(PRIVATE) as ws:
            login(ws, key, ex.store.clock())
            for _ in range(239):
                ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
                assert ws.receive_json()['event'] == 'subscribe'
                assert ws.receive_json()['event'] == 'channel-conn-count'
                ws.send_json({'op': 'unsubscribe', 'args': [ORDERS]})
                assert ws.receive_json()['event'] == 'unsubscribe'
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'
            ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
            assert ws.receive_json()['event'] == 'subscribe'
            assert ws.receive_json()['event'] == 'channel-conn-count'
            ws.send_json({'op': 'unsubscribe', 'args': [ORDERS]})
            assert ws.receive_json()['code'] == '60014'
            with web.websocket_connect(PRIVATE) as other:
                login(other, key, ex.store.clock())
            # Keep the connection alive, without refreshing the request quota.
            for _ in range(180):
                clock.time += 20000
                ws.send_text('ping')
                assert ws.receive_text() == 'pong'
            ws.send_json({'op': 'unsubscribe', 'args': [ORDERS]})
            assert ws.receive_json()['event'] == 'unsubscribe'


def test_control_count_and_disconnect_reclaim_capacity() -> None:
    app = create_app()
    clock = Clock()
    with TestClient(app) as web, ExitStack() as sessions:
        app.state.limits.clock = clock
        ex = app.state.exchange
        ex.create_account('alice')
        ex.create_account('bob')
        keys = {u: app.state.identity.new_key(u, 'wire', trade=True) for u in ('alice', 'bob')}

        def connect(user: str) -> Any:
            clock.time += 400
            ws = sessions.enter_context(web.websocket_connect(PRIVATE))
            login(ws, keys[user], ex.store.clock())
            return ws

        def join(ws: Any, arg: dict[str, str], count: int, *, error: bool = False) -> None:
            ws.send_json({'id': 'count', 'op': 'subscribe', 'args': [arg]})
            ack = ws.receive_json()
            assert ack['id'] == 'count'
            assert ack['event'] == 'subscribe'
            assert ws.receive_json() == {
                'event': 'channel-conn-count-error' if error else 'channel-conn-count',
                'channel': arg['channel'],
                'connCount': str(count),
                'connId': ack['connId'],
            }

        alice = connect('alice')
        join(alice, ORDERS, 1)
        second = {'channel': 'orders', 'instType': 'SWAP'}
        join(alice, second, 1)
        for n in range(2, 31):
            ws = connect('alice')
            join(ws, ORDERS, n)
        join(connect('bob'), ORDERS, 1)
        overflow = connect('alice')
        join(overflow, ORDERS, 30, error=True)
        # Another channel on the same connection is still available.
        join(overflow, {'channel': 'positions', 'instType': 'ANY'}, 1)
        assert overflow.receive_json()['eventType'] == 'snapshot'
        alice.send_json({'op': 'unsubscribe', 'args': [ORDERS]})
        assert alice.receive_json()['event'] == 'unsubscribe'
        join(overflow, ORDERS, 30, error=True)
        alice.send_json({'op': 'unsubscribe', 'args': [second]})
        assert alice.receive_json()['event'] == 'unsubscribe'
        join(overflow, ORDERS, 30)
        # Every open socket must deregister when ExitStack closes it.
    assert app.state.limits.channels == {}


def test_idle_timeout_and_client_ping() -> None:
    app = create_app()
    clock = Clock()
    with TestClient(app) as web:
        app.state.limits.clock = clock
        with web.websocket_connect(PUBLIC) as ws:
            clock.time += 29999
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'
            clock.time += 30000
            ws.send_text('ping')
            assert ws.receive() == {
                'type': 'websocket.close',
                'code': 4004,
                'reason': 'No data received in 30s',
            }


def test_oversize_close_frame() -> None:
    with TestClient(create_app()) as web, web.websocket_connect(PUBLIC) as ws:
        ws.send_text('a' * (128 * 1024 + 1))
        assert ws.receive() == {
            'type': 'websocket.close',
            'code': 1009,
            'reason': 'Request message exceeds the maximum frame length',
        }


def test_revoked_key_without_subscriptions_cannot_keep_pinging() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('alice')
        key = app.state.identity.new_key('alice', 'trade', trade=True)
        login(ws, key, ex.store.clock())
        app.state.identity.revoke('alice', key['apiKey'])
        ws.send_text('ping')
        assert ws.receive() == {
            'type': 'websocket.close',
            'code': 4007,
            'reason': 'API key has been updated or deleted. Please reconnect.',
        }
