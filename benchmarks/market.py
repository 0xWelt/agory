"""Time one complete pass over independent ticker subscriptions, excluding writes."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from agory import Exchange
from agory.ws import Subscription
from benchmarks import measure, report


BTC = 'BTC-USDT'
ETH = 'ETH-USDT'


def market(path: Path, trades: int, readers: int, rounds: int) -> dict[str, list[float]]:
    now = 1_800_000_000_000
    times: dict[str, list[float]] = {}
    capacity = trades + rounds + 3
    with Exchange(path, clock=lambda: now) as ex:
        ex.create_account('maker')
        ex.create_account('taker')
        ex.credit('taker', 'USDT', str(200 * capacity))
        for symbol in (BTC, ETH):
            ex.add_spot(symbol)
            ex.credit('maker', symbol.split('-')[0], str(capacity))
            ex.place_order('maker', symbol, side='sell', price='100', size=str(capacity))

        def match(pair: str) -> None:
            ex.place_order('taker', pair, side='buy', price='100', size='1')

        for _ in range(trades):
            now += 1000
            match(BTC)

        subs = [Subscription({'instId': BTC, 'channel': 'tickers'}) for _ in range(readers)]

        def read() -> list[str]:
            volumes = []
            for sub in subs:
                with ex.store.transaction():
                    volumes.extend(frame['data'][0]['vol24h'] for frame in sub.read(ex, ''))
            return volumes

        volume = trades
        initial = read()
        assert initial == [str(volume)] * readers
        for label, pair in [('idle', ''), ('unrelated', ETH), ('active', BTC)]:
            samples: list[float] = []
            for _ in range(rounds + 2):
                now += 1000
                if pair:
                    match(pair)
                if pair == BTC:
                    volume += 1
                values = measure(samples, read)
                assert values == ([str(volume)] * readers if pair == BTC else [])
            times[label] = samples[2:]
        assert ex.store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    return times


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--trades', type=int, default=3000)
    parser.add_argument('--readers', type=int, default=20)
    parser.add_argument('--rounds', type=int, default=21)
    args = parser.parse_args()
    if min(vars(args).values()) <= 0 or args.trades + 3 * (args.rounds + 2) > 86400:
        parser.error('Use positive counts fitting within one day at one step per second')
    with TemporaryDirectory(dir='.') as directory:
        report(vars(args), market(Path(directory) / 'market.db', **vars(args)))


if __name__ == '__main__':
    main()
