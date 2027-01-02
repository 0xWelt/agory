"""Post-only chase lifecycle, replay, visibility, and cancellation."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.risk import RiskDriver
from agory.trading import TRADE, private_data, trade_request
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_algo import AMEND, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_swap import SPOT, SYM, Clock, check, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

CHASE = {
    'instId': SYM,
    'tdMode': 'cross',
    'side': 'buy',
    'ordType': 'chase',
    'sz': '2',
    'algoClOrdId': 'follow',
    'tag': 'demo',
}
ACTIVE = {'ordType': 'chase', 'instType': 'SWAP'}


def quote(ex: Exchange, px: str, side: str = 'buy', owner: str = 'b') -> str:
    return ex.place_order(owner, SYM, mode='cross', side=side, price=px, size='1').order_id


def create(ex: Exchange, **fields: Any) -> str:
    result = trade_request(ex, 'a', NEW, dict(CHASE, **fields))
    assert result['code'] == '0', result
    return result['data'][0]['algoId']


@pytest.mark.parametrize(
    ('side', 'start', 'better', 'edge', 'initial', 'moved'),
    [('buy', '98', '99', '100', '97.5', '98.5'), ('sell', '102', '101', '100', '102.5', '101.5')],
)
def test_follow_one_child_and_cancel_at_maximum(
    tmp_path: Path, side: str, start: str, better: str, edge: str, initial: str, moved: str
):
    clock = Clock()
    db = tmp_path / 'chase.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        quote(ex, start, side)
        oid = create(ex, side=side, chaseVal='0.5', maxChaseType='distance', maxChaseVal='2.5')
        row = detail(ex, oid)
        child = row['ordId']
        assert row['ordIdList'] == [child]
        assert (row['chaseType'], row['chaseVal'], row['maxChaseType'], row['maxChaseVal']) == (
            'distance',
            '0.5',
            'distance',
            '2.5',
        )
        assert row['actualPx'] == initial
        assert row['actualSz'] == '2'
        current = ex.get_order('a', child)
        assert current.kind == 'post_only'
        assert current.source == '34'
        assert current.algo_id == oid
        assert current.algo_client == 'follow'
        assert private_data(ex, 'a', PENDING, ACTIVE) == [row]
        quote(ex, better, side)
        clock.time += 999
        driver = RiskDriver(ex)
        driver.step()
        assert driver.due == clock.time + 1
        assert ex.get_order('a', child) == current
        assert not ex.store.db.execute('SELECT * FROM armed').fetchone()
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        clock.time += 1
        ex.tick()
        order = ex.get_order('a', child)
        assert fmt(order.price) == moved
        assert detail(ex, oid)['actualPx'] == moved
        assert order.priority > current.priority
        quote(ex, edge, side)
        clock.time += 1000
        ex.tick()
        assert not ex.orders('a')
        history = private_data(ex, 'a', HISTORY, dict(ACTIVE, state='canceled'))
        assert [h['algoId'] for h in history] == [oid]
        assert not private_data(ex, 'a', PENDING, ACTIVE)
        closed = private_data(ex, 'a', TRADE + 'order', {'instId': SYM, 'ordId': child})[0]
        assert (closed['state'], closed['cancelSource']) == ('canceled', '42')
        assert not ex.balance('a', 'USDT').frozen
        check(ex)


def test_taker_fills_do_not_lose_private_fill_data_or_cancel_parent_early():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        first = quote(ex, '100')
        parents = Subscription({'channel': 'orders-algo', 'instType': 'SWAP'})
        children = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        for sub in parents, children:
            assert not sub.read(ex, 'a')
        oid = create(ex)
        child = detail(ex, oid)['ordId']
        ex.cancel_order('b', first)
        quote(ex, '100', 'sell', 'c')
        assert detail(ex, oid)['state'] == 'live'
        assert fmt(ex.get_order('a', child).remaining) == '1'
        clock.time += 1000
        ex.tick()
        assert ex.get_order('a', child).active
        quote(ex, '100', 'sell', 'c')
        assert detail(ex, oid)['state'] == 'effective'
        actions = [f['data'][0] for f in children.read(ex, 'a')]
        assert [v['state'] for v in actions] == ['live', 'partially_filled', 'filled']
        assert [v['fillSz'] for v in actions[1:]] == ['1', '1']
        assert [v['tradeId'] for v in actions[1:]] == [f.trade_id for f in reversed(ex.fills('a'))]
        assert all(v['source'] == '34' and v['algoId'] == oid for v in actions)
        updates = [f['data'][0] for f in parents.read(ex, 'a')]
        assert updates[0]['state'] == 'live'
        assert updates[-1]['state'] == 'effective'
        assert all(not check_row(WS['/ws/v5/business channel orders-algo'], v) for v in updates)
        assert all(v['ordId'] == child for v in updates)
        check(ex)


@pytest.mark.parametrize('by_parent', [True, False])
def test_cancel_either_link_and_forbid_manual_amend(*, by_parent: bool):
    with Exchange() as ex:
        setup(ex)
        quote(ex, '100.01')
        oid = create(ex, chaseType='ratio', chaseVal='0.001')
        child = detail(ex, oid)['ordId']
        assert fmt(ex.get_order('a', child).price) == '99.9'
        parent = {'instId': SYM, 'algoId': oid}
        sub = {'instId': SYM, 'ordId': child}
        assert trade_request(ex, 'b', CANCEL, [parent])['code'] == '1'
        assert trade_request(ex, 'a', AMEND, dict(parent, newSz='4'))['data'][0]['sCode'] == '51506'
        assert (
            trade_request(ex, 'a', TRADE + 'amend-order', dict(sub, newPx='98'))['data'][0]['sCode']
            == '51506'
        )
        assert len(ex.orders('a')) == 1
        if by_parent:
            assert trade_request(ex, 'a', CANCEL, [parent])['code'] == '0'
        else:
            ex.cancel_order('a', child)
        assert detail(ex, oid)['state'] == 'canceled'
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        check(ex)


@pytest.mark.parametrize(
    'bad',
    [
        {'instId': SPOT, 'tdMode': 'cash'},
        {'maxChaseType': 'ratio'},
        {'maxChaseVal': '2'},
        {'chaseVal': '-1'},
        {'chaseType': 'cash'},
        {'orderPx': '100'},
        {'triggerPx': '101'},
        {'sz': '0'},
        {'chaseVal': '100'},
    ],
)
def test_invalid_parameters_do_not_strand_a_strategy(bad: dict[str, str]):
    with Exchange() as ex:
        setup(ex)
        quote(ex, '100')
        before = ex.store.sequence
        assert trade_request(ex, 'a', NEW, CHASE | bad)['code'] == '1'
        assert ex.store.sequence == before


def test_reduce_only_and_partial_cancellation_by_ratio():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, size='2', mode='cross')
        quote(ex, '100', 'sell', 'c')
        oid = create(ex, side='sell', reduceOnly=True, maxChaseType='ratio', maxChaseVal='0.01')
        child = detail(ex, oid)['ordId']
        ex.place_order('b', SYM, mode='cross', size='2', side='buy', price='100')
        assert fmt(ex.get_order('a', child).filled) == '1'
        quote(ex, '99', 'sell', 'c')
        clock.time += 1000
        ex.tick()
        assert detail(ex, oid)['state'] == 'canceled'
        assert fmt(ex.positions('a')[0].size) == '1'
        assert len(ex.fills('a')) == 2
        check(ex)


def test_no_quote_and_insufficient_collateral_leave_no_reservation_or_parent():
    with Exchange() as ex:
        setup(ex)
        before = ex.store.sequence
        assert trade_request(ex, 'a', NEW, CHASE)['data'][0]['sCode'] == '51109'
        assert ex.store.sequence == before
        quote(ex, '100')
        before = ex.store.sequence
        assert trade_request(ex, 'a', NEW, dict(CHASE, sz='101'))['data'][0]['sCode'] == '51008'
        assert ex.store.sequence == before
        assert not private_data(ex, 'a', PENDING, ACTIVE)
        assert not ex.orders('a')
        oid = create(ex)
        assert trade_request(ex, 'a', NEW, CHASE)['data'][0]['sCode'] == '51065'
        assert ex.get_order('a', detail(ex, oid)['ordId']).active
        check(ex)


def test_hedge_close_reprices_against_external_depth_and_never_crosses():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, mode='cross', pos='long')
        first = quote(ex, '100', 'sell', 'c')
        oid = create(ex, side='sell', posSide='long', sz='1', chaseType='ratio', chaseVal='0.001')
        parent = detail(ex, oid)
        child = parent['ordId']
        assert parent['reduceOnly'] == 'true'
        assert fmt(ex.get_order('a', child).price) == '100.1'
        ex.cancel_order('c', first)
        quote(ex, '101.01', 'sell', 'c')
        clock.time += 1000
        ex.tick()
        assert fmt(ex.get_order('a', child).price) == '101.12'
        unchanged = ex.store.sequence
        clock.time += 1000
        ex.tick()
        assert ex.store.sequence == unchanged
        check(ex)


def test_unfunded_reprice_remains_a_single_funded_quote_until_credit():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.transfer('a', 'b', 'USDT', '9901')
        quote(ex, '99')
        oid = create(ex, sz='1')
        child = detail(ex, oid)['ordId']
        quote(ex, '101')
        before = ex.store.sequence
        clock.time += 1000
        ex.tick()
        assert ex.store.sequence == before
        assert fmt(ex.get_order('a', child).held) == '99'
        ex.credit('a', 'USDT', '2')
        clock.time += 1000
        ex.tick()
        assert fmt(ex.get_order('a', child).held) == '101'
        assert len(ex.orders('a')) == 1
        check(ex)
