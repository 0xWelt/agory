"""One subscribed market event or private receipt per documented WS family."""

import pytest
from fastapi.testclient import TestClient

from agory.server import create_app
from agory.trading import trade_request

from tests.okx import CANDLES, WS, Case, Row, check_row, fields, required
from tests.test_swap import SPOT, SYM, spot, trade
from tests.test_ws import login


def _argument(name: str) -> dict[str, str]:
    arg = {'channel': name}
    if name in (
        'instruments',
        'liquidation-orders',
        'liquidation-warning',
        'orders',
        'positions',
        'orders-algo',
        'algo-advance',
    ):
        arg['instType'] = (
            'SWAP' if name in ('liquidation-orders', 'liquidation-warning', 'positions') else 'SPOT'
        )
    elif name not in ('account', 'balance_and_position', 'fills'):
        arg['instId'] = (
            SYM
            if name in ('mark-price', 'open-interest', 'funding-rate', 'mark-price-candle1m')
            else SPOT
        )
    return arg


@pytest.mark.parametrize('subscription', [k for k in WS if ' channel ' in k])
def test_channel(subscription: str) -> None:
    path, _, name = subscription.split()
    case = WS[subscription]
    arg = _argument(name)
    assert required(case['params']) <= arg.keys() <= fields(case['params']).keys()
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(path) as ws:
        ex = app.state.exchange
        for user in ('a', 'b', 'c', 'buyer', 'seller'):
            ex.create_account(user)
            ex.credit(user, 'USDT', '10000')
            ex.credit(user, 'BTC', '100')
        spot(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', size='0.4', price='80')
        if path == '/ws/v5/private' or name in ('orders-algo', 'algo-advance'):
            login(ws, app.state.identity.new_key('a', 'wire', trade=True), ex.store.clock())
        if name == 'algo-advance':
            result = trade_request(
                ex,
                'a',
                '/api/v5/trade/order-algo',
                {
                    'instId': SPOT,
                    'tdMode': 'cash',
                    'side': 'sell',
                    'ordType': 'move_order_stop',
                    'sz': '1',
                    'callbackRatio': '0.05',
                },
            )
            assert result['code'] == '0'
        ws.send_json({'op': 'subscribe', 'args': [arg]})
        ack = ws.receive_json()
        if name == 'fills':
            # These local Lv1 accounts have no VIP4 entitlement.
            assert set(ack) == {'event', 'code', 'msg', 'connId'}
            assert ack['event'] == 'error'
            assert ack['code'] == '64003'
            assert ack['connId']
            return
        assert set(ack) == {'event', 'arg', 'connId'}
        assert ack['event'] == 'subscribe'
        assert ack['arg'] == arg
        assert ack['connId']
        if path == '/ws/v5/private':
            assert ws.receive_json() == {
                'event': 'channel-conn-count',
                'channel': name,
                'connCount': '1',
                'connId': ack['connId'],
            }
        if name == 'instruments':
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'
            ex.add_spot('LTC-USDT')
        if name in ('trades', 'trades-all'):
            spot(ex)
        if name == 'orders-algo':
            placed = trade_request(
                ex,
                'a',
                '/api/v5/trade/order-algo',
                {
                    'instId': SPOT,
                    'side': 'buy',
                    'sz': '1',
                    'ordType': 'trigger',
                    'tdMode': 'cash',
                    'triggerPx': '105',
                    'orderPx': '104',
                },
            )
            assert placed['code'] == '0'
        if name == 'orders':
            ex.place_order('a', SPOT, side='sell', price='100', size='1')
            ex.place_order('buyer', SPOT, side='buy', price='100', size='1')
        if name == 'liquidation-warning':
            ex.set_leverage('a', SYM, 100, mode='isolated')
        if name == 'liquidation-orders':
            spot(ex, '80')
            spot(ex, '80')
            ex.tick()
        frame = ws.receive_json()
        _check_push(
            frame,
            case,
            arg,
            private=path == '/ws/v5/private' or name in ('orders-algo', 'algo-advance'),
        )


def _check_push(frame: Row, case: Case, arg: dict[str, str], *, private: bool) -> None:
    name = arg['channel']
    assert frame['arg'] == (dict(arg, uid='a') if private else arg)
    assert isinstance(frame['data'], list)
    assert frame['data']
    envelope = {'arg', 'data'}
    if name in ('books', 'books-rpi'):
        envelope.add('action')
        assert frame['action'] == 'snapshot'
    if name in ('account', 'positions'):
        envelope.update(('eventType', 'curPage', 'lastPage'))
        assert frame['eventType'] == 'snapshot'
        assert type(frame['curPage']) is int
        assert frame['lastPage'] is True
    assert set(frame) == envelope
    if name == 'instruments':
        assert [d['instId'] for d in frame['data']] == ['LTC-USDT']
    for row in frame['data']:
        if case['id'] in CANDLES:
            assert len(row) == len(fields(case['data']))
            assert all(isinstance(cell, str) for cell in row)
            assert row[-1] in ('0', '1')
        else:
            extra = check_row(case, row)
            assert not extra, (case['id'], sorted(extra))


def test_ws_actions() -> None:
    path = '/ws/v5/private'
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(path) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '10')
        login(ws, app.state.identity.new_key('a', 'wire', trade=True), ex.store.clock())
        instruments = web.get('/api/v5/public/instruments?instType=SPOT').json()['data']
        code = next(row['instIdCode'] for row in instruments if row['instId'] == SPOT)
        assert type(code) is int
        seen = set()
        # Literal operation names from the WS request tables. In particular the
        # batch amend and cancel names do not follow their REST route suffixes.
        for actions in (
            ('order', 'amend-order', 'cancel-order'),
            ('batch-orders', 'batch-amend-orders', 'batch-cancel-orders'),
        ):
            oid = ''
            for op in actions:
                case = WS[path + ' op ' + op]
                arg = {'instIdCode': code}
                if not oid:
                    arg.update(tdMode='cash', ordType='limit', side='sell', px='110', sz='1')
                else:
                    arg['ordId'] = oid
                    if 'amend' in op:
                        arg['newPx'] = '111'
                assert required(case['params']) <= arg.keys() <= fields(case['params']).keys()
                ws.send_json({'id': case['id'], 'op': op, 'args': [arg]})
                ack = ws.receive_json()
                assert set(ack) == {'id', 'op', 'code', 'msg', 'data', 'inTime', 'outTime'}
                assert isinstance(ack['inTime'], str)
                assert isinstance(ack['outTime'], str)
                assert 10**15 <= int(ack['inTime']) <= int(ack['outTime']) < 10**16
                assert ack['id'] == case['id']
                assert ack['op'] == op
                assert ack['code'] == '0'
                (row,) = ack['data']
                assert not check_row(case, row)
                assert row['sCode'] == '0'
                if not oid:
                    oid = row['ordId']
                    assert oid.isdigit()
                assert row['ordId'] == oid
                seen.add(case['id'])
        assert seen == {v['id'] for k, v in WS.items() if ' op ' in k}
