"""Closed-candle RSI activation and derived indices for smart iceberg orders."""

from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange
from agory.bars import SHORT, interval
from agory.conditions import Signal
from agory.rsi import FRAMES, Reading
from agory.trading import private_data, trade_request

from tests.test_algo import HISTORY, NEW, PENDING, detail
from tests.test_iceberg import ICE, QUERY, book, cancel, create
from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

RULE = {
    'triggerAction': 'start',
    'triggerStrategy': 'rsi',
    'timeframe': '3m',
    'triggerCond': 'cross_up',
    'thold': '50',
}
STEP = SHORT['3m']


def test_wilder_first_window_recursion_equality_and_flat_prices():
    reading = Reading()
    for index in range(15):
        reading = reading.add(index + 1, index + 1, 100 + index % 2)
        if index < 14:
            assert reading.current is None
    assert reading.current == 50
    assert not reading.matches(Signal('3m', 'above', 50), 0)
    assert not reading.matches(Signal('3m', 'below', 50), 0)
    new = reading.add(16, 16, 101)
    assert new.current == Decimal('53.571428571428571428571429')
    assert new.matches(Signal('3m', 'cross_up', 50), 15)
    assert new.matches(Signal('3m', 'cross', 50), 15)
    assert not new.matches(Signal('3m', 'cross_down', 50), 15)
    assert not new.matches(Signal('3m', 'cross_up', 50), 16)
    flat = Reading()
    for i in range(35):
        flat = flat.add(i + 1, i + 1, 100)
    assert flat.current is None
    assert flat.add(36, 36, 101).current == 100
    assert flat.add(36, 36, 99).current == 0


@pytest.mark.parametrize('frame', FRAMES)
@pytest.mark.parametrize(
    ('condition', 'price'), [('cross_up', '101'), ('cross_down', '99'), ('cross', '99')]
)
def test_iceberg_cross_waits_for_real_close_and_uses_last_trade(
    frame: str, condition: str, price: str
):
    clock = Clock(1_800_000_000_000)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        rule = dict(RULE, timeframe=frame, triggerCond=condition)
        for i in range(15):
            spot(ex, str(100 + i % 2))
            clock.time = interval(clock.time, frame)[1]
        oid = create(ex, triggerParams=[rule])
        ex.tick()
        assert not detail(ex, oid)['triggerTime']
        assert not ex.store.db.execute('SELECT 1 FROM armed').fetchone()
        assert not ex.store.db.execute('SELECT 1 FROM iceberg_quotes').fetchone()
        (pending,) = private_data(ex, 'a', PENDING, QUERY)
        assert pending['triggerParams'] == [dict(rule, timePeriod='14')]
        spot(ex, '99' if price == '101' else '101')
        end = interval(clock.time, frame)[1]
        clock.time = end - 1
        spot(ex, price)
        book(ex)
        ex.tick()
        assert not detail(ex, oid)['triggerTime']
        seq = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == seq
        assert not ex.orders('a')
        clock.time = end
        ex.tick()
        assert detail(ex, oid)['triggerTime'] == str(end)
        assert len(ex.orders('a')) == 3
        assert not ex.store.db.execute('SELECT 1 FROM rsi_waiting').fetchone()
        cancel(ex, oid)
        (done,) = private_data(ex, 'a', HISTORY, dict(QUERY, state='canceled'))
        assert done['triggerParams'] == pending['triggerParams']
        check(ex)


@pytest.mark.parametrize('rebuild', [False, True])
def test_no_old_cross_or_empty_candles_and_restart_shares_a_single_cache(
    tmp_path: Path, rebuild: bool
):
    path = tmp_path / 'rsi.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex, cold=True)
        for i in range(16):
            spot(ex, str(100 + i % 2))
            clock.time += STEP
        waiting = create(ex, triggerParams=[RULE])
        above = create(ex, algoClOrdId='second', triggerParams=[dict(RULE, triggerCond='above')])
        ex.tick()
        assert not detail(ex, waiting)['triggerTime']
        assert detail(ex, above)['triggerTime']
        assert ex.store.db.execute('SELECT count(*) FROM rsi_cache').fetchone()[0] == 1
        cancel(ex, above)
        if rebuild:
            ex.store.rebuild()
            assert not ex.store.db.execute('SELECT 1 FROM rsi_cache').fetchone()
    with Exchange(path, clock=clock) as ex:
        clock.time += 4 * STEP
        ex.tick()
        assert not detail(ex, waiting)['triggerTime']
        spot(ex, '99')
        clock.time += STEP
        ex.tick()
        assert not detail(ex, waiting)['triggerTime']
        spot(ex, '101')
        clock.time += STEP
        ex.tick()
        assert detail(ex, waiting)['triggerTime']
        cancel(ex, waiting)
        assert not ex.store.db.execute('SELECT 1 FROM rsi_waiting').fetchone()


def test_spot_history_cannot_start_perpetual_and_cancel_wait_is_final():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        rule = dict(RULE, triggerCond='below', timePeriod='14', thold='70')
        oid = create(ex, instId=SYM, tdMode='cross', triggerParams=[rule])
        discarded = create(ex, algoClOrdId='deleted', triggerParams=[rule])
        cancel(ex, discarded)
        for i in range(15):
            spot(ex, str(100 + i % 2))
            if i < 14:
                trade(ex, str(100 + i % 2), buyer='b', seller='c')
            clock.time += STEP
        ex.tick()
        assert not detail(ex, oid)['triggerTime']
        spot(ex)
        trade(ex, buyer='b', seller='c')
        clock.time += STEP
        spot(ex)
        book(ex, SYM)
        ex.tick()
        assert detail(ex, oid)['triggerTime']
        assert {o.symbol for o in ex.orders('a')} == {SYM}
        assert not detail(ex, discarded)['triggerTime']
        cancel(ex, oid, SYM)
        check(ex)


@pytest.mark.parametrize(
    'change',
    [
        {'timeframe': '1m'},
        {'timeframe': '1Dutc'},
        {'triggerCond': 'higher'},
        {'thold': '1.5'},
        {'thold': True},
        {'thold': '0'},
        {'thold': '101'},
        {'thold': '\uff19'},
        {'thold': {}},
        {'timePeriod': '7'},
        {'timePeriod': 14},
        {'triggerPx': '100'},
        {'triggerStrategy': 'instant'},
        {'triggerStrategy': 'price', 'triggerPx': '100'},
        {'triggerStrategy': 'RSI'},
    ],
)
def test_bad_rsi_inputs_leave_no_waiters(change: dict[str, Any]):
    with Exchange() as ex:
        setup(ex)
        reply = trade_request(ex, 'a', NEW, dict(ICE, triggerParams=[RULE | change]))
        assert reply['code'] == '1'
        assert reply['data'][0]['sCode'] == '51000'
        assert not ex.store.db.execute('SELECT 1 FROM rsi_waiting').fetchone()
