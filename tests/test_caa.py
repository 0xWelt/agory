"""Account and order-tag CAA coverage on a controllable exchange clock."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, caa
from agory.models import fixed
from agory.risk import RiskDriver
from agory.server import create_app
from agory.trading import order_row, trade_request

from tests.test_algo import detail, place
from tests.test_limits import post
from tests.test_swap import SPOT, SYM, Clock, check, setup, trade
from tests.test_ws import ORDERS, PRIVATE, login, subscribed


if TYPE_CHECKING:
    from pathlib import Path

    from agory.book import Order


def arm(ex: Exchange, seconds: int = 10, tag: str = '', owner: str = 'a') -> dict[str, str]:
    body = {'timeOut': str(seconds)}
    if tag:
        body['tag'] = tag
    return trade_request(ex, owner, caa.PATH, body)['data'][0]


def bid(ex: Exchange, tag: str = '', owner: str = 'a', symbol: str = SPOT) -> str:
    mode = 'isolated' if symbol == SYM else 'cash'
    return ex.place_order(
        owner, symbol, side='buy', size='2', price='91', tag=tag, mode=mode
    ).order_id


def test_tag_deadline_wakes_idle_exchange_releases_unfilled_and_leaves_position():
    clock = Clock(1587971400123)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        driver = RiskDriver(ex)
        driver.step()
        oid = bid(ex, 'Market1')
        ex.place_order('seller', SPOT, side='sell', size='1', price='91')
        hedge = bid(ex, 'Market1', symbol=SYM)
        other = bid(ex, 'market1')
        untagged = bid(ex)
        foreign = bid(ex, 'Market1', owner='b')
        parent = place(ex, tag='Market1')
        assert arm(ex, 60, 'Market1') == {
            'ts': '1587971400',
            'triggerTime': '1587971460',
            'tag': 'Market1',
        }
        driver.step()
        clock.time += 59999
        driver.step()
        assert ex.get_order('a', oid).state == 'partially_filled'
        clock.time += 1
        driver.step()
        for key in (oid, hedge):
            row = order_row(ex, ex.get_order('a', key))
            assert row['state'] == 'canceled'
            assert row['cancelSource'] == '20'
            assert row['cancelSourceReason'] == 'Cancel all after triggered'
        assert ex.get_order('a', oid).filled == fixed('1')
        assert ex.get_order('b', foreign).active
        assert {o.id for o in ex.orders('a')} == {other, untagged}
        assert ex.positions('a')[0].size == fixed('1')
        assert detail(ex, parent)['state'] == 'live'
        assert not caa.active(ex)
        check(ex)


def test_renew_disable_and_global_overlap_never_repeat():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        tagged = bid(ex, 'aa')
        bid(ex)
        arm(ex, tag='aa')
        arm(ex, owner='b')
        clock.time += 9000
        arm(ex, tag='aa')
        assert arm(ex, 0, owner='b') == {'tag': '', 'triggerTime': '0', 'ts': '10'}
        bid(ex, owner='b')
        clock.time += 1000
        ex.tick()
        assert ex.get_order('a', tagged).active
        arm(ex, tag='aa')
        arm(ex)
        clock.time += 10000
        ex.tick()
        assert not ex.orders('a')
        assert len(ex.orders('b')) == 1
        assert ex.balance('a', 'USDT').frozen == 0
        assert not caa.active(ex)
        new = bid(ex, 'aa')
        clock.time += 10000
        ex.tick()
        assert ex.get_order('a', new).active
        check(ex)


def test_late_renewal_and_restart_preserve_exact_scope(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'timers.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        old = bid(ex, 'x')
        arm(ex, tag='x')
        clock.time += 10001
        newer = bid(ex, 'x')
        arm(ex, tag='x')
        assert not ex.get_order('a', old).active
        assert ex.get_order('a', newer).active
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        driver = RiskDriver(ex)
        driver.step()
        assert ex.get_order('a', newer).active
        assert driver.due == clock.time + 10000
    clock.time += 10000
    with Exchange(db, clock=clock) as ex:
        RiskDriver(ex).step()
        assert not ex.orders('a')
        ex.store.rebuild()
        assert not caa.active(ex)
        check(ex)


def test_live_tag_limit_ignores_renewed_disabled_and_expired_entries():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for i in range(20):
            arm(ex, tag=str(i))
        arm(ex, tag='0')
        arm(ex, 120)
        arm(ex, tag='X', owner='b')
        with pytest.raises(ExchangeError) as rejected:
            arm(ex, tag='X')
        assert rejected.value.code == '51071'
        arm(ex, 0, '0')
        arm(ex, tag='X')
        assert len(caa.active(ex, 'a')) == 21
        clock.time += 10000
        arm(ex, tag='Y')
        assert {t.tag for t in caa.active(ex, 'a')} == {'', 'Y'}


@pytest.mark.parametrize(
    'body',
    [
        [],
        {},
        {'timeOut': '10', 'scope': 'all'},
        {'timeOut': 10},
        {'timeOut': False},
        *[{'timeOut': v} for v in ('-1', '1', '9', '010', '121', '10.5', '\uff10\uff10', '100\n')],
        *[{'timeOut': '10', 'tag': v} for v in ('', 'a-b', 'a' * 17, '交易', None, 2)],
    ],
)
def test_invalid_caa_does_not_replace_timer(body: object):
    with Exchange() as ex:
        ex.create_account('a')
        arm(ex)
        before = ex.store.sequence
        with pytest.raises(ExchangeError) as error:
            trade_request(ex, 'a', caa.PATH, body)
        assert error.value.code == '51000'
        assert ex.store.sequence == before


def test_signed_trading_permission_uid_tag_cap_and_private_stream():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'USDT', '1000')
        auth = app.state.identity
        key = auth.new_key('a', 'trade', trade=True)
        other = auth.new_key('a', 'other', trade=True)
        read = auth.new_key('a', 'read', trade=False)
        login(ws, key, ex.store.clock())
        ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
        subscribed(ws)
        oid = bid(ex, 'A')
        assert ws.receive_json()['data'][0]['state'] == 'live'
        start = Clock(ex.store.clock())
        ex.store.clock = start
        limits = Clock()
        app.state.limits.clock = limits
        body = {'tag': 'A', 'timeOut': '10'}
        assert post(web, read, caa.PATH, body)['code'] == '50120'
        result = post(web, key, caa.PATH, body)
        assert set(result) == {'code', 'msg', 'data'}
        assert result['code'] == '0'
        assert post(web, other, caa.PATH, body)['code'] == '50011'
        assert post(web, other, caa.PATH, dict(body, tag='a'))['code'] == '0'
        assert post(web, key, caa.PATH, {'timeOut': '0'})['code'] == '0'
        limits.time += 1000
        assert post(web, other, caa.PATH, body)['code'] == '0'
        start.time += 10000
        ex.tick()
        data = ws.receive_json()['data'][0]
        assert (data['ordId'], data['state'], data['cancelSource']) == (oid, 'canceled', '20')


def test_disabled_timer_is_a_noop_and_order_created_during_heartbeat_is_covered():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        arm(ex, tag='Desk')
        arm(ex, 0, tag='Desk')
        before = ex.store.sequence
        arm(ex, 0, tag='Desk')
        assert before == ex.store.sequence
        arm(ex)
        clock.time += 9000
        oid = bid(ex, 'Desk')
        clock.time += 1000
        ex.tick()
        assert not ex.get_order('a', oid).active
        check(ex)


def test_failed_sweep_rolls_back_timer_and_cancellations(monkeypatch: pytest.MonkeyPatch):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        first = bid(ex, 'a')
        bid(ex, 'b')
        arm(ex)
        clock.time += 10000
        before = ex.store.sequence
        original = ex._cancel

        def fail(order: Order, reason: str):
            if order.id == first:
                raise RuntimeError('interrupted')
            original(order, reason)

        with monkeypatch.context() as m:
            m.setattr(ex, '_cancel', fail)
            with pytest.raises(RuntimeError, match='interrupted'):
                ex.tick()
        assert ex.store.sequence == before
        assert len(caa.active(ex)) == 1
        assert len(ex.orders('a')) == 2
        check(ex)
        ex.tick()
        assert not ex.orders('a')
        assert not caa.active(ex)
        check(ex)
