"""Time depth snapshots and incremental WebSocket messages, excluding socket I/O."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from agory import Exchange
from agory.ws import Subscription
from benchmarks import measure, report


PAIR = 'BTC-USDT'


def depth(path: Path, readers: int, rounds: int) -> dict[str, list[float]]:
    now = 1_800_000_000_000
    times: dict[str, list[float]] = {}
    with Exchange(path, clock=lambda: now) as ex:
        ex.add_spot(PAIR)
        ex.create_account('buy')
        ex.create_account('sell')
        ex.credit('buy', 'USDT', '1000000')
        ex.credit('sell', 'BTC', '1000')
        for i in range(400):
            ex.place_order('buy', PAIR, side='buy', price=str(1000 - i), size='1')
            ex.place_order('sell', PAIR, side='sell', price=str(1001 + i), size='1')

        streams = [Subscription({'channel': 'books', 'instId': PAIR}) for _ in range(readers)]

        def read() -> list[dict[str, Any]]:
            data = []
            for sub in streams:
                with ex.store.transaction():
                    data.extend(frame['data'][0] for frame in sub.read(ex, ''))
            return data

        times['initial'] = []
        snapshots = measure(times['initial'], read)
        assert len(snapshots) == readers
        assert all(len(row['bids']) == len(row['asks']) == 400 for row in snapshots)
        previous = snapshots[0]['seqId']
        for label in ('unrelated', 'active'):
            samples: list[float] = []
            order_id = ''
            for i in range(rounds + 2):
                now += 100
                if label == 'unrelated':
                    ex.credit('buy', 'USDT', '1')
                elif i % 2:
                    ex.cancel_order('sell', order_id)
                else:
                    order_id = ex.place_order(
                        'sell', PAIR, side='sell', price='1001', size='1'
                    ).order_id
                updates = measure(samples, read)
                if label == 'unrelated':
                    assert not updates
                    continue
                assert len(updates) == readers
                seq = ex.store.book_sequence(PAIR)
                size = '1' if i % 2 else '2'
                for row in updates:
                    assert row['asks'] == [['1001', size, '0', size]]
                    assert not row['bids']
                    assert row['prevSeqId'] == previous
                    assert row['seqId'] == seq
                previous = seq
            times[label] = samples[2:]
    return times


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--readers', type=int, default=40)
    parser.add_argument('--rounds', type=int, default=51)
    args = parser.parse_args()
    if args.readers < 1 or not 1 <= args.rounds <= 590:
        parser.error('Use positive counts and finish the quiet phase before the 60s heartbeat')
    with TemporaryDirectory(dir='.') as directory:
        report(vars(args), depth(Path(directory) / 'depth.db', **vars(args)))


if __name__ == '__main__':
    main()
