"""Band truncation and whole-order protection are separate spot safeguards."""

import pytest

from agory import Exchange, fmt
from agory.bands import INITIAL
from agory.models import fixed
from agory.trading import order_event, order_row

from tests.test_bands import quote
from tests.test_spot import PAIR, audit, setup
from tests.test_swap import Clock


@pytest.mark.parametrize(
    ('side', 'second', 'cancel'),
    [
        ('buy', '110', False),
        ('buy', '110.01', True),
        ('sell', '90', False),
        ('sell', '89.99', True),
    ],
)
@pytest.mark.parametrize('kind', ['market', 'limit', 'ioc', 'fok'])
def test_volume_weighted_estimate_is_inclusive_and_atomic(
    side: str, second: str, *, cancel: bool, kind: str
):
    with Exchange() as ex:
        setup(ex)
        maker, taker = ('A', 'B') if side == 'buy' else ('B', 'A')
        for px in ('100', second):
            ex.place_order(maker, PAIR, side='sell' if side == 'buy' else 'buy', size='1', price=px)
        before = ex.order_book(PAIR)
        receipt = ex.place_order(
            taker,
            PAIR,
            side=side,
            size='2',
            kind=kind,
            price=None if kind == 'market' else second,
            target='base_ccy' if kind == 'market' else '',
        )
        order = ex.get_order(taker, receipt.order_id)
        row = order_row(ex, order)
        if cancel:
            assert row['state'] == 'canceled'
            assert row['cancelSource'] == order_event(order, None)['cancelSource'] == '27'
            assert not order.filled
            assert not order.held
            assert not ex.trades(PAIR)
            assert ex.order_book(PAIR) == before
        else:
            assert row['state'] == 'filled'
            assert row['avgPx'] == ('105' if side == 'buy' else '95')
            assert len(ex.trades(PAIR)) == 2
        audit(ex)


@pytest.mark.parametrize(
    ('side', 'target', 'qty'),
    [
        ('buy', 'base_ccy', '2'),
        ('buy', 'quote_ccy', '210'),
        ('sell', 'base_ccy', '2'),
        ('sell', 'quote_ccy', '190'),
    ],
)
def test_band_preserves_fills_but_cancels_excess_depth(side: str, target: str, qty: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.place_order('A', PAIR, side='sell', size='1', price='100')
        ex.place_order('B', PAIR, side='buy', size='1', price='100')
        maker, taker = ('A', 'B') if side == 'buy' else ('B', 'A')
        for px in ('100', '101' if side == 'buy' else '99'):
            ex.place_order(maker, PAIR, side='sell' if side == 'buy' else 'buy', size='1', price=px)
        clock.time += INITIAL
        # Refresh at 100, then replace only the consumed top level.
        ex.place_order(taker, PAIR, side=side, size='1', price='100')
        ex.place_order(maker, PAIR, side='sell' if side == 'buy' else 'buy', size='1', price='100')
        assert quote(ex, PAIR) == ('100.5', '99.5')
        for expected in ('1', '0'):
            oid = ex.place_order(
                taker, PAIR, side=side, kind='market', target=target, size=qty
            ).order_id
            row = order_row(ex, ex.get_order(taker, oid))
            assert row['state'] == 'canceled'
            assert row['cancelSource'] == '15'
            assert row['sz'] == qty
            assert row['px'] == ''
            assert row['accFillSz'] == expected
            assert len(ex.orders(maker)) == 1
            audit(ex)


def test_self_cancel_and_balance_remain_untouched_when_impact_is_rejected():
    with Exchange() as ex:
        setup(ex, fees=True)
        ex.credit('B', 'BTC', '1')
        ex.place_order('B', PAIR, side='sell', size='1', price='99')
        ex.place_order('A', PAIR, side='sell', size='2', price='106')
        before = ex.balance('B', 'USDT')
        oid = ex.place_order('B', PAIR, side='buy', kind='market', size='212').order_id
        after = ex.get_order('B', oid)
        assert fmt(after.budget) == '212'
        assert order_row(ex, after)['cancelSource'] == '27'
        assert not after.fee
        assert ex.balance('B', 'USDT') == before
        assert ex.balance('B', 'BTC').frozen == fixed('1')
        assert len(ex.orders()) == 2
        audit(ex)


def test_large_second_level_cancels_amendment_without_consuming_the_book():
    with Exchange() as ex:
        setup(ex, fees=True)
        order = ex.place_order('B', PAIR, side='buy', size='4', price='90').order_id
        ex.place_order('A', PAIR, side='sell', size='1', price='100')
        ex.place_order('A', PAIR, side='sell', size='3', price='108')
        # A midpoint test would see 104, while the order would pay 106.
        ex.amend_order('B', order, price='108')
        row = order_row(ex, ex.get_order('B', order))
        assert row['state'] == 'canceled'
        assert row['cancelSource'] == '27'
        assert not ex.trades(PAIR)
        assert ex.balance('B', 'USDT').available == fixed('1000')
        assert len(ex.orders('A')) == 2
        audit(ex)
