"""Auction queries must distinguish continuous executions from a listing uncross."""

from fastapi.testclient import TestClient

from agory import Exchange
from agory.market import public_data
from agory.server import create_app

from tests.test_swap import SPOT, SYM, Clock, setup, trade


PATH = '/api/v5/market/call-auction-details'


def test_direct_listings_have_no_auction_print_or_imbalance():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        ex.place_order('a', SYM, side='buy', price='99', size='3', mode='cross')
        ex.place_order('seller', SPOT, side='sell', price='101', size='2')
        clock.time += 100
        for kind, symbol in [('SPOT', SPOT), ('SWAP', SYM)]:
            seq = ex.store.sequence
            assert public_data(ex, PATH, {'instId': symbol}) == [
                {
                    'instId': symbol,
                    'eqPx': '',
                    'matchedSz': '0',
                    'unmatchedSz': '0',
                    'auctionEndTime': '',
                    'state': 'continuous_trading',
                    'ts': str(clock.time),
                }
            ]
            (m,) = public_data(ex, '/api/v5/public/instruments', {'instType': kind})
            assert isinstance(m, dict)
            assert m['listTime'] == str(clock.time - 100)
            assert m['contTdSwTime'] == m['auctionEndTime'] == ''
            assert ex.store.sequence == seq


def test_public_auction_validation_and_shared_rate_limit():
    app = create_app()
    with TestClient(app) as client:
        clock = Clock()
        app.state.limits.clock = clock
        for query, status, code in [
            ({}, 400, '50014'),
            ({'instId': ''}, 400, '50014'),
            ({'instId': 'MISSING-USDT'}, 200, '51001'),
        ]:
            reply = client.get(PATH, params=query)
            assert (reply.status_code, reply.json()['code']) == (status, code)
            assert not reply.json()['data']
        for i in range(17):
            symbol = SPOT if i % 2 else SYM
            reply = client.get(PATH, params={'instId': symbol}).json()
            assert reply['code'] == '0'
            assert reply['data'][0]['instId'] == symbol
        assert client.get(PATH, params={'instId': SPOT}).json()['code'] == '50011'
        clock.time += 2000
        assert client.get(PATH, params={'instId': SYM}).json()['code'] == '0'
