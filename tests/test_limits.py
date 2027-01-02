"""Independent v5 per-operation budgets and cross-transport quota boundaries."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.limits import RULES, Limits
from agory.market import inst_id_code
from agory.server import create_app

from tests.okx import REST
from tests.test_private_http import BAL, LIMIT, ORDER, TRADE, signed
from tests.test_swap import SPOT, SYM, Clock
from tests.test_ws import PRIVATE, login


# The demo ledger atomically counts successful increases per UTC day (R104).
DAILY = {'POST /api/v5/account/demo-adjust-balance'}

# R01-R103 and R105 in the external reference, checked against each endpoint's rate block.
GROUPS = {
    2: 'R72 R90 R91',
    6: 'R71 R74 R78 R79 R85',
    1: 'R33 R56 R57 R75 R76 R81 R83 R84 R86 R87 R88 R89 R102',
    5: 'R03 R04 R05 R12 R42 R62 R63 R64 R65 R92 R93 R94 R96 R97 R98 R99 R100 R101',
    10: 'R01 R02 R10 R11 R14 R17 R26 R27 R29 R32 R35 R60 R66 R70 R73 R95 R103',
    20: 'R06 R07 R08 R09 R16 R18 R19 R20 R21 R22 R23 R24 R28 R30 R31 R38 R40 R41 R48 R50 R51 R52 R53 R54 R55 R58 R59 R61 R67 R68 R69 R77 R80 R82 R105',
    40: 'R13 R15 R37',
    60: 'R34 R36 R39 R44 R47 R49',
    100: 'R25',
    300: 'R43 R45 R46',
}
CAPS = {name: cap for cap, names in GROUPS.items() for name in names.split()}


def test_limits_inventory() -> None:
    assert RULES.keys().isdisjoint(DAILY)
    assert RULES.keys() | DAILY == REST.keys()
    assert set(CAPS) == {item['id'] for name, item in REST.items() if name not in DAILY}


def post(web: TestClient, key: dict[str, str], target: str, body: object) -> dict[str, Any]:
    raw = json.dumps(body).encode()
    response = web.post(target, content=raw, headers=signed(key, 'POST', target, raw))
    return response.json()


def get(web: TestClient, key: dict[str, str], target: str) -> dict[str, Any]:
    return web.get(target, headers=signed(key, 'GET', target)).json()


def test_balance_shares_keys_not_accounts_and_recovers_at_exact_boundary() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        clock = Clock()
        app.state.limits.clock = clock
        auth = app.state.identity
        for owner in ('a', 'b'):
            ex.create_account(owner)
        a = auth.new_key('a', 'x', trade=True)
        other = auth.new_key('a', 'y', trade=False)
        b = auth.new_key('b', 'z', trade=True)
        for _ in range(9):
            assert get(web, a, BAL)['code'] == '0'
        assert get(web, other, BAL + '?ccy=BTC')['code'] == '0'
        assert get(web, a, BAL)['code'] == '50011'
        assert get(web, b, BAL)['code'] == '0'
        assert get(web, a, '/api/v5/account/config')['code'] == '0'
        clock.time += 1999
        assert get(web, a, BAL)['code'] == '50011'
        clock.time += 1
        assert get(web, a, BAL)['code'] == '0'


def test_public_limits_are_ip_and_operation_specific() -> None:
    app = create_app()
    path = '/api/v5/public/time'
    with TestClient(app, client=('192.0.2.1', 1)) as web:
        app.state.limits.clock = Clock()
        for _ in range(10):
            assert web.get(path).json()['code'] == '0'
        assert web.get(path).json()['code'] == '50011'
        assert web.get('/api/v5/market/ticker?instId=BTC-USDT').json()['code'] == '0'
        other = TestClient(app, client=('192.0.2.2', 1))
        try:
            assert other.get(path).json()['code'] == '0'
        finally:
            other.close()


def test_one_order_batches_share_single_quota_across_rest_and_ws() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        app.state.limits.clock = Clock()
        ex.add_spot('ETH-USDT')
        ex.create_account('alice')
        ex.credit('alice', 'BTC', '1000')
        ex.credit('alice', 'ETH', '100')
        auth = app.state.identity
        key = auth.new_key('alice', 'http', trade=True)
        login(ws, auth.new_key('alice', 'ws', trade=True), ex.store.clock())
        for _ in range(59):
            assert post(web, key, ORDER, LIMIT)['code'] == '0'
        code = inst_id_code(SPOT)
        item: dict[str, Any] = dict(LIMIT)
        del item['instId']
        item['instIdCode'] = code
        ws.send_json({'op': 'batch-orders', 'id': 'b', 'args': [item]})
        placed = ws.receive_json()
        assert placed['code'] == '0'
        oid = placed['data'][0]['ordId']
        before = ex.store.sequence
        assert post(web, key, ORDER, LIMIT)['code'] == '50011'
        assert post(web, key, TRADE + 'batch-orders', [LIMIT])['code'] == '50011'
        ws.send_json({'op': 'order', 'id': 'o', 'args': [item]})
        blocked = ws.receive_json()
        assert blocked['op'] == 'order'
        assert blocked['code'] == '50011'
        assert ex.store.sequence == before
        assert get(web, key, ORDER + '?instId=BTC-USDT&ordId=' + oid)['code'] == '0'
        assert post(web, key, ORDER, dict(LIMIT, instId='ETH-USDT'))['code'] == '0'
        ws.send_json(
            {
                'op': 'batch-amend-orders',
                'id': 'a',
                'args': [{'instIdCode': code, 'ordId': oid, 'newPx': '105'}],
            }
        )
        assert ws.receive_json()['code'] == '0'
        assert post(web, key, TRADE + 'cancel-order', {'instId': SPOT, 'ordId': oid})['code'] == '0'
        assert ex.get_order('alice', oid).state == 'canceled'


@pytest.mark.parametrize('operation', sorted(REST.keys() - DAILY))
def test_each_rule_at_last_allowed_first_denied_and_recovery(operation: str) -> None:
    n = int(REST[operation]['id'][1:])
    cap = CAPS[REST[operation]['id']]
    span = {
        3: 1000,
        33: 5000,
        56: 1000,
        57: 1000,
        71: 1000,
        72: 1000,
        73: 1000,
        74: 1000,
        75: 1000,
        76: 1000,
        81: 1000,
        83: 1000,
        84: 1000,
        85: 1000,
        86: 1000,
        87: 1000,
        88: 1000,
        89: 1000,
        102: 10000,
    }.get(n, 2000)
    clock = Clock()
    limits = Limits(clock)
    with Exchange() as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SYM)
        actor = '192.0.2.1' if 13 <= n <= 33 or 59 <= n <= 61 or 91 <= n <= 100 else 'alice'

        def charge(symbol: str = SPOT, kind: str = 'SPOT', principal: str = actor) -> None:
            params = {'instId': symbol, 'instType': kind}
            limits.admit(
                ex, operation, principal, [params] * 2 if cap == 300 or n == 51 else params
            )

        count = cap // 2 if cap == 300 or n == 51 else cap
        for _ in range(count - 1):
            charge()
        charge()
        with pytest.raises(ExchangeError) as error:
            charge()
        assert error.value.code == ('58102' if n == 72 else '50011')
        charge(principal='other')
        if n in (6, 28):
            charge(kind='SWAP')
        elif n in (26, 27, 29, 30, 36, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 94, 95, 98, 99, 100):
            charge(symbol=SYM)
        else:
            with pytest.raises(ExchangeError):
                charge(symbol=SYM, kind='SWAP')
        clock.time += span - 1
        with pytest.raises(ExchangeError):
            charge()
        clock.time += 1
        charge()


def test_batch_units_split_by_instrument_and_rejection_does_not_consume_other_quotas() -> None:
    clock = Clock()
    limits = Limits(clock)
    with Exchange() as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SYM)
        spot = {'instId': SPOT}
        swap = {'instId': SYM}
        ws_spot = {'instIdCode': inst_id_code(SPOT)}
        path = 'POST ' + TRADE + 'batch-orders'
        for _ in range(14):
            limits.admit(ex, path, 'a', [spot] * 20)
        limits.admit(ex, path, 'a', [spot] * 19)
        with pytest.raises(ExchangeError):
            limits.admit(ex, path, 'a', [ws_spot] * 2, websocket=True)
        limits.admit(ex, path, 'a', [spot, swap])
        with pytest.raises(ExchangeError):
            limits.admit(ex, path, 'a', [spot, swap])
        for _ in range(14):
            limits.admit(ex, path, 'a', [swap] * 20)
        limits.admit(ex, path, 'a', [swap] * 19)
        limits.admit(ex, path, 'a', [spot])
        limits.admit(ex, 'POST ' + ORDER, 'a', spot)


def test_global_new_and_amend_orders_share_capacity_cancellation_survives() -> None:
    clock = Clock()
    limits = Limits(clock)
    with Exchange() as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SYM)
        place = 'POST ' + TRADE + 'batch-orders'
        amend = 'POST ' + TRADE + 'amend-batch-orders'
        for action, inst, iterations in (
            (place, SPOT, 15),
            (place, SYM, 15),
            (amend, SPOT, 15),
            (amend, SYM, 5),
        ):
            for _ in range(iterations):
                limits.admit(ex, action, 'a', [{'instId': inst}] * 20)
        for action in ('order', 'amend-order'):
            with pytest.raises(ExchangeError) as error:
                limits.admit(
                    ex,
                    'POST ' + TRADE + action,
                    'a',
                    {'instIdCode': inst_id_code(SPOT)},
                    websocket=True,
                )
            assert error.value.code == '50061'
        limits.admit(ex, 'POST ' + TRADE + 'cancel-order', 'a', {'instId': SPOT})
        limits.admit(ex, 'POST ' + TRADE + 'close-position', 'a', {'instId': SYM})
        limits.admit(ex, place, 'b', [{'instId': SPOT}] * 2)
        clock.time += 2000
        limits.admit(ex, place, 'a', [{'instId': SPOT}] * 2)


def test_thousand_admitted_signed_orders_then_cancel_and_resume() -> None:
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.add_spot('ETH-USDT')
        clock = Clock()
        app.state.limits.clock = clock
        ex.create_account('alice')
        for coin in ('BTC', 'ETH'):
            ex.credit('alice', coin, '10')
        key = app.state.identity.new_key('alice', 'batch', trade=True)
        login(ws, key, ex.store.clock())
        ids: dict[str, list[str]] = {}
        for symbol in (SPOT, 'ETH-USDT'):
            ids[symbol] = []
            items = [dict(LIMIT, sz='0.01', instId=symbol)] * 20
            for _ in range(15):
                result = post(web, key, TRADE + 'batch-orders', items)
                assert result['code'] == '0'
                ids[symbol].extend(row['ordId'] for row in result['data'])
            assert len(set(ids[symbol])) == 300
            assert post(web, key, TRADE + 'batch-orders', items[:2])['code'] == '50011'
        for symbol, count in ((SPOT, 300), ('ETH-USDT', 100)):
            code = inst_id_code(symbol)
            for offset in range(0, count, 20):
                amendments = [
                    {'instIdCode': code, 'ordId': oid, 'newPx': '101'}
                    for oid in ids[symbol][offset : offset + 20]
                ]
                ws.send_json(
                    {'op': 'batch-amend-orders', 'id': 'a' + str(offset), 'args': amendments}
                )
                assert ws.receive_json()['code'] == '0'
        before = ex.store.sequence
        one = dict(LIMIT, sz='0.01')
        assert post(web, key, ORDER, one)['code'] == '50061'
        ref = {'instIdCode': inst_id_code(SPOT), 'ordId': ids[SPOT][0]}
        ws.send_json({'op': 'amend-order', 'id': 'am', 'args': [dict(ref, newPx='102')]})
        assert ws.receive_json()['code'] == '50061'
        assert ex.store.sequence == before
        assert len(ex.orders()) == 600
        ws.send_json({'op': 'batch-cancel-orders', 'id': 'can', 'args': [ref]})
        assert ws.receive_json()['code'] == '0'
        assert len(ex.orders()) == 599
        clock.time += 2000
        assert post(web, key, ORDER, one)['code'] == '0'
        assert len(ex.orders()) == 600


def test_sliding_window_expires_only_the_oldest_call_and_prunes_dormant_ips() -> None:
    clock = Clock()
    limits = Limits(clock)
    path = 'GET /api/v5/public/time'
    with Exchange() as ex:
        limits.admit(ex, path, 'a', {})
        clock.time += 500
        for _ in range(9):
            limits.admit(ex, path, 'a', {})
        clock.time += 1500
        limits.admit(ex, path, 'a', {})
        with pytest.raises(ExchangeError):
            limits.admit(ex, path, 'a', {})
        clock.time += 3000
        limits.admit(ex, path, 'b', {})
        assert {key[1] for key in limits.windows} == {'b'}
