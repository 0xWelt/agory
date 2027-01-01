from itertools import groupby, takewhile
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, fmt, rollups
from agory.bars import DAY, OFFSET, interval
from agory.market import public_data
from agory.models import Trade, fixed, multiply
from agory.swap_prices import PricePoint

from tests.test_spot import PAIR, setup
from tests.test_ticker import ticker


if TYPE_CHECKING:
    from pathlib import Path

START = DAY * 20780
SWAP = PAIR + '-SWAP'


def record(ex: Exchange, ts: int, price: str, size: str = '1') -> None:
    for symbol in (PAIR, SWAP):
        key = str(ex.store.sequence + 1)
        trade = Trade(key, symbol, ts, fixed(price), fixed(size), 'buy')
        ex.store.put(key, trade, symbol=symbol)
        ex.store.put(str(ex.store.sequence + 1), PricePoint(ts, trade.price), symbol=symbol)


def check_window(ex: Exchange, now: int) -> None:
    trades = ex.trades(PAIR, limit=-1)
    recent = list(takewhile(lambda t: t.time >= now - DAY, trades))

    def opening(start: int) -> str:
        return next((fmt(t.price) for t in reversed(recent) if t.time >= start), '')

    expected = {
        'open24h': opening(now - DAY),
        'high24h': fmt(max(t.price for t in recent)) if recent else '',
        'low24h': fmt(min(t.price for t in recent)) if recent else '',
        'sodUtc0': opening(now - now % DAY),
        'sodUtc8': opening(now - (now + OFFSET) % DAY),
    }
    for name, symbol in (('ticker', PAIR), ('ticker', SWAP), ('index-tickers', PAIR)):
        (row,) = public_data(ex, '/api/v5/market/' + name, {'instId': symbol})
        assert isinstance(row, dict)
        assert expected.items() <= row.items()
        if name == 'ticker':
            assert row['last'] == fmt(trades[0].price)
            assert row['lastSz'] == fmt(trades[0].size)
            assert row['vol24h'] == fmt(sum(t.size for t in recent))
            amount = sum(multiply(t.price, t.size) for t in recent)
            assert row['volCcy24h'] == (fmt(amount) if symbol == PAIR else row['vol24h'])


def test_incremental_day_and_partial_minute():
    now = START
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        ex.add_swap(SWAP)
        for i, jump in enumerate((0, 3, 3, 7, 59999, 60000, 60005, 86400000, 86400003)):
            now = START + jump
            with ex.store.transaction(write=True):
                record(ex, now, str(11 + i), '0.02')
            check_window(ex, now)
        for now in (START + DAY + 4, START + DAY + 60001, START + 3 * DAY, START + DAY):
            check_window(ex, now)
        with ex.store.transaction(write=True):
            record(ex, START + DAY + 10, '29')
            record(ex, START + DAY + 120000, '9')
        now += 120000
        check_window(ex, now)


def test_bounded_window_reads_only_new_minutes():
    now = START
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        with ex.store.transaction(write=True):
            for _ in range(1500):
                now += 60000
                seq = str(ex.store.sequence + 1)
                trade = Trade(seq, PAIR, now, fixed('10'), fixed('1'), 'buy')
                ex.store.put(seq, trade, symbol=PAIR)
        assert ticker(ex)['vol24h'] == '1441'
        seq = ex.store.sequence
        with ex.store.transaction(write=True):
            key = str(seq + 1)
            ex.store.put(key, Trade(key, PAIR, now, fixed('11'), fixed('1'), 'sell'), symbol=PAIR)
        with (
            patch.object(rollups, 'minutes', wraps=rollups.minutes) as updates,
            patch.object(ex.store, 'samples', wraps=ex.store.samples) as tape,
        ):
            assert ticker(ex)['vol24h'] == '1442'
            updates.assert_called_once_with(ex.store, Trade, PAIR, seq)
            tape.assert_not_called()
        assert len(ex.tickers[PAIR].day.rows) <= 1441


@pytest.mark.parametrize('bar', ['1s', '1m', '3m', '6H', '1Dutc', '1W', '1M', '3Mutc'])
def test_bars_match_raw_samples(bar: str):
    with Exchange() as ex, ex.store.transaction(write=True):
        for i, delta in enumerate((1, 2, 1801, 60001, 60123, 4, DAY, DAY * 121)):
            record(ex, START + delta, str(i + 2), '0.5')
        for symbol in (PAIR, SWAP):
            for model in (Trade, PricePoint):
                expected = []
                samples = ex.store.samples(model, symbol)
                for (start, end), group in groupby(samples, lambda p: interval(p.time, bar)):
                    points = list(group)
                    prices = [p.price for p in points]
                    volume = sum(p.size for p in points if isinstance(p, Trade))
                    quote = sum(multiply(p.price, p.size) for p in points if isinstance(p, Trade))
                    expected.append(
                        (start, end, prices[-1], max(prices), min(prices), prices[0], volume, quote)
                    )
                actual = rollups.candles(ex.store, model, symbol, bar, 0, 10**21)
                assert [
                    (a, b, s.opening, s.high, s.low, s.close, s.volume, s.quote)
                    for a, b, s in actual
                ] == expected


def test_old_database_reopen_and_rebuild(tmp_path: Path):
    path = tmp_path / 'market.db'
    with Exchange(path, clock=lambda: START) as ex:
        setup(ex)
        ex.add_swap(SWAP)
        with ex.store.transaction(write=True):
            record(ex, START, '9999999999999999.99999999', '2')
            record(ex, START, '12')
        sequence = ex.store.sequence
        ex.store.db.executescript("""
            DROP TABLE minutes;
            DROP INDEX account_page;
            DROP INDEX account_seq;
            CREATE INDEX by_owner ON latest(kind,owner,seq);
            CREATE INDEX owner_page ON latest(kind,owner,active,CAST(key AS INTEGER));
        """)
    for _ in range(2):
        with Exchange(path, clock=lambda: START) as ex:
            check_window(ex, START)
            names = {r['name'] for r in ex.store.db.execute('PRAGMA index_list(latest)')}
            assert {'account_page', 'account_seq'} <= names
            assert not names & {'owner_page', 'by_owner'}
            assert ticker(ex)['volCcy24h'] == '20000000000000011.99999998'
            ex.store.rebuild()
            assert ex.store.sequence == sequence
            assert ex.store.db.execute('SELECT count(*) FROM minutes').fetchone()[0] == 4
            assert ex.store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
