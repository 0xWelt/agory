"""RPI opt-in timing across authenticated HTTP and WebSocket order paths."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agory.market import inst_id_code
from agory.models import fmt
from agory.server import create_app

from tests.test_private_http import LIMIT, ORDER, TRADE, signed
from tests.test_swap import SPOT
from tests.test_ws import login


if TYPE_CHECKING:
    from collections.abc import Generator

    from fastapi import FastAPI

type Key = dict[str, str]
CHANGE = TRADE + 'amend-order'
CANCEL = TRADE + 'cancel-order'
BATCH = TRADE + 'batch-orders'
WS = '/ws/v5/private'
CLIENT = {'instId': SPOT, 'clOrdId': 'delayed'}
SELL = dict(LIMIT, **CLIENT, rpiTakerAccess=True)
CODE = inst_id_code(SPOT)


def post(
    web: TestClient, key: Key, path: str, payload: object, *, expiry: int = 0
) -> dict[str, Any]:
    raw = json.dumps(payload).encode()
    headers = signed(key, 'POST', path, raw)
    if expiry:
        headers['expTime'] = str(expiry)
    return web.post(path, headers=headers, content=raw).json()


def setup(app: FastAPI) -> tuple[Key, Key]:
    ex = app.state.exchange
    for who in ('A', 'B'):
        ex.create_account(who)
        ex.credit(who, 'USDT', '10000')
        ex.credit(who, 'BTC', '100')
    ex.configure_rpi(SPOT, ('B',), delay_ms=20)
    return (
        app.state.identity.new_key('A', 'a', trade=True),
        app.state.identity.new_key('B', 'b', trade=True),
    )


@contextmanager
def paused() -> Generator[tuple[Event, Event]]:
    entered, resume = Event(), Event()

    async def delay(seconds: float) -> None:
        assert seconds == 0.02
        entered.set()
        assert await asyncio.to_thread(resume.wait, 5)

    with patch('agory.speed.sleep', delay):
        try:
            yield entered, resume
        finally:
            resume.set()


def test_other_requests_can_cross_a_delayed_post_only_without_blocking_the_writer():
    app = create_app()
    with TestClient(app) as web, ThreadPoolExecutor(1) as pool:
        a, b = setup(app)
        ex = app.state.exchange
        with paused() as (entered, resume):
            job = pool.submit(post, web, a, ORDER, dict(SELL, ordType='post_only'))
            assert entered.wait(3)
            assert not ex.orders('A')
            ex.add_spot('ETH-USDT')
            other = dict(LIMIT, clOrdId='delayed', instId='ETH-USDT', side='buy')
            assert post(web, a, ORDER, other)['data'][0]['sCode'] == '51016'
            assert post(web, a, CHANGE, dict(CLIENT, newPx='102'))['data'][0]['sCode'] == '54047'
            assert post(web, a, CANCEL, CLIENT)['data'][0]['sCode'] == '54048'
            assert post(web, a, ORDER, dict(LIMIT, **CLIENT))['data'][0]['sCode'] == '51016'
            assert post(web, b, ORDER, dict(LIMIT, **CLIENT, side='buy'))['code'] == '0'
            resume.set()
            reply = job.result(timeout=3)
        assert reply['code'] == '0'
        order = ex.get_order('A', reply['data'][0]['ordId'])
        assert order.reason == 'post_only'
        assert order.state == 'canceled'
        assert not app.state.speed.keys
        assert not app.state.speed.used


def test_ws_can_cancel_while_awaiting_a_receipt_and_http_cannot_bypass_by_alias():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(WS) as ws:
        a, _ = setup(app)
        ex = app.state.exchange
        oid = post(web, a, ORDER, dict(LIMIT, **CLIENT))['data'][0]['ordId']
        login(ws, a, ex.store.clock())
        with paused() as (entered, resume):
            change = {'instIdCode': CODE, 'ordId': oid, 'newPx': '101', 'rpiTakerAccess': True}
            ws.send_json({'id': 'change', 'op': 'amend-order', 'args': [change]})
            assert entered.wait(3)
            assert post(web, a, CANCEL, CLIENT)['data'][0]['sCode'] == '54048'
            assert post(web, a, CHANGE, dict(CLIENT, newPx='99'))['data'][0]['sCode'] == '54047'
            ws.send_json(
                {'id': 'cancel', 'op': 'cancel-order', 'args': [{'instIdCode': CODE, 'ordId': oid}]}
            )
            conflict = ws.receive_json()
            assert (conflict['id'], conflict['data'][0]['sCode']) == ('cancel', '54048')
            assert fmt(ex.get_order('A', oid).price) == '100'
            resume.set()
            response = ws.receive_json()
            assert (response['id'], response['code']) == ('change', '0')
        assert fmt(ex.get_order('A', oid).price) == '101'
        assert post(web, a, CANCEL, CLIENT)['code'] == '0'
        assert not ex.orders('A')


def test_batch_replies_keep_row_order_and_capacity_is_reusable():
    app = create_app()
    with TestClient(app) as web, ThreadPoolExecutor(1) as pool:
        a, _ = setup(app)
        app.state.speed.capacity = 1
        with paused() as (entered, resume):
            payload = [SELL, dict(LIMIT, clOrdId='now'), dict(SELL, clOrdId='overflow')]
            job = pool.submit(post, web, a, BATCH, payload)
            assert entered.wait(3)
            assert [o.client_id for o in app.state.exchange.orders('A')] == ['now']
            assert not job.done()
            resume.set()
            result = job.result(timeout=3)
        assert result['code'] == '2'
        assert [r['sCode'] for r in result['data']] == ['0', '0', '54049']
        assert [r['clOrdId'] for r in result['data']] == ['delayed', 'now', 'overflow']
        assert post(web, a, ORDER, dict(SELL, clOrdId='overflow'))['code'] == '0'
        assert not app.state.speed.used


@pytest.mark.parametrize('revoke', [True, False])
def test_recheck_deadline_and_revocation_before_matching(revoke: bool):
    app = create_app()
    with TestClient(app) as web, ThreadPoolExecutor(1) as pool:
        a, _ = setup(app)
        ex = app.state.exchange
        with paused() as (entered, resume):
            cutoff = ex.store.clock() + 2000
            job = pool.submit(post, web, a, ORDER, SELL, expiry=cutoff)
            assert entered.wait(3)
            if revoke:
                app.state.identity.revoke('A', a['apiKey'])
            else:
                ex.store.clock = lambda: cutoff + 1
            resume.set()
            result = job.result(timeout=3)
        assert result['code'] == ('50119' if revoke else '50037')
        assert result['data'] == []
        assert not ex.orders('A')
        assert not app.state.speed.keys
        assert not app.state.speed.used


def test_both_rest_and_ws_delayed_rows_recheck_counterparty_and_report_in_input_order():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(WS) as ws:
        a, b = setup(app)
        ex = app.state.exchange
        login(ws, a, ex.store.clock())
        row = {
            'instIdCode': CODE,
            'tdMode': 'cash',
            'ordType': 'limit',
            'side': 'buy',
            'px': '101',
            'sz': '1',
        }
        with paused() as (entered, resume):
            ws.send_json(
                {
                    'id': 'mixed',
                    'op': 'batch-orders',
                    'args': [
                        dict(row, clOrdId='later', rpiTakerAccess=True),
                        dict(row, clOrdId='early', px='98'),
                    ],
                }
            )
            assert entered.wait(3)
            assert [o.client_id for o in ex.orders('A')] == ['early']
            receipt = post(web, b, ORDER, dict(LIMIT, ordType='rpi'))
            assert receipt['code'] == '0'
            resume.set()
            result = ws.receive_json()
            assert result['code'] == '0'
            assert result['id'] == 'mixed'
            assert [r['clOrdId'] for r in result['data']] == ['later', 'early']
            assert int(result['data'][0]['ordId']) > int(result['data'][1]['ordId'])
            assert ex.fills('A')[0].rpi
            assert int(result['outTime']) >= int(result['inTime'])


def test_delayed_amendment_does_not_restore_a_filled_order():
    app = create_app()
    with TestClient(app) as web, ThreadPoolExecutor(1) as pool:
        a, b = setup(app)
        ex = app.state.exchange
        oid = post(web, a, ORDER, dict(LIMIT, **CLIENT))['data'][0]['ordId']
        with paused() as (entered, resume):
            job = pool.submit(post, web, a, CHANGE, dict(CLIENT, newPx='101', rpiTakerAccess=True))
            assert entered.wait(3)
            assert post(web, b, ORDER, dict(LIMIT, side='buy'))['code'] == '0'
            resume.set()
            reply = job.result(timeout=3)
        assert reply['code'] == '1'
        assert not ex.orders('A')
        assert ex.get_order('A', oid).state == 'filled'
        assert not app.state.speed.used
        assert post(web, a, ORDER, dict(LIMIT, **CLIENT))['code'] == '0'


def test_ineligible_account_is_not_queued_and_disabled_delay_preserves_matching():
    app = create_app()
    with TestClient(app) as web:
        a, _ = setup(app)
        ex = app.state.exchange
        ex.configure_rpi(SPOT, ('B',), excluded=('A',), delay_ms=20)
        with patch('agory.speed.sleep') as sleeper:
            assert post(web, a, ORDER, SELL)['data'][0]['sCode'] == '54046'
            ex.configure_rpi(SPOT, ('B',), delay_ms=0)
            assert post(web, a, ORDER, SELL)['code'] == '0'
            sleeper.assert_not_called()
