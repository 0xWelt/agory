"""Perpetual market orders follow endogenous price limits with a bounded retry window."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.market_orders import DURATION, STEP
from agory.models import fixed
from agory.risk import RiskDriver
from agory.trading import TRADE, private_data, trade_request

from tests.test_algo import detail, place
from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


def market_order(ex: Exchange, side: str = 'buy', size: str = '1', owner: str = 'a') -> str:
    return ex.place_order(owner, SYM, mode='cross', side=side, kind='market', size=size).order_id


@pytest.mark.parametrize(
    ('side', 'edge', 'outer', 'ref'), [('buy', '102', '103', '104'), ('sell', '98', '97', '96')]
)
def test_partial_market_follows_index_after_restart(
    tmp_path: Path, side: str, edge: str, outer: str, ref: str
):
    clock = Clock()
    db = tmp_path / 'swap.sqlite'
    opp = 'sell' if side == 'buy' else 'buy'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        for px in ('100', outer):
            ex.place_order('b', SYM, side=opp, mode='cross', price=px, size='1')
        oid = market_order(ex, side, '2')
        first = ex.get_order('a', oid)
        assert first.state == 'partially_filled'
        assert first.held == first.price == fixed(edge)
        assert fmt(first.filled) == '1'
        assert fmt(ex.balance('a', 'USDT').frozen) == str(100 + int(edge))
        with pytest.raises(ExchangeError) as wrong:
            ex.amend_order('a', oid, price='100')
        assert wrong.value.code == '51506'
        check(ex)
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        driver = RiskDriver(ex)
        clock.time += STEP - 1
        spot(ex, ref)
        driver.step()
        assert driver.due == clock.time + 1
        assert ex.get_order('a', oid) == first
        clock.time += 1
        driver.step()
        filled = ex.get_order('a', oid)
        assert filled.state == 'filled'
        assert fmt(filled.value) == str(100 + int(outer))
        assert not filled.held
        assert not ex.orders(symbol=SYM)
        seq = ex.store.sequence
        driver.step()
        assert ex.store.sequence == seq
        assert ex.next_reprice is None
        assert len(ex.fills('a')) == 2
        check(ex)


def test_reprice_preserves_priority_if_unchanged_and_rolls_back_unfunded_increase():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.create_account('small')
        ex.credit('small', 'USDT', '102')
        oid = market_order(ex, owner='small')
        current = ex.get_order('small', oid)
        assert current.held == fixed('102')
        ex.tick()
        clock.time += STEP
        before = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == before
        spot(ex, '104')
        ex.tick()
        assert ex.get_order('small', oid) == current
        clock.time += STEP
        before = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == before
        assert ex.get_order('small', oid) == current
        assert ex.order_book(SYM)['bids'] == [(fixed('102'), fixed('1'), 1)]
        ex.credit('small', 'USDT', '3')
        clock.time += STEP - 1
        ex.tick()
        assert ex.get_order('small', oid) == current
        clock.time += 1
        ex.tick()
        updated = ex.get_order('small', oid)
        assert updated.priority > current.priority
        assert updated.held == updated.price == fixed('104.04')
        ex.cancel_order('small', oid)
        clock.time += STEP
        ex.tick()
        assert not ex.next_reprice
        assert not ex.order_book(SYM)['bids']
        assert ex.balance('small', 'USDT').available == fixed('105')
        check(ex)


def test_market_follow_ends_after_ten_minutes_without_implicit_cancel():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        oid = market_order(ex)
        clock.time += DURATION - STEP
        spot(ex, '102')
        ex.tick()
        old = ex.get_order('a', oid)
        assert old.price == fixed('103.02')
        clock.time += STEP
        ex.tick()
        final = ex.get_order('a', oid)
        assert final.price == fixed('101.5')
        assert ex.next_reprice is None
        clock.time += STEP
        spot(ex, '101.4')
        ex.tick()
        assert ex.get_order('a', oid) == final
        ex.cancel_order('a', oid)
        check(ex)


def test_market_child_and_remainder_keep_order_id_after_maker_fill():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        oid = place(
            ex,
            instId=SYM,
            tdMode='cross',
            posSide='long',
            triggerPxType='index',
            triggerPx='101',
            orderPx='-1',
            sz='2',
        )
        spot(ex, '102')
        child = detail(ex, oid)['ordId']
        order = ex.get_order('a', child)
        assert order.kind == 'market'
        assert order.active
        assert fmt(order.price) == '103.02'
        ex.place_order('b', SYM, mode='cross', side='sell', price='103', size='1')
        spot(ex, '103')
        clock.time += STEP
        ex.tick()
        order = ex.get_order('a', child)
        assert order.state == 'partially_filled'
        assert fmt(order.price) == '104.04'
        assert fmt(order.held) == '104.04'
        assert ex.fills('a')[0].maker
        assert detail(ex, oid)['ordId'] == child
        close = trade_request(ex, 'a', TRADE + 'cancel-order', {'instId': SYM, 'ordId': child})
        assert close['code'] == '0'
        status = private_data(ex, 'a', TRADE + 'order', {'instId': SYM, 'ordId': child})[0]
        assert (status['cancelSource'], status['accFillSz']) == ('1', '1')
        check(ex)


def test_close_market_remainder_reserves_reduction_until_later_fill():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        oid = ex.close_position('a', SYM, 'isolated').order_id
        order = ex.get_order('a', oid)
        assert not order.held
        assert order.reduce_only
        assert order.active
        assert fmt(order.price) == '98'
        ex.place_order(
            'b', SYM, mode='isolated', side='buy', size='1', price='97', reduce_only=True
        )
        assert ex.positions('a')
        spot(ex, '96')
        clock.time += STEP
        ex.tick()
        assert not ex.positions('a')
        assert not ex.positions('b')
        assert ex.get_order('a', oid).state == 'filled'
        assert fmt(ex.balance('a', 'USDT').available) == '9997'
        check(ex)


def test_both_sides_reprice_fifo_and_recheck_opposing_candidates():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        first = market_order(ex, owner='a')
        second = market_order(ex, owner='b')
        # Both have the same creation time, yet the original first buyer
        # must trade before the second when the band expands.
        ex.place_order('c', SYM, mode='cross', side='sell', size='1.5', price='103')
        spot(ex, '104')
        clock.time += STEP
        ex.tick()
        assert ex.get_order('a', first).state == 'filled'
        assert ex.get_order('b', second).filled == fixed('0.5')
        assert ex.get_order('b', second).held == fixed('52.02')
        ex.order_book(SYM)
        market_order(ex, side='sell', size='1', owner='c')
        assert ex.get_order('b', second).state == 'filled'
        ex.tick()
        assert len(ex.orders(symbol=SYM)) == 1
        check(ex)


def test_expired_index_does_not_unprice_an_existing_order():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        oid = market_order(ex)
        original = ex.get_order('a', oid)
        clock.time += 60_500
        ex.tick()
        assert ex.get_order('a', oid) == original
        assert not ex.swap_status(SYM).valid
        spot(ex, '104')
        clock.time += STEP
        ex.tick()
        assert ex.get_order('a', oid).price == fixed('104.04')
        check(ex)
