"""Check that key restrictions follow the authenticated connection, never client headers."""

import json
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, ip_binding
from agory.identity import Identity
from agory.server import create_app

from tests.test_identity import ADMIN, KEYS, LOCAL, SESSION
from tests.test_limits import get
from tests.test_private_http import ACCOUNT, BAL, LIMIT, ORDER, signed
from tests.test_ws import BUSINESS, PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path


CONFIG = ACCOUNT + 'config'


def test_per_key_configuration_and_signed_requests(tmp_path: Path):
    path = tmp_path / 'credentials.db'
    app = create_app(path)
    with TestClient(app, client=LOCAL) as web:
        assert web.post(SESSION, json=ADMIN).json()['admin']
        ex = app.state.exchange
        ex.credit('admin', 'BTC', '20')
        ip = '127.0.0.1,192.0.2.0/24,2001:db8::/48'
        saved = web.post(KEYS, json={'label': 'desk', 'trade': True, 'ip': ip}).json()['data'][0]
        assert web.get(KEYS).json()['data'][0]['ip'] == ip
        assert web.post(KEYS, json={'ip': ip}).status_code == 400
        assert web.post(KEYS, json={'label': 'broken', 'ip': '127.0.0.1,'}).status_code == 400
        assert len(web.get(KEYS).json()['data']) == 1
        read = app.state.identity.new_key('admin', 'readonly', trade=False)
        a = get(web, saved, CONFIG)['data'][0]
        b = get(web, read, CONFIG)['data'][0]
        assert (a['ip'], a['label'], a['perm']) == (ip, 'desk', 'read_only,trade')
        assert (b['ip'], b['label'], b['perm']) == ('', 'readonly', 'read_only')
        assert not set(saved.values()).intersection(v for v in a.values() if isinstance(v, str))
        with web.websocket_connect(PRIVATE) as ws:
            login(ws, saved, ex.store.clock())
        session_key = web.post(KEYS, json={'trade': True}).json()['data'][0]
        assert get(web, session_key, CONFIG)['data'][0]['ip'] == ''
        ex.store.rebuild()
        assert not ex.store.db.execute(
            'SELECT 1 FROM events WHERE instr(payload,?) OR instr(payload,?)', (ip, saved['apiKey'])
        ).fetchone()
    with TestClient(create_app(path), client=('2001:db8:0:1::7', 5555)) as web:
        assert get(web, saved, CONFIG)['data'][0]['ip'] == ip
    with TestClient(create_app(path), client=('192.0.2.250', 5555)) as web:
        assert get(web, saved, BAL)['code'] == '0'
    app = create_app(path)
    with TestClient(app, client=('192.0.3.1', 5555)) as web:
        forwarded = {'X-Forwarded-For': '127.0.0.1', 'Forwarded': 'for=192.0.2.2'}
        denied = web.get(CONFIG, headers=signed(saved, 'GET', CONFIG) | forwarded)
        assert denied.status_code == 401
        assert denied.json()['code'] == '50110'
        assert denied.json()['data'] == []
        assert get(web, read, CONFIG)['data'][0] == b
        body = json.dumps(LIMIT).encode()
        denied = web.post(
            ORDER, content=body, headers=signed(saved, 'POST', ORDER, body) | forwarded
        )
        assert denied.json()['code'] == '50110'
        assert not app.state.exchange.orders('admin')


@pytest.mark.parametrize('stream', [PRIVATE, BUSINESS])
def test_socket_denial_does_not_authenticate_connection(stream: str):
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        auth = app.state.identity
        ex = app.state.exchange
        ex.create_account('a')
        restricted = auth.new_key('a', 'restricted', trade=True, ip='192.0.2.0/24')
        allowed = auth.new_key('a', 'desk', trade=True, ip='127.0.0.0/8')
        with web.websocket_connect(stream, headers={'X-Forwarded-For': '192.0.2.1'}) as ws:
            login(ws, restricted, ex.store.clock(), error='60009')
            login(ws, allowed, ex.store.clock())


@pytest.mark.parametrize(
    'binding',
    ['bad', '::1,', '*', '127.0.0.256', '::1%1', '127.0.0.3/24', '172.16.0.0/42', 'x' * 1001],
)
def test_malformed_networks_are_not_unbound_keys(binding: str):
    with pytest.raises(ExchangeError) as exc:
        ip_binding.validate(binding)
    assert exc.value.code == '51000'


def test_missing_peer_and_network_limit():
    networks = ','.join('192.0.2.' + str(n) for n in range(20))
    ip_binding.validate(networks)
    ip_binding.authorize(networks, '192.0.2.19')
    with pytest.raises(ExchangeError) as exc:
        ip_binding.validate(networks + ',::1')
    assert exc.value.code == '59503'
    with pytest.raises(ExchangeError) as exc:
        ip_binding.authorize(networks, '')
    assert exc.value.code == '50110'


def test_database_upgrade_preserves_old_keys(tmp_path: Path):
    path = tmp_path / 'old.db'
    with Exchange(path) as ex:
        ex.create_account('a')
        auth = Identity(ex)
        old = auth.new_key('a', 'older', trade=True)
        ex.store.db.execute('ALTER TABLE api_keys DROP COLUMN ip')
        ex.store.db.execute('ALTER TABLE api_keys DROP COLUMN revision')
    with TestClient(create_app(path), client=LOCAL) as web:
        row = get(web, old, CONFIG)['data'][0]
        assert (row['ip'], row['label'], row['perm']) == ('', 'older', 'read_only,trade')
