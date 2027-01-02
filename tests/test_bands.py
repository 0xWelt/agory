"""Order validation and public price bands run against the same simulated clock."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.bands import INITIAL, PATH, STEP, BandQuote
from agory.market import inst_id_code, public_data
from agory.server import create_app
from agory.trading import ACCOUNT, TRADE, private_data, trade_request
from agory.ws import Subscription

from tests.test_limits import get, post
from tests.test_swap import MAX_AGE, SPOT, SYM, Clock, check, setup, spot
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path

ARG = {'channel': 'price-limit', 'instId': SYM}
ORDER = TRADE + 'order'
BID = {
    'instId': SYM,
    'side': 'buy',
    'tdMode': 'isolated',
    'ordType': 'limit',
    'sz': '1',
    'px': '110',
}


def quote(ex: Exchange, symbol: str = SYM) -> tuple[object, object]:
    row = public_data(ex, PATH, {'instId': symbol})[0]
    assert isinstance(row, dict)
    assert row['enabled'] == bool(row['buyLmt'] and row['sellLmt'])
    return row['buyLmt'], row['sellLmt']


def test_listing_transition_tick_rounding_and_stale_state():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        assert quote(ex) == ('', '')
        clock.time += INITIAL - STEP
        spot(ex, '100.03')
        assert quote(ex) == ('102.03', '98.03')
        assert quote(ex, SPOT) == ('', '')
        clock.time += STEP
        assert quote(ex) == quote(ex, SPOT) == ('100.53', '99.53')
        clock.time += MAX_AGE
        assert quote(ex) == quote(ex, SPOT) == ('', '')
        spot(ex, '100.03')
        ex.set_market_enabled(SYM, enabled=False)
        assert quote(ex) == ('', '')
        ex.set_market_enabled(SYM, enabled=True)
        assert quote(ex) == ('100.53', '99.53')
        ex.add_spot('ETH-BTC')
        assert quote(ex, 'ETH-BTC') == ('', '')


def test_quote_window_is_time_weighted_sparse_and_replayable(tmp_path: Path):
    db = tmp_path / 'bands.sqlite'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        setup(ex, cold=True)
        clock.time += INITIAL
        spot(ex)
        ex.place_order('a', SYM, side='buy', mode='cross', size='1', price='99.9')
        oid = ex.place_order('b', SYM, side='sell', mode='cross', size='1', price='100.5').order_id
        ex.tick()
        assert quote(ex) == ('100.7', '99.7')
        clock.time += STEP
        seq = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == seq
        clock.time += STEP
        ex.amend_order('b', oid, price='100.2')
        ex.tick()
        assert quote(ex) == ('100.65', '99.65')
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        assert quote(ex) == ('100.65', '99.65')
        clock.time += STEP
        ex.cancel_order('b', oid)
        ex.tick()
        assert quote(ex) == ('100.65', '99.65')
        clock.time += MAX_AGE
        spot(ex)
        ex.tick()
        assert quote(ex) == ('100.5', '99.5')
        check(ex)


def test_rollback_and_duplicate_quote_slots_do_not_leak_cached_premiums():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        clock.time += INITIAL
        spot(ex)
        slot = clock.time // STEP
        assert quote(ex) == ('100.5', '99.5')
        with pytest.raises(RuntimeError), ex.store.transaction(write=True):
            ex.store.put('sample', BandQuote(slot, 500000000, slot + 2), symbol=SYM)
            assert quote(ex) == ('101', '100')
            raise RuntimeError
        with ex.store.transaction(write=True):
            ex.store.put('sample', BandQuote(slot, -500000000, slot + 2), symbol=SYM)
            assert quote(ex) == ('100', '99')
        assert quote(ex) == ('100', '99')
        assert quote(ex) == ('100', '99')


def test_depth_change_latency_and_index_expiry_without_a_new_event():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        sub = Subscription(ARG)
        assert not sub.read(ex, '')[0]['data'][0]['enabled']
        spot(ex)
        clock.time += STEP - 1
        assert not sub.read(ex, '')
        clock.time += 1
        row = sub.read(ex, '')[0]['data'][0]
        assert row == public_data(ex, PATH, {'instId': SYM})[0]
        clock.time += STEP
        assert not sub.read(ex, '')
        clock.time += MAX_AGE
        assert not sub.read(ex, '')[0]['data'][0]['enabled']


@pytest.mark.parametrize(
    ('symbol', 'mode', 'side', 'expected'),
    [
        (SPOT, 'cash', 'buy', '100.5'),
        (SPOT, 'cash', 'sell', '99.5'),
        (SYM, 'cross', 'buy', '100.5'),
        (SYM, 'isolated', 'sell', '99.5'),
    ],
)
def test_outside_price_rejection_auto_adjustment_and_replay(
    symbol: str, mode: str, side: str, expected: str
):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        clock.time += INITIAL
        spot(ex)
        ex.credit('a', 'BTC', '5')
        params = dict(
            BID, instId=symbol, tdMode=mode, side=side, px='110' if side == 'buy' else '90'
        )
        before = ex.balance('a', 'USDT')
        assert trade_request(ex, 'a', ORDER, params)['data'][0]['sCode'] == '51006'
        assert not ex.orders('a')
        assert ex.balance('a', 'USDT') == before
        params['pxAmendType'] = '1'
        placed = trade_request(ex, 'a', ORDER, params, command_id='once')
        oid = placed['data'][0]['ordId']
        assert fmt(ex.get_order('a', oid).price) == expected
        assert trade_request(ex, 'a', ORDER, params, command_id='once') == placed
        ref = {'instId': symbol, 'ordId': oid, 'newPx': params['px']}
        amended = TRADE + 'amend-order'
        assert trade_request(ex, 'a', amended, ref)['data'][0]['sCode'] == '51006'
        accepted = trade_request(ex, 'a', amended, dict(ref, pxAmendType='1', newSz='2'))
        assert accepted['code'] == '0'
        assert fmt(ex.get_order('a', oid).price) == expected
        denied = trade_request(ex, 'a', amended, dict(ref, cxlOnFail=True))
        assert denied['data'][0]['sCode'] == '51006'
        assert not ex.orders('a')
        check(ex)


def test_signed_batch_and_websocket_share_live_band_and_contract():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        for owner in ('a', 'buyer', 'seller'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '1000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        key = app.state.identity.new_key('a', 'agent', trade=True)
        for prefix in (ACCOUNT, '/api/v5/public/'):
            target = prefix + 'instruments?instType=SWAP'
            current = get(web, key, target)['data'][0]
            assert (current['initPxLmtPct'], current['floatPxLmtPct'], current['maxPxLmtPct']) == (
                '0.02',
                '0.005',
                '0.01',
            )
        placed = post(
            web,
            key,
            TRADE + 'batch-orders',
            [BID, dict(BID, pxAmendType='1'), dict(BID, pxAmendType='2')],
        )
        assert [r['sCode'] for r in placed['data']] == ['51006', '0', '51000']
        oid = placed['data'][1]['ordId']
        login(ws, key, ex.store.clock())
        args = {'instIdCode': inst_id_code(SYM), 'ordId': oid, 'newPx': '120', 'pxAmendType': '1'}
        ws.send_json({'id': 'w', 'op': 'amend-order', 'args': [args]})
        assert ws.receive_json()['code'] == '0'
        assert fmt(ex.get_order('a', oid).price) == '102'
        assert private_data(ex, 'a', ORDER, {'instId': SYM, 'ordId': oid})[0]['px'] == '102'


def test_local_listing_width_and_order_parameter_validation():
    with Exchange() as ex:
        ex.add_spot(SPOT)
        for width in ('0', '1', '10', '-1'):
            with pytest.raises(ExchangeError):
                ex.add_swap(SYM, initial_limit=width)
        ex.add_swap(SYM, initial_limit='0.05')
        rows = public_data(ex, '/api/v5/public/instruments', {'instType': 'SWAP'})
        assert isinstance(rows[0], dict)
        assert rows[0]['initPxLmtPct'] == '0.05'
        ex.create_account('a')
        for value in ('', 0, 1, True, False, '+1', []):
            rejected = trade_request(ex, 'a', ORDER, dict(BID, pxAmendType=value))
            assert rejected['data'][0]['sCode'] == '51000'
