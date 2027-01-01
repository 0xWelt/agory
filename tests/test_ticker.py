import json
import subprocess
import sys
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, ExchangeError, rollups
from agory.bars import DAY, OFFSET
from agory.market import public_data
from agory.models import Trade, fixed
from agory.ws import Subscription

from tests.test_spot import PAIR, setup


if TYPE_CHECKING:
    from pathlib import Path


def ticker(ex: Exchange) -> dict[str, object]:
    (row,) = public_data(ex, '/api/v5/market/ticker', {'instId': PAIR})
    assert isinstance(row, dict)
    return row


def test_ticker_fanout():
    now = DAY
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.credit('A', 'ETH', '1')
        ex.place_order('A', PAIR, side='sell', price='10', size='2')
        subs = [Subscription({'instId': PAIR, 'channel': 'tickers'}) for _ in range(20)]

        def read() -> list[dict[str, object]]:
            return [frame['data'][0] for sub in subs for frame in sub.read(ex, '')]

        with (
            patch.object(rollups, 'minutes', wraps=rollups.minutes) as scans,
            patch.object(ex, 'order_book', wraps=ex.order_book) as depth,
        ):
            initial = read()
            assert len(initial) == 20
            initial[0]['askPx'] = 'mutated'
            assert initial[1]['askPx'] == ticker(ex)['askPx'] == '10'
            assert scans.call_count == depth.call_count == 1
            now += 1000
            ex.place_order('A', 'ETH-USDT', side='sell', price='1', size='1')
            ex.place_order('B', 'ETH-USDT', side='buy', price='1', size='1')
            assert not read()
            assert ticker(ex)['ts'] == str(now)
            assert scans.call_count == depth.call_count == 1
            now += 1000
            ex.place_order('B', PAIR, side='buy', price='10', size='1')
            assert read() == [ticker(ex)] * 20
            assert ticker(ex)['askSz'] == ticker(ex)['vol24h'] == '1'
            assert scans.call_count == depth.call_count == 2
            now += 1000
            ex.cancel_order('A', ex.orders('A')[0].id)
            assert read() == [ticker(ex)] * 20
            assert ticker(ex)['askPx'] == ''
            assert scans.call_count == 2
            assert depth.call_count == 3


@pytest.mark.parametrize(('offset', 'field'), [(0, 'sodUtc0'), (OFFSET, 'sodUtc8')])
def test_wall_clock_boundaries(offset: int, field: str):
    now = DAY * 4 - offset - 1
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        ex.place_order('A', PAIR, side='sell', price='10', size='1')
        ex.place_order('B', PAIR, side='buy', price='10', size='1')
        assert ticker(ex)[field] == '10'
        now += 1
        assert ticker(ex)[field] == ''
        now += DAY - 1
        assert ticker(ex)['open24h'] == '10'
        now += 1
        row = ticker(ex)
        assert row['last'] == '10'
        assert row['open24h'] == ''
        assert row['vol24h'] == '0'
        now -= DAY + 1
        assert ticker(ex)[field] == '10'


def test_rolled_back_revision_is_not_reused(tmp_path: Path):
    path = tmp_path / 'market.db'
    with Exchange(path, clock=lambda: DAY) as ex:
        setup(ex)
        seq = str(ex.store.sequence + 1)

        def record(price: str) -> str:
            trade = Trade(seq, PAIR, DAY, fixed(price), fixed('1'), 'buy')
            ex.store.put(seq, trade, symbol=PAIR)
            assert ticker(ex)['last'] == price
            raise ExchangeError('51000', 'reject')

        with pytest.raises(ExchangeError, match='reject'):
            ex.store.execute('A', None, [], lambda: record('10'))
        with Exchange(path, clock=lambda: DAY) as writer:
            with writer.store.transaction(write=True):
                writer.store.put(
                    seq, Trade(seq, PAIR, DAY, fixed('20'), fixed('1'), 'buy'), symbol=PAIR
                )
            assert ticker(ex)['last'] == '20'
            writer.store.rebuild()
            assert ticker(ex)['last'] == '20'


def test_market_driver():
    command = [
        sys.executable,
        '-m',
        'benchmarks.market',
        '--trades',
        '4',
        '--readers',
        '3',
        '--rounds',
        '2',
    ]
    result = subprocess.run(command, check=True, capture_output=True, text=True)  # noqa: S603 - fixed local module and arguments
    times = json.loads(result.stdout)['ms']
    assert set(times) == {'idle', 'unrelated', 'active'}
    assert all(len(series['samples']) == 2 for series in times.values())
