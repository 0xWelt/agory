"""A band-priced IOC cannot sweep less favorable legacy quotes or rest."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, fmt
from agory.market import inst_id_code
from agory.server import create_app
from agory.trading import TRADE, private_data, trade_request

from tests.test_bands import ORDER
from tests.test_limits import post
from tests.test_swap import MAX_AGE, SPOT, SYM, Clock, check, setup, spot
from tests.test_ws import PRIVATE, login


IOC = {'instId': SYM, 'tdMode': 'cross', 'ordType': 'optimal_limit_ioc', 'sz': '3', 'side': 'buy'}


@pytest.mark.parametrize(
    ('side', 'first', 'edge', 'outside', 'avg'),
    [('buy', '100', '102', '102.01', '101'), ('sell', '100', '98', '97.99', '99')],
)
def test_optimal_ioc_respects_boundary_and_replays(
    side: str, first: str, edge: str, outside: str, avg: str
):
    with Exchange() as ex:
        setup(ex)
        for px in (first, edge, outside):
            ex.place_order(
                'b', SYM, side='sell' if side == 'buy' else 'buy', mode='cross', size='1', price=px
            )
        params = dict(IOC, side=side)
        result = trade_request(ex, 'a', ORDER, params, command_id='take')
        assert result['code'] == '0'
        oid = result['data'][0]['ordId']
        retry = trade_request(ex, 'a', ORDER, params, command_id='take')
        assert retry['data'][0]['ordId'] == oid
        for _ in range(2):
            order = private_data(ex, 'a', ORDER, {'instId': SYM, 'ordId': oid})[0]
            assert (order['state'], order['accFillSz'], order['avgPx']) == ('canceled', '2', avg)
            assert (order['ordType'], order['px'], order['cancelSource']) == (
                'optimal_limit_ioc',
                edge,
                '14',
            )
            assert not ex.orders('a')
            (resting,) = ex.orders('b')
            assert fmt(resting.price) == outside
            assert not ex.get_order('a', oid).held
            check(ex)
            ex.store.rebuild()


def test_missing_band_prevents_any_sweep_including_close():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)

        def place(owner: str, side: str, price: str) -> None:
            ex.place_order(owner, SYM, side=side, size='1', mode='cross', price=price)

        place('b', 'sell', '100')
        place('a', 'buy', '100')
        place('b', 'buy', '10')
        clock.time += MAX_AGE + 1
        attempt = trade_request(ex, 'a', ORDER, dict(IOC, side='sell', sz='1', reduceOnly=True))
        canceled = ex.get_order('a', attempt['data'][0]['ordId'])
        assert canceled.state == 'canceled'
        assert not canceled.filled
        assert len(ex.orders('b')) == 1
        assert trade_request(ex, 'c', ORDER, IOC)['data'][0]['sCode'] == '51008'
        check(ex)


def test_optimal_ioc_signed_batch_and_private_socket():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        for name in ('a', 'buyer', 'seller'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '1000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        key = app.state.identity.new_key('a', 'agent', trade=True)
        batch = [
            dict(IOC, instId=SPOT, tdMode='cash'),
            dict(IOC, px='102'),
            dict(IOC, tgtCcy='base_ccy'),
            IOC,
        ]
        results = post(web, key, TRADE + 'batch-orders', batch)['data']
        assert [r['sCode'] for r in results] == ['51000', '51000', '51000', '0']
        empty = ex.get_order('a', results[-1]['ordId'])
        assert empty.state == 'canceled'
        assert not empty.held
        ex.place_order('seller', SYM, mode='cross', side='sell', size='3', price='99')
        login(ws, key, ex.store.clock())
        args = {**IOC, 'instIdCode': inst_id_code(SYM)}
        del args['instId']
        ws.send_json({'id': 'take', 'op': 'order', 'args': [args]})
        row = ws.receive_json()['data'][0]
        assert row['sCode'] == '0'
        closed = ex.get_order('a', row['ordId'])
        assert closed.state == 'filled'
        assert fmt(closed.price) == '102'
        assert fmt(closed.value) == '297'
        check(ex)
