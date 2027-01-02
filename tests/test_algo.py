"""Spot trigger lifecycle under matching, account isolation and journal recovery."""

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agory import Exchange, ExchangeError, fmt
from agory.conditions import Trigger, crossed
from agory.models import fixed
from agory.server import create_app
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.test_limits import get, post
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot
from tests.test_ws import BUSINESS, PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path

    from agory.book import Order, Plan
    from agory.models import Instrument


BASE = '/api/v5/trade/'
NEW = BASE + 'order-algo'
AMEND = BASE + 'amend-algos'
CANCEL = BASE + 'cancel-algos'
PENDING = BASE + 'orders-algo-pending'
HISTORY = BASE + 'orders-algo-history'
FILTER = {'ordType': 'trigger'}
ARG = {'channel': 'orders-algo', 'instType': 'SPOT'}
BODY = dict(FILTER, instId=SPOT, tdMode='cash', side='buy', sz='2', triggerPx='105', orderPx='104')


def place(ex: Exchange, owner: str = 'a', **fields: str) -> str:
    reply = trade_request(ex, owner, NEW, BODY | fields)
    assert reply['code'] == '0', reply
    return reply['data'][0]['algoId']


def detail(ex: Exchange, oid: str, owner: str = 'a') -> dict[str, Any]:
    return private_data(ex, owner, NEW, {'algoId': oid})[0]


def test_cross_amend_restart_partial_and_cancel(tmp_path: Path) -> None:
    db = tmp_path / 'book.db'
    with Exchange(db) as ex:
        setup(ex)
        oid = place(ex, algoClOrdId='buy1', tag='sample')
        assert ex.balance('a', 'USDT').frozen == 0
        assert not ex.orders('a')
        assert (
            trade_request(ex, 'a', NEW, dict(BODY, algoClOrdId='buy1'))['data'][0]['sCode']
            == '51065'
        )
        update = {
            'instId': SPOT,
            'algoClOrdId': 'buy1',
            'newTriggerPx': '106',
            'newOrdPx': '104',
            'reqId': 'm1',
        }
        assert trade_request(ex, 'a', AMEND, update)['data'][0] == {
            'sCode': '0',
            'sMsg': '',
            'algoId': oid,
            'algoClOrdId': 'buy1',
            'reqId': 'm1',
        }
        spot(ex, '105')
        assert detail(ex, oid)['state'] == 'live'
        ex.store.db.execute('DELETE FROM armed')
        ex.store.rebuild()
    with Exchange(db) as ex:
        spot(ex, '107')
        parent = detail(ex, oid)
        child = parent['ordId']
        assert parent['ordIdList'] == [child]
        assert parent['state'] == 'effective'
        assert parent['actualSz'] == '2'
        assert not private_data(ex, 'a', PENDING, FILTER)
        assert private_data(ex, 'a', HISTORY, dict(FILTER, algoId=oid)) == [parent]
        ref = {'instId': SPOT, 'ordId': child}
        order = private_data(ex, 'a', BASE + 'order', ref)[0]
        assert (order['algoId'], order['algoClOrdId'], order['source'], order['tag']) == (
            oid,
            'buy1',
            '6',
            'sample',
        )
        assert (
            trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': oid}])['data'][0]['sCode']
            == '51416'
        )
        ex.place_order('seller', SPOT, side='sell', price='104', size='1')
        assert ex.get_order('a', child).state == 'partially_filled'
        assert fmt(ex.balance('a', 'USDT').frozen) == '104'
        ex.store.rebuild()
    with Exchange(db) as ex:
        ex.cancel_order('a', child)
        spot(ex, '108')
        assert detail(ex, oid) == parent
        assert len(ex.orders(owner='a', active=None)) == 1
        assert fmt(ex.balance('a', 'USDT').available) == '9896'
        assert ex.balance('a', 'USDT').frozen == 0
        check(ex)


def test_order_failed_isolated_from_original_trade_and_suppressed_on_business() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.create_account('poor')
        bad = place(ex, 'poor')
        good = place(ex, 'a', sz='200', orderPx='100')
        sub = Subscription(ARG)
        assert not sub.read(ex, 'poor')
        spot(ex, '105')
        assert fmt(ex.trades(SPOT)[0].price) == '105'
        failed = detail(ex, bad, 'poor')
        assert (failed['state'], failed['failCode'], failed['ordIdList']) == (
            'order_failed',
            '51008',
            [],
        )
        assert not ex.orders('poor', active=None)
        assert not sub.read(ex, 'poor')
        assert private_data(ex, 'poor', HISTORY, dict(FILTER, state='order_failed')) == [failed]
        assert detail(ex, good)['actualSz'] == '100'
        assert ex.balance('a', 'USDT').frozen == fixed('10000')
        check(ex)


@pytest.mark.parametrize(
    ('kind', 'result'), [('ioc', 'canceled'), ('fok', 'canceled'), ('', 'live')]
)
def test_child_type_and_downward_trigger(kind: str, result: str) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '3')
        oid = place(ex, side='sell', advanceOrdType=kind, triggerPx='95', orderPx='97')
        spot(ex, '96')
        assert detail(ex, oid)['state'] == 'live'
        spot(ex, '95')
        child = ex.get_order('a', detail(ex, oid)['ordId'])
        assert child.kind == (kind or 'limit')
        assert child.state == result
        check(ex)


def test_market_and_cascading_trigger_trades_are_seen_once() -> None:
    with Exchange() as ex:
        setup(ex)
        market = place(ex, sz='108', orderPx='-1')
        follow = place(ex, 'b', triggerPx='108', orderPx='99')
        ex.place_order('seller', SPOT, side='sell', price='108', size='1')
        spot(ex, '105')
        child = ex.get_order('a', detail(ex, market)['ordId'])
        assert child.kind == 'market'
        assert child.filled == fixed('1')
        assert detail(ex, follow, 'b')['state'] == 'effective'
        assert [fmt(trade.price) for trade in ex.trades(SPOT)][:3] == ['108', '105', '100']
        assert len(ex.orders(owner='b', active=None)) == 1
        check(ex)


def test_isolation_id_precedence_and_partial_cancel() -> None:
    with Exchange() as ex:
        setup(ex)
        first = place(ex, algoClOrdId='entry')
        second = place(ex, 'b', algoClOrdId='entry')
        with pytest.raises(ExchangeError, match='does not exist'):
            detail(ex, first, 'b')
        ids = [{'instId': SPOT, 'algoId': oid, 'algoClOrdId': 'entry'} for oid in (second, first)]
        result = trade_request(ex, 'a', CANCEL, ids)
        assert result['code'] == '2'
        assert [item['sCode'] for item in result['data']] == ['51400', '0']
        assert detail(ex, second, 'b')['state'] == 'live'
        assert detail(ex, first)['state'] == 'canceled'
        fresh = place(ex, algoClOrdId='entry')
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'entry'})[0]['algoId'] == fresh
        with pytest.raises(ExchangeError, match='10 orders'):
            trade_request(ex, 'a', CANCEL, ids * 6)


@pytest.mark.parametrize('cancel', [False, True])
def test_amend_failure_and_market_state(cancel: bool) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_market_enabled(SYM, enabled=False)
        oid = place(ex)
        with pytest.raises(ExchangeError, match='Cancel'):
            ex.set_market_enabled(SPOT, enabled=False)
        p = {
            'instId': SPOT,
            'algoId': oid,
            'reqId': 'amend1',
            'newTriggerPx': '106',
            'newOrdPx': '0',
            'cxlOnFail': cancel,
        }
        sub = Subscription(ARG)
        assert not sub.read(ex, 'a')
        assert trade_request(ex, 'a', AMEND, p)['code'] == '1'
        event = sub.read(ex, 'a')[0]['data'][0]
        assert (event['reqId'], event['amendResult']) == ('amend1', '-1')
        assert event['state'] == ('canceled' if cancel else 'live')
        assert event['triggerPx'] == '105'
        if cancel:
            ex.set_market_enabled(SPOT, enabled=False)


def test_cursor_order_and_visibility() -> None:
    clock = Clock(1_800_000_000_000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        ids = [place(ex) for _ in range(6)]
        refs = [{'instId': SPOT, 'algoId': oid} for oid in ids]
        trade_request(ex, 'a', AMEND, dict(refs[0], newTriggerPx='107', newOrdPx='99'))
        ask = dict(FILTER, before=ids[1], limit='2')
        assert [v['algoId'] for v in private_data(ex, 'a', PENDING, ask)] == ids[2:4][::-1]
        assert not private_data(ex, 'a', PENDING, dict(FILTER, instType='SWAP'))
        trade_request(ex, 'a', CANCEL, refs)
        previous = dict(FILTER, state='canceled', after=ids[4], limit='2')
        assert [v['algoId'] for v in private_data(ex, 'a', HISTORY, previous)] == ids[2:4][::-1]
        clock.time += 95 * 86400000
        assert private_data(ex, 'a', HISTORY, previous) == []
        for args in (FILTER, dict(previous, algoId=ids[1]), dict(FILTER, state='live')):
            with pytest.raises(ExchangeError):
                private_data(ex, 'a', HISTORY, args)


@pytest.mark.parametrize(
    ('params', 'code'),
    [
        ({'triggerPxType': 'mark'}, '51415'),
        ({'tgtCcy': 'quote_ccy'}, '51281'),
        ({'instId': SYM, 'tdMode': 'isolated'}, '51298'),
        ({'tag': 'a' * 17}, '51000'),
        ({'sz': True}, '51000'),
        ({'algoClOrdId': 'x y'}, '51000'),
        ({'orderPx': ''}, '51000'),
        ({'advanceOrdType': 'fok', 'orderPx': '-1'}, '51000'),
    ],
)
def test_invalid_conditions_leave_no_parent(params: dict[str, Any], code: str) -> None:
    with Exchange() as ex:
        setup(ex)
        assert trade_request(ex, 'a', NEW, BODY | params)['data'][0]['sCode'] == code
        assert not ex.store.records(Trigger)


def test_login_business_role_channels_and_revocation(tmp_path: Path) -> None:
    app = create_app(tmp_path / 'market.sqlite3')
    with TestClient(app) as web, web.websocket_connect(BUSINESS) as ws:
        ex = app.state.exchange
        for name in ('a', 'buyer', 'seller'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '10000')
            ex.credit(name, 'BTC', '100')
        spot(ex)
        auth = app.state.identity
        reader = auth.new_key('a', 'data', trade=False)
        trader = auth.new_key('a', 'orders', trade=True)
        assert post(web, reader, NEW, BODY)['code'] == '50120'
        first = post(web, trader, NEW, BODY)['data'][0]['algoId']
        request = {'op': 'subscribe', 'args': [ARG]}
        ws.send_json(request)
        assert ws.receive_json()['code'] == '60011'
        login(ws, reader, ex.store.clock())
        ws.send_json(request)
        assert ws.receive_json()['event'] == 'subscribe'
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
        ws.send_json({'op': 'subscribe', 'args': [{'channel': 'candle1m', 'instId': SPOT}]})
        assert ws.receive_json()['event'] == 'subscribe'
        assert ws.receive_json()['arg']['channel'] == 'candle1m'
        ws.send_json({'op': 'order', 'id': 'no', 'args': [BODY]})
        assert ws.receive_json()['code'] == '60028'
        assert post(web, trader, CANCEL, [{'instId': SPOT, 'algoId': first}])['code'] == '0'
        assert ws.receive_json()['data'][0]['state'] == 'canceled'
        assert get(web, reader, NEW + '?algoId=' + first)['data'][0]['state'] == 'canceled'
        with web.websocket_connect(PRIVATE) as private:
            login(private, reader, ex.store.clock())
            private.send_json(request)
            assert private.receive_json()['code'] == '60018'
        auth.revoke('a', reader['apiKey'])
        ws.send_text('ping')
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4007


def test_late_child_rejection_rolls_back_only_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    with Exchange() as ex:
        setup(ex)
        oid = place(ex)
        match = ex._match

        def reject(market: Instrument, order: Order, *, ban_amend: bool) -> Plan:
            plan = match(market, order, ban_amend=ban_amend)
            if order.algo_id:
                raise ExchangeError('51008', 'Insufficient balance')
            return plan

        monkeypatch.setattr(ex, '_match', reject)
        spot(ex, '105')
        assert detail(ex, oid)['state'] == 'order_failed'
        assert ex.balance('a', 'USDT').available == fixed('10000')
        assert not ex.orders('a', active=None)
        assert ex.order_book(SPOT) == {'asks': [], 'bids': []}
        assert len(ex.trades(SPOT)) == 2
        assert ex.store.db.execute('SELECT count(*) FROM armed').fetchone()[0] == 0
        check(ex)


def test_index_ordering_and_cap_across_active_triggers() -> None:
    with Exchange() as ex:
        setup(ex)
        ids = [place(ex, triggerPx=str(11_000_000_000_000 + i)) for i in range(500)]
        assert trade_request(ex, 'a', NEW, BODY)['data'][0]['sCode'] == '51261'
        ex.store.rebuild()
        assert crossed(ex.store.db, SPOT, fixed('11000000000001')) == [int(i) for i in ids[:2]]
        trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': ids[0]}])
        assert place(ex) not in ids
        assert crossed(ex.store.db, SPOT, fixed('10999999999999')) == [int(ex.store.sequence)]
