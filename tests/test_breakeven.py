"""Estimate the remaining leg's zero-net-PnL price independently of the current mark."""

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from agory import Exchange
from agory.swap import INTERVAL
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_position_value import leg
from tests.test_swap import SYM, Clock, setup, spot, trade
from tests.test_swap_streams import POS


if TYPE_CHECKING:
    from pathlib import Path


def zero_after_close(row: dict[str, str], taker: str) -> None:
    # Reconstruct remaining value using the displayed entry, direction and net booked PnL.
    price = Decimal(row['bePx'])
    size = Decimal(row['pos'])
    expected = (
        Decimal(row['realizedPnl'])
        + size * (price - Decimal(row['avgPx']))
        - abs(size) * price * Decimal(taker)
    )
    assert abs(expected) <= Decimal('0.00000002') * abs(size)


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_partial_close_fees_and_private_updates(mode: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, fee='0.001', initial_limit='0.1')
        trade(ex, mode=mode, size='2')
        sub = Subscription(POS)
        long = sub.read(ex, 'a')[0]['data'][0]
        assert long['bePx'] == '100.2002002'
        assert leg(ex, 'b')['bePx'] == '99.8001998'
        clock.time += 100
        trade(ex, '105', buyer='b', seller='a', mode=mode)
        reduced = sub.read(ex, 'a')[0]['data'][0]
        assert reduced == leg(ex)
        assert reduced['pnl'] == '5'
        assert reduced['fee'] == '-0.305'
        assert Decimal(reduced['bePx']) < 100
        assert Decimal(leg(ex, 'b')['bePx']) < 100
        for owner in ('a', 'b'):
            zero_after_close(leg(ex, owner), '0.001')
        clock.time += 100
        trade(ex, '102', buyer='b', seller='a', mode=mode)
        closed = sub.read(ex, 'a')[0]['data'][0]
        assert closed['bePx'] == ''
        assert (
            private_data(ex, 'a', ACCOUNT + 'positions', {'posId': long['posId']})[0]['bePx'] == ''
        )
        trade(ex, '101', mode=mode)
        reopened = leg(ex)
        assert reopened['posId'] == long['posId']
        assert reopened['pnl'] == '0'
        zero_after_close(reopened, '0.001')


def test_funding_replay_and_collateral_survive_restart(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'priced.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        trade(ex)
        assert leg(ex)['bePx'] == '100'
        ex.adjust_margin('a', SYM, '20')
        assert leg(ex)['bePx'] == '100'
        clock.time = INTERVAL
        spot(ex)
        ex.tick()
        assert leg(ex)['bePx'] == '100.01'
        # The short receives 0.01 and can pay 0.01 more to buy back the same unit.
        assert leg(ex, 'b')['fundingFee'] == '0.01'
        assert leg(ex, 'b')['bePx'] == '100.01'
        zero_after_close(leg(ex, 'b'), '0')
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        assert leg(ex)['bePx'] == '100.01'
        zero_after_close(leg(ex), '0')


def test_position_flip_starts_a_fresh_cost_basis():
    with Exchange(clock=Clock()) as ex:
        setup(ex, fee='0.002', initial_limit='0.15')
        trade(ex)
        trade(ex, '110', '3', buyer='b', seller='a')
        leg_a = leg(ex)
        assert leg_a['pos'] == '-2'
        assert leg_a['avgPx'] == '110'
        assert leg_a['realizedPnl'] == '-0.44'
        zero_after_close(leg_a, '0.002')


def test_very_profitable_partial_close_has_no_positive_long_solution():
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.5')
        trade(ex, size='11')
        trade(ex, '112', '10', buyer='b', seller='a')
        assert leg(ex)['pnl'] == '120'
        assert leg(ex)['bePx'] == ''
