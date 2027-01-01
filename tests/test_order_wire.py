"""Transport-specific order entry, receipts, and final state after partial execution."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.server import create_app
from agory.trading import private_data, trade_request

from tests.okx import REST, WS, check_row, fields
from tests.test_private_http import LIMIT, ORDER, TRADE, signed
from tests.test_spot import PAIR, setup
from tests.test_ws import ORDERS, PRIVATE, login


@pytest.mark.parametrize('size', ['3', '4'])
def test_shrink_through_filled_quantity(size: str) -> None:
    with Exchange() as ex:
        setup(ex)
        oid = ex.place_order('A', PAIR, side='sell', price='100', size='10').order_id
        ex.place_order('B', PAIR, side='buy', price='100', size='4')
        ref = {'ordId': oid, 'instId': PAIR}
        amend = trade_request(
            ex, 'A', TRADE + 'amend-order', ref | {'newSz': size, 'reqId': 'amend1'}
        )
        assert amend['data'][0]['sCode'] == '0'
        assert amend['data'][0]['reqId'] == 'amend1'
        row = private_data(ex, 'A', ORDER, ref)[0]
        assert row['state'] == 'filled'
        assert row['accFillSz'] == row['sz'] == '4'
        assert len(ex.trades(PAIR)) == 1
        assert ex.balance('A', 'BTC').frozen == 0
        assert fmt(ex.balance('A', 'BTC').available) == '6'
        assert trade_request(ex, 'A', TRADE + 'cancel-order', ref)['data'][0]['sCode'] == '51400'
        assert (
            trade_request(ex, 'A', TRADE + 'amend-order', ref | {'newSz': '5'})['data'][0]['sCode']
            == '51503'
        )


def test_amend_duplicate_resolution_before_effects() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = ex.place_order(
            'A', PAIR, side='sell', price='100', size='5', client_id='first'
        ).order_id
        ref = {'instId': PAIR, 'ordId': oid}
        assert private_data(ex, 'A', ORDER, ref | {'clOrdId': 'different'})[0]['clOrdId'] == 'first'
        first = ref | {'newPx': '101', 'reqId': '1'}
        second = {'instId': PAIR, 'clOrdId': 'first', 'newSz': '6', 'reqId': '2'}
        previous = ex.store.sequence
        with pytest.raises(ExchangeError) as error:
            trade_request(ex, 'A', TRADE + 'amend-batch-orders', [first, second])
        assert error.value.code == '51512'
        assert ex.store.sequence == previous
        assert trade_request(ex, 'A', TRADE + 'amend-order', ref)['data'][0]['sCode'] == '51500'
        result = trade_request(ex, 'A', TRADE + 'amend-order', ref | {'newSz': '20'})['data'][0]
        assert (result['sCode'], result['subCode']) == ('51502', '1030')


def test_failed_items_cannot_echo_unrelated_keys() -> None:
    with Exchange() as ex:
        setup(ex)
        for action in ('order', 'cancel-order', 'amend-order'):
            for suffix in (action, action.replace('order', 'batch-orders')):
                path = TRADE + suffix
                bad = {'tag': 'bad', 'reqId': 'bad', 'invalid': 'bad'}
                result = trade_request(ex, 'A', path, [bad] if 'batch' in suffix else bad)
                row = result['data'][0]
                assert row['sCode'] != '0'
                assert set(row) == fields(REST['POST ' + path]['data']).keys()
        assert not ex.orders()


def test_rest_and_ws_exchange_one_order() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.credit('maker', 'BTC', '10')
        ex.create_account('buyer')
        ex.credit('buyer', 'USDT', '400')
        key = app.state.identity.new_key('maker', 'entry', trade=True)
        login(ws, key, ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        assert ws.receive_json()['event'] == 'subscribe'
        code = web.get('/api/v5/public/instruments?instType=SPOT').json()['data'][0]['instIdCode']
        coded: dict[str, Any] = {k: v for k, v in LIMIT.items() if k != 'instId'}
        coded['instIdCode'] = code
        for payload in (coded, coded | LIMIT):
            body = json.dumps(payload).encode()
            result = web.post(ORDER, content=body, headers=signed(key, 'POST', ORDER, body)).json()
            assert result['code'] != '0'
        for body in (LIMIT, coded | {'instIdCode': str(code)}, coded | {'instIdCode': True}):
            ws.send_json({'op': 'order', 'id': 'bad', 'args': [body]})
            assert ws.receive_json()['code'] != '0'
        assert not ex.orders()
        ws.send_json(
            {
                'op': 'order',
                'id': 'good',
                'args': [coded | {'instId': 'IGNORED', 'clOrdId': 'sell10'}],
            }
        )
        ack = ws.receive_json()
        assert ack['code'] == '0'
        oid = ack['data'][0]['ordId']
        assert ack['data'][0]['subCode'] == ''
        assert ws.receive_json()['data'][0]['state'] == 'live'
        ex.place_order('buyer', PAIR, side='buy', price='100', size='4')
        event = ws.receive_json()['data'][0]
        assert not check_row(WS[PRIVATE + ' channel orders'], event)
        assert event['state'] == 'partially_filled'
        assert event['fillSz'] == '4'
        assert event['execType'] == 'M'
        url = f'{ORDER}?instId={PAIR}&ordId={oid}'
        detail = web.get(url, headers=signed(key, 'GET', url)).json()['data'][0]
        assert not check_row(REST['GET ' + ORDER], detail)
        assert detail['tradeId'] == event['tradeId']
        assert 'execType' not in detail
        cancel = TRADE + 'cancel-order'
        raw = json.dumps({'instId': PAIR, 'ordId': oid, 'clOrdId': 'ignored'}).encode()
        receipt = web.post(cancel, content=raw, headers=signed(key, 'POST', cancel, raw)).json()
        assert receipt['data'][0]['clOrdId'] == 'sell10'
        end = ws.receive_json()['data'][0]
        assert end['cancelSource'] == '1'
        assert end['state'] == 'canceled'
        assert end['accFillSz'] == '4'
        assert end['fillSz'] == '0'
        assert ex.balance('maker', 'BTC').frozen == 0


def test_invalid_code_collision_and_mixed_ws_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('one')
        ex.credit('one', 'BTC', '10')
        key = app.state.identity.new_key('one', 'wire', trade=True)
        login(ws, key, ex.store.clock())
        code = web.get('/api/v5/public/instruments?instType=SPOT').json()['data'][0]['instIdCode']
        item = dict(LIMIT, instIdCode=code)
        ws.send_json({'op': 'batch-orders', 'id': 'one', 'args': [item, dict(item, instIdCode=0)]})
        result = ws.receive_json()
        assert result['code'] == '2'
        assert [r['sCode'] for r in result['data']] == ['0', '51001']
        oid = result['data'][0]['ordId']
        ref = {'instIdCode': code, 'ordId': oid}
        ws.send_json(
            {
                'op': 'batch-amend-orders',
                'id': 'two',
                'args': [dict(ref, newSz='2'), dict(ref, newPx='110')],
            }
        )
        assert ws.receive_json()['code'] == '51512'
        assert fmt(ex.orders()[0].size) == '10'
        monkeypatch.setattr('agory.trading.inst_id_code', lambda _: code)
        ws.send_json({'op': 'cancel-order', 'id': 'three', 'args': [ref]})
        assert ws.receive_json()['data'][0]['sCode'] == '51001'
        assert ex.orders()[0].id == oid


@pytest.mark.parametrize(
    ('op', 'status', 'code'),
    [
        ('batch-orders', 200, '51111'),
        ('amend-batch-orders', 400, '51501'),
        ('cancel-batch-orders', 400, '51406'),
    ],
)
def test_batch_count_limit(op: str, status: int, code: str) -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('one')
        key = app.state.identity.new_key('one', 'wire', trade=True)
        path = TRADE + op
        body = json.dumps([LIMIT] * 21).encode()
        res = web.post(path, content=body, headers=signed(key, 'POST', path, body))
        assert res.status_code == status
        assert res.json()['code'] == code
        assert not ex.orders()


def test_receipt_subcodes_and_lot_size() -> None:
    with Exchange() as ex:
        setup(ex)
        batch = [dict(LIMIT, sz='11'), dict(LIMIT, sz='0.015'), dict(LIMIT, sz='1')]
        rows = trade_request(ex, 'A', TRADE + 'batch-orders', batch)['data']
        assert [(item['sCode'], item['subCode']) for item in rows] == [
            ('51008', '1000'),
            ('51121', ''),
            ('0', ''),
        ]


@pytest.mark.parametrize(
    'op',
    [
        'order',
        'amend-order',
        'cancel-order',
        'batch-orders',
        'batch-amend-orders',
        'batch-cancel-orders',
    ],
)
def test_malformed_trade_uses_operation_ack_without_ledger_effects(op: str) -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('alice')
        login(ws, app.state.identity.new_key('alice', 'test', trade=True), ex.store.clock())
        before = ex.store.sequence
        for args in ([], [None], {}, [{}, 1]):
            start = ex.store.clock() * 1000
            ws.send_json({'op': op, 'id': 'Test123', 'args': args})
            reply = ws.receive_json()
            assert set(reply) == {'id', 'op', 'code', 'msg', 'data', 'inTime', 'outTime'}
            assert reply['id'] == 'Test123'
            assert reply['op'] == op
            assert reply['code'] == '60013'
            assert reply['data'] == []
            assert (
                start
                <= int(reply['inTime'])
                <= int(reply['outTime'])
                <= (ex.store.clock() + 1) * 1000
            )
        assert ex.store.sequence == before


def test_rest_batch_paths_are_not_websocket_actions() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('alice')
        ex.credit('alice', 'BTC', '25')
        login(ws, app.state.identity.new_key('alice', 'test', trade=True), ex.store.clock())
        code = web.get('/api/v5/public/instruments?instType=SPOT').json()['data'][0]['instIdCode']
        item = dict(LIMIT, instIdCode=code)
        item.pop('instId', None)
        ws.send_json({'id': 'p', 'op': 'batch-orders', 'args': [item, dict(item, px='109')]})
        placed = ws.receive_json()
        assert placed['code'] == '0'
        ids = [r['ordId'] for r in placed['data']]
        refs = [{'instIdCode': code, 'ordId': oid} for oid in ids]
        for wrong in ('amend-batch-orders', 'cancel-batch-orders'):
            before = ex.store.sequence
            ws.send_json(
                {
                    'id': 'x',
                    'op': wrong,
                    'args': [dict(r, newPx='102') for r in refs]
                    if wrong.startswith('amend')
                    else refs,
                }
            )
            err = ws.receive_json()
            assert err['event'] == 'error'
            assert err['code'] == '60019'
            assert err['id'] == 'x'
            assert ex.store.sequence == before
        for op in ('batch-amend-orders', 'batch-cancel-orders'):
            args = [dict(r, newPx='106') for r in refs] if 'amend' in op else refs
            ws.send_json({'id': 'r', 'op': op, 'args': args})
            ack = ws.receive_json()
            assert ack['op'] == op
            assert ack['code'] == '0'
            assert [row['ordId'] for row in ack['data']] == ids
            assert all(row['sCode'] == '0' for row in ack['data'])
            if 'amend' in op:
                assert [fmt(o.price) for o in ex.orders()] == ['106', '106']
        assert not ex.orders()
        assert not ex.balance('alice', 'BTC').frozen
        ws.send_json({'id': 'over', 'op': 'batch-orders', 'args': [item] * 33})
        result = ws.receive_json()
        assert result['op'] == 'batch-orders'
        assert result['code'] == '51111'
        assert result['data'] == []
        assert not ex.orders()


def test_invalid_ws_messages_do_not_receive_rest_json_errors() -> None:
    with TestClient(create_app()) as web, web.websocket_connect(PRIVATE) as ws:
        for raw in ('{', '{"op":"order","op":"order"}', '[]'):
            ws.send_text(raw)
            assert ws.receive_json()['code'] == '60012'
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
