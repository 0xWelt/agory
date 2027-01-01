"""Bounded history reads over multiple pages, updates and index rebuilds."""

from typing import TYPE_CHECKING

from agory import Exchange
from agory.market import public_data
from agory.models import Trade
from agory.trading import ACCOUNT, TRADE, private_data

from tests.test_swap import SPOT, Clock


if TYPE_CHECKING:
    from pathlib import Path


def test_old_canceled_order_and_latest_fill_stay_in_creation_order(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / 'trades.db'
    with Exchange(path, clock=clock) as ex:
        ex.add_spot(SPOT)
        for owner, currency in [('buyer', 'USDT'), ('seller', 'BTC')]:
            ex.create_account(owner)
            ex.credit(owner, currency, '30000')
        old = ex.place_order('buyer', SPOT, side='buy', price='90', size='1').order_id
        sell = ex.place_order('seller', SPOT, side='sell', price='100', size='240').order_id
        ids = []
        for _ in range(217):
            clock.time += 60_000
            ids.append(ex.place_order('buyer', SPOT, side='buy', price='101', size='1').order_id)
        ex.amend_order('buyer', old, price='91')
        ex.cancel_order('buyer', old)
        fills = ex.fills('buyer', limit=-1)
        trades = ex.trades(SPOT, limit=-1)
        seq = ex.store.sequence
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        for endpoint in ['orders-history', 'orders-history-archive']:

            def page(after: str, route: str = endpoint) -> list[str]:
                query = {'instType': 'SPOT', 'after': after, 'limit': '100'}
                return [row['ordId'] for row in private_data(ex, 'buyer', TRADE + route, query)]

            a = page('99999999999999999999')
            b = page(a[-1])
            c = page(b[-1])
            assert a + b + c == [*reversed(ids), old]
            assert page(c[-1]) == []
        filtered = private_data(
            ex,
            'buyer',
            TRADE + 'orders-history',
            {'instType': 'SPOT', 'state': 'canceled', 'limit': '1'},
        )
        assert [row['ordId'] for row in filtered] == [old]
        (pending,) = private_data(ex, 'seller', TRADE + 'orders-pending', {})
        assert pending['ordId'] == sell
        assert pending['tradeId'] == trades[0].id
        assert pending['accFillSz'] == '217'
        (row,) = private_data(ex, 'buyer', TRADE + 'fills', {'ordId': ids[0], 'limit': '1'})
        assert row['billId'] == fills[-1].id
        assert row['tradeId'] == trades[-1].id
        bills = private_data(ex, 'buyer', ACCOUNT + 'bills', {'type': '2', 'ccy': 'USDT'})
        assert [row['tradeId'] for row in bills] == [t.id for t in trades[:100]]
        assert all(b['ordId'] in ids for b in bills)
        assert not private_data(ex, 'buyer', TRADE + 'fills', {'before': '99999999999999999999'})
        assert ex.store.sequence == seq


def test_market_history_and_candles_across_sample_pages():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        ex.add_spot(SPOT)
        ex.add_swap(SPOT + '-SWAP')
        for owner, currency in [('a', 'USDT'), ('b', 'BTC')]:
            ex.create_account(owner)
            ex.credit(owner, currency, '100000')
        ex.place_order('b', SPOT, side='sell', price='50', size='300')
        for _ in range(267):
            clock.time += 60_000
            ex.place_order('a', SPOT, side='buy', price='50', size='1')
        trades = ex.trades(SPOT, limit=-1)
        assert list(ex.store.samples(Trade, SPOT)) == trades
        m = '/api/v5/market/'
        params = {'instId': SPOT, 'after': trades[125].id, 'before': trades[163].id}
        page = public_data(ex, m + 'history-trades', params)
        assert [t['tradeId'] for t in page if isinstance(t, dict)] == [
            t.id for t in trades[126:163]
        ]
        assert (
            public_data(ex, m + 'history-trades', dict(params, before='99999999999999999999')) == []
        )
        bars = public_data(ex, m + 'history-candles', {'instId': SPOT, 'limit': '300'})
        assert len(bars) == 267
        assert len({b[0] for b in bars if isinstance(b, list)}) == 267
        page = public_data(
            ex, m + 'history-index-candles', {'instId': SPOT, 'after': str(trades[199].time - 1000)}
        )
        assert len(page) == 67
