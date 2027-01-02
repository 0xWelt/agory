"""Swap subscriptions use the same local prices and positions as REST."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.market import inst_id_code
from agory.server import create_app
from agory.streams import MarketCursor, market_update
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade
from tests.test_swap_http import LONG
from tests.test_ws import BUSINESS, PRIVATE, PUBLIC, login, subscribed


POS = {'channel': 'positions', 'instType': 'SWAP'}
MARK = {'channel': 'mark-price', 'instId': SYM}


def subscribe(ws: Any, arg: dict[str, str], count: int = 1) -> None:
    ws.send_json({'op': 'subscribe', 'args': [arg]})
    if arg['channel'] in ('orders', 'positions'):
        subscribed(ws, count)
    else:
        assert ws.receive_json()['event'] == 'subscribe'


def test_swap_order_and_position_reconnect() -> None:
    app = create_app()
    with (
        TestClient(app) as web,
        web.websocket_connect(PRIVATE) as ws,
        web.websocket_connect(PUBLIC) as pub,
    ):
        ex = app.state.exchange
        for owner in ('a', 'b', 'buyer', 'seller'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '1000')
        ex.credit('seller', 'BTC', '2')
        key = app.state.identity.new_key('a', 'demo', trade=True)
        login(ws, key, ex.store.clock())
        subscribe(pub, MARK)
        assert pub.receive_json()['data'][0]['markPx'] == ''
        spot(ex)
        assert pub.receive_json()['data'][0]['markPx'] == '100'
        subscribe(ws, POS)
        assert ws.receive_json()['data'] == []
        subscribe(ws, {'channel': 'orders', 'instFamily': SPOT, 'instType': 'SWAP'})
        ws.send_json(
            {'op': 'order', 'id': 'open', 'args': [dict(LONG, instIdCode=inst_id_code(SYM))]}
        )
        assert ws.receive_json()['code'] == '0'
        assert ws.receive_json()['data'][0]['state'] == 'live'
        ex.place_order('b', SYM, mode='cross', side='sell', price='100', size='2')
        events = {
            frame['arg']['channel']: frame for frame in (ws.receive_json(), ws.receive_json())
        }
        row = events['positions']['data'][0]
        assert events['positions']['eventType'] == 'event_update'
        assert row['pos'] == '2'
        assert row['posSide'] == 'net'
        assert row['lever'] == '1'
        assert events['orders']['data'][0]['state'] == 'filled'
        assert [row] == private_data(ex, 'a', ACCOUNT + 'positions', {})
        with web.websocket_connect(PRIVATE) as again:
            login(again, key, ex.store.clock())
            subscribe(again, POS, 2)
            stable = again.receive_json()
            assert stable['eventType'] == 'snapshot'
            assert stable['data'] == [row]
            ex.place_order(
                'b', SYM, mode='cross', side='buy', price='102', size='2', reduce_only=True
            )
            ex.close_position('a', SYM, 'isolated')
            (flat,) = again.receive_json()['data']
            assert flat['posId'] == row['posId']
            assert flat['pos'] == '0'
            assert flat['realizedPnl'] == '4'
            assert private_data(ex, 'a', ACCOUNT + 'positions', {}) == []


def test_time_driven_updates_without_trades_and_account_isolation():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode='cross')
        quotes = [
            Subscription(dict(MARK, channel=channel))
            for channel in ('mark-price', 'funding-rate', 'open-interest')
        ]
        quotes.append(Subscription({'channel': 'index-tickers', 'instId': SPOT}))
        for channel in quotes:
            assert channel.read(ex, '')
        viewer = Subscription(POS)
        combined = Subscription({'channel': 'balance_and_position'})
        balances = Subscription({'channel': 'account', 'ccy': 'USDT'})
        assert viewer.read(ex, 'a')[0]['data'][0]['pos'] == '1'
        assert combined.read(ex, 'a')[0]['data'][0]['posData'][0]['pos'] == '1'
        assert balances.read(ex, 'a')
        ex.credit('b', 'USDT', '100')
        for sub in (viewer, combined, balances):
            assert sub.read(ex, 'a') == []
        spot(ex, '90')
        clock.time += 5000
        assert viewer.read(ex, 'a')[0]['data'][0]['upl'] == '-5'
        assert balances.read(ex, 'a')[0]['data'][0]['details'][0]['availBal'] == '9895'
        assert combined.read(ex, 'a') == []
        for channel in quotes:
            channel.read(ex, '')
        clock.time += MAX_AGE + 1
        assert viewer.read(ex, 'a')[0]['data'][0]['upl'] == ''
        assert balances.read(ex, 'a')[0]['data'][0]['details'][0]['availBal'] == '0'
        assert quotes[0].read(ex, '')[0]['data'][0]['markPx'] == ''
        assert quotes[1].read(ex, '')[0]['data'][0]['fundingRate'] == ''
        assert quotes[2].read(ex, '') == []
        assert quotes[3].read(ex, '')[0]['data'][0]['idxPx'] == ''


def test_rapid_net_reversal_reuses_position_id_and_preserves_close_history():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, initial_limit='0.05')
        trade(ex)
        sub = Subscription(POS)
        combined = Subscription({'channel': 'balance_and_position'})
        original = sub.read(ex, 'a')[0]['data'][0]
        combined.read(ex, 'a')
        trade(ex, '105', '2', seller='a', buyer='b')
        clock.time += 50
        (opened,) = sub.read(ex, 'a')[0]['data']
        assert opened['posId'] == original['posId']
        assert opened['tradeId'] == ex.trades(SYM)[0].id
        (closed,) = private_data(
            ex, 'a', ACCOUNT + 'positions-history', {'posId': original['posId']}
        )
        assert closed['pnl'] == '5'
        assert opened['pos'] == '-1'
        delta = combined.read(ex, 'a')[0]['data'][0]
        assert delta['trades'] == [{'instId': SYM, 'tradeId': ex.trades(SYM)[0].id}]
        assert delta['posData'][0]['pos'] == '-1'
        assert delta['posData'][0]['posId'] == opened['posId']
        assert 'upl' not in delta['posData'][0]


def test_public_liquidation_has_no_owner_or_private_order_id():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        sub = Subscription({'channel': 'liquidation-orders', 'instType': 'SWAP'})
        assert not sub.read(ex, '')
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='80')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        (event,) = sub.read(ex, '')[0]['data']
        assert set(event) == {'instType', 'instId', 'uly', 'details'}
        (detail,) = event['details']
        assert detail['side'] == 'sell'
        assert detail['sz'] == '1'
        assert detail['bkPx'] == '80'
        assert detail['posSide'] == 'net'
        assert detail['ccy'] == ''
        assert 'fillPx' not in detail
        assert not {'ordId', 'uid', 'owner'} & detail.keys()
        assert sub.read(ex, '') == []
        assert not Subscription(sub.arg).read(ex, '')


def test_business_paths_and_invalid_channels():
    app = create_app()
    with (
        TestClient(app) as web,
        web.websocket_connect(BUSINESS) as bars,
        web.websocket_connect(PUBLIC) as feed,
    ):
        ex = app.state.exchange
        for owner in ('seller', 'buyer'):
            ex.create_account(owner)
        ex.credit('seller', 'BTC', '2')
        ex.credit('buyer', 'USDT', '1000')
        mark = {'channel': 'mark-price-candle1m', 'instId': SYM}
        index = {'channel': 'index-candle1m', 'instId': SPOT}
        feed.send_json({'op': 'subscribe', 'args': [mark]})
        assert feed.receive_json()['code'] == '64001'
        bars.send_json({'op': 'subscribe', 'args': [MARK]})
        assert bars.receive_json()['code'] == '64002'
        for arg in (index, mark, {'channel': 'trades-all', 'instId': SPOT}):
            subscribe(bars, arg)
        spot(ex)
        for arg in (index, mark):
            msg = bars.receive_json()
            assert msg['arg'] == arg
            assert msg['data'][0][1:5] == ['100'] * 4
        assert bars.receive_json()['data'][0]['px'] == '100'
        with pytest.raises(ExchangeError):
            market_update(ex, dict(MARK, instId=SPOT), MarketCursor())
