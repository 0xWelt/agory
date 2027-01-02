"""SWAP post-only depth protection across private trading, feeds and recovery."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.market import inst_id_code
from agory.models import UNIT
from agory.server import create_app
from agory.streams import MarketCursor, market_update
from agory.trading import TRADE, trade_request

from tests.test_algo import AMEND, BODY, CANCEL, NEW, detail, place
from tests.test_cross_priority import ETH, move, offer, two_markets
from tests.test_limits import get, post
from tests.test_market_orders import market_order
from tests.test_optimal import IOC
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot, trade
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path

MAKER = dict(IOC, ordType='post_only', px='99')
ARG = {'channel': 'instruments', 'instType': 'SWAP'}


def test_state_updates_and_restart(tmp_path: Path):
    db = tmp_path / 'depth.sqlite'
    with Exchange(db) as ex:
        setup(ex)
        with pytest.raises(ValueError, match='enabled perpetual'):
            ex.set_depth_protection(SPOT, enabled=True)
        cursor = MarketCursor()
        assert not market_update(ex, ARG, cursor)
        ex.set_depth_protection(SYM, enabled=True)
        (update,) = market_update(ex, ARG, cursor)
        (row,) = update['data']
        assert row['instId'] == SYM
        assert row['state'] == 'post_only'
        assert 'depth_protection' not in row
        before = ex.store.sequence
        ex.set_depth_protection(SYM, enabled=True)
        assert ex.store.sequence == before
        assert not market_update(ex, ARG, cursor)
        ex.store.rebuild()
    with Exchange(db) as ex:
        assert ex.instrument(SYM).depth_protection
        ex.set_depth_protection(SYM, enabled=False)
        assert market_update(ex, ARG, cursor)[0]['data'][0]['state'] == 'live'
        ex.set_depth_protection(SYM, enabled=True)
        ex.set_market_enabled(SYM, enabled=False)
        assert market_update(ex, ARG, cursor)[0]['data'][0]['state'] == 'suspend'
        with pytest.raises(ValueError, match='enabled perpetual'):
            ex.set_depth_protection(SYM, enabled=True)
        ex.set_market_enabled(SYM, enabled=True)
        assert not ex.instrument(SYM).depth_protection


def test_signed_batch_and_socket_share_post_only_state():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        for name in ('a', 'buyer', 'seller'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '1000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        key = app.state.identity.new_key('a', 'agent', trade=True)
        ex.set_depth_protection(SYM, enabled=True)
        for group in ('public', 'account'):
            target = f'/api/v5/{group}/instruments?instType=SWAP&instId={SYM}'
            assert get(web, key, target)['data'][0]['state'] == 'post_only'
        batch = [dict(MAKER, ordType=k) for k in ('limit', 'ioc', 'fok', 'rpi')]
        batch.extend([dict(IOC, ordType='market'), IOC, MAKER])
        rows = post(web, key, TRADE + 'batch-orders', batch)['data']
        assert [r['sCode'] for r in rows] == ['54012'] * 6 + ['0']
        oid = rows[-1]['ordId']
        login(ws, key, ex.store.clock())
        args = {**IOC, 'instIdCode': inst_id_code(SYM)}
        del args['instId']
        ws.send_json({'id': 'take', 'op': 'order', 'args': [args]})
        assert ws.receive_json()['data'][0]['sCode'] == '54012'
        identity = {'instIdCode': inst_id_code(SYM), 'ordId': oid}
        ws.send_json({'id': 'move', 'op': 'amend-order', 'args': [dict(identity, newPx='98')]})
        assert ws.receive_json()['data'][0]['sCode'] == '0'
        assert fmt(ex.get_order('a', oid).price) == '98'
        ws.send_json({'id': 'drop', 'op': 'cancel-order', 'args': [identity]})
        assert ws.receive_json()['data'][0]['sCode'] == '0'
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen


def test_old_limit_cannot_amend_but_can_cancel_and_maker_cannot_cross():
    with Exchange() as ex:
        setup(ex)
        old = ex.place_order('b', SYM, mode='cross', side='sell', size='1', price='100').order_id
        ex.set_depth_protection(SYM, enabled=True)
        with pytest.raises(ExchangeError) as denied:
            ex.amend_order('b', old, price='101')
        assert denied.value.code == '54012'
        oid = ex.place_order(
            'a', SYM, mode='cross', side='buy', kind='post_only', size='1', price='100'
        ).order_id
        assert ex.get_order('a', oid).state == 'canceled'
        assert ex.get_order('b', old).active
        ex.cancel_order('b', old)
        spot(ex, '101')
        ex.set_depth_protection(SYM, enabled=False)
        trade(ex)


def test_no_strategy_bypass_and_existing_algo_can_cancel():
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        params = {
            'instId': SYM,
            'posSide': 'long',
            'tdMode': 'cross',
            'triggerPxType': 'index',
            'triggerPx': '101',
            'orderPx': '97',
        }
        oid = place(ex, **params)
        keep = place(ex, **dict(params, triggerPx='106'))
        ex.set_depth_protection(SYM, enabled=True)
        assert trade_request(ex, 'a', NEW, BODY | params)['data'][0]['sCode'] == '54012'
        target = {'instId': SYM, 'algoId': keep}
        assert (
            trade_request(ex, 'a', AMEND, dict(target, newOrdPx='99'))['data'][0]['sCode']
            == '54012'
        )
        assert trade_request(ex, 'a', CANCEL, [target])['data'][0]['sCode'] == '0'
        spot(ex, '104')
        assert detail(ex, oid)['failCode'] == '54012'
        assert not ex.orders('a')
        check(ex)


def test_no_forced_sale_during_protection_and_resume_afterward():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        bid = ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='80').order_id
        ex.set_depth_protection(SYM, enabled=True)
        ex.adjust_margin('a', SYM, '1')
        with pytest.raises(ExchangeError) as denied:
            ex.adjust_margin('a', SYM, '1', add=False)
        assert denied.value.code == '54012'
        with pytest.raises(ExchangeError) as denied:
            ex.set_leverage('a', SYM, 5, mode='isolated')
        assert denied.value.code == '54012'
        with pytest.raises(ExchangeError) as denied:
            ex.close_position('a', SYM, 'isolated', auto_cancel=True)
        assert denied.value.code == '54012'
        for _ in range(4):
            spot(ex, '80')
        assert ex.positions('a')[0].margin_ratio < UNIT
        ex.tick()
        assert ex.positions('a')[0].size == UNIT
        assert ex.get_order('c', bid).active
        ex.set_depth_protection(SYM, enabled=False)
        ex.tick()
        assert not ex.positions('a')
        check(ex)


def test_legacy_market_order_cannot_sweep_until_protection_ends():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.place_order('b', SYM, side='sell', mode='cross', size='1', price='103')
        oid = market_order(ex)
        first = ex.get_order('a', oid)
        ex.set_depth_protection(SYM, enabled=True)
        clock.time += 500
        spot(ex, '104')
        ex.tick()
        assert ex.get_order('a', oid) == first
        ex.set_depth_protection(SYM, enabled=False)
        clock.time += 500
        ex.tick()
        assert ex.get_order('a', oid).state == 'filled'
        check(ex)


def test_protected_cross_leg_still_contributes_to_shared_risk():
    with Exchange(clock=Clock()) as ex:
        two_markets(ex)
        deep = offer(ex, SYM, '2')
        offer(ex, ETH, '1')
        ex.set_depth_protection(SYM, enabled=True)
        move(ex)
        ex.tick()
        (closed,) = ex.liquidations('a')
        assert closed.symbol == ETH
        assert ex.positions('a')[0].symbol == SYM
        assert ex.get_order('c', deep).remaining == 2 * UNIT
        check(ex)
