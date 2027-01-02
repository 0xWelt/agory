"""Standalone conditional and OCO orders use the shared trigger journal."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.models import fixed
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_algo import AMEND, ARG, BASE, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_swap import SPOT, SYM, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

TP = {'tpTriggerPx': '105', 'tpOrdPx': '104'}
SL = {'slTriggerPx': '95', 'slOrdPx': '96'}
OCO = {'instId': SPOT, 'tdMode': 'cash', 'ordType': 'oco', 'sz': '2', 'side': 'sell', **TP, **SL}
SWAP = {
    'instId': SYM,
    'tdMode': 'isolated',
    'posSide': 'net',
    'side': 'sell',
    'ordType': 'conditional',
    'sz': '1',
    'reduceOnly': True,
}


def submit(ex: Exchange, p: dict[str, Any], owner: str = 'a') -> str:
    reply = trade_request(ex, owner, NEW, p)
    assert reply['code'] == '0', reply
    return reply['data'][0]['algoId']


@pytest.mark.parametrize(
    ('first', 'other', 'leg', 'px'), [('105', '95', 'tp', '104'), ('95', '105', 'sl', '96')]
)
def test_oco_fires_once_after_rebuild(
    tmp_path: Path, first: str, other: str, leg: str, px: str
) -> None:
    path = tmp_path / 'trigger.db'
    with Exchange(path) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        oid = submit(ex, OCO)
        assert not ex.balance('a', 'BTC').frozen
        assert not private_data(ex, 'a', PENDING, {'ordType': 'conditional'})
        assert ex.store.db.execute('SELECT count(*) FROM armed').fetchone()[0] == 2
        ex.store.rebuild()
    with Exchange(path) as ex:
        sub = Subscription(ARG)
        assert not sub.read(ex, 'a')
        spot(ex, first)
        order = detail(ex, oid)
        assert order['state'] == 'effective'
        assert order['actualSide'] == leg
        assert order['actualPx'] == px
        assert order['triggerPx'] == ''
        assert not check_row(REST['GET ' + NEW], order)
        child = private_data(ex, 'a', BASE + 'order', {'instId': SPOT, 'ordId': order['ordId']})[0]
        assert (child['algoId'], child['source'], child['px']) == (oid, '7', px)
        assert ex.store.db.execute('SELECT count(*) FROM armed').fetchone()[0] == 0
        (msg,) = sub.read(ex, 'a')
        assert not check_row(WS['/ws/v5/business channel orders-algo'], msg['data'][0])
        assert msg['data'][0]['actualSide'] == leg
        ex.cancel_order('a', child['ordId'])
        spot(ex, other)
        assert len(ex.orders('a', active=None)) == 1
        assert private_data(ex, 'a', HISTORY, {'ordType': 'oco', 'state': 'effective'}) == [order]
        check(ex)


@pytest.mark.parametrize('pair', ['conditional,oco', 'oco,conditional'])
def test_combined_stops_share_page_order_cursor_and_limit(pair: str):
    with Exchange() as ex:
        setup(ex)
        for owner in ('a', 'b'):
            ex.credit(owner, 'BTC', '25')
        stop = {**OCO, 'ordType': 'conditional'}
        del stop['tpTriggerPx'], stop['tpOrdPx']
        ids = []
        for i in range(6):
            ids.append(submit(ex, stop if i % 2 else OCO))
            submit(ex, OCO, 'b')
        q = {'ordType': pair, 'instId': SPOT, 'limit': '2'}

        def page(path: str, **params: str) -> list[str]:
            return [r['algoId'] for r in private_data(ex, 'a', path, q | params)]

        assert page(PENDING) == ids[4:][::-1]
        assert page(PENDING, before=ids[1]) == ids[2:4][::-1]
        assert page(PENDING, after=ids[4]) == ids[2:4][::-1]
        assert page(PENDING, algoId=ids[2]) == [ids[2]]
        assert not page(PENDING, instType='SWAP')
        assert page(PENDING, ordType='oco') == [ids[4], ids[2]]
        trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': oid} for oid in ids])
        assert not page(PENDING)
        assert page(HISTORY, state='canceled') == ids[4:][::-1]
        assert page(HISTORY, state='canceled', after=ids[4]) == ids[2:4][::-1]
        assert page(HISTORY, algoId=ids[3]) == [ids[3]]
        assert not page(HISTORY, state='effective')
        assert trade_request(ex, 'a', NEW, {**OCO, 'ordType': pair})['code'] == '1'
        check(ex)


@pytest.mark.parametrize(
    'kind',
    [
        'conditional,',
        'oco,oco',
        'oco,trigger',
        'twap,conditional',
        'conditional,oco,chase',
        'conditional, oco',
    ],
)
def test_unrelated_strategy_filters_cannot_be_combined(kind: str):
    with Exchange() as ex:
        setup(ex)
        for path, p in [(PENDING, {}), (HISTORY, {'state': 'effective'})]:
            with pytest.raises(ExchangeError) as info:
                private_data(ex, 'a', path, dict(p, ordType=kind))
            assert info.value.code == '51000'


def test_net_conditional_with_both_prices_only_executes_sl() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.06')
        trade(ex)
        oid = submit(ex, SWAP | TP | SL)
        data = detail(ex, oid)
        assert data['tpTriggerPx'] == ''
        assert data['slTriggerPx'] == '95'
        assert data['reduceOnly'] == 'true'
        trade(ex, '106', buyer='c')
        assert detail(ex, oid)['state'] == 'live'
        trade(ex, '95', buyer='c')
        fired = detail(ex, oid)
        assert fired['actualSide'] == 'sl'
        assert ex.get_order('a', fired['ordId']).reduce_only
        check(ex)


def test_oco_independent_feeds_and_amend() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex)
        order = (
            SWAP
            | TP
            | SL
            | {'ordType': 'oco', 'slTriggerPxType': 'mark', 'tpTriggerPxType': 'index'}
        )
        oid = submit(ex, order)
        p = {
            'instId': SYM,
            'algoId': oid,
            'newTpTriggerPx': '102',
            'newSz': '0.4',
            'reqId': 'take2',
        }
        assert trade_request(ex, 'a', AMEND, p)['code'] == '0'
        assert detail(ex, oid)['slTriggerPxType'] == 'mark'
        trade(ex, '90', buyer='c')
        assert detail(ex, oid)['state'] == 'live'
        spot(ex, '104')
        parent = detail(ex, oid)
        assert (parent['actualSide'], parent['actualSz']) == ('tp', '0.4')
        assert len(ex.orders('a')) == 1
        check(ex)


def test_spot_buy_market_targets_base_or_quote() -> None:
    with Exchange() as ex:
        setup(ex)
        payload = {
            'instId': SPOT,
            'tdMode': 'cash',
            'side': 'buy',
            'ordType': 'conditional',
            'tpTriggerPx': '98',
            'tpOrdPx': '-1',
        }
        first = submit(ex, dict(payload, tgtCcy='base_ccy', sz='2'))
        second = submit(ex, dict(payload, tgtCcy='quote_ccy', sz='100'), 'c')
        ex.place_order('seller', SPOT, side='sell', price='100', size='3')
        spot(ex, '98')
        assert fmt(ex.get_order('a', detail(ex, first)['ordId']).filled) == '2'
        assert fmt(ex.get_order('c', detail(ex, second, 'c')['ordId']).filled) == '1'
        assert fmt(ex.balance('a', 'USDT').available) == '9800'
        check(ex)


def test_cancel_and_failed_leg_clear_both_thresholds() -> None:
    with Exchange() as ex:
        setup(ex)
        first = submit(ex, OCO)
        second = submit(ex, OCO)
        assert trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': first}])['code'] == '0'
        updates = Subscription(ARG)
        updates.read(ex, 'a')
        spot(ex, '105')
        assert detail(ex, first)['state'] == 'canceled'
        assert detail(ex, second)['state'] == 'order_failed'
        assert updates.read(ex, 'a')[0]['data'][0]['failCode'] == '51008'
        assert not ex.orders('a')
        assert not ex.store.db.execute('SELECT id FROM armed').fetchall()


@pytest.mark.parametrize(
    ('params', 'code'),
    [
        ({'tpTriggerPx': '94'}, '51279'),
        ({'slTriggerPx': '103'}, '51280'),
        ({'side': 'buy', 'slTriggerPx': '110'}, '51277'),
        ({'side': 'buy', 'tpTriggerPx': '90'}, '51278'),
        ({'tpOrdPx': ''}, '51000'),
        ({'slTriggerPxType': 'mark'}, '51415'),
        ({'tgtCcy': 'base_ccy'}, '51000'),
        ({'triggerPx': '10'}, '51000'),
        ({'tpTriggerPx': 'abc'}, '51000'),
    ],
)
def test_invalid_orders_leave_no_armed_thresholds(params: dict[str, str], code: str) -> None:
    with Exchange() as ex:
        setup(ex)
        reply = trade_request(ex, 'a', NEW, OCO | params)
        assert reply['data'][0]['sCode'] == code
        assert not ex.store.db.execute('SELECT id FROM armed').fetchall()


def test_spot_remove_one_leg_and_retain_the_other() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '10')
        oid = submit(ex, OCO)
        ref = {'instId': SPOT, 'algoId': oid}
        assert trade_request(ex, 'a', AMEND, dict(ref, newTpOrdPx='0'))['code'] == '0'
        assert (
            trade_request(ex, 'a', AMEND, dict(ref, newSlTriggerPx='0'))['data'][0]['sCode']
            == '51531'
        )
        spot(ex, '107')
        assert detail(ex, oid)['state'] == 'live'
        spot(ex, '94')
        assert detail(ex, oid)['actualSide'] == 'sl'
        assert ex.balance('a', 'BTC').frozen == fixed('2')
