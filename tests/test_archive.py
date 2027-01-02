"""Public CSV exports use exchange data only, including the pre-window close."""

from io import BytesIO
from typing import TYPE_CHECKING
from zipfile import ZipFile

from agory import Exchange
from agory.archive import _PRIOR, _RANGE, Archive
from agory.history import DAY
from agory.rollups import MINUTE
from agory.swap import INTERVAL

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

START = 1756656000000


def unpack(data: bytes) -> list[str]:
    with ZipFile(BytesIO(data)) as z:
        assert z.testzip() is None
        assert len(z.namelist()) == 1
        out = z.read(z.namelist()[0]).decode('utf-8')
        assert out.endswith('\r\n')
        return out.splitlines()


def export(ex: Exchange, spec: Archive) -> bytes:
    buffer = BytesIO()
    assert spec.write(ex, buffer) == len(buffer.getvalue())
    return buffer.getvalue()


def test_trade_ordering_and_replay(tmp_path: Path):
    db = tmp_path / 'market.sqlite3'
    clock = Clock(START - 1)
    spec = Archive('1', START, False, (SPOT,))
    assert (
        spec.path == '/cdn/okex/traderecords/trades/daily/20250901/BTC-USDT-trades-2025-09-01.zip'
    )
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        assert not export(ex, spec)
        clock.time += 1
        spot(ex, '101')
        spot(ex, '102')
        clock.time = spec.end
        spot(ex, '100')
        clock.time = spec.end - 1
        spot(ex, '99')
        raw = export(ex, spec)
        rows = unpack(raw)
        late, _, second, first, _ = ex.trades(SPOT)
        assert rows == [
            'instrument_name,trade_id,side,price,size,created_time',
            f'BTC-USDT,{first.id},buy,101,1,{START}',
            f'BTC-USDT,{second.id},buy,102,1,{START}',
            f'BTC-USDT,{late.id},buy,99,1,{START + DAY - 1}',
        ]
        assert (
            ex.store.db.execute("SELECT count(*) FROM events WHERE kind='Fill'").fetchone()[0] == 10
        )
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        assert export(ex, spec) == raw
    with Exchange(db, _read_only=True, clock=clock) as ex:
        assert export(ex, spec) == raw


def test_closed_minutes_and_no_price_before_first_match():
    spec = Archive('2', START, False, (SPOT,))
    clock = Clock(START + MINUTE)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        assert not export(ex, spec)
        spot(ex)
        spot(ex, '101')
        trade(ex, price='101', size='0.02')
        clock.time += 2 * MINUTE
        spot(ex, '98')
        rows = unpack(export(ex, spec))
        assert len(rows) == 1440
        assert (
            rows[0] == 'instrument_name,open,high,low,close,vol,vol_ccy,vol_quote,open_time,confirm'
        )
        assert rows[1] == f'BTC-USDT,100,101,100,101,2,201,201,{START + MINUTE},1'
        assert rows[2] == f'BTC-USDT,101,101,101,101,0,0,0,{START + 2 * MINUTE},1'
        assert rows[-1] == f'BTC-USDT,98,98,98,98,0,0,0,{spec.end - MINUTE},1'
        swap = Archive('2', START, False, (SYM,), 'SWAP')
        assert swap.name == 'allswap-candlesticks-2025-09-01'
        assert (
            unpack(export(ex, swap))[1]
            == f'{SYM},101,101,101,101,0.02,0.02,2.02,{START + MINUTE},1'
        )
        next_day = Archive('2', spec.end, False, (SPOT,))
        assert unpack(export(ex, next_day))[1] == f'BTC-USDT,98,98,98,98,0,0,0,{spec.end},1'


def test_multiple_symbols_and_funding_csv():
    clock = Clock(START)
    spec = Archive('3', START, True, (SYM,))
    assert spec.end == START + 30 * DAY
    assert (
        spec.path
        == '/cdn/okex/traderecords/swaprates/monthly/202509/BTC-USDT-SWAP-fundingrates-2025-09.zip'
    )
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        ex.add_spot('ABC-USDT')
        ex.credit('seller', 'ABC', '4')
        ex.place_order('buyer', 'ABC-USDT', side='buy', price='1', size='1')
        ex.place_order('seller', 'ABC-USDT', side='sell', kind='market', size='1')
        combined = Archive('1', START, False, ('ABC-USDT', SPOT), 'SPOT')
        rows = unpack(export(ex, combined))
        assert len(rows) == 3
        assert rows[1].startswith('ABC-USDT,')
        assert ',sell,' in rows[1]
        assert rows[2].startswith('BTC-USDT,')
        assert not export(ex, spec)
        clock.time += INTERVAL
        spot(ex)
        ex.tick()
        assert unpack(export(ex, spec)) == [
            'instrument_name,funding_rate,funding_time',
            f'{SYM},0.0001,{clock.time}',
        ]
        assert not export(ex, Archive('3', spec.end, True, (SYM,)))


def test_trade_queries_seek_dates_without_sorting():
    with Exchange() as ex:
        for sql, params in ((_RANGE, (SPOT, START, START + DAY)), (_PRIOR, (SPOT, START))):
            plans = [r[-1] for r in ex.store.db.execute('EXPLAIN QUERY PLAN ' + sql, params)]
            assert any('market_time' in p and 'SEARCH' in p for p in plans)
            assert not any('TEMP B-TREE' in p for p in plans)
