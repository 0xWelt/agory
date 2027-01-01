"""Private order event permissions and committed cursor recovery."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.server import create_app
from agory.ws import Subscription

from tests.test_spot import PAIR, setup
from tests.test_ws import ORDERS, PRIVATE, login, subscribed


@pytest.mark.parametrize(
    ('arg', 'code'),
    [
        ({'channel': 'orders'}, '60027'),
        ({'channel': 'positions'}, '60027'),
        ({'channel': 'fills'}, '64003'),
        ({'channel': 'fills', 'instId': PAIR}, '64003'),
        ({'channel': 'orders', 'instType': 'SPOT', 'uid': 'other'}, '60018'),
        ({'channel': 'positions', 'instType': 'SPOT'}, '60018'),
        ({'channel': 'orders', 'instType': 'SWAP', 'uly': PAIR}, '64000'),
    ],
)
def test_disallowed_subscription_never_receives_private_events(
    arg: dict[str, str], code: str
) -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('alice')
        ex.create_account('bob')
        ex.credit('alice', 'BTC', '2')
        ex.credit('bob', 'USDT', '100')
        login(ws, app.state.identity.new_key('alice', 'readonly', trade=False), ex.store.clock())
        ws.send_json({'id': 'reject', 'op': 'subscribe', 'args': [arg]})
        err = ws.receive_json()
        assert err['event'] == 'error'
        assert err['id'] == 'reject'
        assert err['code'] == code
        ex.place_order('alice', PAIR, side='sell', price='10', size='1')
        ex.place_order('bob', PAIR, side='buy', price='10', size='1')
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        ack = subscribed(ws)
        assert ack['arg'] == ORDERS
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
        ex.place_order('alice', PAIR, side='sell', price='12', size='1')
        update = ws.receive_json()
        assert update['arg'] == dict(ORDERS, uid='alice')
        assert update['data'][0]['state'] == 'live'
        assert update['data'][0]['px'] == '12'


def test_many_interleaved_order_and_fill_events_survive_page_boundaries() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.credit('A', 'BTC', '1')
        orders = Subscription(ORDERS)
        assert not orders.read(ex, 'A')
        oid = ex.place_order('A', PAIR, side='sell', price='10', size='11').order_id
        for _ in range(1001):
            ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        ex.cancel_order('A', oid)
        rows = []
        while page := orders.read(ex, 'A'):
            assert len(page) <= 256
            assert all(f['arg'] == dict(ORDERS, uid='A') for f in page)
            rows.extend(f['data'][0] for f in page)
            assert len(rows) <= 1003
        assert len(rows) == 1003
        assert rows[0]['state'] == 'live'
        assert rows[-1]['state'] == 'canceled'
        assert rows[-1]['fillSz'] == '0'
        assert rows[-1]['accFillSz'] == '10.01'
        assert all(row['ordId'] == oid for row in rows)
        assert [r['tradeId'] for r in rows[1:-1]] == [
            x.trade_id for x in reversed(ex.fills('A', limit=1001))
        ]
        assert all(r['execType'] == 'M' and r['fillSz'] == '0.01' for r in rows[1:-1])
        assert ex.balance('A', 'BTC').frozen == 0
        assert not Subscription(ORDERS).read(ex, 'A')
