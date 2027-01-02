"""Trailing extremes, activation, an independent business channel and market execution."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, fmt
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_algo import AMEND, ARG, CANCEL, HISTORY, NEW, PENDING, detail, place
from tests.test_stops import submit
from tests.test_swap import SPOT, SYM, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

TRAIL = {'instId': SPOT, 'tdMode': 'cash', 'side': 'sell', 'ordType': 'move_order_stop', 'sz': '1'}
ADV = {'channel': 'algo-advance', 'instType': 'ANY'}


def test_spot_activation_extreme_rebuild_and_fill(tmp_path: Path) -> None:
    db = tmp_path / 'trails.sqlite'
    with Exchange(db) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '3')
        oid = submit(ex, dict(TRAIL, callbackRatio='0.05', activePx='105'))
        spot(ex, '90')
        assert detail(ex, oid)['moveTriggerPx'] == ''
        spot(ex, '106')
        assert detail(ex, oid)['moveTriggerPx'] == '100.7'
        spot(ex, '110')
        assert detail(ex, oid)['moveTriggerPx'] == '104.5'
        spot(ex, '108')
        assert detail(ex, oid)['moveTriggerPx'] == '104.5'
        assert not ex.balance('a', 'BTC').frozen
        ex.store.rebuild()
    with Exchange(db) as ex:
        feed = Subscription(dict(ADV, algoId=oid))
        (snapshot,) = feed.read(ex, 'a')
        assert snapshot['data'][0]['moveTriggerPx'] == '104.5'
        ex.place_order('b', SPOT, side='buy', price='104', size='1')
        spot(ex, '104.5')
        row = detail(ex, oid)
        assert row['state'] == 'effective'
        (fired,) = feed.read(ex, 'a')
        assert not check_row(WS['/ws/v5/business channel algo-advance'], fired['data'][0])
        child = ex.get_order('a', row['ordId'])
        assert (child.kind, child.source, child.state) == ('market', '25', 'filled')
        assert fmt(ex.balance('a', 'USDT').available) == '10104'
        assert not Subscription(ADV).read(ex, 'a')
        assert private_data(
            ex, 'a', HISTORY, {'ordType': 'move_order_stop', 'state': 'effective'}
        ) == [row]
        check(ex)


def test_trailing_buy_low_watermark_and_gap() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = submit(ex, dict(TRAIL, side='buy', sz='105', activePx='98', callbackSpread='5'))
        spot(ex, '107')
        assert detail(ex, oid)['state'] == 'live'
        spot(ex, '95')
        spot(ex, '90')
        spot(ex, '94')
        assert detail(ex, oid)['moveTriggerPx'] == '95'
        ex.place_order('seller', SPOT, side='sell', price='105', size='1')
        spot(ex, '97')
        assert fmt(ex.balance('a', 'BTC').available) == '1'
        assert detail(ex, oid)['moveTriggerPx'] == '95'
        check(ex)


@pytest.mark.parametrize('hedge', [False, True])
def test_swap_reduces_only_the_target_position(*, hedge: bool) -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.05')
        side = 'long' if hedge else 'net'
        if hedge:
            ex.set_position_mode('a', 'long_short_mode')
        trade(ex, pos=side)
        p = dict(
            TRAIL, instId=SYM, tdMode='isolated', posSide=side, callbackSpread='3', reduceOnly=True
        )
        oid = submit(ex, p)
        assert detail(ex, oid)['moveTriggerPx'] == '97'
        trade(ex, '105', buyer='c')
        assert detail(ex, oid)['moveTriggerPx'] == '102'
        ex.place_order('b', SYM, mode='isolated', side='buy', size='2', price='101')
        ex.place_order('c', SYM, mode='isolated', side='sell', size='1', price='101')
        assert not ex.positions('a')
        parent = detail(ex, oid)
        assert parent['state'] == 'effective'
        assert ex.get_order('a', parent['ordId']).source == '25'
        check(ex)


def test_separate_channels_snapshot_filter_and_cancel() -> None:
    with Exchange() as ex:
        setup(ex)
        first = submit(ex, dict(TRAIL, callbackSpread='2', activePx='100'))
        second = submit(ex, dict(TRAIL, callbackSpread='3'))
        other = submit(ex, dict(TRAIL, callbackSpread='4'), 'b')
        normal = Subscription(ARG)
        assert not normal.read(ex, 'a')
        feed = Subscription(dict(ADV, algoId=second))
        assert not Subscription(dict(ADV, algoId=other)).read(ex, 'a')
        assert not Subscription(dict(ADV, instType='SWAP')).read(ex, 'a')
        (initial,) = feed.read(ex, 'a')
        assert initial['data'][0]['algoId'] == second
        assert detail(ex, first)['moveTriggerPx'] == '98'
        ref = {'instId': SPOT, 'algoId': second}
        assert (
            trade_request(ex, 'a', AMEND, dict(ref, newSz='0.5', cxlOnFail=True))['data'][0][
                'sCode'
            ]
            == '51506'
        )
        assert detail(ex, second)['state'] == 'live'
        trade_request(ex, 'a', CANCEL, [ref])
        (event,) = feed.read(ex, 'a')
        assert event['data'][0]['state'] == 'canceled'
        assert not normal.read(ex, 'a')
        assert private_data(ex, 'a', PENDING, {'ordType': 'move_order_stop'}) == [detail(ex, first)]
        place(ex)
        assert not feed.read(ex, 'a')
        assert normal.read(ex, 'a')[0]['data'][0]['ordType'] == 'trigger'


@pytest.mark.parametrize(
    'extra',
    [
        {},
        {'callbackRatio': '0.01', 'callbackSpread': '1'},
        {'callbackRatio': '0'},
        {'callbackSpread': '1', 'orderPx': '1'},
        {'activePx': '-1', 'callbackRatio': '0.1'},
    ],
)
def test_invalid_fields(extra: dict[str, str]) -> None:
    with Exchange() as ex:
        setup(ex)
        assert trade_request(ex, 'a', NEW, TRAIL | extra)['code'] == '1'
        assert not ex.store.db.execute('SELECT id FROM armed').fetchall()


def test_maximum_trailing_orders_and_limit_release() -> None:
    with Exchange() as ex:
        setup(ex)
        p = dict(TRAIL, callbackSpread='1')
        ids = [submit(ex, p) for _ in range(50)]
        assert trade_request(ex, 'a', NEW, p)['data'][0]['sCode'] == '51260'
        trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': ids[0]}])
        assert submit(ex, p) not in ids
