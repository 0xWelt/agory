"""Only authorized demo instances can alter an account's simulated assets."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, cli
from agory.demo import PATH, DemoQuota, adjust
from agory.history import DAY
from agory.ledger import ISSUER
from agory.models import UNIT, Balance
from agory.server import create_app
from agory.swap import MAX_AGE
from agory.trading import private_data

from tests.test_private_http import signed
from tests.test_swap import SPOT, Clock, setup, spot, trade
from tests.test_ws import PRIVATE, login, subscribed


if TYPE_CHECKING:
    from pathlib import Path


def body(kind: str = 'increase', **values: str) -> dict[str, Any]:
    return {
        'type': kind,
        'adjustments': [{'ccy': key, 'amt': value} for key, value in values.items()],
    }


def post(
    web: TestClient, key: dict[str, str], payload: object, mode: str = '1'
) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(payload).encode()
    headers = signed(key, 'POST', PATH, raw)
    if mode:
        headers['x-simulated-trading'] = mode
    reply = web.post(PATH, content=raw, headers=headers)
    return reply.status_code, reply.json()


def test_demo_is_explicit_and_trade_key_required(monkeypatch: pytest.MonkeyPatch):
    app = create_app()
    with TestClient(app) as web:
        assert not app.state.demo_adjustments
        app.state.exchange.create_account('a')
        user = app.state.identity.new_key('a', 'trader', trade=True)
        status, err = post(web, user, body(BTC='0.5'))
        assert (status, err['code']) == (401, '50101')
        assert not app.state.exchange.balance('a', 'BTC').total
    launch = Mock()
    monkeypatch.setattr(cli.uvicorn, 'run', launch)
    monkeypatch.setattr('sys.argv', ['agory', 'serve', '--demo-adjustments', '--db', ':memory:'])
    cli.main()
    app = launch.call_args.args[0]
    with TestClient(app) as web:
        ex = app.state.exchange
        auth = app.state.identity
        ex.create_account('a')
        ex.credit('a', 'BTC', '1')
        ex.credit('a', 'USDT', '10000')
        trader = auth.new_key('a', 'operator', trade=True)
        readonly = auth.new_key('a', 'reader', trade=False)
        p = body(BTC='0.5', USDT='3000')
        seq = ex.store.sequence
        assert web.post(PATH, json=p).status_code == 401
        for header in ['', '0', 'true']:
            status, err = post(web, trader, p, header)
            assert (status, err['code']) == (401, '50101')
        assert post(web, readonly, p)[1]['code'] == '50120'
        assert ex.store.sequence == seq
        assert post(web, trader, p) == (
            200,
            {
                'code': '0',
                'msg': '',
                'data': [
                    {
                        'remainCnt': '2',
                        'totalCnt': '3',
                        'details': [
                            {'ccy': 'BTC', 'amt': '0.5', 'bal': '1.5'},
                            {'ccy': 'USDT', 'amt': '3000', 'bal': '13000'},
                        ],
                    }
                ],
            },
        )


def test_utc_limits_survive_replay_clock_rewind_and_different_accounts(tmp_path: Path):
    db = tmp_path / 'demo.sqlite'
    clock = Clock(2 * DAY - 1)
    with Exchange(db, clock=clock) as ex:
        ex.create_account('a')
        ex.create_account('b')
        for remaining in ('2', '1', '0'):
            result = adjust(ex, 'a', body(BTC='1', ETH='1', USDT='5000', OKB='100'))
            assert result['remainCnt'] == remaining
        assert adjust(ex, 'b', body(OKB='0.00000001'))['remainCnt'] == '2'
        assert adjust(ex, 'a', body('reduce', USDT='15000', BTC='2'))['remainCnt'] == '0'
        assert ex.balance('a', 'USDT').total == 0
        assert ex.balance('a', 'BTC').total == UNIT
        for ccy in ('BTC', 'ETH', 'USDT', 'OKB'):
            assert sum(b.total for b in ex.store.records(Balance) if b.currency == ccy) == 0
        assert ex.balance(ISSUER, 'OKB').total == -300 * UNIT - 1
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        for day in (1, 2, 1):
            clock.time = (day + 1) * DAY - 1
            if day == 2:
                assert adjust(ex, 'a', body(ETH='0.1'))['remainCnt'] == '2'
            else:
                with pytest.raises(ExchangeError) as quota:
                    adjust(ex, 'a', body(ETH='0.1'))
                assert quota.value.code == '59691'


def test_batch_failure_preserves_balances_orders_and_quota():
    with Exchange() as ex:
        ex.add_spot(SPOT)
        ex.create_account('a')
        adjust(ex, 'a', body(USDT='50', BTC='1'))
        order = ex.place_order('a', SPOT, side='sell', size='0.8', price='100')
        seq = ex.store.sequence
        for amount, code in [('1.00000001', '59692'), ('0.20000001', '59693')]:
            with pytest.raises(ExchangeError) as caught:
                adjust(ex, 'a', body('reduce', USDT='20', BTC=amount))
            assert caught.value.code == code
            assert ex.balance('a', 'USDT').total == 50 * UNIT
            assert ex.store.sequence == seq
        result = adjust(ex, 'a', body('reduce', BTC='0.2'))
        assert result['details'] == [{'ccy': 'BTC', 'amt': '0.2', 'bal': '0.8'}]
        assert ex.balance('a', 'BTC').frozen == 80_000_000
        assert ex.get_order('a', order.order_id).state == 'live'
        ex.cancel_order('a', order.order_id)
        assert adjust(ex, 'a', body('reduce', BTC='0.8'))['remainCnt'] == '2'
        assert not private_data(ex, 'a', '/api/v5/account/bills', {})
        assert ex.store.records(DemoQuota, owner='a') == [DemoQuota(1)]


def test_cross_loss_and_expired_marks_limit_reduction():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode='cross')
        spot(ex, '90')
        assert ex.balance('a', 'USDT').available == 9900 * UNIT
        with pytest.raises(ExchangeError) as loss:
            adjust(ex, 'a', body('reduce', USDT='9896'))
        assert loss.value.code == '59693'
        assert adjust(ex, 'a', body('reduce', USDT='9895'))['remainCnt'] == '3'
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError) as stale:
            adjust(ex, 'a', body('reduce', USDT='1'))
        assert stale.value.code == '59693'
        assert adjust(ex, 'a', body(USDT='5000'))['remainCnt'] == '2'


@pytest.mark.parametrize(
    'p',
    [
        [],
        {},
        body(),
        body('deposit', OKB='1'),
        body(BTC='1') | {'account': 'b'},
        {'type': 'increase', 'adjustments': [{'ccy': 'BTC', 'amt': '1', 'type': 'reduce'}]},
        body(BTC='-0.1'),
        body(USDT='5000.00000001'),
        body(BTC='1.00000001'),
        body(ETH='0.000000001'),
        body(OKB='101'),
        body(USDC='1'),
        {'type': 'increase', 'adjustments': [True]},
        {'type': 'reduce', 'adjustments': [{'ccy': 'BTC', 'amt': 0.1}]},
        {'type': 'increase', 'adjustments': [{'ccy': 'BTC', 'amt': '0.5'}] * 2},
    ],
)
def test_invalid_currency_and_amount_do_not_spend_the_quota(p: object):
    with Exchange() as ex:
        ex.create_account('a')
        seq = ex.store.sequence
        with pytest.raises(ExchangeError):
            adjust(ex, 'a', p)
        assert ex.store.sequence == seq
        assert adjust(ex, 'a', body(BTC='0', OKB='100'))['remainCnt'] == '2'


def test_concurrent_writers_share_the_limit_and_account_socket():
    app = create_app(demo_adjustments=True)
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '1')
        auth = app.state.identity
        keys = [auth.new_key('a', f'key{i}', trade=True) for i in range(6)]
        login(ws, keys[0], ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [{'channel': 'account', 'ccy': 'BTC'}]})
        subscribed(ws)
        assert ws.receive_json()['data'][0]['details'][0]['cashBal'] == '1'
        with ThreadPoolExecutor(max_workers=6) as pool:
            pending = [pool.submit(post, web, k, body(BTC='1')) for k in keys]
            results = [f.result(timeout=5) for f in pending]
        assert all(status == 200 for status, _ in results)
        assert sorted(r['code'] for _, r in results) == ['0'] * 3 + ['59691'] * 3
        assert ex.balance('a', 'BTC').total == 4 * UNIT
        last = ''
        for _ in range(3):
            last = ws.receive_json()['data'][0]['details'][0]['cashBal']
            if last == '4':
                break
        assert last == '4'
        for _ in range(5):
            assert post(web, keys[0], body('reduce', BTC='0.1'))[1]['data'][0]['remainCnt'] == '0'


def test_quota_persistence_failure_reverts_both_sides_and_all_assets():
    with Exchange() as ex:
        ex.create_account('a')
        seq = ex.store.sequence
        ex.store.db.execute("""CREATE TEMP TRIGGER fail_quota BEFORE INSERT ON events
            WHEN NEW.kind='DemoQuota' BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        with pytest.raises(sqlite3.IntegrityError, match='interrupted'):
            adjust(ex, 'a', body(BTC='1', USDT='5000'))
        assert ex.store.sequence == seq
        assert not ex.store.records(Balance)
        assert not ex.store.records(DemoQuota)
