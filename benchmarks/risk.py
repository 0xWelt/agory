"""Measure a quiet perpetual risk pass with live and expired spot references."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from agory import Exchange
from agory.swap import MAX_AGE, Position
from benchmarks import measure, report


def seed(ex: Exchange, accounts: int, mode: str) -> None:
    users = [f'trader{i}' for i in range(accounts)]
    for owner in users:
        ex.create_account(owner)
        ex.credit(owner, 'USDT', '10000')
    for base in ('BTC', 'ETH'):
        pair, swap = base + '-USDT', base + '-USDT-SWAP'
        ex.add_spot(pair)
        ex.add_swap(swap)
        ex.credit(users[0], base, '1')
        ex.place_order(users[0], pair, side='sell', size='1', price='100')
        ex.place_order(users[1], pair, side='buy', size='1', price='100')
        for i, owner in enumerate(users):
            side = 'sell' if i % 2 else 'buy'
            ex.place_order(owner, swap, side=side, price='100', size='1', mode=mode)
        positions = ex.store.records(Position, symbol=swap, active=True)
        assert len(positions) == accounts
        assert sum(p.size for p in positions) == 0


def risk(path: Path, accounts: int, rounds: int, mode: str) -> dict[str, list[float]]:
    now = 1_800_000_000_000
    times = {}
    with Exchange(path, clock=lambda: now) as ex:
        seed(ex, accounts, mode)
        seq = ex.store.sequence
        for state in ('fresh', 'expired'):
            samples: list[float] = []
            for _ in range(rounds + 2):
                measure(samples, ex.tick)
            assert ex.store.sequence == seq
            assert not ex.orders()
            positions = ex.positions('trader0')
            assert len(positions) == 2
            assert all(bool(p.mark_price) == (state == 'fresh') for p in positions)
            times[f'{mode}_{state}'] = samples[2:]
            now += MAX_AGE + 1
    return times


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--accounts', type=int, default=100)
    parser.add_argument('--rounds', type=int, default=101)
    args = parser.parse_args()
    if args.accounts < 2 or args.accounts % 2 or args.rounds < 1:
        parser.error('Use a positive even number of accounts and positive rounds')
    with TemporaryDirectory(dir='.') as directory:
        times = {}
        for mode in ('isolated', 'cross'):
            times.update(risk(Path(directory) / f'{mode}.db', **vars(args), mode=mode))
        report(vars(args), times)


if __name__ == '__main__':
    main()
