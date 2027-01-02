"""Position-level TP/SL lifecycle, independent of order and position ID reuse."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange
from agory.models import fixed
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_algo import AMEND, CANCEL, NEW, detail
from tests.test_stops import submit
from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

FULL = {
    'instId': SYM,
    'tdMode': 'isolated',
    'side': 'sell',
    'ordType': 'conditional',
    'slTriggerPx': '98',
    'slTriggerPxType': 'index',
    'slOrdPx': '-1',
    'closeFraction': '1',
    'reduceOnly': True,
}
POS = '/api/v5/account/positions'
ARG = {'channel': 'orders-algo', 'instType': 'SWAP'}


@pytest.mark.parametrize('hedge', [False, True])
def test_increase_then_market_close_after_restart(tmp_path: Path, *, hedge: bool) -> None:
    db = tmp_path / 'exchange.db'
    with Exchange(db) as ex:
        setup(ex)
        payload: dict[str, Any] = dict(FULL)
        if hedge:
            ex.set_position_mode('a', 'long_short_mode')
            payload['posSide'] = 'long'
            payload.pop('reduceOnly')
        trade(ex, pos='long' if hedge else 'net')
        oid = submit(ex, payload)
        assert trade_request(ex, 'a', NEW, payload)['data'][0]['sCode'] == '51342'
        state = detail(ex, oid)
        assert (state['closeFraction'], state['sz']) == ('1', '')
        trade(ex, pos='long' if hedge else 'net', size='2')
        (pos,) = private_data(ex, 'a', POS, {})
        assert pos['closeOrderAlgo'] == [
            {
                'algoId': oid,
                'slTriggerPx': '98',
                'slTriggerPxType': 'index',
                'tpTriggerPx': '',
                'tpTriggerPxType': '',
                'closeFraction': '1',
            }
        ]
        assert not check_row(REST['GET ' + POS], pos)
        assert private_data(ex, 'b', POS, {})[0]['closeOrderAlgo'] == []
        ex.store.rebuild()
    with Exchange(db) as ex:
        feed = Subscription(ARG)
        feed.read(ex, 'a')
        ex.place_order('b', SYM, mode='isolated', side='buy', size='3', price='98')
        spot(ex, '96')
        assert not ex.positions('a')
        (event,) = feed.read(ex, 'a')
        row = event['data'][0]
        assert not check_row(WS['/ws/v5/business channel orders-algo'], row)
        assert row['state'] == 'effective'
        assert row['actualSz'] == '3'
        assert detail(ex, oid)['actualSide'] == 'sl'
        assert ex.get_order('a', row['ordId']).state == 'filled'
        check(ex)


def test_linked_cancellation_partial_close_reversal_and_reopen() -> None:
    with Exchange() as ex:
        setup(ex)
        trade(ex, size='2')
        fixed_size = {k: v for k, v in FULL.items() if k != 'closeFraction'}
        fixed_size['sz'] = '1'
        full = submit(ex, FULL)
        linked = submit(ex, dict(fixed_size, cxlOnClosePos=True))
        separate = submit(ex, dict(fixed_size, cxlOnClosePos=False))
        trade(ex, buyer='b', seller='a', size='1')
        assert all(detail(ex, oid)['state'] == 'live' for oid in (full, linked, separate))
        trade(ex, buyer='b', seller='a', size='2')
        assert ex.positions('a')[0].size == fixed('1') * -1
        assert [detail(ex, o)['state'] for o in (full, linked, separate)] == [
            'canceled',
            'canceled',
            'live',
        ]
        trade(ex, size='2')
        assert ex.positions('a')[0].size == fixed('1')
        assert not private_data(ex, 'a', POS, {})[0]['closeOrderAlgo']
        check(ex)


def test_position_events_on_arm_amend_cancel_and_manual_exit() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        sub = Subscription({'channel': 'positions', 'instType': 'SWAP'})

        def current() -> list[dict[str, str]]:
            clock.time += 100
            (frame,) = sub.read(ex, 'a')
            (record,) = frame['data']
            assert not check_row(WS['/ws/v5/private channel positions'], record)
            return record['closeOrderAlgo']

        assert not current()
        oid = submit(ex, FULL)
        assert current()[0]['algoId'] == oid
        ref = {'instId': SYM, 'algoId': oid}
        assert trade_request(ex, 'a', AMEND, dict(ref, newSz='1'))['data'][0]['sCode'] == '51524'
        assert (
            trade_request(ex, 'a', AMEND, dict(ref, newSlOrdPx='90'))['data'][0]['sCode'] == '51523'
        )
        assert trade_request(ex, 'a', AMEND, dict(ref, newSlTriggerPx='97'))['code'] == '0'
        assert current()[0]['slTriggerPx'] == '97'
        trade_request(ex, 'a', CANCEL, [ref])
        assert not current()
        second = submit(ex, FULL)
        assert current()[0]['algoId'] == second
        trade(ex, buyer='b', seller='a')
        assert not current()
        assert detail(ex, second)['state'] == 'canceled'


@pytest.mark.parametrize(
    ('patch', 'code'),
    [
        ({'closeFraction': '0.5'}, '51000'),
        ({'sz': '1'}, '51000'),
        ({'reduceOnly': False}, '51328'),
        ({'slOrdPx': '99'}, '51330'),
        ({'side': 'buy', 'slTriggerPx': '102'}, '51331'),
        ({'cxlOnClosePos': 'true'}, '51000'),
    ],
)
def test_close_validation(patch: dict[str, Any], code: str) -> None:
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        assert trade_request(ex, 'a', NEW, FULL | patch)['data'][0]['sCode'] == code
        assert ex.store.db.execute('SELECT count(*) FROM armed').fetchone()[0] == 0
