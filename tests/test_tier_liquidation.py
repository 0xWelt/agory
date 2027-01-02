"""Maintenance breaches lower the risk tier before deciding whether to keep closing."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, tiers
from agory.ledger import INSURANCE
from agory.models import UNIT, fixed
from agory.trading import ACCOUNT, TRADE, private_data
from agory.ws import Subscription

from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


def large(
    ex: Exchange,
    *,
    mode: str = 'isolated',
    owner: str = 'a',
    size: str = '1100',
    leverage: int = 50,
):
    setup(ex)
    for name in ('a', 'b', 'c'):
        if name != owner:
            ex.credit(name, 'USDT', '1000000')
    ex.set_leverage(owner, SYM, leverage, mode=mode)
    if mode == 'cross':
        ex.transfer(owner, 'seller', 'USDT', '7800')
    if size == '5100':
        ex.credit(owner, 'USDT', '5000')
    trade(ex, size=size, mode=mode)


def liquidity(ex: Exchange, size: str, price: str = '100', side: str = 'buy') -> str:
    return ex.place_order('c', SYM, mode='cross', side=side, price=price, size=size).order_id


@pytest.mark.parametrize(
    ('mode', 'owner', 'shock', 'side', 'subtype'),
    [
        ('isolated', 'a', '96.9', 'buy', '100'),
        ('isolated', 'b', '103.1', 'sell', '101'),
        ('cross', 'a', '96.9', 'buy', '100'),
    ],
)
def test_recovery_leaves_position_and_unneeded_liquidity(
    mode: str, owner: str, shock: str, side: str, subtype: str
):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        large(ex, mode=mode, owner=owner)
        maker = liquidity(ex, '1100', side=side)
        orders = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        assert not orders.read(ex, owner)
        spot(ex, shock)
        assert ex.positions(owner)[0].margin_ratio < UNIT
        ex.tick()
        check(ex)
        (leg,) = ex.positions(owner)
        assert abs(leg.size) == 1000 * UNIT
        assert leg.margin_ratio > UNIT
        assert ex.get_order('c', maker).remaining == 1000 * UNIT
        (attempt,) = ex.liquidations(owner)
        assert attempt.state == 'partial'
        assert attempt.filled == 100 * UNIT
        history = private_data(
            ex,
            owner,
            TRADE + 'orders-history',
            {'instType': 'SWAP', 'category': 'partial_liquidation'},
        )
        (partial,) = history
        assert partial['ordId'] == attempt.order_id
        assert partial['sz'] == partial['accFillSz'] == '100'
        assert partial['state'] == 'filled'
        frames = orders.read(ex, owner)
        assert frames
        assert all(frame['data'] for frame in frames)
        for frame in frames:
            for row in frame['data']:
                assert row['category'] == 'partial_liquidation'
        assert private_data(ex, owner, ACCOUNT + 'positions-history', {})[0]['type'] == '4'
        assert (
            private_data(ex, owner, TRADE + 'fills', {'instType': 'SWAP'})[0]['subType'] == subtype
        )
        ex.tick()
        assert ex.liquidations(owner) == [attempt]


def test_step_down_repeats_until_first_tier_and_full_close(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'tiers.db'
    with Exchange(db, clock=clock) as ex:
        large(ex, size='5100')
        liquidity(ex, '5100', price='80')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        (last, middle, first) = ex.liquidations('a')
        assert [i.filled // UNIT for i in (first, middle, last)] == [100, 4000, 1000]
        assert [i.state for i in (first, middle, last)] == ['partial', 'partial', 'filled']
        assert len({first.order_id, middle.order_id, last.order_id}) == 3
        assert not ex.positions('a')
        (row,) = private_data(ex, 'a', ACCOUNT + 'positions-history', {})
        assert row['closeTotalPos'] == '5100'
        assert row['type'] == '3'
        assert row['liqPenalty'] == '-1952'
        # First step contributes 32. The other two each record a gross shortfall.
        assert [i.insurance for i in (first, middle, last)] == [0, 71832 * UNIT, 20000 * UNIT]
        assert ex.balance(INSURANCE, 'USDT').total == -91800 * UNIT
        check(ex)
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        ex.tick()
        assert ex.liquidations('a') == [last, middle, first]
        (order,) = private_data(
            ex, 'a', TRADE + 'orders-history', {'instType': 'SWAP', 'category': 'full_liquidation'}
        )
        assert order['ordId'] == last.order_id
        assert ex.get_order('a', last.order_id).liquidation is True
        assert ex.get_order('a', first.order_id).liquidation == 'partial'
        assert (
            len(
                private_data(
                    ex,
                    'a',
                    TRADE + 'orders-history',
                    {'instType': 'SWAP', 'category': 'partial_liquidation'},
                )
            )
            == 2
        )
        check(ex)


def test_insufficient_depth_stops_and_retries_only_the_remaining_step():
    with Exchange(clock=Clock()) as ex:
        large(ex)
        liquidity(ex, '40')
        spot(ex, '96.90')
        ex.tick()
        assert ex.positions('a')[0].size == 1060 * UNIT
        first = ex.liquidations('a')[0]
        assert ex.get_order('a', first.order_id).remaining == 60 * UNIT
        ex.tick()
        ex.tick()
        assert [i.state for i in ex.liquidations('a')] == ['no_liquidity', 'partial']
        maker = liquidity(ex, '100')
        ex.tick()
        assert ex.positions('a')[0].size == 1000 * UNIT
        assert ex.get_order('c', maker).remaining == 40 * UNIT
        check(ex)


@pytest.mark.parametrize(('margin', 'breach'), [('396', True), ('396.00000001', False)])
def test_exact_ratio_boundary_and_one_atom_of_headroom(margin: str, breach: bool):
    with Exchange(clock=Clock()) as ex:
        large(ex, size='1000', leverage=100)
        ex.adjust_margin('a', SYM, margin)
        liquidity(ex, '1000', price='99')
        spot(ex, '98')
        assert ex.positions('a')[0].margin_ratio == UNIT
        ex.tick()
        assert bool(ex.liquidations('a')) == breach
        check(ex)


def test_reduction_rounds_the_target_tier_to_a_valid_lot():
    with Exchange() as ex:
        ex.add_spot('BTC-USDT')
        market = ex.add_swap(SYM, lot_size='3')
        assert tiers.reduction(market, fixed('1002')) == 3 * UNIT
        assert tiers.reduction(market, -fixed('999')) == 999 * UNIT
