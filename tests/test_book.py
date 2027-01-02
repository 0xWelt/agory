from dataclasses import replace
from random import Random

import pytest

from agory.book import Order, depth, plan
from agory.models import UNIT, ExchangeError


def order(k: int, price: int, size: int, side: str = 'sell', owner: str = 'A') -> Order:
    return Order(str(k), owner, 'BTC-USDT', side, price * UNIT, size * UNIT, k, 1, 1)


def test_fifo_depth_and_price_improvement() -> None:
    book = [order(2, 100, 2), order(1, 100, 3), order(3, 99, 3), order(4, 102, 1)]
    assert depth(book, 2)['asks'] == [(99 * UNIT, 3 * UNIT, 1), (100 * UNIT, 5 * UNIT, 2)]
    result = plan(order(5, 101, 7, 'buy', 'B'), book, UNIT)
    assert [(m.maker.id, m.size // UNIT) for m in result.actions] == [('3', 3), ('1', 3), ('2', 1)]
    assert book[1].remaining == 3 * UNIT
    assert not result.cancel_reason


def test_sell_sweeps_bids() -> None:
    book = [order(1, 100, 3, 'buy'), order(2, 101, 2, 'buy'), order(3, 99, 4, 'buy')]
    ask = order(4, 100, 9, 'sell', 'B')
    assert plan(ask, book, UNIT).filled == 5 * UNIT
    assert plan(replace(ask, kind='ioc'), book, UNIT).cancel_reason == 'unfilled'
    assert plan(replace(ask, kind='post_only'), book, UNIT).actions == ()
    assert plan(replace(ask, kind='market', price=0), book, UNIT).filled == 9 * UNIT
    assert depth(book)['bids'][0][0] == 101 * UNIT


def test_no_partial_fok_or_self_trade_side_effect() -> None:
    book = [order(1, 100, 1), order(2, 100, 2, owner='B')]
    incoming = order(3, 100, 3, 'buy')
    result = plan(incoming, book, UNIT)
    assert result.actions[0].cancel_maker
    assert result.filled == 2 * UNIT
    assert not plan(replace(incoming, kind='fok'), book, UNIT).actions
    assert plan(replace(incoming, kind='fok', size=2 * UNIT), book, UNIT).filled == 2 * UNIT
    assert not plan(replace(incoming, stp='cancel_taker'), book, UNIT).actions
    assert plan(replace(incoming, stp='cancel_both'), book, UNIT).actions[0].cancel_maker
    with pytest.raises(ExchangeError):
        plan(replace(incoming, kind='fok', stp='cancel_both'), book, UNIT)


def test_quote_budget_and_lots() -> None:
    book = [order(1, 100, 1), order(2, 110, 3)]
    incoming = replace(order(3, 0, 4, 'buy', 'B'), kind='market', budget=230 * UNIT)
    assert plan(incoming, book, UNIT).filled == 2 * UNIT


def test_randomized_matching_invariants() -> None:
    rng = Random(240)
    for _ in range(250):
        book = [order(k, rng.randint(95, 105), rng.randint(1, 8)) for k in range(30)]
        taker = order(31, rng.randint(95, 105), rng.randint(1, 180), 'buy', 'B')
        result = plan(taker, book, UNIT)
        keys = [(x.maker.price, x.maker.priority) for x in result.actions]
        assert keys == sorted(keys)
        assert all(0 < m.size <= m.maker.remaining for m in result.actions)
        supply = sum(o.remaining for o in book if o.price <= taker.price)
        assert result.filled == min(supply, taker.size)
