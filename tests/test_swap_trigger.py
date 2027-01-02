"""OKX v5 trigger orders in long/short mode on a simulated linear perpetual."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.models import fixed
from agory.server import create_app
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.test_algo import AMEND, BODY, CANCEL, FILTER, HISTORY, NEW, PENDING, detail, place
from tests.test_limits import get, post
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot, trade
from tests.test_ws import BUSINESS, login


if TYPE_CHECKING:
    from pathlib import Path


LONG = {'instId': SYM, 'tdMode': 'isolated', 'posSide': 'long'}
SHORT = dict(LONG, posSide='short', side='sell', tdMode='cross')


def test_three_independent_price_feeds_and_durable_arm(tmp_path: Path) -> None:
    db = tmp_path / 'trigger.sqlite'
    with Exchange(db) as ex:
        setup(ex, initial_limit='0.08')
        ex.set_position_mode('a', 'long_short_mode')
        by_index = place(ex, **LONG, triggerPxType='index', triggerPx='101', orderPx='95')
        by_mark = place(ex, **LONG, triggerPxType='mark', triggerPx='100.5', orderPx='94')
        assert detail(ex, by_index)['last'] == ''
        with pytest.raises(ExchangeError) as denied:
            ex.set_position_mode('a', 'net_mode')
        assert denied.value.code == '59000'
        trade(ex, buyer='c')
        by_last = place(ex, **LONG, triggerPxType='last', triggerPx='105', orderPx='96')
        ex.store.rebuild()
    with Exchange(db) as ex:
        orders = Subscription({'channel': 'orders-algo', 'instType': 'SWAP', 'instFamily': SPOT})
        assert not orders.read(ex, 'a')
        trade(ex, price='108', buyer='c')
        assert detail(ex, by_index)['state'] == 'live'
        assert detail(ex, by_mark)['state'] == 'effective'
        assert detail(ex, by_last)['state'] == 'effective'
        events = [r['data'][0] for r in orders.read(ex, 'a')]
        assert [r['triggerPxType'] for r in events] == ['last', 'mark']
        spot(ex, '150')
        assert detail(ex, by_index)['state'] == 'live'
        spot(ex, '104')
        assert detail(ex, by_index)['state'] == 'effective'
        assert not private_data(ex, 'a', PENDING, FILTER)
        assert (
            len(private_data(ex, 'a', HISTORY, dict(FILTER, state='effective', instType='SWAP')))
            == 3
        )
        assert not private_data(ex, 'a', HISTORY, dict(FILTER, state='effective', instType='SPOT'))
        assert len(ex.orders('a')) == 3
        assert all(o.pos_side == 'long' and o.mode == 'isolated' for o in ex.orders('a'))
        check(ex)


@pytest.mark.parametrize('mode', ['isolated', 'cross'])
def test_open_partial_close_and_position_cap(mode: str) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        ex.set_leverage('a', SYM, 5, mode=mode, pos_side='long' if mode == 'isolated' else 'net')
        context = dict(LONG, tdMode=mode, triggerPxType='index', orderPx='-1')
        oid = place(ex, **context, triggerPx='101', sz='3')
        assert detail(ex, oid)['lever'] == '5'
        assert not ex.balance('a', 'USDT').frozen
        ex.place_order('b', SYM, mode='cross', side='sell', size='3', price='101')
        spot(ex, '102')
        parent = detail(ex, oid)
        assert parent['state'] == 'effective'
        child = ex.get_order('a', parent['ordId'])
        assert child.filled == fixed('3')
        assert child.budget == 0
        assert ex.positions('a')[0].size == fixed('3')
        close = place(ex, **context, side='sell', triggerPx='99', sz='3')
        ex.place_order('a', SYM, mode=mode, side='sell', pos_side='long', size='1', price='120')
        ex.place_order('b', SYM, mode='cross', side='buy', size='3', price='99')
        spot(ex, '97')
        result = detail(ex, close)
        assert result['actualSz'] == '2'
        assert ex.get_order('a', result['ordId']).filled == fixed('2')
        assert ex.positions('a')[0].size == fixed('1')
        assert ex.orders('a')[0].remaining == fixed('1')
        check(ex)


def test_adjust_to_available_margin_and_missing_leg() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        opening = place(ex, **SHORT, triggerPxType='index', triggerPx='98', orderPx='100', sz='200')
        missing = place(
            ex, **LONG, side='sell', triggerPxType='index', triggerPx='98', orderPx='101'
        )
        spot(ex, '96')
        assert detail(ex, opening)['actualSz'] == '100'
        assert fmt(ex.balance('a', 'USDT').frozen) == '10000'
        assert detail(ex, missing)['failCode'] == '51058'
        assert not ex.positions('a')
        check(ex)


def test_retarget_price_and_cancel_swap_strategy() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.05')
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, buyer='c')
        oid = place(ex, **SHORT, triggerPxType='last', triggerPx='98', orderPx='103')
        request = {
            'instId': SYM,
            'algoId': oid,
            'newTriggerPx': '97',
            'newOrdPx': '104',
            'newTriggerPxType': 'index',
        }
        assert trade_request(ex, 'a', AMEND, request)['code'] == '0'
        trade(ex, '95', buyer='c')
        assert detail(ex, oid)['state'] == 'live'
        assert detail(ex, oid)['triggerPxType'] == 'index'
        assert trade_request(ex, 'a', CANCEL, [{'instId': SYM, 'algoId': oid}])['code'] == '0'
        ex.set_position_mode('a', 'net_mode')
        spot(ex, '94')
        assert not ex.orders('a')


def test_expired_premium_is_repriced_before_fresh_index_expires() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, initial_limit='0.08')
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, '108', buyer='c')
        clock.time += 30000
        spot(ex, '100')
        assert fmt(ex.swap_status(SYM).mark_price) == '100.5'
        oid = place(ex, **SHORT, triggerPx='100.25', orderPx='110', triggerPxType='mark')
        clock.time += 30001
        assert fmt(ex.swap_status(SYM).mark_price) == '100'
        ex.tick()
        assert detail(ex, oid)['state'] == 'effective'
        ex.tick()
        assert len(ex.orders('a')) == 1


def test_signed_business_socket_and_hedge_order(tmp_path: Path) -> None:
    app = create_app(tmp_path / 'strategy.sqlite')
    with TestClient(app) as web, web.websocket_connect(BUSINESS) as ws:
        ex = app.state.exchange
        for owner in ('a', 'b', 'buyer', 'seller'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '2000')
            ex.credit(owner, 'BTC', '10')
        spot(ex)
        key = app.state.identity.new_key('a', 'algo', trade=True)
        login(ws, key, ex.store.clock())
        ws.send_json(
            {
                'op': 'subscribe',
                'args': [{'channel': 'orders-algo', 'instType': 'SWAP', 'instId': SYM}],
            }
        )
        assert ws.receive_json()['event'] == 'subscribe'
        target = BODY | LONG | {'triggerPxType': 'mark', 'triggerPx': '103', 'orderPx': '-1'}
        assert post(web, key, NEW, target)['data'][0]['sCode'] == '51298'
        assert (
            post(web, key, '/api/v5/account/set-position-mode', {'posMode': 'long_short_mode'})[
                'code'
            ]
            == '0'
        )
        assert post(web, key, NEW, dict(target, posSide='net'))['code'] == '1'
        oid = post(web, key, NEW, target)['data'][0]['algoId']
        assert ws.receive_json()['data'][0]['algoId'] == oid
        ex.place_order('b', SYM, mode='cross', side='sell', size='2', price='103')
        spot(ex, '106')
        event = ws.receive_json()['data'][0]
        assert (event['state'], event['instType'], event['posSide']) == (
            'effective',
            'SWAP',
            'long',
        )
        child = get(web, key, '/api/v5/trade/order?instId=' + SYM + '&ordId=' + event['ordId'])[
            'data'
        ][0]
        assert (child['state'], child['sz'], child['source']) == ('filled', '2', '6')
        assert child['algoId'] == oid
        check(ex)
