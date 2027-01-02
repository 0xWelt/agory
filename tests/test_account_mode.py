"""Account-level precheck, execution guards and durable compatibility with existing users."""

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.account_mode import PRECHECK, SWITCH
from agory.identity import Identity
from agory.market import inst_id_code
from agory.server import create_app
from agory.trading import private_data, trade_request

from tests.okx import REST, check_row
from tests.test_algo import BODY, CANCEL, NEW, place
from tests.test_limits import get, post
from tests.test_private_http import ACCOUNT, LIMIT, ORDER
from tests.test_swap import SPOT, SYM, Clock, setup, trade
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path


def change(ex: Exchange, level: str = '1') -> dict[str, str]:
    return trade_request(ex, 'a', SWITCH, {'acctLv': level})['data'][0]


def pre(ex: Exchange, level: str = '1') -> dict[str, Any]:
    result = private_data(ex, 'a', PRECHECK, {'acctLv': level})[0]
    assert not check_row(REST['GET ' + PRECHECK], result)
    return result


def test_precheck_does_not_reserve_switch_and_live_changes_win():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        before = ex.store.sequence
        row = pre(ex)
        assert row['sCode'] == '0'
        assert row['curAcctLv'] == '2'
        assert row['acctLv'] == '1'
        assert row['mgnBf']['details'] == [{'ccy': 'USDT', 'availEq': '10000', 'mgnRatio': ''}]
        assert row['mgnAft']['details'] == []
        assert ex.store.sequence == before
        oid = ex.place_order('a', SPOT, price='90', size='1', side='buy').order_id
        strategy = place(ex)
        blocked = pre(ex)
        assert blocked['sCode'] == '1'
        assert blocked['mgnBf'] is None
        assert blocked['mgnAft'] is None
        assert {i['type'] for i in blocked['unmatchedInfoCheck']} == {
            'pending_orders',
            'pending_algos',
        }
        with pytest.raises(ExchangeError) as err:
            change(ex)
        assert err.value.code == '59132'
        ex.cancel_order('a', oid)
        assert pre(ex)['sCode'] == '1'
        trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': strategy}])
        trade(ex)
        pos = ex.positions('a')[0]
        assert pre(ex)['unmatchedInfoCheck'] == [
            {'type': 'all_positions', 'posList': [pos.id], 'totalAsset': ''}
        ]
        with pytest.raises(ExchangeError) as err:
            change(ex)
        assert err.value.code == '59134'
        assert ex.account('a').level == '2'


def test_level_persists_across_rebuild_restart_disable_and_enable(tmp_path: Path):
    db = tmp_path / 'mode.db'
    with Exchange(db) as ex:
        auth = Identity(ex)
        auth.create('admin', 'TestLocalAdmin123', admin=True)
        auth.create('member', 'TestOnlyMode123')
        trade_request(ex, 'member', SWITCH, {'acctLv': '1'})
        auth.enabled('member', value=False)
        auth.enabled('member', value=True)
        ex.store.rebuild()
    with Exchange(db) as ex:
        assert private_data(ex, 'member', ACCOUNT + 'config', {})[0]['acctLv'] == '1'


def test_spot_mode_excludes_derivatives_but_keeps_cash_and_other_accounts():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        assert change(ex) == {'acctLv': '1'}
        assert private_data(ex, 'a', ACCOUNT + 'instruments', {'instType': 'SWAP'}) == []
        assert private_data(ex, 'a', ACCOUNT + 'instruments', {'instType': 'SPOT'})
        assert private_data(ex, 'b', ACCOUNT + 'instruments', {'instType': 'SWAP'})
        with pytest.raises(ExchangeError) as err:
            ex.set_position_mode('a', 'long_short_mode')
        assert err.value.code == '51010'
        with pytest.raises(ExchangeError):
            ex.set_leverage('a', SYM, 2, mode='cross')
        with pytest.raises(ExchangeError):
            private_data(ex, 'a', ACCOUNT + 'leverage-info', {'instId': SYM, 'mgnMode': 'cross'})
        with pytest.raises(ExchangeError):
            private_data(
                ex, 'a', ACCOUNT + 'max-size', {'instId': SYM, 'tdMode': 'cross', 'px': '1'}
            )
        with pytest.raises(ExchangeError):
            ex.close_position('a', SYM, 'cross')
        with pytest.raises(ExchangeError):
            ex.adjust_margin('a', SYM, '2')
        item = dict(BODY, instId=SYM, tdMode='cross')
        assert trade_request(ex, 'a', NEW, item)['data'][0]['sCode'] == '51010'
        ex.place_order('a', SPOT, side='buy', price='100', size='1')
        ex.place_order('seller', SPOT, side='sell', price='100', size='1')
        assert ex.account('b').level == '2'
        assert pre(ex, '2')['sCode'] == '0'
        assert change(ex, '2') == {'acctLv': '2'}
        trade(ex)


@pytest.mark.parametrize(
    ('body', 'code'),
    [
        ({}, '51000'),
        ({'acctLv': 1}, '51000'),
        ({'acctLv': '1', 'lever': '1'}, '51000'),
        ({'acctLv': '3'}, '51070'),
        ({'acctLv': '4'}, '51070'),
    ],
)
def test_invalid_or_not_enabled_mode(body: dict[str, object], code: str):
    with Exchange() as ex:
        ex.create_account('a')
        with pytest.raises(ExchangeError) as err:
            trade_request(ex, 'a', SWITCH, body)
        assert err.value.code == code
        assert ex.account('a').level == '2'


def test_signed_switch_affects_an_already_logged_in_socket():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        auth = app.state.identity
        reader = auth.new_key('a', 'read', trade=False)
        writer = auth.new_key('a', 'trade', trade=True)
        login(ws, writer, ex.store.clock())
        assert post(web, reader, SWITCH, {'acctLv': '1'})['code'] == '50120'
        assert get(web, reader, PRECHECK + '?acctLv=1')['data'][0]['sCode'] == '0'
        assert post(web, writer, SWITCH, {'acctLv': '1'})['code'] == '0'
        order = dict(LIMIT, instId=SYM, tdMode='cross')
        assert post(web, writer, ORDER, order)['data'][0]['sCode'] == '51010'
        del order['instId']
        ws.send_json(
            {'op': 'order', 'args': [dict(order, instIdCode=inst_id_code(SYM))], 'id': 'test'}
        )
        assert ws.receive_json()['data'][0]['sCode'] == '51010'
        assert not ex.orders('a')
