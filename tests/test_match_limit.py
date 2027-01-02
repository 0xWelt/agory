"""The match budget counts maker orders in price-time order, not lots or levels."""

from dataclasses import replace

import pytest

from agory import Exchange, book
from agory.book import Order, plan
from agory.models import UNIT, Trade, fixed
from agory.trading import order_event, order_row

from tests.test_book import order
from tests.test_swap import SPOT, SYM, Clock, check, setup


@pytest.mark.parametrize('kind', ['limit', 'ioc', 'market', 'fok'])
def test_one_thousand_and_one_matches_with_same_price_and_self_cancellation(kind: str):
    sellers = [order(i, 100, 2, owner=str(i % 3)) for i in range(1, 1002)]
    own = order(0, 99, 1, owner='taker')
    book = [own, *sellers]
    taker = replace(order(1200, 100, 2002, 'buy', 'taker'), kind=kind)
    result = plan(taker, book, UNIT)
    assert result.cancel_reason == 'match_limit'
    if kind == 'fok':
        assert result.actions == ()
    else:
        assert result.filled == 2000 * UNIT
        assert len(result.actions) == 1001
        assert result.actions[0].cancel_maker
        assert result.actions[-1].maker.id == '1000'
    exact = plan(replace(taker, size=2000 * UNIT), book, UNIT)
    assert exact.cancel_reason == ''
    assert exact.filled == 2000 * UNIT


def test_price_cap_non_crossing_maker_or_quote_exhaustion_does_not_count_as_a_match():
    bids = [order(i, 2, 1, 'buy') for i in range(1000)]
    sell = order(1100, 2, 1001, 'sell', 'B')
    partial = plan(sell, [*bids, order(1001, 1, 1, 'buy')], UNIT)
    assert partial.cancel_reason == ''
    assert partial.filled == 1000 * UNIT
    quote = replace(sell, kind='market', budget=2000 * UNIT)
    assert not plan(quote, [*bids, order(1001, 2, 1, 'buy')], UNIT).cancel_reason


def test_sweep_and_fok_at_live_boundary_preserve_remaining_maker_and_release_holds():
    with Exchange(clock=Clock()) as ex:
        setup(ex, cold=True)
        makers = ['supplier1', 'supplier2', 'supplier3']
        for owner in makers:
            ex.create_account(owner)
            ex.credit(owner, 'BTC', '10')
        for i in range(1001):
            owner = makers[i % len(makers)]
            last = ex.place_order(owner, SPOT, side='sell', size='0.01', price='100').order_id

        def sweep(kind: str) -> Order:
            oid = ex.place_order(
                'a', SPOT, side='buy', size='10.01', price='100', kind=kind
            ).order_id
            result = ex.get_order('a', oid)
            assert result.state == 'canceled'
            assert result.held == 0
            assert (
                order_row(ex, result)['cancelSource']
                == order_event(result, None)['cancelSource']
                == '33'
            )
            return result

        assert sweep('fok').filled == 0
        assert not ex.trades(SPOT)
        assert len(ex.orders(symbol=SPOT)) == 1001
        assert sweep('limit').filled == fixed('10')
        assert len(ex.store.records(Trade, symbol=SPOT)) == 1000
        assert [item.id for item in ex.orders(symbol=SPOT)] == [last]
        assert ex.balance('a', 'BTC').total == fixed('10')
        assert ex.balance('a', 'USDT').available == fixed('9000')
        ex.store.rebuild()
        assert ex.order_book(SPOT)['asks'] == [(fixed('100'), fixed('0.01'), 1)]
        check(ex)


def test_swap_taker_stops_before_extra_maker(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(book, 'MAX_MATCHES', 2)
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        for owner in ('b', 'c', 'seller'):
            ex.place_order(owner, SYM, side='sell', size='1', price='100', mode='cross')
        oid = ex.place_order('a', SYM, side='buy', size='3', price='100', mode='isolated').order_id
        taker = ex.get_order('a', oid)
        assert order_row(ex, taker)['cancelSource'] == '33'
        assert taker.filled == 2 * UNIT
        assert ex.positions('a')[0].size == 2 * UNIT
        assert ex.order_book(SYM)['asks'] == [(100 * UNIT, UNIT, 1)]
        check(ex)
