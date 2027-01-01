"""Measure account lookups, depth and non-crossing orders against a populated book."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from agory import Exchange
from agory.models import fixed
from benchmarks import measure, report


PAIR = 'BTC-USDT'


def orders(path: Path, resting: int, rounds: int) -> dict[str, list[float]]:
    now = 1_800_000_000_000
    times: dict[str, list[float]] = {
        field: []
        for field in ('ordId', 'clOrdId', 'depth50', 'addAsk', 'cancelAsk', 'addBid', 'cancelBid')
    }
    with Exchange(path, clock=lambda: now) as ex:
        ex.add_spot(PAIR)
        ex.create_account('maker')
        ex.create_account('buyer')
        ex.credit('maker', 'BTC', str(resting + 1))
        ex.credit('buyer', 'USDT', '100')

        def ask(i: int) -> str:
            receipt = ex.place_order(
                'maker', PAIR, side='sell', price=str(100 + i % 100), size='1', client_id=f'a{i}'
            )
            return receipt.order_id

        def bid(i: int) -> str:
            receipt = ex.place_order(
                'buyer', PAIR, side='buy', price='99', size='1', client_id=f'b{i}'
            )
            return receipt.order_id

        first = ask(0)
        for i in range(1, resting):
            now += 1
            ask(i)

        for i in range(resting, resting + rounds + 2):
            now += 1
            target = measure(times['ordId'], lambda: ex.get_order('maker', first, symbol=PAIR))
            found = measure(
                times['clOrdId'], lambda: ex.get_order('maker', client_id='a0', symbol=PAIR)
            )
            assert target == found
            book = measure(times['depth50'], lambda: ex.order_book(PAIR, 50))
            assert len(book['asks']) == min(50, resting)
            assert not book['bids']
            assert book['asks'][0] == (
                fixed('100'),
                fixed(str((resting + 99) // 100)),
                (resting + 99) // 100,
            )
            sale = measure(times['addAsk'], lambda n=i: ask(n))
            measure(times['cancelAsk'], lambda oid=sale: ex.cancel_order('maker', oid))
            buy = measure(times['addBid'], lambda n=i: bid(n))
            measure(times['cancelBid'], lambda oid=buy: ex.cancel_order('buyer', oid))

        assert len(ex.orders()) == resting
        assert not ex.trades(PAIR)
        assert ex.balance('maker', 'BTC').frozen == fixed(str(resting))
        assert ex.balance('buyer', 'USDT').frozen == 0
        assert ex.store.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    return {name: series[2:] for name, series in times.items()}


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--resting', type=int, default=1000)
    parser.add_argument('--rounds', type=int, default=201)
    args = parser.parse_args()
    if min(vars(args).values()) <= 0:
        parser.error('Use positive counts')
    with TemporaryDirectory(dir='.') as directory:
        report(vars(args), orders(Path(directory) / 'orders.db', **vars(args)))


if __name__ == '__main__':
    main()
