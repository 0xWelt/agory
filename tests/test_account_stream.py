"""Documented subscription metadata, initial and timed snapshots, and event deltas."""

import json

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.server import create_app
from agory.ws import Subscription

from tests.test_swap import SYM, Clock, setup, spot, trade
from tests.test_ws import PRIVATE, login, subscribed


ACCOUNT = {'channel': 'account'}
POS = {'channel': 'positions', 'instType': 'SWAP'}


def with_interval(arg: dict[str, str], period: str | int) -> dict[str, str]:
    return dict(arg, extraParams=json.dumps({'updateInterval': period}))


def test_account_snapshot_and_incremental_currency_scope() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        sub = Subscription(ACCOUNT)
        (snap,) = sub.read(ex, 'a')
        assert snap['arg'] == {'uid': 'a', 'channel': 'account'}
        assert snap['eventType'] == 'snapshot'
        assert snap['curPage'] == 1
        assert snap['lastPage'] is True
        assert {b['ccy'] for b in snap['data'][0]['details']} == {'BTC', 'USDT'}
        ex.credit('a', 'BTC', '1')
        clock.time += 49
        assert not sub.read(ex, 'a')
        clock.time += 1
        (event,) = sub.read(ex, 'a')
        assert set(event) == {'arg', 'eventType', 'data'}
        assert event['eventType'] == 'event_update'
        (coin,) = event['data'][0]['details']
        assert coin['ccy'] == 'BTC'
        assert coin['cashBal'] == '3'
        ex.transfer('a', 'b', 'BTC', '3')
        clock.time += 50
        (gone,) = sub.read(ex, 'a')
        (coin,) = gone['data'][0]['details']
        assert coin['ccy'] == 'BTC'
        assert coin['cashBal'] == '0'
        clock.time += 4900
        (regular,) = sub.read(ex, 'a')
        assert regular['eventType'] == 'snapshot'
        assert [c['ccy'] for c in regular['data'][0]['details']] == ['USDT']
        assert Subscription(dict(ACCOUNT, ccy='BTC')).read(ex, 'a')[0]['data'][0]['details'] == []


@pytest.mark.parametrize(
    ('value', 'delay'), [('2000', 2000), (3000, 3000), ('4000', 4000), (100, 5000)]
)
def test_position_update_then_regular_snapshot_when_both_due(value: str | int, delay: int) -> None:
    clock = Clock(1005)
    with Exchange(clock=clock) as ex:
        setup(ex)
        arg = dict(POS, instId=SYM, instFamily='ETH-USDT')
        sub = Subscription(with_interval(arg, value))
        (initial,) = sub.read(ex, 'a')
        assert initial == {
            'eventType': 'snapshot',
            'curPage': 1,
            'lastPage': True,
            'arg': dict(arg, uid='a'),
            'data': [],
        }
        clock.time += delay - 1
        assert not sub.read(ex, 'a')
        clock.time += 1
        trade(ex)
        change, renewal = sub.read(ex, 'a')
        assert change['eventType'] == 'event_update'
        assert set(change) == {'arg', 'eventType', 'data'}
        assert change['data'][0]['pos'] == '1'
        assert renewal == dict(initial, data=change['data'])
        clock.time += delay
        assert sub.read(ex, 'a') == [renewal]
        trade(ex, buyer='b', seller='a')
        clock.time += 50
        (flat,) = sub.read(ex, 'a')
        assert flat['eventType'] == 'event_update'
        assert flat['data'][0]['pos'] == '0'
        assert flat['data'][0]['tradeId'] == ex.trades(SYM)[0].id
        clock.time += delay
        assert sub.read(ex, 'a') == [initial]


@pytest.mark.parametrize('base', [ACCOUNT, POS])
def test_events_only_ignore_unrelated_valuations_and_continue_with_account_events(
    base: dict[str, str],
) -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        sub = Subscription(with_interval(base, '0'))
        assert sub.read(ex, 'a')[0]['eventType'] == 'snapshot'
        clock.time += 10000
        spot(ex, '99')
        assert sub.read(ex, 'a') == []
        ex.adjust_margin('a', SYM, '5')
        clock.time += 50
        (event,) = sub.read(ex, 'a')
        assert event['eventType'] == 'event_update'
        assert 'extraParams' not in event['arg']
        assert 'curPage' not in event
        clock.time += 10000
        assert not sub.read(ex, 'a')


def test_snapshot_pages_are_typed_and_deltas_have_no_page_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agory import portfolio

    monkeypatch.setattr(portfolio, 'PAGE', 1)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        trade(ex)
        trade(ex, mode='cross')
        for arg in (ACCOUNT, POS):
            sub = Subscription(arg)
            first, second = sub.read(ex, 'a')
            assert (first['curPage'], second['curPage']) == (1, 2)
            assert first['lastPage'] is False
            assert second['lastPage'] is True
            assert first['data'] != second['data']
            ex.adjust_margin('a', SYM, '10')
            clock.time += 50
            events = sub.read(ex, 'a')
            # Moving cash into isolated collateral changes the risk ratio of
            # the cross leg too. Both rows must arrive without snapshot flags.
            if arg == POS:
                assert {p['data'][0]['mgnMode'] for p in events} == {'cross', 'isolated'}
            else:
                assert len(events) == 1
            assert all(set(page) == {'arg', 'eventType', 'data'} for page in events)


def test_configuration_only_affects_subscription_and_is_not_echoed() -> None:
    app = create_app()
    with TestClient(app) as client, client.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('user')
        ex.credit('user', 'BTC', '2')
        login(ws, app.state.identity.new_key('user', 'demo', trade=False), ex.store.clock())
        for invalid in ('bad', '[]', '{"foo":1}', '{"updateInterval":"0","updateInterval":"2000"}'):
            ws.send_json({'op': 'subscribe', 'args': [dict(ACCOUNT, extraParams=invalid)]})
            assert ws.receive_json()['code'] == '60013'
        arg = dict(ACCOUNT, ccy='BTC')
        ws.send_json({'op': 'subscribe', 'args': [with_interval(arg, '0')]})
        assert subscribed(ws)['arg'] == arg
        first = ws.receive_json()
        assert first['arg'] == dict(ACCOUNT, uid='user')
        assert first['data'][0]['details'][0]['ccy'] == 'BTC'
        ws.send_json({'op': 'unsubscribe', 'args': [arg]})
        assert ws.receive_json()['event'] == 'unsubscribe'
        ex.credit('user', 'BTC', '1')
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'
