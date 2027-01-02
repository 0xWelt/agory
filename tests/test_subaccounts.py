"""Only a bound master can issue new standard accounts. Listings remain master-scoped."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, subaccounts
from agory.identity import Identity
from agory.models import Account, SubAccount
from agory.server import create_app
from agory.subaccounts import CREATE, LIST
from agory.trading import ACCOUNT, private_data

from tests.test_identity import LOCAL
from tests.test_limits import get, post
from tests.test_swap import Clock


if TYPE_CHECKING:
    from pathlib import Path


BODY = {'subAcct': 'First01', 'type': '1', 'label': 'Desk01*'}


def test_signed_creation_role_isolation_and_reopen(tmp_path: Path):
    path = tmp_path / 'members.db'
    app = create_app(path)
    with TestClient(app, client=LOCAL) as web:
        auth = app.state.identity
        ex = app.state.exchange
        app.state.limits.clock = clock = Clock()
        for user in ('a', 'b'):
            ex.create_account(user)
        unbound = auth.new_key('a', 'unbound', trade=True)
        readonly = auth.new_key('a', 'reader', trade=False, ip=LOCAL[0])
        a = auth.new_key('a', 'creator', trade=True, ip=LOCAL[0])
        b = auth.new_key('b', 'other', trade=True, ip='127.0.0.0/8')
        assert post(web, unbound, CREATE, BODY)['code'] == '50120'
        assert post(web, readonly, CREATE, BODY)['code'] == '50120'
        assert get(web, readonly, LIST)['data'] == []
        assert not ex.store.get(Account, BODY['subAcct'])
        clock.time += 1000
        created = post(web, a, CREATE, BODY)
        assert created['code'] == '0'
        member = created['data'][0]
        name = member['subAcct']
        assert name == BODY['subAcct']
        assert len(member['ts']) == 13
        assert member['label'] == BODY['label']
        assert member['uid'] != 'a'
        assert ex.balance(name, 'USDT').total == 0
        assert post(web, a, CREATE, dict(BODY, subAcct='Second01'))['code'] == '50011'
        assert get(web, b, LIST + '?subAcct=' + name)['data'] == []
        assert post(web, b, CREATE, BODY)['code'] != '0'
        key = auth.new_key(name, 'child', trade=True, ip=LOCAL[0])
        assert post(web, key, CREATE, dict(BODY, subAcct='Third01'))['code'] == '59500'
        assert get(web, key, LIST)['code'] == '59500'
        cfg = get(web, key, ACCOUNT + 'config')['data'][0]
        assert (cfg['uid'], cfg['mainUid']) == (member['uid'], 'a')
        (row,) = get(web, readonly, LIST + '?enable=true')['data']
        assert row == {
            **member,
            'type': '1',
            'enable': True,
            'mobile': '',
            'gAuth': False,
            'frozenFunc': [],
            'canTransOut': False,
            'subAcctLv': '1',
            'firstLvSubAcct': name,
            'ifDma': False,
        }
        auth.enabled(name, value=False)
        assert get(web, readonly, LIST + '?enable=true')['data'] == []
        ex.store.rebuild()
    with TestClient(create_app(path), client=LOCAL) as web:
        assert get(web, unbound, LIST + '?enable=false')['data'] == [{**row, 'enable': False}]
        assert get(web, key, ACCOUNT + 'config')['code'] == '50119'
        assert get(web, readonly, LIST + '?subAcct=first01')['data'] == []
        assert get(web, b, LIST)['data'] == []


def test_creation_time_pagination_survives_permission_changes():
    clock = Clock(1_800_000_000_000)
    with Exchange(clock=clock) as ex:
        ex.create_account('owner')
        auth = Identity(ex)
        for n in range(103):
            ex.create_account(f'alpha{n:03}', master='owner')
            clock.time += 1
        auth.enabled('alpha001', value=False)

        def names(**p: str) -> list[str]:
            return [r['subAcct'] for r in private_data(ex, 'owner', LIST, p)]

        assert len(names()) == 100
        assert names(limit='2') == ['alpha102', 'alpha101']
        assert names(enable='false') == ['alpha001']
        assert names(before='1800000000001', limit='2') == ['alpha003', 'alpha002']
        assert names(after='1800000000003', limit='2') == ['alpha002', 'alpha001']
        assert names(after='1800000000003', before='1800000000001') == ['alpha002']
        for filters in [
            {'limit': '101'},
            {'limit': '0'},
            {'enable': '1'},
            {'subAcct': '!'},
            {'type': '1'},
            {'before': '1e5'},
        ]:
            with pytest.raises(ExchangeError):
                names(**filters)


@pytest.mark.parametrize(
    'patch',
    [
        {'subAcct': '123456'},
        {'subAcct': '123ab'},
        {'subAcct': 'x' * 21},
        {'subAcct': 'First_01'},
        {'label': 'short'},
        {'label': 'test\nfoo'},
        {'label': 'y' * 33},
        {'type': '5'},
        {'pwd': 'unsupported'},
        {'canTransOut': True},
        {'subAcct': 1},
        {'type': ''},
    ],
)
def test_invalid_standard_creation_is_atomic(patch: dict[str, object]):
    with Exchange() as ex:
        ex.create_account('master')
        auth = Identity(ex)
        key = auth.new_key('master', 'issuer', trade=True, ip=LOCAL[0])
        actor = auth.active_key(key['apiKey'])
        seq = ex.store.sequence
        with pytest.raises(ExchangeError):
            subaccounts.create(ex, actor, BODY | patch)
        assert ex.store.sequence == seq
        assert ex.store.records(SubAccount) == []
