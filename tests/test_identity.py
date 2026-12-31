import base64
import hmac
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.identity import SESSION_SECONDS, Identity
from agory.server import create_app


if TYPE_CHECKING:
    from pathlib import Path


LOCAL = ('127.0.0.1', 4567)
ADMIN = {'user': 'admin', 'password': 'local-simulation'}
TRADER = {'user': 'alice', 'password': 'virtual-market'}
SESSION = '/api/session'
USERS = '/api/admin/accounts'
KEYS = '/api/keys'


def test_setup_is_local_and_password_is_redacted() -> None:
    with TestClient(create_app(), client=('192.0.2.4', 10000)) as web:
        assert web.post(SESSION, json=ADMIN).status_code == 403
        assert web.get(SESSION).json()['setup']
    with TestClient(create_app(), client=LOCAL) as web:
        assert (
            web.post(SESSION, json=ADMIN, headers={'origin': 'https://another.invalid'}).status_code
            == 403
        )
        bad = web.post(SESSION, json={'password': ADMIN['password']})
        assert bad.status_code == 400
        assert ADMIN['password'] not in bad.text
        assert web.get(KEYS).status_code == 403


def test_account_lifecycle(tmp_path: Path) -> None:
    file = tmp_path / 'local.db'
    app = create_app(file)
    with TestClient(app, client=LOCAL) as web:
        login = web.post(SESSION, json=ADMIN)
        assert login.json() == {'user': 'admin', 'setup': False, 'admin': True}
        assert 'HttpOnly' in login.headers['set-cookie']
        assert web.post(USERS, json=TRADER).json()['code'] == '0'
        credit = {'user': 'alice', 'ccy': 'BTC', 'amount': '2', 'commandId': 'a-1'}
        for _ in range(2):
            assert web.post('/api/admin/credit', json=credit).json()['code'] == '0'
        assert web.get(USERS).json()['data'][0]['balances'][0]['availBal'] == '2'
        assert (
            web.post('/api/admin/status', json={'user': 'admin', 'enabled': False}).status_code
            == 403
        )
        web.delete(SESSION)
        assert web.get(SESSION).json()['user'] is None
        assert web.post(SESSION, json={**TRADER, 'password': 'incorrect'}).status_code == 403
        assert web.post(SESSION, json=TRADER).json()['user'] == 'alice'
        assert web.get(USERS).status_code == 403
        assert web.post('/api/admin/credit', json=credit).status_code == 403
        key = web.post(KEYS, json={'label': 'test'}).json()['data'][0]
        assert key['secretKey'] not in web.get(KEYS).text
        assert key['passphrase'] not in web.get(KEYS).text
        assert web.get(KEYS).json()['data'][0]['trade'] is False
        assert web.delete(KEYS, params={'apiKey': key['apiKey']}).json()['code'] == '0'
        key = web.post(KEYS, json={'label': 'test', 'trade': True}).json()['data'][0]
    assert file.stat().st_mode & 0o077 == 0
    with TestClient(app, client=LOCAL) as web:
        assert web.get(SESSION).json()['setup'] is False
        web.post(SESSION, json=ADMIN)
        assert web.delete(KEYS, params={'apiKey': key['apiKey']}).status_code == 403
        assert (
            web.post('/api/admin/status', json={'user': 'alice', 'enabled': False}).json()['code']
            == '0'
        )
        with pytest.raises(ExchangeError):
            app.state.identity.active_key(key['apiKey'])
        assert web.post(SESSION, json=TRADER).status_code == 403
        assert (
            web.post('/api/admin/status', json={'user': 'alice', 'enabled': True}).json()['code']
            == '0'
        )
        assert web.post(SESSION, json=TRADER).status_code == 200
        assert web.get(KEYS).json()['data'] == []


def test_signing_and_expiry() -> None:
    now = 1704067200000
    with Exchange(clock=lambda: now) as ex:
        auth = Identity(ex)
        auth.create('A', 'simulated', admin=True)
        token = auth.login('A', 'simulated')
        key = auth.new_key('A', 'client', trade=False)
        timestamp = datetime.fromtimestamp(now / 1000, UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        path = b'/api/v5/account/balance?ccy=BTC%2CETH'
        signature = base64.b64encode(
            hmac.digest(key['secretKey'].encode(), timestamp.encode() + b'GET' + path, 'sha256')
        ).decode()
        headers = {
            'ok-access-key': key['apiKey'],
            'ok-access-sign': signature,
            'ok-access-passphrase': key['passphrase'],
            'ok-access-timestamp': timestamp,
        }
        actor = auth.signed_request(headers, 'GET', path, b'')
        assert actor.owner == 'A'
        assert not actor.trade
        assert not actor.admin
        with pytest.raises(ExchangeError, match='signature'):
            auth.signed_request(headers, 'GET', path + b'x', b'')
        now += 31000
        with pytest.raises(ExchangeError, match='expired'):
            auth.signed_request(headers, 'GET', path, b'')
        assert auth.session(token)
        now += SESSION_SECONDS * 1000
        assert auth.session(token) is None
