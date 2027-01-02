"""Host bootstrap and local instrument administration."""

from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, cli
from agory.identity import Identity
from agory.server import create_app

from tests.test_identity import ADMIN, LOCAL, SESSION, TRADER, USERS
from tests.test_private_http import signed
from tests.test_swap import SPOT, SYM, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

MARKETS = '/api/admin/instruments'
STATE = MARKETS + '/status'


def test_cli_init_and_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = str(tmp_path / 'persistent.db')
    prompt = Mock(return_value='local-admin-test')
    monkeypatch.setattr(cli, 'getpass', prompt)
    monkeypatch.setattr('sys.argv', ['agory', 'init', '--admin', 'root', '--db', path])
    cli.main()
    assert prompt.call_count == 2
    with Exchange(path) as ex:
        auth = Identity(ex)
        assert not auth.setup_required()
        assert auth.login('root', 'local-admin-test')
    with pytest.raises(SystemExit):
        cli.main()
    assert prompt.call_count == 2
    monkeypatch.delenv('FORWARDED_ALLOW_IPS', raising=False)
    launch = Mock()
    monkeypatch.setattr(cli.uvicorn, 'run', launch)
    monkeypatch.setattr('sys.argv', ['agory', 'serve', '--db', path])
    cli.main()
    assert launch.call_args.kwargs == {'host': '127.0.0.1', 'port': 8000, 'forwarded_allow_ips': ''}
    monkeypatch.setenv('FORWARDED_ALLOW_IPS', '192.0.2.3')
    monkeypatch.setattr(
        'sys.argv', ['agory', 'serve', '--db', path, '--host', '::1', '--port', '18090']
    )
    cli.main()
    assert launch.call_args.kwargs == {
        'host': '::1',
        'port': 18090,
        'forwarded_allow_ips': '192.0.2.3',
    }
    with TestClient(create_app(path), client=('192.0.2.1', 1000)) as web:
        assert web.post(SESSION, json={'user': 'root', 'password': 'local-admin-test'}).json()[
            'admin'
        ]


def test_init_rejects_unusable_password_and_volatile_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(cli, 'getpass', Mock(side_effect=['test-one', 'test-two']))
    with pytest.raises(ExchangeError, match='persistent'):
        cli.initialize(':memory:', 'demo')
    with pytest.raises(ExchangeError, match='match'):
        cli.initialize(str(tmp_path / 'test.db'), 'demo')
    with Exchange(tmp_path / 'test.db') as ex:
        assert Identity(ex).setup_required()


def test_admin_lists_and_suspends_markets(tmp_path: Path):
    app = create_app(tmp_path / 'venue.db')
    spot = {
        'instType': 'SPOT',
        'instId': 'ETH-USDT',
        'tickSz': '0.01',
        'lotSz': '0.001',
        'minSz': '0.01',
        'makerFee': '0.0002',
        'takerFee': '0.0005',
    }
    swap = {'instType': 'SWAP', 'instId': 'ETH-USDT-SWAP'}
    pause = {'instId': 'ETH-USDT', 'enabled': False}
    with TestClient(app, client=LOCAL) as web:
        assert web.get(MARKETS).status_code == 403
        assert web.post(SESSION, json=ADMIN).json()['admin']
        assert web.post(USERS, json=TRADER).status_code == 200
        assert web.post(MARKETS, json=swap).status_code == 400
        assert web.post(MARKETS, json=dict(spot, lotSz='0.00000001')).status_code == 400
        assert web.post(MARKETS, json=spot).json()['data'][0]['makerFee'] == '0.0002'
        assert web.post(MARKETS, json=spot).status_code == 400
        assert web.post(MARKETS, json=swap).json()['code'] == '0'
        assert len(web.get(MARKETS).json()['data']) == 4
        assert web.post(STATE, json=pause).status_code == 400
        assert web.post(STATE, json=dict(pause, instId=swap['instId'])).status_code == 200
        ex = app.state.exchange
        ex.credit('admin', 'USDT', '500')
        oid = ex.place_order('admin', 'ETH-USDT', side='buy', price='100', size='1').order_id
        assert web.post(STATE, json=pause).status_code == 400
        ex.cancel_order('admin', oid)
        assert web.post(STATE, json=pause).status_code == 200
        assert (
            web.post(STATE, json=dict(pause, instId=swap['instId'], enabled=True)).status_code
            == 400
        )
        with pytest.raises(ExchangeError, match='suspended'):
            ex.place_order('admin', 'ETH-USDT', side='buy', price='100', size='1')
        assert not web.post(SESSION, json=TRADER).json()['admin']
        assert web.post(STATE, json=dict(pause, enabled=True)).status_code == 403
        assert web.post(MARKETS, json=spot).status_code == 403
        key = app.state.identity.new_key('admin', 'no-admin-permission', trade=True)
        web.delete(SESSION)
        assert web.get(MARKETS, headers=signed(key, 'GET', MARKETS)).status_code == 403
    with TestClient(app, client=LOCAL) as web:
        assert web.post(SESSION, json=ADMIN).json()['admin']
        assert not app.state.exchange.instrument('ETH-USDT').enabled
        for name in (spot['instId'], swap['instId']):
            assert web.post(STATE, json={'instId': name, 'enabled': True}).status_code == 200
        assert app.state.exchange.instrument('ETH-USDT-SWAP').enabled


def test_cannot_isolate_active_contract_from_index():
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        with pytest.raises(ExchangeError, match='positions'):
            ex.set_market_enabled(SYM, enabled=False)
        with pytest.raises(ExchangeError, match='swap'):
            ex.set_market_enabled(SPOT, enabled=False)
        trade(ex, seller='a', buyer='b')
        assert not ex.set_market_enabled(SYM, enabled=False).enabled
        assert not ex.set_market_enabled(SPOT, enabled=False).enabled
        assert not ex.set_market_enabled(SPOT, enabled=False).enabled
