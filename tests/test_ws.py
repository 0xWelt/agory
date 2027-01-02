import base64
import hmac
from typing import Any

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from agory.market import inst_id_code
from agory.server import create_app

from tests.test_identity import ADMIN, LOCAL
from tests.test_private_http import LIMIT, ORDER, signed


PUBLIC = '/ws/v5/public'
PRIVATE = '/ws/v5/private'
BUSINESS = '/ws/v5/business'
BOOK = {'channel': 'books', 'instId': 'BTC-USDT'}
ORDERS = {'channel': 'orders', 'instType': 'SPOT'}


def subscribed(ws: Any, count: int = 1) -> dict[str, Any]:
    ack = ws.receive_json()
    assert ack['event'] == 'subscribe'
    assert ws.receive_json() == {
        'event': 'channel-conn-count',
        'channel': ack['arg']['channel'],
        'connCount': str(count),
        'connId': ack['connId'],
    }
    return ack


def login(ws: Any, key: dict[str, str], ts: int, *, error: str = '') -> None:
    stamp = str(ts // 1000)
    sign = base64.b64encode(
        hmac.digest(key['secretKey'].encode(), (stamp + 'GET/users/self/verify').encode(), 'sha256')
    ).decode()
    ws.send_json(
        {
            'op': 'login',
            'args': [
                {
                    'apiKey': key['apiKey'],
                    'passphrase': key['passphrase'],
                    'timestamp': stamp,
                    'sign': sign,
                }
            ],
        }
    )
    reply = ws.receive_json()
    if error:
        assert (reply['event'], reply['code']) == ('error', error)
    else:
        assert reply['event'] == 'login'


def test_streams_and_ownership() -> None:
    app = create_app()
    with (
        TestClient(app) as web,
        web.websocket_connect(PUBLIC) as quotes,
        web.websocket_connect(PRIVATE) as ws,
    ):
        ex = app.state.exchange
        for owner in ('a', 'b'):
            ex.create_account(owner)
        ex.credit('a', 'BTC', '10')
        ex.credit('b', 'USDT', '1000')
        key = app.state.identity.new_key('a', 'demo', trade=True)
        quotes.send_text('ping')
        assert quotes.receive_text() == 'pong'
        quotes.send_json({'op': 'subscribe', 'args': [BOOK]})
        assert quotes.receive_json()['event'] == 'subscribe'
        snap = quotes.receive_json()
        assert snap['action'] == 'snapshot'
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        assert ws.receive_json()['code'] == '60011'
        login(ws, key, ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        subscribed(ws)
        ws.send_json(
            {
                'op': 'order',
                'id': 'sell1',
                'args': [dict(LIMIT, instIdCode=inst_id_code('BTC-USDT'))],
            }
        )
        receipt = ws.receive_json()
        assert receipt['id'] == 'sell1'
        oid = receipt['data'][0]['ordId']
        assert ws.receive_json()['data'][0]['state'] == 'live'
        delta = quotes.receive_json()['data'][0]
        assert delta['prevSeqId'] == snap['data'][0]['seqId']
        assert delta['asks'][0][:2] == ['100', '10']
        ex.place_order('b', 'BTC-USDT', side='buy', price='101', size='4')
        update = ws.receive_json()['data'][0]
        assert update['state'] == 'partially_filled'
        assert update['accFillSz'] == '4'
        assert update['ordId'] == oid
        assert update['execType'] == 'M'
        query = ORDER + '?instId=BTC-USDT&ordId=' + oid
        assert (
            web.get(query, headers=signed(key, 'GET', query)).json()['data'][0]['state']
            == 'partially_filled'
        )
        assert quotes.receive_json()['data'][0]['asks'][0][1] == '6'
        quotes.send_json({'op': 'unsubscribe', 'args': [BOOK]})
        assert quotes.receive_json()['event'] == 'unsubscribe'
        ws.send_json(
            {
                'op': 'cancel-order',
                'args': [{'instIdCode': inst_id_code('BTC-USDT'), 'ordId': oid}],
                'id': 'c',
            }
        )
        assert ws.receive_json()['data'][0]['sCode'] == '0'
        assert ws.receive_json()['data'][0]['state'] == 'canceled'
        app.state.identity.revoke('a', key['apiKey'])
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4007
        assert app.state.limits.channels == {}
        with web.websocket_connect(PUBLIC) as again:
            again.send_json({'op': 'subscribe', 'args': [BOOK]})
            assert again.receive_json()['event'] == 'subscribe'
            assert again.receive_json()['data'][0]['asks'] == []


def test_temporary_signed_account_and_invalid_messages() -> None:
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        web.post('/api/session', json=ADMIN)
        ex = app.state.exchange
        with web.websocket_connect(PRIVATE) as ws:
            for message in (None, {'op': 'order', 'args': []}, {'op': 'subscribe', 'args': [BOOK]}):
                ws.send_json(message)
                assert ws.receive_json()['event'] == 'error'
            temp = web.post('/api/keys', json={'trade': False}).json()['data'][0]
            login(ws, temp, ex.store.clock())
            ws.send_json({'op': 'subscribe', 'args': [{'channel': 'account'}]})
            subscribed(ws)
            assert ws.receive_json()['data'][0]['details'] == []
            ex.credit('admin', 'BTC', '2')
            assert ws.receive_json()['data'][0]['details'][0]['availBal'] == '2'
            web.delete('/api/session')
            assert ws.receive()['code'] == 4007
        with (
            pytest.raises(WebSocketDisconnect),
            web.websocket_connect(PRIVATE, headers={'Origin': 'https://other.invalid'}),
        ):
            pass


def test_candles_and_trades() -> None:
    app = create_app()
    with (
        TestClient(app) as client,
        client.websocket_connect(BUSINESS) as ws,
        client.websocket_connect(PUBLIC) as feed,
    ):
        ex = app.state.exchange
        ex.create_account('a')
        ex.create_account('b')
        ex.credit('a', 'BTC', '1')
        ex.credit('b', 'USDT', '100')
        for channel, conn in [('candle1m', ws), ('trades', feed)]:
            conn.send_json({'op': 'subscribe', 'args': [dict(BOOK, channel=channel)]})
            assert conn.receive_json()['event'] == 'subscribe'
        ex.place_order('a', 'BTC-USDT', side='sell', size='1', price='100')
        ex.place_order('b', 'BTC-USDT', side='buy', size='1', price='100')
        assert ws.receive_json()['data'][0][1:6] == ['100', '100', '100', '100', '1']
        assert feed.receive_json()['data'][0]['px'] == '100'


def test_market_sweep_has_one_terminal_event_and_two_fills() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        for name in ('a', 'b'):
            ex.create_account(name)
        ex.credit('a', 'BTC', '2')
        ex.credit('b', 'USDT', '500')
        for price in ('100', '101'):
            ex.place_order('a', 'BTC-USDT', side='sell', price=price, size='1')
        key = app.state.identity.new_key('b', 'test', trade=True)
        login(ws, key, ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        subscribed(ws)
        ws.send_json(
            {
                'op': 'order',
                'id': 'q',
                'args': [
                    {
                        'instIdCode': inst_id_code('BTC-USDT'),
                        'tdMode': 'cash',
                        'side': 'buy',
                        'ordType': 'market',
                        'sz': '150.00000001',
                    }
                ],
            }
        )
        assert ws.receive_json()['code'] == '0'
        rows = [ws.receive_json()['data'][0] for _ in range(3)]
        assert [r['state'] for r in rows] == ['live', 'partially_filled', 'filled']
        path = '/api/v5/trade/fills?instType=SPOT'
        fills = web.get(path, headers=signed(key, 'GET', path)).json()['data']
        assert [r['tradeId'] for r in rows[1:]] == [r['tradeId'] for r in reversed(fills)]
        assert ex.balance('b', 'USDT').frozen == 0


def test_idle_interval_does_not_restart_receive() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from agory.ws import incoming_frames

    async def check() -> None:
        event = asyncio.Event()
        ws = AsyncMock()

        async def delayed() -> dict[str, str]:
            await event.wait()
            return {'type': 'websocket.receive', 'text': 'ping'}

        ws.receive.side_effect = delayed
        frames = incoming_frames(ws, lambda: 0.01)
        assert await anext(frames) is None
        event.set()
        assert await anext(frames) == {'type': 'websocket.receive', 'text': 'ping'}
        await frames.aclose()
        ws.receive.assert_awaited_once()

    asyncio.run(check())
