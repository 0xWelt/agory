"""A process interruption must never leave a one-sided fill or duplicate a retry."""

import multiprocessing
import os
import runpy
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agory import Exchange, fmt

from tests.test_swap import SPOT
from tests.test_ticker import ticker


if TYPE_CHECKING:
    from agory.models import Receipt


def _buy(ex: Exchange) -> Receipt:
    return ex.place_order('B', SPOT, side='buy', size='4', price='101', command_id='buyer-request')


def _interrupt(path: Path, *, mid_fill: bool) -> None:
    ex = Exchange.open(path)
    if mid_fill:
        # A test-only trigger in the disposable child exits as the first fill
        # is journaled, before the writer can commit the ledger or any receipt.
        ex.store.db.create_function('interrupt_writer', 0, lambda: os._exit(71))
        ex.store.db.execute("""
             CREATE TEMP TRIGGER interrupt_fill AFTER INSERT ON events
             WHEN NEW.kind='Fill' BEGIN SELECT interrupt_writer(); END
        """)
    _buy(ex)
    # Simulate a committed order whose HTTP acknowledgment never arrived.
    os._exit(72)


@pytest.mark.parametrize('mid_fill', [True, False])
def test_crash_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mid_fill: bool) -> None:
    # Spawn must import this test function under pytest's importlib mode.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    path = tmp_path / 'crash.sqlite3'
    with Exchange.open(path) as ex:
        ex.add_spot(SPOT)
        ex.create_account('A')
        ex.create_account('B')
        ex.credit('A', 'BTC', '10')
        ex.credit('B', 'USDT', '1000')
        ask = ex.place_order('A', SPOT, side='sell', size='10', price='100')
        before = ex.store.sequence
    process = multiprocessing.get_context('spawn').Process(
        target=_interrupt, args=(path,), kwargs={'mid_fill': mid_fill}
    )
    process.start()
    process.join(10)
    if process.is_alive():
        process.terminate()
        process.join(3)
        pytest.fail('Test writer did not exit')
    assert process.exitcode == (71 if mid_fill else 72)
    with Exchange.open(path) as ex:
        assert ex.store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert ticker(ex)['vol24h'] == ('0' if mid_fill else '4')
        ex.store.rebuild()
        assert (ex.store.sequence == before) is mid_fill
        assert len(ex.trades(SPOT)) == int(not mid_fill)
        assert fmt(ex.balance('A', 'BTC').frozen) == ('10' if mid_fill else '6')
        result = _buy(ex)
        assert result == _buy(ex)
        assert ticker(ex)['vol24h'] == '4'
        assert len(ex.trades(SPOT)) == len(ex.fills('A')) == len(ex.fills('B')) == 1
        assert fmt(ex.balance('B', 'USDT').available) == '600'
        assert fmt(ex.balance('A', 'USDT').available) == '400'
        ex.cancel_order('A', ask.order_id)
        assert fmt(ex.balance('A', 'BTC').available) == '6'


def test_two_agent_example(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / 'examples' / 'two_agents.py'
    runpy.run_path(str(script))['run'](tmp_path / 'scenario.sqlite3')
