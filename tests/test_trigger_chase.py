"""A trigger creates a child strategy, which owns the post-only order."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_algo import AMEND, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_chase import quote
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

PARAMS = {
    'chaseType': 'distance',
    'chaseVal': '0.5',
    'maxChaseType': 'ratio',
    'maxChaseVal': '0.05',
}
TRIGGER = {
    'instId': SYM,
    'ordType': 'trigger',
    'advanceOrdType': 'chase',
    'tdMode': 'isolated',
    'side': 'buy',
    'posSide': 'long',
    'sz': '2',
    'triggerPxType': 'index',
    'triggerPx': '102',
    'advChaseParams': [PARAMS],
    'algoClOrdId': 'outer',
    'tag': 'demo',
}


def create(ex: Exchange, **fields: Any) -> str:
    reply = trade_request(ex, 'a', NEW, dict(TRIGGER, **fields))
    assert reply['code'] == '0', reply
    return reply['data'][0]['algoId']


def seed(ex: Exchange):
    setup(ex)
    ex.set_position_mode('a', 'long_short_mode')


def test_trigger_creates_only_one_strategy_link_with_edited_values_on_replay(tmp_path: Path):
    db = tmp_path / 'chain.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        seed(ex)
        quote(ex, '100')
        parent = create(ex)
        before = detail(ex, parent)
        assert before['advChaseParams'] == [PARAMS]
        assert before['subAlgoIdList'] == before['ordIdList'] == []
        assert not before['ordPx']
        assert not before['ordId']
        assert not ex.balance('a', 'USDT').frozen
        assert not ex.orders('a')
        fields = {'newChaseVal': '0.2', 'newMaxChaseVal': '0.03'}
        update = {
            'instId': SYM,
            'algoId': parent,
            'reqId': 'edit',
            'newTriggerPx': '101',
            'newTriggerPxType': 'index',
            'newSz': '1',
            'advChaseParams': [fields],
        }
        ack = trade_request(ex, 'a', AMEND, update)
        assert ack['code'] == '0', ack
        expect = dict(PARAMS, chaseVal='0.2', maxChaseVal='0.03')
        assert detail(ex, parent)['advChaseParams'] == [expect]
        assert private_data(ex, 'a', PENDING, {'ordType': 'trigger'})[0]['advChaseParams'] == [
            expect
        ]
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        sub = Subscription({'channel': 'orders-algo', 'instType': 'SWAP'})
        assert not sub.read(ex, 'a')
        spot(ex, '102')
        parent_row = detail(ex, parent)
        assert parent_row['state'] == 'effective'
        assert parent_row['ordIdList'] == []
        assert not parent_row['ordId']
        (child,) = parent_row['subAlgoIdList']
        linked = detail(ex, child)
        assert linked['ordType'] == 'chase'
        assert linked['state'] == 'live'
        assert linked['tag'] == 'demo'
        assert linked['subAlgoIdList'] == []
        assert linked['actualPx'] == '99.8'
        assert linked['actualSz'] == '1'
        assert not linked['algoClOrdId']
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'outer'}) == [parent_row]
        assert private_data(ex, 'a', HISTORY, {'ordType': 'trigger', 'state': 'effective'}) == [
            parent_row
        ]
        events = [r['data'][0] for r in sub.read(ex, 'a')]
        assert {row['algoId'] for row in events} == {parent, child}
        assert all(not check_row(WS['/ws/v5/business channel orders-algo'], row) for row in events)
        (order,) = ex.orders('a')
        assert order.id == linked['ordId']
        assert order.algo_id == child
        assert order.source == '34'
        assert fmt(order.held) == '99.8'
        assert trade_request(ex, 'a', AMEND, update)['data'][0]['sCode'] == '51503'
        spot(ex, '104')
        assert ex.orders('a') == [order]
        result = trade_request(ex, 'a', CANCEL, [{'instId': SYM, 'algoId': child}])
        assert result['code'] == '0'
        assert not ex.orders('a')
        assert detail(ex, parent)['state'] == 'effective'
        assert detail(ex, child)['state'] == 'canceled'
        check(ex)


@pytest.mark.parametrize(
    'bad',
    [
        {'orderPx': '-1'},
        {'orderPx': '100'},
        {'advChaseParams': []},
        {'advChaseParams': {}},
        {'advChaseParams': [PARAMS, PARAMS]},
        {'advChaseParams': [dict(PARAMS, chaseVal=0.1)]},
        {'advChaseParams': [{'maxChaseVal': '1'}]},
        {'advChaseParams': [{'other': '1'}]},
        {'advanceOrdType': 'ioc'},
        {'instId': SPOT, 'tdMode': 'cash'},
        {'attachAlgoOrds': []},
        {'chaseType': 'ratio'},
    ],
)
def test_nested_rejects_mixed_or_invalid_parameters(bad: dict[str, Any]):
    with Exchange() as ex:
        seed(ex)
        seq = ex.store.sequence
        assert trade_request(ex, 'a', NEW, TRIGGER | bad)['code'] == '1'
        assert ex.store.sequence == seq


def test_unfunded_or_empty_activation_cannot_leave_a_half_created_chase():
    with Exchange() as ex:
        seed(ex)
        parent = create(ex)
        spot(ex, '104')
        result = detail(ex, parent)
        assert result['state'] == 'order_failed'
        assert result['failCode'] == '51109'
        assert result['subAlgoIdList'] == []
        assert not ex.orders('a')
        quote(ex, '100')
        other = create(ex, sz='200', triggerPx='103')
        spot(ex, '105')
        assert detail(ex, other)['failCode'] == '51008'
        assert not private_data(ex, 'a', PENDING, {'ordType': 'chase'})
        assert not ex.balance('a', 'USDT').frozen
        check(ex)


@pytest.mark.parametrize(
    ('settings', 'change'),
    [
        ({}, {'newChaseVal': '1'}),
        ({}, {'newMaxChaseVal': '1'}),
        (PARAMS, {'newChaseVal': '0'}),
        (PARAMS, {'newMaxChaseVal': '0'}),
        (PARAMS, {'chaseType': 'ratio'}),
        (PARAMS, {}),
    ],
)
def test_pending_amendment_preserves_units_and_chase_price_mode(
    settings: dict[str, str], change: dict[str, str]
):
    with Exchange() as ex:
        seed(ex)
        parent = create(ex, advChaseParams=[settings])
        before = detail(ex, parent)
        edit = {
            'instId': SYM,
            'algoId': parent,
            'newTriggerPx': '103',
            'newTriggerPxType': 'index',
            'advChaseParams': [change],
        }
        assert trade_request(ex, 'a', AMEND, edit)['code'] == '1'
        after = detail(ex, parent)
        assert after['state'] == 'live'
        assert after['advChaseParams'] == before['advChaseParams']
        assert after['triggerPx'] == before['triggerPx']
        assert trade_request(ex, 'a', AMEND, dict(edit, cxlOnFail=True))['code'] == '1'
        assert detail(ex, parent)['state'] == 'canceled'


def test_missing_chase_list_and_mixed_amendment_do_not_change_pending_order():
    with Exchange() as ex:
        seed(ex)
        bad = dict(TRIGGER)
        del bad['advChaseParams']
        assert trade_request(ex, 'a', NEW, bad)['code'] == '1'
        parent = create(ex)
        edit = {
            'instId': SYM,
            'algoId': parent,
            'newTriggerPx': '104',
            'newTriggerPxType': 'index',
            'newOrdPx': '103',
        }
        assert trade_request(ex, 'a', AMEND, edit)['code'] == '1'
        assert detail(ex, parent)['triggerPx'] == '102'
        ordinary = dict(bad, orderPx='100', algoClOrdId='basic')
        del ordinary['advanceOrdType']
        original = trade_request(ex, 'a', NEW, ordinary)['data'][0]['algoId']
        mixed = dict(edit, algoId=original, advChaseParams=[{'newChaseVal': '1'}])
        assert trade_request(ex, 'a', AMEND, mixed)['code'] == '1'
        assert detail(ex, original)['ordPx'] == '100'
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        check(ex)


def test_cancel_before_activation_and_reuse_client_id():
    with Exchange() as ex:
        seed(ex)
        first = create(ex, advChaseParams=[{}])
        assert detail(ex, first)['advChaseParams'][0]['chaseVal'] == '0'
        assert (
            trade_request(ex, 'a', CANCEL, [{'instId': SYM, 'algoClOrdId': 'outer'}])['code'] == '0'
        )
        second = create(ex, advChaseParams=[{'chaseType': 'ratio'}])
        quote(ex, '99')
        spot(ex, '104')
        assert detail(ex, first)['subAlgoIdList'] == []
        (chase,) = detail(ex, second)['subAlgoIdList']
        assert detail(ex, chase)['actualPx'] == '99'
        assert len(ex.orders('a')) == 1
        check(ex)
