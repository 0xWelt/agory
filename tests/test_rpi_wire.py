"""Protocol boundaries for retail price improvement."""

from typing import Any

import pytest

from agory import Exchange
from agory.market import inst_id_code, public_data
from agory.streams import MarketCursor, market_update
from agory.trading import ACCOUNT, TRADE, private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_rpi import place, seed
from tests.test_swap import SPOT, SYM, Clock, check, setup


INSTRUMENTS = '/api/v5/public/instruments'
ORDER = TRADE + 'order'
CHANGE = TRADE + 'amend-order'
ASK = {'instId': SPOT, 'tdMode': 'cash', 'ordType': 'rpi', 'side': 'sell', 'px': '100', 'sz': '6'}
BID = dict(ASK, ordType='limit', side='buy', sz='1')
FEED = {'channel': 'orders', 'instType': 'SPOT'}


def send(
    ex: Exchange,
    who: str,
    endpoint: str,
    payload: dict[str, Any],
    *,
    ws: bool = False,
    batch: bool = False,
) -> dict[str, Any]:
    if batch:
        endpoint = endpoint.removesuffix('order') + 'batch-orders'
    if ws:
        payload = dict(payload)
        payload['instIdCode'] = inst_id_code(payload.pop('instId'))
    reply = trade_request(ex, who, endpoint, [payload] if batch else payload, websocket=ws)
    assert reply['code'] == '0', reply
    return reply['data'][0]


@pytest.mark.parametrize('ws', [False, True])
@pytest.mark.parametrize('batch', [False, True])
def test_rpi_create_opt_in_amend_omission_and_reenable(ws: bool, batch: bool):
    with Exchange(clock=Clock()) as ex:
        seed(ex)
        maker = send(ex, 'a', ORDER, ASK, ws=ws, batch=batch)['ordId']
        take = send(ex, 'buyer', ORDER, dict(BID, px='98', rpiTakerAccess=True), ws=ws, batch=batch)
        ref = {'instId': SPOT, 'ordId': take['ordId']}
        send(ex, 'buyer', CHANGE, dict(ref, newPx='101'), ws=ws, batch=batch)
        assert private_data(ex, 'buyer', ORDER, ref)[0]['state'] == 'live'
        assert not ex.fills('a')
        send(ex, 'buyer', CHANGE, dict(ref, newSz='2', rpiTakerAccess=True), ws=ws, batch=batch)
        assert private_data(ex, 'buyer', ORDER, ref)[0]['state'] == 'filled'
        assert ex.fills('a')[0].order_id == maker
        assert ex.fills('a')[0].rpi
        check(ex)


@pytest.mark.parametrize('symbol', [SPOT, SYM])
def test_account_permissions_do_not_leak_into_public_or_ws_fields(symbol: str):
    with Exchange() as ex:
        setup(ex)
        query = {'instType': 'SWAP' if symbol == SYM else 'SPOT', 'instId': symbol}
        arg = {'channel': 'instruments', 'instType': query['instType']}
        cursor = MarketCursor()
        assert not market_update(ex, arg, cursor)

        def get(who: str) -> dict[str, Any]:
            return private_data(ex, who, ACCOUNT + 'instruments', query)[0]

        assert get('a')['rpi'] == '0'
        ex.configure_rpi(symbol, ('a',), levels=3, bps=18)
        (instrument,) = public_data(ex, INSTRUMENTS, query)
        assert isinstance(instrument, dict)
        assert (instrument['rpiMinLevel'], instrument['rpiMinPxBand']) == ('3', '18')
        assert 'rpi' not in instrument
        assert not check_row(REST['GET ' + INSTRUMENTS], instrument)
        assert get('a')['rpi'] == '2'
        assert get('b')['rpi'] == '1'
        assert not check_row(REST['GET ' + ACCOUNT + 'instruments'], get('a'))
        for frame in market_update(ex, arg, cursor):
            assert not check_row(WS['/ws/v5/public channel instruments'], frame['data'][0])
        fee = private_data(ex, 'a', ACCOUNT + 'trade-fee', {'instType': query['instType']})[0]
        assert fee['feeGroup'][0]['rpiMaker'] == '0'
        assert not check_row(REST['GET ' + ACCOUNT + 'trade-fee'], fee)
        ex.configure_rpi(symbol, None)
        fees = private_data(ex, 'a', ACCOUNT + 'trade-fee', {'instType': query['instType']})
        assert fees[0]['feeGroup'][0]['rpiMaker'] == ''


@pytest.mark.parametrize('ws', [False, True])
def test_rejected_post_only_and_rounded_rpi_notifications(ws: bool):
    with Exchange() as ex:
        seed(ex)
        place(ex, 'buyer', 'buy', '100', '1', kind='limit')
        sub = Subscription(FEED)
        assert not sub.read(ex, 'a')
        for kind, code in [('rpi', '45'), ('post_only', '31')]:
            row = send(ex, 'a', ORDER, dict(ASK, ordType=kind), ws=ws)
            (frame,) = sub.read(ex, 'a')
            update = frame['data'][0]
            assert update['state'] == 'canceled'
            assert update['cancelSource'] == code
            assert update['ordId'] == row['ordId']
            assert not check_row(WS['/ws/v5/private channel orders'], update)
        rounded = send(ex, 'a', ORDER, dict(ASK, rpiPxRound=True), ws=ws)
        events = [x['data'][0] for x in sub.read(ex, 'a')]
        assert [e['state'] for e in events] == ['live', 'live']
        assert all(e['px'] == '100.01' and e['ordId'] == rounded['ordId'] for e in events)
        assert events[0]['amendSource'] == '6'
        assert events[0]['amendResult'] == '0'
        assert not events[1].get('amendSource')
        assert all(not check_row(WS['/ws/v5/private channel orders'], e) for e in events)
        send(
            ex,
            'a',
            CHANGE,
            {
                'instId': SPOT,
                'ordId': rounded['ordId'],
                'newPx': '99',
                'rpiPxRound': True,
                'reqId': 'x',
            },
            ws=ws,
        )
        (frame,) = sub.read(ex, 'a')
        assert frame['data'][0]['amendSource'] == '6'
        assert frame['data'][0]['reqId'] == 'x'
        send(ex, 'c', ORDER, dict(BID, px='101', rpiTakerAccess=True), ws=ws)
        (frame,) = sub.read(ex, 'a')
        assert frame['data'][0]['state'] == 'partially_filled'
        assert not frame['data'][0].get('amendSource')
        check(ex)


@pytest.mark.parametrize(
    'bad',
    [
        {'rpiPxRound': 'true'},
        {'rpiTakerAccess': 1},
        {'rpiPxRound': None},
        {'isElpTakerAccess': True},
        {'ordType': 'elp'},
    ],
)
def test_flags_are_strict_booleans_and_retired_names_are_not_aliases(bad: dict[str, Any]):
    with Exchange() as ex:
        seed(ex)
        assert trade_request(ex, 'a', ORDER, dict(ASK, **bad))['data'][0]['sCode'] == '51000'
        assert not ex.orders('a')


def test_batch_does_not_borrow_another_rows_maker_permission_or_notional():
    with Exchange() as ex:
        seed(ex)
        rows = [
            dict(ASK, sz='4'),
            ASK,
            dict(ASK, reduceOnly=True),
            dict(ASK, attachAlgoOrds=[{'slOrdPx': '-1', 'slTriggerPx': '110'}]),
        ]
        answer = trade_request(ex, 'a', TRADE + 'batch-orders', rows)
        assert answer['code'] == '2'
        assert [r['sCode'] for r in answer['data']] == ['54051', '0', '54039', '54040']
        assert len(ex.orders('a')) == 1
        assert not ex.order_book(SPOT)['asks']
        check(ex)
