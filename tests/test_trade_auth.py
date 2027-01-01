"""Independent REST and WebSocket authentication on the same browser origin."""

import pytest
from fastapi.testclient import TestClient

from agory.server import create_app

from tests.test_identity import ADMIN, KEYS, LOCAL, SESSION
from tests.test_private_http import BAL, LIMIT, ORDER, signed
from tests.test_ws import ORDERS, PRIVATE, login


def test_no_cookie_shortcut() -> None:
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        assert web.post(SESSION, json=ADMIN).json()['admin']
        assert web.get(KEYS).status_code == 200
        for request in (web.get(BAL), web.post(ORDER, json=LIMIT)):
            assert request.status_code == 401
            assert request.json()['code'] == '50103'
            assert request.json()['data'] == []
        with web.websocket_connect(PRIVATE) as ws:
            ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
            assert ws.receive_json()['code'] == '60011'
            ws.send_json({'op': 'order', 'id': '1', 'args': [LIMIT]})
            assert ws.receive_json()['code'] == '60011'
        assert not app.state.exchange.orders()


@pytest.mark.parametrize(
    ('header', 'code'),
    [('KEY', '50103'), ('PASSPHRASE', '50104'), ('SIGN', '50106'), ('TIMESTAMP', '50107')],
)
def test_missing_headers(header: str, code: str) -> None:
    app = create_app()
    with TestClient(app) as web:
        app.state.exchange.create_account('reader')
        key = app.state.identity.new_key('reader', 'test', trade=False)
        headers = signed(key, 'GET', BAL)
        del headers['OK-ACCESS-' + header]
        res = web.get(BAL, headers=headers)
        assert res.status_code == 401
        assert res.json()['code'] == code


def test_socket_errors_and_repeat_login() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        app.state.exchange.create_account('reader')
        key = app.state.identity.new_key('reader', 'test', trade=False)
        now = app.state.exchange.store.clock()
        args = {
            'apiKey': key['apiKey'],
            'passphrase': key['passphrase'],
            'timestamp': str(now // 1000),
            'sign': 'wrong',
        }
        for override, code in [
            ({'timestamp': 'abc'}, '60004'),
            ({'timestamp': '1'}, '60006'),
            ({'passphrase': 'wrong'}, '60024'),
            ({}, '60007'),
            ({'apiKey': '0' * 32}, '60032'),
            ({'sign': ''}, '60027'),
        ]:
            ws.send_json({'op': 'login', 'args': [args | override]})
            error = ws.receive_json()
            assert error['event'] == 'error'
            assert error['code'] == code
            assert key['passphrase'] not in str(error)
        login(ws, key, now)
        ws.send_json({'op': 'login', 'args': [args]})
        assert ws.receive_json()['code'] == '60031'
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        assert ws.receive_json()['event'] == 'subscribe'


def test_temporary_key_lifetime() -> None:
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        assert web.post(SESSION, json=ADMIN).json()['admin']
        api = web.post(KEYS, json={'label': 'bot', 'trade': True}).json()['data'][0]
        response = web.post(KEYS, json={'trade': True})
        assert response.headers['cache-control'] == 'no-store'
        temp = response.json()['data'][0]
        assert temp == web.post(KEYS, json={'trade': True}).json()['data'][0]
        assert temp['apiKey'] != api['apiKey']
        assert len(web.get(KEYS).json()['data']) == 1
        assert temp['secretKey'] not in str(web.get(SESSION).json())
        assert web.get(BAL, headers=signed(temp, 'GET', BAL)).json()['code'] == '0'
        with web.websocket_connect(PRIVATE) as ws:
            login(ws, temp, app.state.exchange.store.clock())
            ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
            assert ws.receive_json()['event'] == 'subscribe'
            web.delete(SESSION)
            assert ws.receive_json()['code'] == '60032'
        assert web.get(BAL, headers=signed(temp, 'GET', BAL)).json()['code'] == '50119'
        assert web.get(BAL, headers=signed(api, 'GET', BAL)).json()['code'] == '0'
        assert web.post(KEYS, json={'trade': True}).status_code == 403


def test_terminal_credentials_cannot_survive_expiry_or_cross_accounts() -> None:
    from agory import Exchange, ExchangeError
    from agory.identity import SESSION_SECONDS, Identity

    now = 1704067200000
    with Exchange(clock=lambda: now) as ex:
        auth = Identity(ex)
        auth.create('alice', 'simulation', admin=True)
        auth.create('bob', 'simulation')
        one = auth.login('alice', 'simulation')
        two = auth.login('bob', 'simulation')
        reader = auth.terminal_key(one, trade=False)['apiKey']
        writer = auth.terminal_key(one, trade=True)['apiKey']
        other = auth.terminal_key(two, trade=True)['apiKey']
        assert not auth.active_key(reader).trade
        assert auth.active_key(writer).trade
        assert not auth.active_key(writer).admin
        assert auth.active_key(other).owner == 'bob'
        assert not auth.keys('alice')
        auth.enabled('bob', value=False)
        with pytest.raises(ExchangeError):
            auth.active_key(other)
        assert auth.active_key(writer).owner == 'alice'
        now += SESSION_SECONDS * 1000
        with pytest.raises(ExchangeError):
            auth.active_key(writer)
        with pytest.raises(ExchangeError):
            auth.terminal_key(one, trade=True)


def test_order_deadlines_only_apply_to_placement_and_amendment() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.credit('maker', 'BTC', '10')
        key = app.state.identity.new_key('maker', 'trade', trade=True)
        login(ws, key, ex.store.clock())
        code = web.get('/api/v5/public/instruments?instType=SPOT').json()['data'][0]['instIdCode']
        oid = ex.place_order('maker', 'BTC-USDT', side='sell', price='101', size='1').order_id
        item = {'instIdCode': code, 'ordId': oid}
        for op in ('order', 'amend-order', 'batch-orders', 'batch-amend-orders'):
            ws.send_json({'op': op, 'args': [item], 'id': 'late', 'expTime': '1'})
            response = ws.receive_json()
            assert response['code'] == '50037'
            assert response['op'] == op
            assert response['data'] == []
        ws.send_json({'op': 'cancel-order', 'args': [item], 'id': 'cancel', 'expTime': '1'})
        assert ws.receive_json()['code'] == '0'
        assert not ex.orders()
        path = '/api/v5/account/set-position-mode'
        body = b'{"posMode":"net_mode"}'
        headers = signed(key, 'POST', path, body) | {'expTime': '1'}
        assert web.post(path, headers=headers, content=body).json()['code'] == '0'
