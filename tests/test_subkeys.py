"""Exercise real local credentials, revocation, and pre-authorized delayed commands."""

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, subkeys
from agory.identity import Identity
from agory.server import create_app
from agory.subaccounts import CREATE
from agory.subkeys import APIKEY, DELETE, MODIFY

from tests.test_identity import LOCAL
from tests.test_limits import get, post
from tests.test_private_http import ACCOUNT, BAL, LIMIT, ORDER
from tests.test_rpi_delay import SELL, paused
from tests.test_subaccounts import BODY
from tests.test_swap import SPOT, Clock
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path


CHILD = BODY['subAcct']
KEY = {'subAcct': CHILD, 'label': 'desk01', 'passphrase': 'Simulation01!'}
CFG = ACCOUNT + 'config'


def setup(app: Any, web: TestClient) -> dict[str, str]:
    ex = app.state.exchange
    ex.create_account('creator')
    creator = app.state.identity.new_key('creator', 'parent', trade=True, ip=LOCAL[0])
    assert post(web, creator, CREATE, BODY)['code'] == '0'
    ex.credit(CHILD, 'BTC', '20')
    return creator


def test_issue_update_reopen_and_delete(tmp_path: Path):
    db = tmp_path / 'market.db'
    app = create_app(db)
    with TestClient(app, client=LOCAL) as web:
        creator = setup(app, web)
        auth = app.state.identity
        observer = auth.new_key('creator', 'readonly', trade=False)
        response = post(web, creator, APIKEY, KEY)
        assert response['code'] == '0'
        (key,) = response['data']
        assert key['passphrase'] == KEY['passphrase']
        assert key['secretKey']
        assert key['perm'] == 'read_only'
        assert key['ip'] == ''
        assert get(web, key, CFG)['data'][0]['mainUid'] == 'creator'
        assert post(web, key, ORDER, LIMIT)['code'] == '50120'
        ref = {'subAcct': CHILD, 'apiKey': key['apiKey']}
        meta = {k: key[k] for k in ('label', 'apiKey', 'perm', 'ip', 'ts')}
        assert get(web, observer, APIKEY + '?subAcct=' + CHILD)['data'] == [meta]
        assert get(web, observer, APIKEY + '?' + urlencode(ref))['data'] == [meta]
        patch = {'label': 'desk02', 'perm': 'trade', 'ip': LOCAL[0]}
        assert post(web, observer, MODIFY, ref | patch)['code'] == '50120'
        with web.websocket_connect(PRIVATE) as ws:
            login(ws, key, app.state.exchange.store.clock())
            result = post(web, creator, MODIFY, ref | patch)
            assert result['data'] == [{**ref, **meta, **patch, 'perm': 'read_only,trade'}]
            ws.send_text('ping')
            assert ws.receive()['code'] == 4007
        assert not auth.db.execute(
            'SELECT 1 FROM events WHERE instr(payload,?) OR instr(payload,?) OR instr(payload,?)',
            (key['secretKey'], key['passphrase'], key['apiKey']),
        ).fetchone()
        assert not auth.db.execute(
            'SELECT 1 FROM api_keys WHERE passphrase=?', (key['passphrase'],)
        ).fetchone()
        app.state.exchange.store.rebuild()
    app = create_app(db)
    with TestClient(app, client=LOCAL) as web:
        conf = get(web, key, CFG)['data'][0]
        assert (conf['label'], conf['perm'], conf['ip']) == ('desk02', 'read_only,trade', LOCAL[0])
        assert post(web, key, ORDER, LIMIT)['code'] == '0'
        with web.websocket_connect(PRIVATE) as ws:
            login(ws, key, app.state.exchange.store.clock())
            assert post(web, creator, DELETE, ref)['data'] == [{'subAcct': CHILD}]
            ws.send_text('ping')
            assert ws.receive()['code'] == 4007
        assert len(app.state.exchange.orders(CHILD)) == 1
        assert get(web, key, BAL)['code'] == '50119'
        assert get(web, creator, APIKEY + '?subAcct=' + CHILD)['data'] == []
        assert get(web, creator, APIKEY + '?' + urlencode(ref))['code'] == '59506'


def test_delay_rechecks_revision_even_when_master_restores_trade():
    app = create_app()
    with TestClient(app, client=LOCAL) as web, ThreadPoolExecutor(1) as pool:
        creator = setup(app, web)
        clock = Clock()
        app.state.limits.clock = clock
        ex = app.state.exchange
        ex.create_account('market')
        ex.configure_rpi(SPOT, ('market',), delay_ms=20)
        key = post(web, creator, APIKEY, dict(KEY, perm='trade'))['data'][0]
        ref = {'apiKey': key['apiKey'], 'subAcct': CHILD}
        with paused() as (entered, resume):
            job = pool.submit(post, web, key, ORDER, SELL)
            assert entered.wait(3)
            for perm in ('read_only', 'trade'):
                assert post(web, creator, MODIFY, dict(ref, perm=perm))['code'] == '0'
                clock.time += 1000
            resume.set()
            assert job.result(timeout=3)['code'] == '50120'
        assert not ex.orders(CHILD)
        assert not app.state.speed.used
        assert post(web, key, ORDER, LIMIT)['code'] == '0'


def test_query_and_changes_do_not_reveal_or_overwrite_another_child():
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        creator = setup(app, web)
        auth = app.state.identity
        clock = Clock()
        app.state.limits.clock = clock
        auth.ex.create_account('other')
        other = auth.new_key('other', 'second', trade=True, ip=LOCAL[0])
        unbound = auth.new_key('creator', 'outside', trade=True)
        auth.ex.create_account('sibling', master='creator')
        key = post(web, creator, APIKEY, dict(KEY, perm='trade', ip='127.0.0.1'))['data'][0]
        ref = {'subAcct': CHILD, 'apiKey': key['apiKey']}
        sibling = dict(ref, subAcct='sibling')
        clock.time += 1000
        assert get(web, key, APIKEY + '?subAcct=' + CHILD)['code'] == '59500'
        assert get(web, other, APIKEY + '?subAcct=' + CHILD)['code'] == '59510'
        assert get(web, creator, APIKEY + '?' + urlencode(sibling))['code'] == '59506'
        for path in (MODIFY, DELETE):
            assert post(web, unbound, path, ref)['code'] == '50120'
            clock.time += 1000
            assert post(web, creator, path, sibling)['code'] == '59506'
            assert post(web, other, path, ref)['code'] == '59510'
        clock.time += 1000
        assert post(web, creator, APIKEY, KEY)['code'] == '59502'
        changed = post(web, creator, MODIFY, dict(ref, ip='192.0.2.1'))['data'][0]
        assert changed['perm'] == 'read_only,trade'
        assert get(web, key, BAL)['code'] == '50110'
        clock.time += 1000
        result = post(web, creator, MODIFY, dict(ref, ip='', perm='read_only'))
        assert result['data'][0]['label'] == KEY['label']
        assert get(web, key, BAL)['code'] == '0'
        assert post(web, key, ORDER, LIMIT)['code'] == '50120'
        assert auth.keys(CHILD)[0]['trade'] is False


def test_duplicate_label_on_update_and_fifty_key_limit():
    with Exchange() as ex:
        auth = Identity(ex)
        ex.create_account('owner')
        ex.create_account(CHILD, master='owner')
        root = auth.new_key('owner', 'main', trade=True, ip=LOCAL[0])
        master = auth.active_key(root['apiKey'])
        clients = [
            subkeys.execute(auth, master, APIKEY, dict(KEY, label=f'k{i}')) for i in range(50)
        ]
        assert len(auth.keys(CHILD)) == 50
        req = {'apiKey': clients[1]['apiKey'], 'subAcct': CHILD, 'label': 'k0'}
        with pytest.raises(ExchangeError) as err:
            subkeys.execute(auth, master, MODIFY, req)
        assert err.value.code == '59502'
        assert auth.active_key(req['apiKey']).label == 'k1'
        with pytest.raises(ExchangeError) as err:
            subkeys.execute(auth, master, APIKEY, dict(KEY, label='more'))
        assert err.value.code == '59501'
        subkeys.execute(auth, master, DELETE, {'subAcct': CHILD, 'apiKey': clients[0]['apiKey']})
        assert (
            subkeys.execute(auth, master, APIKEY, dict(KEY, label='k0'))['apiKey']
            != clients[0]['apiKey']
        )


@pytest.mark.parametrize(
    ('patch', 'expected'),
    [
        ({'passphrase': 'Abc1!'}, '59505'),
        ({'passphrase': 'OnlyAlpha11'}, '59505'),
        ({'passphrase': 'A1!' + 32 * 'x'}, '59505'),
        ({'passphrase': 'Aa123 456'}, '59505'),
        ({'ip': ','.join(['::1'] * 21)}, '59503'),
        ({'ip': 'x'}, '51000'),
        ({'perm': 'withdraw'}, '51000'),
        ({'label': 'x' * 51}, '51000'),
        ({'key': 'not-allowed'}, '51000'),
        ({'perm': True}, '51000'),
        ({'label': ''}, '50014'),
    ],
)
def test_validation_stores_nothing(patch: dict[str, object], expected: str):
    with Exchange() as ex:
        auth = Identity(ex)
        ex.create_account('master')
        ex.create_account(CHILD, master='master')
        root = auth.new_key('master', 'local', trade=True, ip=LOCAL[0])
        master = auth.active_key(root['apiKey'])
        with pytest.raises(ExchangeError) as err:
            subkeys.execute(auth, master, APIKEY, KEY | patch)
        assert err.value.code == expected
        assert not auth.keys(CHILD)
