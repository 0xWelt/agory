"""Main account keys may inspect their own members through the dedicated read routes."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, funding
from agory.models import fixed
from agory.server import create_app
from agory.subaccounts import BALANCES, FUNDING, TRADING, WITHDRAWAL
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data

from tests.test_identity import LOCAL
from tests.test_limits import get
from tests.test_swap import SPOT, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


CHILD = 'teamMember'
PARAM = {'subAcct': CHILD}
QUERY = '?subAcct=' + CHILD


def test_signed_member_balances_after_hold_transfer_and_replay(tmp_path: Path):
    db = tmp_path / 'balance.db'
    app = create_app(db)
    with TestClient(app, client=LOCAL) as web:
        ex = app.state.exchange
        auth = app.state.identity
        ex.create_account('master')
        ex.create_account(CHILD, master='master')
        ex.credit('master', 'USDT', '999')
        ex.credit(CHILD, 'USDT', '100')
        ex.credit(CHILD, 'BTC', '4')
        k = auth.new_key('master', 'read', trade=False)
        child = auth.new_key(CHILD, 'me', trade=True)
        funding.move(ex, CHILD, {'ccy': 'BTC', 'from': '18', 'to': '6', 'amt': '0.5'})
        funding.move(ex, CHILD, {'ccy': 'USDT', 'from': '18', 'to': '6', 'amt': '12.125'})
        ex.place_order(CHILD, SPOT, side='sell', size='1', price='100')
        account = get(web, k, TRADING + QUERY)['data'][0]
        details = {r['ccy']: r for r in account['details']}
        assert details['USDT']['availBal'] == '87.875'
        assert details['BTC']['cashBal'] == '3.5'
        assert details['BTC']['frozenBal'] == '1'
        assert get(web, k, ACCOUNT + 'balance')['data'][0]['details'][0]['cashBal'] == '999'
        assert get(web, k, TRADING + QUERY + '&ccy=BTC')['code'] == '51000'
        assert get(web, child, FUNDING + QUERY)['code'] == '59500'
        funds = get(web, k, FUNDING + QUERY + '&ccy=USDT,BTC')['data']
        assert [(r['ccy'], r['bal']) for r in funds] == [('USDT', '12.125'), ('BTC', '0.5')]
        assert funds == get(web, child, funding.BALANCES + '?ccy=USDT,BTC')['data']
        ex.store.rebuild()
    with TestClient(create_app(db), client=LOCAL) as web:
        member_view = get(web, k, WITHDRAWAL + QUERY + '&ccy=BTC,USDT')
        assert member_view == get(web, child, ACCOUNT + 'max-withdrawal?ccy=BTC,USDT')
        assert [r['maxWd'] for r in member_view['data']] == ['2.5', '87.875']
        for route in (WITHDRAWAL, FUNDING):
            assert get(web, k, route + QUERY + '&ccy=' + ','.join(['BTC'] * 21))['code'] == '51000'
            assert get(web, k, route + QUERY + '&ccy=ETH')['data'] == []


@pytest.mark.parametrize('path', BALANCES)
def test_owner_cannot_probe_another_family_or_delegate(path: str):
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        ex = app.state.exchange
        auth = app.state.identity
        ex.create_account('master')
        app.state.limits.clock = clock = Clock()
        ex.create_account('other')
        ex.create_account(CHILD, master='master')
        ex.create_account('foreign', master='other')
        key = auth.new_key('master', 'read', trade=False)
        assert get(web, key, path)['code'] == '50014'
        assert get(web, key, path + QUERY + '&subAcct=other')['code'] == '51000'
        for name in ('foreign', 'unknown', 'master', 'other'):
            result = get(web, key, path + '?subAcct=' + name)
            assert result == {'code': '59510', 'msg': 'Sub-account does not exist', 'data': []}
        assert get(web, key, path + QUERY)['code'] == '0'
        auth.enabled(CHILD, value=False)
        if path != WITHDRAWAL:
            assert get(web, key, path + QUERY)['code'] == '50011'
        clock.time += 2000
        assert get(web, key, path + QUERY)['code'] == '59508'


def test_cross_risk_and_stale_mark_are_reflected_in_member_limit():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.create_account(CHILD, master='a')
        ex.credit(CHILD, 'USDT', '200')
        trade(ex, mode='cross', buyer=CHILD)

        def limit() -> str:
            own = private_data(ex, CHILD, ACCOUNT + 'max-withdrawal', {})
            member = private_data(ex, 'a', WITHDRAWAL, PARAM)
            assert member == own
            return member[0]['maxWd']

        before = limit()
        spot(ex, '96')
        assert fixed(limit()) < fixed(before)
        clock.time += MAX_AGE + 1
        assert limit() == '0'
        assert not private_data(ex, 'a', FUNDING, PARAM)
