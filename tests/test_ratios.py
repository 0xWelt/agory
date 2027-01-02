"""Rebuild account and position ratios without bias from multiple position legs."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, stats
from agory.flows import STEP
from agory.market import public_data
from agory.models import UNIT
from agory.ratios import Census, Sides, quotient
from agory.swap import Position, save

from tests.test_interest import START, series
from tests.test_swap import SYM, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


def seed_top(ex: Exchange) -> str:
    """Two unambiguous leaders out of 40 independently funded accounts."""
    pair = 'RAT-USDT'
    symbol = pair + '-SWAP'
    ex.add_spot(pair)
    ex.add_swap(symbol)
    for i in range(20):
        for owner in (f'Long{i}', f'Short{i}'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '5000')
    ex.credit('Short0', 'RAT', '1')
    ex.place_order('Short0', pair, side='sell', price='100', size='1')
    ex.place_order('Long0', pair, side='buy', price='100', size='1')
    for i in range(20):
        size = '10' if not i else '1'
        ex.place_order(f'Short{i}', symbol, side='sell', mode='cross', size=size, price='100')
        ex.place_order(f'Long{i}', symbol, side='buy', mode='cross', size=size, price='100')
    ex.place_order('Short1', symbol, side='sell', mode='cross', size='1', price='100')
    ex.place_order('Long0', symbol, side='buy', mode='cross', size='1', price='100')
    return symbol


def test_ratio_of_net_account_counts_and_history(tmp_path: Path):
    clock = Clock(START)
    db = tmp_path / 'ratio.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        trade(ex, buyer='a', seller='b', size='2', mode='cross')
        trade(ex, buyer='a', seller='c', size='1', mode='isolated')
        query = {'instId': SYM}
        assert public_data(ex, stats.ALL_RATIO, query) == [[str(START), '0.5']]
        assert public_data(ex, stats.COIN_RATIO, {'ccy': 'BTC'}) == [[str(START), '0.5']]
        assert not public_data(ex, stats.TOP_ACCOUNTS, query)
        clock.time += STEP
        spot(ex)
        trade(ex, buyer='b', seller='a', size='2', mode='cross')
        clock.time += STEP
        expected = [[str(clock.time), '1'], [str(START + STEP), '1'], [str(START), '0.5']]
        assert public_data(ex, stats.ALL_RATIO, query) == expected
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        assert public_data(ex, stats.ALL_RATIO, query) == expected
        assert public_data(ex, stats.ALL_RATIO, query | {'end': str(START + STEP)}) == expected[-1:]


def test_top_account_and_position_ratios_use_the_same_group():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        symbol = seed_top(ex)
        query = {'instId': symbol}
        assert public_data(ex, stats.TOP_ACCOUNTS, query) == [[str(START), '1']]
        assert public_data(ex, stats.TOP_POSITIONS, query) == [[str(START), '1.1']]
        clock.time += STEP
        with pytest.raises(RuntimeError, match='abort'), ex.store.transaction(write=True):
            save(
                ex, Position('Long2', symbol, 'cross', 'net', 1, size=10 * UNIT, updated=clock.time)
            )
            save(
                ex,
                Position('Short2', symbol, 'cross', 'net', 1, size=-10 * UNIT, updated=clock.time),
            )
            assert public_data(ex, stats.TOP_ACCOUNTS, query) == [[str(START), '1']]
            raise RuntimeError('abort')
        assert series(public_data(ex, stats.TOP_POSITIONS, query))[0] == [str(clock.time), '1.1']


def test_hedges_use_net_sign_for_accounts_and_both_sides_for_position_size():
    census = Census()
    census.set_size('p', 'a', 7)
    census.set_size('q', 'a', -7)
    for i in range(19):
        census.set_size(str(i), str(i), 1 if i % 2 else -1)
    assert census.count == Sides(9, 10)
    assert census.select(by_position=True) == Sides(7, 7)
    assert census.select(by_position=False) == Sides(0, 0)
    census.set_size('p', 'a', 5)
    assert census.count == Sides(9, 11)
    assert census.select(by_position=False) == Sides(0, 1)
    assert census.select(by_position=True) == Sides(5, 7)
    census.set_size('p', 'a', 0)
    census.set_size('q', 'a', 0)
    assert census.count == Sides(9, 10)
    assert not census.select(by_position=True).gross
    assert quotient(Sides(2, 3), 2) == '0.67'
    assert quotient(Sides(2, 3), 16) == '0.6666666666666667'
