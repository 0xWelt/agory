"""Private position risk alerts are filtered after shared collateral valuation."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.risk_warning import HOUR
from agory.server import create_app
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_swap import MAX_AGE, SPOT, SYM, Clock, setup, spot, trade
from tests.test_ws import PRIVATE, PUBLIC, login, subscribed


ARG = {'channel': 'liquidation-warning', 'instType': 'SWAP'}


def test_hourly_alerts_filter_scope_and_skip_unchanged_books():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription(dict(ARG, instFamily=SPOT))
        assert private_data(ex, 'a', ACCOUNT + 'config', {})[0]['liquidationGear'] == '-1'
        assert not sub.read(ex, 'a')
        trade(ex)
        assert not sub.read(ex, 'a')
        ex.set_leverage('a', SYM, 100, mode='isolated')
        (frame,) = sub.read(ex, 'a')
        assert frame['arg'] == dict(ARG, uid='a', instFamily=SPOT)
        pos = private_data(ex, 'a', ACCOUNT + 'positions', {})[0]
        row = frame['data'][0]
        assert row == {
            **{k: pos[k] for k in row if k not in {'posCcy', 'pTime'}},
            'posCcy': '',
            'pTime': str(clock.time),
        }
        assert row['mgnRatio'] == '2.5'
        assert not Subscription(ARG).read(ex, 'b')
        assert not Subscription(dict(ARG, instFamily='ETH-USDT')).read(ex, 'a')
        assert not Subscription(dict(ARG, instId='ETH-USDT-SWAP')).read(ex, 'a')
        with patch.object(ex, 'positions', wraps=ex.positions) as scan:
            assert not sub.read(ex, 'a')
            scan.assert_not_called()
        clock.time += HOUR - 1
        spot(ex)
        assert not sub.read(ex, 'a')
        clock.time += 1
        assert sub.read(ex, 'a')[0]['data'][0]['pTime'] == str(clock.time)
        clock.time += HOUR
        assert not sub.read(ex, 'a')
        spot(ex)
        assert sub.read(ex, 'a')
        ex.adjust_margin('a', SYM, '1')
        assert not Subscription(ARG).read(ex, 'a')
        trade(ex, seller='a', buyer='b')
        assert not sub.read(ex, 'a')
        assert sub.warnings
        assert not sub.warnings.sent


def test_cross_uses_full_account_before_filter_and_requires_every_mark():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        eth = 'ETH-USDT-SWAP'
        ex.add_swap(eth)
        ex.credit('seller', 'ETH', '5')
        ex.place_order('seller', 'ETH-USDT', side='sell', size='1', price='100')
        ex.place_order('buyer', 'ETH-USDT', side='buy', size='1', price='100')
        ex.transfer('a', 'c', 'USDT', '9997.6')
        ex.set_leverage('a', SYM, 100)
        ex.set_leverage('a', eth, 100)
        trade(ex, mode='cross')
        assert not Subscription(ARG).read(ex, 'a')
        ex.place_order('b', eth, side='buy', mode='cross', size='1', price='100')
        ex.place_order('a', eth, side='sell', mode='cross', size='1', price='100')
        (frame,) = Subscription(ARG).read(ex, 'a')
        assert {(p['instId'], p['mgnRatio'], p['pos']) for p in frame['data']} == {
            (SYM, '3', '1'),
            (eth, '3', '-1'),
        }
        arg = dict(ARG, instType='ANY', instId=SYM)
        assert [r['instId'] for r in Subscription(arg).read(ex, 'a')[0]['data']] == [SYM]
        clock.time += MAX_AGE + 1
        spot(ex)
        assert not Subscription(arg).read(ex, 'a')


def test_warning_access_filters_resubscription_and_wire_types():
    app = create_app()
    with (
        TestClient(app) as web,
        web.websocket_connect(PRIVATE) as ws,
        web.websocket_connect(PUBLIC) as public,
    ):
        ex = app.state.exchange
        for actor in ('a', 'b', 'buyer', 'seller'):
            ex.create_account(actor)
            ex.credit(actor, 'USDT', '500')
        ex.credit('seller', 'BTC', '2')
        spot(ex)
        ex.set_leverage('a', SYM, 100, mode='isolated')
        trade(ex)
        req = {'op': 'subscribe', 'args': [ARG]}
        ws.send_json(req)
        assert ws.receive_json()['code'] == '60011'
        public.send_json(req)
        assert public.receive_json()['code'] == '60018'
        login(ws, app.state.identity.new_key('a', 'wire', trade=False), ex.store.clock())
        for _ in range(2):
            ws.send_json(req)
            subscribed(ws)
            push = ws.receive_json()
            assert push['arg'] == dict(ARG, uid='a')
            assert push['data'][0]['lever'] == '100'
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'
            ws.send_json(dict(req, op='unsubscribe'))
            assert ws.receive_json()['event'] == 'unsubscribe'


@pytest.mark.parametrize(
    ('arg', 'code'),
    [
        ({'channel': 'liquidation-warning'}, '60027'),
        (dict(ARG, instType='SPOT'), '60018'),
        (dict(ARG, extraParams='{}'), '60018'),
        (dict(ARG, uid='b'), '60018'),
    ],
)
def test_private_validation(arg: dict[str, str], code: str):
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        login(ws, app.state.identity.new_key('a', 'read', trade=False), ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [arg]})
        assert ws.receive_json()['code'] == code
