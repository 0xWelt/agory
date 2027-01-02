"""Transfers between distinct members require either master authority or sender opt-in."""

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, asset_bills, funding
from agory.funding import SIBLINGS, STATUS, TRANSFER, between, move, wallet
from agory.models import UNIT
from agory.server import create_app
from agory.subaccounts import LIST, PERMISSION, permission
from agory.trading import ACCOUNT, private_data

from tests.test_limits import get, post
from tests.test_member_transfer import START, USER, group
from tests.test_swap import Clock, check


if TYPE_CHECKING:
    from pathlib import Path


TARGET = 'member02'
DIRECT = {
    'type': '4',
    'from': '18',
    'to': '18',
    'subAcct': TARGET,
    'ccy': 'USDT',
    'amt': '25',
    'clientId': 'send1',
}
VIA = {
    'fromSubAccount': USER,
    'toSubAccount': TARGET,
    'ccy': 'USDT',
    'amt': '25',
    'from': '18',
    'to': '18',
}


def test_permission_revoke_rebuild_and_status_by_sender(tmp_path: Path):
    path = tmp_path / 'members.db'
    app = create_app(path)
    with TestClient(app) as web:
        auth = app.state.identity
        ex = app.state.exchange
        clock = Clock()
        app.state.limits.clock = clock
        ex.create_account('a')
        ex.credit('a', 'USDT', '10000')
        ex.create_account(USER, master='a')
        ex.credit(USER, 'USDT', '100')
        ex.create_account(TARGET, master='a')
        a = auth.new_key('a', 'master', trade=True)
        read = auth.new_key('a', 'readonly', trade=False)
        x = auth.new_key(USER, 'sender', trade=True)
        y = auth.new_key(TARGET, 'receiver', trade=True)
        request = {'subAcct': USER + ',' + TARGET}
        assert post(web, x, TRANSFER, DIRECT)['code'] == '58119'
        assert post(web, read, PERMISSION, request)['code'] == '50120'
        assert post(web, x, PERMISSION, request)['code'] == '59500'
        assert post(web, a, PERMISSION, request)['data'] == [
            {'subAcct': who, 'canTransOut': True} for who in (USER, TARGET)
        ]
        assert get(web, read, LIST + '?subAcct=' + USER)['data'][0]['canTransOut'] is True
        (r,) = post(web, x, TRANSFER, DIRECT)['data']
        assert set(r) == {'transId', 'amt', 'ccy', 'from', 'to', 'clientId'}
        url = STATUS + '?type=4&clientId=send1'
        status = get(web, x, url)['data'][0]
        assert (status['type'], status['subAcct'], status['state']) == ('4', TARGET, 'success')
        assert get(web, y, url)['data'] == []
        assert get(web, a, url)['code'] == '58127'
        assert get(web, a, asset_bills.MEMBERS)['data'] == []
        assert ex.balance('a', 'USDT').total == 10000 * UNIT
        assert ex.balance(USER, 'USDT').total == 75 * UNIT
        assert ex.balance(TARGET, 'USDT').total == 25 * UNIT
        assert post(web, a, PERMISSION, dict(request, canTransOut=False))['code'] == '50011'
        ex.store.rebuild()
        check(ex)
    app = create_app(path)
    with TestClient(app) as web:
        assert get(web, x, url)['data'][0] == status
        assert post(web, x, TRANSFER, DIRECT)['code'] == '58404'
        assert post(web, a, PERMISSION, dict(request, canTransOut=False))['code'] == '0'
        assert post(web, x, TRANSFER, dict(DIRECT, clientId='new'))['code'] == '58119'
        reply = post(web, a, SIBLINGS, VIA)
        assert reply['code'] == '0'
        assert set(reply['data'][0]) == {'transId'}
        assert post(web, y, SIBLINGS, VIA)['code'] == '59500'
        assert post(web, read, SIBLINGS, VIA)['code'] == '50120'
        assert app.state.exchange.balance(TARGET, 'USDT').total == 50 * UNIT


@pytest.mark.parametrize('source', ['6', '18'])
@pytest.mark.parametrize('target', ['6', '18'])
@pytest.mark.parametrize('direct', [True, False])
def test_atomic_wallet_pair(source: str, target: str, *, direct: bool):
    with Exchange(clock=Clock(START)) as ex:
        group(ex)
        ex.create_account(TARGET, master='a')
        if source == '6':
            move(ex, USER, {'ccy': 'USDT', 'amt': '25', 'from': '18', 'to': '6'})
        if direct:
            permission(ex, 'a', {'subAcct': USER})
            reply = move(ex, USER, DIRECT | {'from': source, 'to': target})
        else:
            reply = between(
                ex,
                'a',
                VIA | {'from': source, 'to': target, 'loanTrans': False, 'omitPosRisk': 'false'},
            )
        record = ex.store.get(funding.Transfer, reply['transId'])
        assert record
        assert (record.sender, record.member) == (USER, TARGET)
        assert not private_data(ex, 'a', asset_bills.MEMBERS, {})
        assert ex.balance(USER, 'USDT').total == 75 * UNIT
        assert ex.balance(wallet(USER), 'USDT').total == 0
        to = TARGET if target == '18' else wallet(TARGET)
        assert ex.balance(to, 'USDT').total == 25 * UNIT
        assert not private_data(ex, TARGET, asset_bills.RECENT, {})
        if target == '18':
            assert private_data(ex, TARGET, ACCOUNT + 'bills', {})[0]['subType'] == '11'
        check(ex)


def test_foreign_permission_failure_rolls_back_and_same_user_cannot_receive():
    with Exchange() as ex:
        group(ex)
        for body in (
            {'subAcct': USER + ',foreign'},
            {'subAcct': USER + ',unknown'},
            {'subAcct': USER, 'canTransOut': 'true'},
            {'subAcct': ','.join([USER] * 21)},
            {'subAcct': USER, 'other': 1},
            {'subAcct': 123},
            {},
        ):
            before = ex.store.sequence
            with pytest.raises(ExchangeError):
                permission(ex, 'a', body)
            assert ex.store.sequence == before
        permission(ex, 'a', {'subAcct': USER})
        for name in (USER, 'foreign', 'a', 'missing'):
            before = ex.store.sequence
            with pytest.raises(ExchangeError) as exc:
                move(ex, USER, dict(DIRECT, subAcct=name))
            assert exc.value.code == '59507'
            with pytest.raises(ExchangeError, match='different sub-accounts'):
                between(ex, 'a', dict(VIA, toSubAccount=name))
            assert ex.store.sequence == before
        for body in (
            dict(VIA, fromSubAccount=''),
            dict(VIA, toSubAccount=True),
            dict(VIA, clientId='bad'),
        ):
            with pytest.raises(ExchangeError):
                between(ex, 'a', body)


def test_master_and_direct_transfers_share_one_spendable_balance():
    with Exchange() as ex:
        group(ex)
        ex.create_account(TARGET, master='a')
        permission(ex, 'a', {'subAcct': USER})

        def send(i: int) -> str:
            try:
                if i % 2:
                    move(ex, USER, dict(DIRECT, amt='60', clientId=str(i)))
                else:
                    between(ex, 'a', dict(VIA, amt='60'))
            except ExchangeError as error:
                return error.code
            return '0'

        with ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(send, range(12)))
        assert outcomes.count('0') == 1
        assert outcomes.count('58116') == 11
        assert ex.balance(USER, 'USDT').total == 40 * UNIT
        assert ex.balance(TARGET, 'USDT').total == 60 * UNIT
        check(ex)
