"""REST refresh, WS depth separation, visibility and sequenced level updates."""

from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.market import public_data
from agory.server import create_app
from agory.ws import Subscription

from tests.test_rpi import place, seed
from tests.test_swap import SPOT, SYM, Clock, check


PATH = '/api/v5/market/books-rpi'


def side(channel: str, symbol: str = SPOT) -> Subscription:
    return Subscription({'channel': channel, 'instId': symbol})


def read(ex: Exchange, sub: Subscription, action: str = '') -> dict[str, Any]:
    (frame,) = sub.read(ex, '')
    assert frame.get('action', '') == action
    (row,) = frame['data']
    assert ('checksum' in row) == (sub.arg['channel'] == 'books')
    return row


def snapshot(ex: Exchange, symbol: str = SPOT, **kw: str) -> dict[str, Any]:
    (data,) = public_data(ex, PATH, {'instId': symbol, **kw})
    assert isinstance(data, dict)
    return data


@pytest.mark.parametrize('symbol', [SPOT, SYM])
@pytest.mark.parametrize(('direction', 'key'), [('buy', 'bids'), ('sell', 'asks')])
def test_same_price_organic_and_rpi_have_independent_views(symbol: str, direction: str, key: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        seed(ex, symbol)
        place(ex, 'a', direction, '100', '50', symbol=symbol)
        place(ex, 'c', direction, '100', '1', kind='limit', symbol=symbol)
        place(ex, 'b', direction, '100', '50', symbol=symbol)
        ordinary = side('books', symbol)
        combined = side('books-rpi', symbol)
        special = side('bbo-rpi-tbt', symbol)
        assert read(ex, ordinary, 'snapshot')[key] == [['100', '1', '0', '1']]
        assert read(ex, side('bbo-tbt', symbol))[key] == [['100', '1', '0', '1']]
        first = read(ex, combined, 'snapshot')
        assert first == dict(snapshot(ex, symbol), prevSeqId=-1)
        assert first[key] == [['100', '101', '1', '3']]
        assert read(ex, special)[key] == [['100', '100', '0', '2']]
        taker = 'buy' if direction == 'sell' else 'sell'
        place(ex, 'buyer', taker, '100', '2', kind='limit', symbol=symbol, rpi_taker_access=True)
        clock.time += 9
        assert not special.read(ex, '')
        clock.time += 1
        assert read(ex, special)[key] == [['100', '99', '0', '2']]
        clock.time += 89
        assert not combined.read(ex, '')
        clock.time += 1
        delta = read(ex, combined, 'update')
        assert delta['prevSeqId'] == first['seqId'] < delta['seqId']
        assert delta[key] == [['100', '99', '0', '2']]
        assert read(ex, ordinary, 'update')[key] == [['100', '0', '0', '0']]
        assert snapshot(ex, symbol)[key] == delta[key]
        clock.time += 60000
        quiet = read(ex, combined, 'update')
        assert quiet['prevSeqId'] == quiet['seqId'] == delta['seqId']
        assert quiet['asks'] == quiet['bids'] == []
        assert read(ex, special)[key] == delta[key]
        check(ex)


def test_hidden_reveal_removes_and_reinserts_without_changing_rpi_best():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        seed(ex)
        maker = place(ex, 'a', 'sell', '99')
        place(ex, 'b', 'sell', '101')
        place(ex, 'c', 'sell', '102', '2', kind='limit')
        combined, best = side('books-rpi'), side('bbo-rpi-tbt')
        assert read(ex, best)['asks'] == [['99', '6', '0', '1']]
        initial = read(ex, combined, 'snapshot')
        assert initial['asks'] == [
            ['99', '6', '0', '1'],
            ['101', '6', '0', '1'],
            ['102', '2', '2', '1'],
        ]
        assert snapshot(ex)['asks'] == initial['asks'][:1]
        blocker = place(ex, 'buyer', 'buy', '100', kind='limit')
        clock.time += 100
        hidden = read(ex, combined, 'update')
        assert hidden['asks'] == [['99', '0', '0', '0']]
        assert hidden['bids'] == [['100', '6', '6', '1']]
        assert not best.read(ex, '')
        assert snapshot(ex, sz='400')['asks'] == initial['asks'][1:]
        ex.cancel_order('buyer', blocker.id)
        clock.time += 100
        visible = read(ex, combined, 'update')
        assert visible['asks'] == initial['asks'][:1]
        assert visible['bids'] == [['100', '0', '0', '0']]
        assert visible['prevSeqId'] == hidden['seqId']
        ex.cancel_order('a', maker.id)
        clock.time += 100
        assert read(ex, best)['asks'] == [['101', '6', '0', '1']]


def test_crossed_improvements_only_on_rpi_bbo():
    with Exchange() as ex:
        seed(ex, levels=0)
        place(ex, 'b', 'sell', '99')
        regular = place(ex, 'buyer', 'buy', '100', kind='limit')
        place(ex, 'a', 'buy', '101')
        ex.cancel_order('buyer', regular.id)
        combined = snapshot(ex)
        assert combined['bids'] == combined['asks'] == []
        first = read(ex, side('bbo-rpi-tbt'))
        assert first['asks'] == [['99', '6', '0', '1']]
        assert first['bids'] == [['101', '6', '0', '1']]


def test_rpi_feed_falls_back_to_organic_size_with_no_program():
    with Exchange() as ex:
        seed(ex)
        ex.configure_rpi(SPOT, None)
        place(ex, 'buyer', 'buy', '100', '1', kind='limit')
        assert snapshot(ex)['bids'] == [['100', '1', '1', '1']]
        special = read(ex, side('bbo-rpi-tbt'))
        assert special['asks'] == special['bids'] == []
        for sz in ('0', '401', '1.0'):
            with pytest.raises(ExchangeError, match='Invalid sz'):
                snapshot(ex, sz=sz)


def test_wait_does_not_hold_transaction_and_publishes_newest_book():
    app = create_app()
    with TestClient(app) as client:
        ex = app.state.exchange
        ex.create_account('buyer')
        ex.credit('buyer', 'USDT', '500')
        calls = []

        async def refresh(delay: float) -> None:
            assert not ex.store.db.in_transaction
            calls.append(delay)
            place(ex, 'buyer', 'buy', '100', '1', kind='limit')

        with patch('agory.server.sleep', refresh):
            assert client.get(PATH + '?instId=' + SPOT + '&sz=401').json()['code'] == '51000'
            row = client.get(PATH + '?instId=' + SPOT).json()['data'][0]
        assert len(calls) == 1
        assert 0 < calls[0] <= 0.2
        assert row['bids'] == [['100', '1', '1', '1']]


def test_depth_pushes_follow_the_documented_order_on_one_connection():
    expected = ['bbo-tbt', 'bbo-rpi-tbt', 'books', 'books-rpi', 'books5']
    with TestClient(create_app()) as client, client.websocket_connect('/ws/v5/public') as ws:
        ws.send_json(
            {
                'op': 'subscribe',
                'args': [{'channel': c, 'instId': SPOT} for c in reversed(expected)],
            }
        )
        events = [ws.receive_json() for _ in range(len(expected) * 2)]
        assert [e['arg']['channel'] for e in events if 'data' in e] == expected


def test_400th_level_leaves_and_returns_as_rpi_quote_changes():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        seed(ex)
        for i in range(400):
            place(ex, 'seller', 'sell', str(110 + i), '0.01', kind='limit')
        combined = side('books-rpi')
        first = read(ex, combined, 'snapshot')
        assert len(first['asks']) == 400
        maker = place(ex, 'a', 'sell', '109')
        clock.time += 100
        assert read(ex, combined, 'update')['asks'] == [
            ['109', '6', '0', '1'],
            ['509', '0', '0', '0'],
        ]
        assert snapshot(ex, sz='400')['asks'][-1][0] == '508'
        ex.cancel_order('a', maker.id)
        clock.time += 100
        assert read(ex, combined, 'update')['asks'] == [
            ['109', '0', '0', '0'],
            ['509', '0.01', '0.01', '1'],
        ]
