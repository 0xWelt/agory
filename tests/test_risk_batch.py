from unittest.mock import patch

from agory import Exchange
from agory.swap import MAX_AGE, Position
from agory.swap_prices import IndexTrade

from tests.test_swap import SYM, Clock, check, setup, spot, trade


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
            owner: str, rows: list[Position], marks: dict[str, tuple[int, int]]
        ) -> list[Position]:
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
