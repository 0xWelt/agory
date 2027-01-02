"""VIP private fills and the execution boundaries that REST does not aggregate."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.history import DAY
from agory.server import create_app
from agory.streams import PAGE
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path


FEED = {'channel': 'fills'}
BIG = '9223372036854775807'


def test_grades_and_member_midnight_replay(tmp_path: Path):
    path = tmp_path / 'vip.db'
    clock = Clock(DAY * 2 // 3 - 1)
    with Exchange(path, clock=clock) as ex:
        ex.add_spot(SPOT)
        ex.create_account('desk', vip=4)
        ex.create_account('member01', master='desk')
        assert ex.fee_level('desk') == 'VIP4'
        assert ex.fee_level('member01') == 'Lv1'
        with pytest.raises(ValueError, match='VIP tier'):
            ex.create_account('member02', master='desk', vip=4)
        for invalid in (True, 10, -1):
            with pytest.raises(ValueError, match='VIP tier'):
                ex.create_account('invalid', vip=invalid)
        clock.time += 1
        assert ex.fee_level('member01') == 'VIP4'
        assert private_data(ex, 'desk', ACCOUNT + 'config', {})[0]['level'] == 'VIP4'
        assert (
            private_data(ex, 'member01', ACCOUNT + 'trade-fee', {'instType': 'SPOT'})[0]['level']
            == 'VIP4'
        )
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        assert ex.vip_tier('member01') == ex.vip_tier('desk') == 4


@pytest.mark.parametrize('tier', [3, 4, 9])
def test_gate_empty_on_subscribe_and_rejections(tier: int):
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('desk', vip=tier)
        ex.create_account('other')
        ex.credit('desk', 'USDT', '100')
        ex.credit('other', 'BTC', '5')

        def fill(client: str):
            ex.place_order('other', SPOT, side='sell', price='10', size='1')
            ex.place_order('desk', SPOT, side='buy', price='10', size='1', client_id=client)

        fill('1')
        login(ws, app.state.identity.new_key('desk', 'read', trade=False), ex.store.clock())

        def subscribe(params: dict[str, str]) -> dict[str, object]:
            ws.send_json({'id': 'x', 'op': 'subscribe', 'args': [params]})
            return ws.receive_json()

        if tier < 4:
            assert subscribe(FEED)['code'] == '64003'
            return
        assert subscribe(dict(FEED, uid='other'))['code'] == '60018'
        assert subscribe(dict(FEED, instId='UNKNOWN'))['code'] == '60018'
        valid = dict(FEED, instId=SPOT)
        assert subscribe(valid)['event'] == 'subscribe'
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
        fill('abc')
        frame = ws.receive_json()
        assert frame['arg'] == dict(valid, uid='desk')
        (row,) = frame['data']
        assert row['clOrdId'] == '0'
        assert row['count'] == '1'
        assert ex.get_order('desk', row['ordId']).client_id == 'abc'
        ws.send_json({'op': 'unsubscribe', 'args': [valid]})
        assert ws.receive_json()['event'] == 'unsubscribe'
        assert subscribe(valid)['event'] == 'subscribe'
        fill(BIG)
        assert ws.receive_json()['data'][0]['clOrdId'] == BIG


def test_aggregation_is_per_taker_price_and_owner_and_excludes_unrelated_symbols():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.create_account('desk', vip=4)
        ex.credit('desk', 'USDT', '10000')
        buyer = Subscription(FEED)
        filter_spot = Subscription(dict(FEED, instId=SPOT))
        maker = Subscription(FEED)
        for sub in (buyer, filter_spot):
            assert not sub.read(ex, 'desk')
        assert not maker.read(ex, 'a')
        for px in ('100', '100', '101'):
            ex.place_order('a', SYM, mode='cross', side='sell', price=px, size='1')
        ex.place_order(
            'desk', SYM, mode='cross', side='buy', price='101', size='3', client_id=str(2**63)
        )
        spot(ex)
        prints = [f['data'][0] for f in buyer.read(ex, 'desk')]
        assert [
            (r['count'], r['fillSz'], r['fillPx'], r['execType'], r['clOrdId']) for r in prints
        ] == [('2', '2', '100', 'T', '0'), ('1', '1', '101', 'T', '0')]
        assert prints[0]['tradeId'] == ex.fills('desk')[1].trade_id
        assert not filter_spot.read(ex, 'desk')
        assert [(f['data'][0]['execType'], f['data'][0]['count']) for f in maker.read(ex, 'a')] == [
            ('M', '1')
        ] * 3
        assert not buyer.read(ex, 'desk')


def test_page_boundary_keeps_hundreds_of_identical_fills_in_one_group():
    with Exchange(clock=Clock()) as ex:
        ex.add_spot(SPOT)
        ex.create_account('buyer', vip=4)
        ex.create_account('seller')
        n = PAGE + 5
        ex.credit('seller', 'BTC', '500')
        ex.credit('buyer', 'USDT', '50000')
        sub = Subscription(FEED)
        assert not sub.read(ex, 'buyer')
        for _ in range(n + 1):
            ex.place_order('seller', SPOT, side='sell', size='1', price='100')
        for size in (n, 1):
            ex.place_order('buyer', SPOT, side='buy', size=str(size), price='100')
        (first,) = sub.read(ex, 'buyer')
        assert first['data'][0]['count'] == first['data'][0]['fillSz'] == str(n)
        assert first['data'][0]['tradeId'] == ex.trades(SPOT, limit=2)[1].id
        assert sub.read(ex, 'buyer')[0]['data'][0]['count'] == '1'
        assert sub.read(ex, 'buyer') == []


def test_liquidation_is_not_a_normal_taker_execution():
    with Exchange(clock=Clock()) as ex:
        setup(ex, fee='0.001')
        ex.set_leverage('a', SYM, 100, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', price='100', size='1')
        sub = Subscription(FEED)
        assert not sub.read(ex, 'a')
        spot(ex, '98.92')
        ex.tick()
        assert ex.liquidations('a')[0].filled
        assert not sub.read(ex, 'a')


def test_unrelated_events_advance_cursor_without_delivery():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        sub = Subscription(FEED)
        assert not sub.read(ex, 'c')
        spot(ex)
        trade(ex)
        assert not sub.read(ex, 'c')
        assert sub.seen == ex.store.sequence
        assert not sub.read(ex, 'c')
