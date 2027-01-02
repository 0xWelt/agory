"""Recreate historical perpetual exposure from positions, independently of volume."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, stats
from agory.bars import DAY
from agory.flows import STEP
from agory.market import Row, public_data
from agory.models import UNIT, Trade
from agory.moves import transfer
from agory.swap import Position, save
from agory.ws import Subscription

from tests.test_moves import CHILD, ROOT, prepare
from tests.test_swap import SYM, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

START = 20780 * DAY
OP = '/api/v5/public/open-interest'


def series(rows: list[Row]) -> list[list[str]]:
    result = []
    for row in rows:
        assert isinstance(row, list)
        result.append(row)
    return result


def history(ex: Exchange, **params: str) -> list[list[str]]:
    return series(public_data(ex, stats.OI, {'instId': SYM, **params}))


def turnover(ex: Exchange, **params: str) -> list[list[str]]:
    return series(public_data(ex, stats.VOLUME, {'ccy': 'BTC', **params}))


def test_partial_close_quiet_intervals_and_independent_turnover():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex)
        assert history(ex) == [[str(START), '0', '0', '0']]
        trade(ex, size='2')
        clock.time += STEP
        spot(ex)
        trade(ex, price='101', size='1', buyer='b', seller='a')
        clock.time += STEP
        expected = [
            [str(START + 2 * STEP), '1', '1', '101'],
            [str(START + STEP), '1', '1', '101'],
            [str(START), '2', '2', '200'],
        ]
        assert history(ex) == expected
        assert turnover(ex) == [
            [str(START + 2 * STEP), '101', '0'],
            [str(START + STEP), '101', '101'],
            [str(START), '200', '200'],
        ]
        assert turnover(ex, period='1H') == [[str(START), '101', '301']]
        assert history(ex, end=str(START + 2 * STEP), begin=str(START)) == expected[1:2]
        assert history(ex, limit='1') == expected[:1]
        assert turnover(ex, begin=str(START), end=str(START)) == [[str(START), '200', '200']]
        clock.time += STEP
        spot(ex)
        trade(ex, size='1', buyer='b', seller='a')
        assert history(ex)[0] == [str(clock.time), '0', '0', '0']
        assert history(ex)[1:] == expected


def test_same_period_revisions_disappear_on_rollback_and_reopen(tmp_path: Path):
    db = tmp_path / 'positions.sqlite'
    clock = Clock(START)
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        trade(ex, size='2')
        clock.time += STEP
        spot(ex)
        trade(ex, size='2')
        trade(ex, size='1', buyer='b', seller='a')
        before = history(ex)
        assert before == [[str(clock.time), '3', '3', '300'], [str(START), '2', '2', '200']]
        with pytest.raises(RuntimeError, match='abort'), ex.store.transaction(write=True):
            save(ex, Position('a', SYM, 'isolated', 'net', 5, size=7 * UNIT, updated=clock.time))
            assert history(ex)[0][1] == '7'
            raise RuntimeError('abort')
        assert history(ex) == before
        seq = ex.store.sequence
        ex.store.db.execute('DROP TABLE position_steps')
    with Exchange(db, clock=clock) as ex:
        assert history(ex) == before
        ex.store.rebuild()
        assert history(ex) == before
        assert ex.store.sequence == seq


def test_real_time_websocket_and_history_use_one_side_and_last_execution():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, price='101', size='2')
        channel = Subscription({'channel': 'open-interest', 'instId': SYM})
        (frame,) = channel.read(ex, '')
        (row,) = public_data(ex, OP, {'instId': SYM, 'instType': 'SWAP'})
        assert isinstance(row, dict)
        assert frame['data'] == [row]
        assert row['oiUsd'] == history(ex)[0][-1] == '202'
        assert ex.swap_status(SYM).mark_price != 101 * UNIT


def test_position_move_into_opposite_leg_reduces_interest_without_book_print():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock)
        spot(ex)
        trade(ex, mode='cross', buyer='a', seller=CHILD)
        assert history(ex)[0][1] == '3'
        for _ in range(5):
            clock.time += 60000
            spot(ex)
        transfer(ex, ROOT, '0', CHILD, (leg,), 'internal')
        assert history(ex)[0][1] == '2'
        assert turnover(ex)[0][-1] == '0'


def test_extreme_fixed_point_size_and_historical_prices():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex)
        with ex.store.transaction(write=True):
            uid = str(ex.store.sequence + 1)
            ex.store.put(uid, Trade(uid, SYM, START, 3 * UNIT, UNIT, 'buy'), symbol=SYM)
            for key, qty in [('p', 10**23), ('q', -(10**23))]:
                save(ex, Position(key, SYM, 'isolated', 'net', 5, size=qty, updated=clock.time))
        assert history(ex) == [
            [str(START), '1000000000000000', '1000000000000000', '3000000000000000']
        ]
