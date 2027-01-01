"""Channel-specific public snapshots, deltas and per-match identities."""

from itertools import product
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, depth
from agory.market import public_data
from agory.models import UNIT, fmt
from agory.server import create_app
from agory.ws import Subscription

from tests.test_spot import PAIR, setup
from tests.test_streams import subscription
from tests.test_swap import Clock


@pytest.mark.parametrize('bids', [False, True])
def test_sorted_deltas_match_a_price_map_for_all_small_book_shapes(bids: bool) -> None:
    prices = sorted([1, UNIT, UNIT + 1, 10**24 - 1], reverse=bids)
    for old_mask, new_mask in product(range(16), repeat=2):
        prior = {p: (UNIT, 1) for i, p in enumerate(prices) if old_mask & (1 << i)}
        current = {
            p: (UNIT + (i == 1), 2 if i == 2 else 1)
            for i, p in enumerate(prices)
            if new_mask & (1 << i)
        }
        expected = tuple(
            (fmt(price), fmt(size), '0', str(count))
            for price in prices
            if prior.get(price) != current.get(price)
            for size, count in [current.get(price, (0, 0))]
        )
        assert (
            depth._levels(
                tuple((p, *value) for p, value in current.items()),
                tuple((p, *value) for p, value in prior.items()),
                bids=bids,
            )
            == expected
        )


def test_share_data_without_sharing_sequence_or_mutable_messages():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for i in range(400):
            ex.place_order('A', PAIR, side='sell', size='0.01', price=str(10 + i))
        first, second = (Subscription(subscription('books')) for _ in range(2))
        with patch.object(depth, '_encode', wraps=depth._encode) as encode:
            snapshot = first.read(ex, '')[0]['data'][0]
            original = snapshot['seqId']
            snapshot['asks'][0][0] = 'edited'
            # A new subscriber starts at the current sequence even when the
            # changed order was below the depth visible to existing readers.
            ex.place_order('A', PAIR, side='sell', size='0.01', price='500')
            clock.time += 100
            assert not first.read(ex, '')
            other = second.read(ex, '')[0]['data'][0]
            assert other['seqId'] > original
            assert other['asks'][0][0] == '10'
            assert encode.call_count == 1
            ex.place_order('B', PAIR, side='buy', size='0.01', price='10')
            clock.time += 100
            a = first.read(ex, '')[0]['data'][0]
            a['asks'][0][1] = 'edited'
            b = second.read(ex, '')[0]['data'][0]
            assert a['prevSeqId'] == original
            assert b['prevSeqId'] == other['seqId']
            assert a['seqId'] == b['seqId']
            assert b['asks'] == [['10', '0', '0', '0'], ['500', '0.01', '0', '1']]
            assert encode.call_count == 2


def test_delayed_reader_gets_its_own_delta_and_rejoins():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        fast, slow = (Subscription(subscription('books')) for _ in range(2))
        assert fast.read(ex, '') == slow.read(ex, '')
        old = slow.cursor.sequence
        ex.place_order('A', PAIR, side='sell', size='1', price='15')
        clock.time += 100
        assert fast.read(ex, '')[0]['data'][0]['asks'] == [['15', '1', '0', '1']]
        ex.place_order('B', PAIR, side='buy', size='2', price='10')
        clock.time += 100
        update = fast.read(ex, '')[0]['data'][0]
        assert update['asks'] == []
        lagged = slow.read(ex, '')[0]['data'][0]
        assert lagged['prevSeqId'] == old
        assert lagged['seqId'] == update['seqId']
        assert lagged['asks'] == [['15', '1', '0', '1']]
        assert lagged['bids'] == [['10', '2', '0', '1']]
        ex.place_order('A', PAIR, side='sell', size='1', price='10')
        clock.time += 100
        assert slow.read(ex, '') == fast.read(ex, '')


def test_book_chain_survives_gaps_idle_and_reset() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        arg = subscription('books')
        book = Subscription(arg)
        ex.place_order('B', PAIR, side='buy', price='9', size='1')
        (initial,) = book.read(ex, '')
        snap = initial['data'][0]
        assert snap['prevSeqId'] == -1
        assert snap['checksum'] == 0
        ex.credit('A', 'BTC', '1')
        assert Subscription(arg).read(ex, '')[0]['data'][0]['seqId'] == snap['seqId']
        assert public_data(ex, '/api/v5/market/books', {'instId': PAIR}) == [
            {'bids': snap['bids'], 'asks': snap['asks'], 'ts': snap['ts'], 'seqId': snap['seqId']}
        ]
        clock.time += 59999
        assert not book.read(ex, '')
        clock.time += 1
        (idle,) = book.read(ex, '')
        assert idle['action'] == 'update'
        assert idle['data'] == [
            dict(snap, ts=str(clock.time), prevSeqId=snap['seqId'], bids=[], asks=[])
        ]
        ex.place_order('A', PAIR, side='sell', price='12', size='1')
        clock.time += 100
        gap = book.read(ex, '')[0]['data'][0]
        assert gap['prevSeqId'] == snap['seqId']
        assert gap['seqId'] > gap['prevSeqId'] + 1
        # A receiver that missed the last update must discard its local book.
        ex.place_order('A', PAIR, side='sell', price='13', size='1')
        clock.time += 100
        delta = book.read(ex, '')[0]['data'][0]
        assert delta['prevSeqId'] == gap['seqId'] != snap['seqId']
        reset = Subscription(arg)
        fresh = reset.read(ex, '')[0]['data'][0]
        assert fresh['prevSeqId'] == -1
        assert fresh['seqId'] == delta['seqId']
        assert [row[0] for row in fresh['asks']] == ['12', '13']
        # A reset can decrease seqId. Preserve the link and continue from the new ID.
        reset.cursor.sequence = 10**12
        ex.place_order('B', PAIR, side='buy', price='10', size='1')
        clock.time += 100
        restart = reset.read(ex, '')[0]['data'][0]
        assert restart['prevSeqId'] == 10**12
        assert restart['seqId'] < restart['prevSeqId']
        ex.place_order('B', PAIR, side='buy', price='11', size='1')
        clock.time += 100
        assert reset.read(ex, '')[0]['data'][0]['prevSeqId'] == restart['seqId']


@pytest.mark.parametrize('channel', ['books5', 'bbo-tbt'])
def test_quiet_snapshot_only_depth_repeats_full_levels(channel: str) -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        book = Subscription(subscription(channel))
        ex.place_order('A', PAIR, side='sell', price='12', size='1')
        initial = book.read(ex, '')[0]
        assert set(initial) == {'arg', 'data'}
        row = initial['data'][0]
        assert set(row) == {'ts', 'bids', 'asks', 'seqId'}
        clock.time += 60000
        latest = book.read(ex, '')[0]
        assert latest['data'] == [dict(row, ts=str(clock.time))]
        assert not book.read(ex, '')


def test_trade_streams_differentiate_price_order_and_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        public = Subscription(subscription('trades'))
        business = Subscription(subscription('trades-all'))
        for sub in (public, business):
            assert sub.read(ex, '') == []
        for price in ('10', '10', '11'):
            ex.place_order('A', PAIR, side='sell', price=price, size='1')
        for size in ('2.5', '0.5'):
            ex.place_order('B', PAIR, side='buy', price='11', size=size)
        single = [f['data'][0] for f in business.read(ex, '')]
        monkeypatch.setattr('agory.streams.PAGE', 1)
        agg = [public.read(ex, '')[0]['data'][0] for _ in range(3)]
        assert [r['tradeId'] for r in single] == [t.id for t in reversed(ex.trades(PAIR))]
        assert [r['sz'] for r in single] == ['1', '1', '0.5', '0.5']
        assert all(
            set(r) == {'instId', 'tradeId', 'px', 'sz', 'side', 'source', 'ts'} for r in single
        )
        assert [r['count'] for r in agg] == ['2', '1', '1']
        assert [r['tradeId'] for r in agg] == [r['tradeId'] for r in single[1:]]
        assert [r['sz'] for r in agg] == ['2', '0.5', '0.5']
        assert all(
            r['side'] == 'buy' and r['source'] == '0' and type(r['seqId']) is int for r in agg
        )
        assert not public.read(ex, '')
        assert not business.read(ex, '')


def test_over_two_thousand_matches_are_drained_in_bounded_ordered_pages() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.credit('A', 'BTC', '21')
        sub = Subscription(subscription('trades'))
        assert not sub.read(ex, '')
        ex.place_order('A', PAIR, side='sell', price='10', size='21')
        for _ in range(2001):
            ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        expected = [t.id for t in reversed(ex.trades(PAIR, limit=2001))]
        got = []
        while frames := sub.read(ex, ''):
            assert 0 < len(frames) <= 256
            got.extend(frame['data'][0]['tradeId'] for frame in frames)
            assert len(got) <= len(expected)
        assert len(got) == 2001
        assert got == expected
        assert not Subscription(sub.arg).read(ex, '')


def test_reconnect_sends_new_non_empty_snapshot() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('A')
        ex.credit('A', 'BTC', '2')
        arg = subscription('books')
        for n in range(2):
            with web.websocket_connect('/ws/v5/public') as ws:
                ws.send_json({'id': 'sync', 'op': 'subscribe', 'args': [arg]})
                assert ws.receive_json()['id'] == 'sync'
                snap = ws.receive_json()
                assert snap['action'] == 'snapshot'
                assert snap['data'][0]['prevSeqId'] == -1
                assert len(snap['data'][0]['asks']) == n
                ex.place_order('A', PAIR, side='sell', price=str(10 + n), size='1')
                msg = ws.receive_json()
                assert msg['action'] == 'update'
                assert msg['data'][0]['prevSeqId'] == snap['data'][0]['seqId']
                assert msg['data'][0]['checksum'] == 0
