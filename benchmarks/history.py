"""Measure trade writes and market history on the same exchange after reopening it."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from agory import Exchange
from agory.market import Row, public_data
from benchmarks import measure, report


PAIR = 'BTC-USDT'
SWAP = PAIR + '-SWAP'


def history(path: Path, trades: int, rounds: int) -> dict[str, list[float]]:
    now = 1_800_000_000_000
    writes: list[float] = []
    with Exchange(path, clock=lambda: now) as ex:
        ex.add_spot(PAIR)
        ex.add_swap(SWAP)
        ex.create_account('ask')
        ex.create_account('bid')
        ex.credit('ask', 'BTC', str(trades))
        ex.credit('bid', 'USDT', str(100 * trades))
        ex.place_order('ask', PAIR, side='sell', size=str(trades), price='100')

        def match() -> None:
            ex.place_order('bid', PAIR, side='buy', size='1', price='100')

        for _ in range(trades):
            now += 1000
            measure(writes, match)

    times = {'fill': writes[-min(500, trades) :]}
    with Exchange(path, clock=lambda: now) as ex:

        def read(name: str, symbol: str, bar: str) -> list[Row]:
            params = {'instId': symbol}
            if bar:
                params['bar'] = bar
            with ex.store.transaction():
                return public_data(ex, '/api/v5/market/' + name, params)

        cold: list[float] = []
        row = measure(cold, lambda: read('ticker', PAIR, ''))[0]
        assert isinstance(row, dict)
        assert row['vol24h'] == str(trades)
        times['first_ticker'] = cold
        for name, symbol, bar in (
            ('candles', PAIR, '1m'),
            ('history-candles', PAIR, '1H'),
            ('index-candles', PAIR, '1m'),
            ('mark-price-candles', SWAP, '1m'),
            ('index-tickers', PAIR, ''),
        ):
            samples: list[float] = []
            expected = read(name, symbol, bar)
            assert expected
            for _ in range(rounds + 2):
                data = measure(samples, lambda n=name, s=symbol, b=bar: read(n, s, b))
                assert data == expected
            times[name] = samples[2:]
        assert ex.store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    return times


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--trades', type=int, default=3000)
    parser.add_argument('--rounds', type=int, default=21)
    args = parser.parse_args()
    if not 1 <= args.trades <= 86400 or args.rounds < 1:
        parser.error('Use 1 to 86400 trades and at least one round')
    with TemporaryDirectory(dir='.') as directory:
        report(vars(args), history(Path(directory) / 'history.db', **vars(args)))


if __name__ == '__main__':
    main()
