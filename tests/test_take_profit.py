"""TP limits are real reducing orders linked to independently addressable stops."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.conditions import Trigger
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, check_row
from tests.okx import WS as REF
from tests.test_algo import AMEND, BASE, CANCEL, NEW, detail
from tests.test_stops import SWAP, submit
from tests.test_swap import SPOT, SYM, check, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

PAIR = dict(
    SWAP,
    ordType='oco',
    tpOrdKind='limit',
    tpOrdPx='105',
    slTriggerPx='96',
    slOrdPx='95',
    cxlOnClosePos=True,
)
ORDER = BASE + 'order'


def get(ex: Exchange, oid: str) -> dict[str, Any]:
    return private_data(ex, 'a', ORDER, {'instId': SYM, 'ordId': oid})[0]


def test_oco_pair_is_linked_across_views_and_cancels_after_restart(tmp_path: Path):
    path = tmp_path / 'pairs.db'
    with Exchange(path) as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        spot = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        algo = Subscription({'channel': 'orders-algo', 'instType': 'SWAP'})
        assert not spot.read(ex, 'a')
        assert not algo.read(ex, 'a')
        aid = submit(ex, dict(PAIR, algoClOrdId='closeA'))
        stop = detail(ex, aid)
        oid = stop['linkedOrd']['ordId']
        assert not check_row(REST['GET ' + NEW], stop)
        row = get(ex, oid)
        assert row['state'] == 'live'
        assert row['isTpLimit'] == 'true'
        assert row['ordType'] == 'limit'
        assert row['px'] == '105'
        assert row['reduceOnly'] == 'true'
        assert row['linkedAlgoOrd'] == {'algoId': aid}
        assert not check_row(REST['GET ' + ORDER], row)
        assert [
            r['ordId'] for r in private_data(ex, 'a', BASE + 'orders-pending', {'instType': 'SWAP'})
        ] == [oid]
        (event,) = spot.read(ex, 'a')
        assert event['data'][0]['isTpLimit'] == 'true'
        assert 'linkedAlgoOrd' not in event['data'][0]
        assert not check_row(REF['/ws/v5/private channel orders'], event['data'][0])
        (armed,) = algo.read(ex, 'a')
        assert armed['data'][0]['linkedOrd'] == {'ordId': oid}
        assert not check_row(REF['/ws/v5/business channel orders-algo'], armed['data'][0])
        ex.store.rebuild()
    with Exchange(path) as ex:
        assert detail(ex, aid)['linkedOrd']['ordId'] == oid
        assert trade_request(ex, 'a', CANCEL, [{'instId': SYM, 'algoId': aid}])['code'] == '0'
        assert get(ex, oid)['cancelSource'] == '37'
        assert detail(ex, aid)['state'] == 'canceled'
        assert not ex.orders('a')
        check(ex)


def test_take_partial_then_sl_withdraws_remainder_before_reserving_close():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        aid = submit(ex, PAIR)
        oid = detail(ex, aid)['linkedOrd']['ordId']
        ex.place_order('c', SYM, mode='cross', side='buy', size='0.3', price='105')
        assert detail(ex, aid)['sz'] == '0.7'
        assert get(ex, oid)['state'] == 'partially_filled'
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='96')
        ex.place_order('b', SYM, mode='cross', side='sell', size='0.3', price='96')
        stop = detail(ex, aid)
        assert (stop['state'], stop['actualSide'], stop['actualSz']) == ('effective', 'sl', '0.7')
        assert get(ex, oid)['cancelSource'] == '36'
        assert get(ex, stop['ordId'])['accFillSz'] == '0.7'
        assert not ex.orders('a')
        assert not ex.positions('a')
        check(ex)


@pytest.mark.parametrize('cancel', [True, False])
def test_reduce_and_cancel_or_fill_from_tp_side(cancel: bool):
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        aid = submit(ex, PAIR)
        oid = detail(ex, aid)['linkedOrd']['ordId']
        ex.amend_order('a', oid, price='104', size='0.8')
        assert detail(ex, aid)['sz'] == '0.8'
        if cancel:
            ex.cancel_order('a', oid)
        else:
            ex.place_order('c', SYM, mode='cross', side='buy', size='0.8', price='104')
        assert not ex.orders('a')
        assert detail(ex, aid)['state'] == 'canceled'
        assert fmt(ex.positions('a')[0].size) == ('1' if cancel else '0.2')
        check(ex)


def test_pair_validates_sl_amendments_and_cxl_on_fail():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        aid = submit(ex, PAIR)
        oid = detail(ex, aid)['linkedOrd']['ordId']
        ref = {'instId': SYM, 'algoId': aid}

        def amend(**params: Any) -> str:
            return trade_request(ex, 'a', AMEND, ref | params)['data'][0]['sCode']

        assert amend(newSz='0.5') == '51090'
        assert amend(newTpOrdPx='108', newTpTriggerPx='109') == '51098'
        assert amend(newSlTriggerPx='97') == '0'
        assert detail(ex, aid)['slTriggerPx'] == '97'
        assert get(ex, oid)['state'] == 'live'
        assert amend(newSz='0.9', cxlOnFail=True) == '51090'
        assert get(ex, oid)['cancelSource'] == '37'
        assert detail(ex, aid)['state'] == 'canceled'


@pytest.mark.parametrize(
    ('changes', 'code'),
    [
        ({'instId': SPOT, 'tdMode': 'cash'}, '51094'),
        ({'ordType': 'conditional'}, '51095'),
        ({'tpOrdPx': '-1'}, '51093'),
        ({'cxlOnClosePos': False}, '51096'),
        ({'slTriggerPx': ''}, '51095'),
        ({'sz': '2'}, '51112'),
    ],
)
def test_invalid_pair_never_leaves_one_leg(changes: dict[str, Any], code: str):
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        result = trade_request(ex, 'a', NEW, PAIR | changes)
        assert result['data'][0]['sCode'] == code, result
        assert not ex.orders('a')
        assert not ex.store.records(Trigger, owner='a')
        check(ex)


def test_hedge_short_limit_and_full_execution_are_confined_to_the_short_leg():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        ex.set_position_mode('a', 'long_short_mode')
        ex.place_order('a', SYM, mode='cross', side='sell', pos_side='short', price='100', size='1')
        ex.place_order('b', SYM, mode='cross', side='buy', price='100', size='1')
        request = dict(
            PAIR,
            tdMode='cross',
            side='buy',
            posSide='short',
            tpOrdPx='95',
            slTriggerPx='104',
            slOrdPx='105',
        )
        aid = submit(ex, request)
        oid = detail(ex, aid)['linkedOrd']['ordId']
        assert get(ex, oid)['posSide'] == 'short'
        ex.place_order('c', SYM, mode='cross', side='sell', size='1', price='95')
        assert get(ex, oid)['state'] == 'filled'
        assert detail(ex, aid)['state'] == 'canceled'
        assert not ex.positions('a')
        check(ex)


def test_eligible_market_already_at_limit_closes_atomically():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        ex.place_order('c', SYM, mode='isolated', side='buy', size='1', price='106')
        aid = submit(ex, PAIR)
        stop = detail(ex, aid)
        assert stop['state'] == 'canceled'
        take = get(ex, stop['linkedOrd']['ordId'])
        assert (take['state'], take['avgPx']) == ('filled', '106')
        assert not ex.orders('a')
        assert not ex.positions('a')
        check(ex)
