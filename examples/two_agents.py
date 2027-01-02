"""Run a local two-account market, recover it and close a perpetual position."""

from pathlib import Path
from tempfile import TemporaryDirectory

from agory import Exchange, fmt


SPOT = 'BTC-USDT'
SWAP = 'BTC-USDT-SWAP'


def demo_time() -> int:
    # Both sections share a fixed time to keep the example independent of funding boundaries.
    return 1_800_000_000_000


def run(path: Path) -> None:
    with Exchange(path, clock=demo_time) as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SWAP, initial_limit='0.05')
        ex.create_account('A')
        ex.create_account('B')
        ex.credit('A', 'BTC', '10', command_id='seed-btc')
        ex.credit('B', 'USDT', '1000', command_id='seed-usdt')
        ask = ex.place_order('A', SPOT, side='sell', price='100', size='10', command_id='ask')
        buy = ex.place_order('B', SPOT, side='buy', price='101', size='4', command_id='buy')
        order = ex.get_order('A', ask.order_id)
        assert order.state == 'partially_filled'
        assert fmt(order.filled) == '4'
        assert fmt(order.remaining) == '6'
        assert fmt(ex.balance('A', 'BTC').frozen) == '6'
        assert ex.fills('A')[0].trade_id == ex.fills('B')[0].trade_id
        assert fmt(ex.fills('B')[0].price) == '100'
        assert fmt(ex.balance('B', 'USDT').available) == '600'

    with Exchange(path, clock=demo_time) as ex:
        # The client can replay the same command if it missed the first reply.
        again = ex.place_order('B', SPOT, side='buy', price='101', size='4', command_id='buy')
        assert again == buy
        assert len(ex.trades(SPOT)) == 1
        ex.cancel_order('A', ask.order_id)
        assert ex.get_order('A', ask.order_id).state == 'canceled'
        assert fmt(ex.balance('A', 'BTC').available) == '6'
        assert fmt(ex.balance('A', 'USDT').available) == '400'
        assert fmt(ex.balance('B', 'BTC').available) == '4'
        assert fmt(ex.swap_status(SWAP).index_price) == '100'

        ex.set_leverage('A', SWAP, 5, mode='isolated')
        ex.place_order('B', SWAP, mode='cross', side='sell', price='100', size='1')
        ex.place_order('A', SWAP, mode='isolated', side='buy', kind='market', size='1')
        assert fmt(ex.positions('A')[0].margin) == '20'
        ex.place_order('B', SWAP, mode='cross', side='buy', price='105', size='1', reduce_only=True)
        close = ex.close_position('A', SWAP, 'isolated')
        assert ex.get_order('A', close.order_id).state == 'filled'
        assert fmt(ex.position_history('A')[0].realized_pnl) == '5'
        assert not ex.orders()
        assert not ex.positions('A')
        assert not ex.positions('B')
        assert fmt(ex.balance('A', 'USDT').available) == '405'
        assert fmt(ex.balance('B', 'USDT').available) == '595'


if __name__ == '__main__':
    with TemporaryDirectory() as directory:
        run(Path(directory) / 'demo.sqlite3')
    print('Spot 4 of 10 filled at 100, 6 canceled after restart. Swap PnL +5 / -5 USDT.')  # noqa: T201 - command-line result
