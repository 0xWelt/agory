from typing import TYPE_CHECKING
from unittest.mock import patch

from agory import Exchange
from agory.models import UNIT
from agory.swap import MAX_AGE, Position
from agory.swap_prices import IndexTrade

from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from agory.swap import _Valuation


def test_quiet_pass_loads_positions_once_and_prices_per_market():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        trade(ex, buyer='c', seller='seller')
        seq = ex.store.sequence
        with (
            patch.object(ex.store, 'records', wraps=ex.store.records) as rows,
            patch.object(ex.store, 'get', wraps=ex.store.get) as reads,
        ):
            ex.tick()
        assert sum(c.args[0] is Position for c in rows.call_args_list) == 1
        # One funding check and one valuation, independent of the four owners.
        assert sum(c.args[0] is IndexTrade for c in reads.call_args_list) == 2
        assert ex.store.sequence == seq


def test_price_expires_between_owners_in_the_same_pass():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_leverage('b', SYM, 10, mode='isolated')
        trade(ex)
        spot(ex, '120')
        spot(ex, '120')
        assert ex.positions('b')[0].margin_ratio < 0
        value = ex._value_positions
        observed = {}

        def evaluate(
            owner: str, rows: list[Position], marks: dict[str, tuple[int, int, int]]
        ) -> list[_Valuation]:
            positions = value(owner, rows, marks)
            observed[owner] = positions[0].mark_price
            if owner == 'a':
                clock.time += MAX_AGE + 1
            return positions

        with patch.object(ex, '_value_positions', side_effect=evaluate):
            ex.tick()
        assert observed['a'] > 0
        assert observed['b'] == 0
        assert not ex.liquidations('b')
        check(ex)


def test_liquidation_rereads_the_counterparty_before_its_turn():
    with Exchange() as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order(
            'b', SYM, side='buy', size='1', price='80', mode='isolated', reduce_only=True
        )
        spot(ex, '80')
        spot(ex, '80')
        with patch.object(ex, '_value_positions', wraps=ex._value_positions) as value:
            ex.tick()
        seen = [c.args[1] for c in value.call_args_list if c.args[0] == 'b']
        assert seen
        assert seen[-1] == []
        assert ex.liquidations('a')[0].state == 'filled'
        assert not ex.positions('a')
        assert not ex.positions('b')
        check(ex)


def test_filtered_cross_valuation_uses_the_entire_portfolio_and_current_marks():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode='cross')
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP')
        ex.credit('seller', 'ETH', '1')
        ex.place_order('seller', 'ETH-USDT', side='sell', price='200', size='1')
        ex.place_order('buyer', 'ETH-USDT', side='buy', price='200', size='1')
        for owner, side in [('b', 'sell'), ('a', 'buy')]:
            ex.place_order(owner, 'ETH-USDT-SWAP', side=side, mode='cross', price='200', size='1')

        original = ex.store.records(Position, active=True)
        (btc,) = ex.positions('a', SYM)
        ratio = (10000 * UNIT) * UNIT // (6 * UNIT // 5)
        assert btc.mark_price == 100 * UNIT
        assert btc.mmr == 2 * UNIT // 5
        assert btc.margin_ratio == ratio
        assert [p.margin_ratio for p in ex.positions('a')] == [ratio, ratio]

        clock.time += MAX_AGE + 1
        spot(ex)
        ex.tick()
        (current,) = ex.positions('a', SYM)
        assert current.mark_price == btc.mark_price
        assert current.margin_ratio == 0
        assert btc.margin_ratio == ratio
        assert not ex.liquidations('a')
        assert ex.store.records(Position, active=True) == original
        check(ex)


def test_healthy_pass_does_not_copy_position_snapshots():
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        trade(ex, buyer='c', seller='seller', mode='cross')
        with patch('agory.swap._Valuation.snapshot', side_effect=AssertionError('unexpected copy')):
            ex.tick()
        check(ex)
