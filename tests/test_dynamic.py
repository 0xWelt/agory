"""Signed percentage protection follows the fills of the underlying order."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_algo import BASE, NEW, PENDING
from tests.test_attached import BOTH, BUY, EDIT, ORDER, new, parent
from tests.test_split import fill, sell
from tests.test_swap import SYM, Clock, check, setup


if TYPE_CHECKING:
    from pathlib import Path


ENTRY = dict(BUY, instId=SYM, tdMode='cross')
LONG = {
    'attachAlgoClOrdId': 'stop',
    'tpTriggerRatio': '0.05',
    'tpOrdPx': '-1',
    'slTriggerRatio': '-0.02',
    'slOrdPx': '-1',
}
SHORT = dict(LONG, tpTriggerRatio='-0.05', slTriggerRatio='0.02')


def armed(ex: Exchange, name: str = 'stop') -> dict[str, Any]:
    return private_data(ex, 'a', NEW, {'algoClOrdId': name})[0]


@pytest.mark.parametrize('kind', ['limit', 'market', 'ioc', 'fok'])
def test_two_level_fill_uses_executed_average_and_preserves_original(kind: str):
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.06')
        sell(ex, '97')
        sell(ex, '100', '2')
        request = dict(ENTRY, ordType=kind)
        if kind == 'market':
            del request['px']
        sub = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        sub.read(ex, 'a')
        oid = new(ex, LONG, request)
        row = parent(ex, oid, SYM)
        assert row['avgPx'] == '99'
        assert row['attachAlgoOrds'][0]['tpTriggerRatio'] == '0.05'
        assert not row['attachAlgoOrds'][0]['failCode']
        events = [item for frame in sub.read(ex, 'a') for item in frame['data']]
        assert events[-1]['attachAlgoOrds'][0]['slTriggerRatio'] == '-0.02'
        assert all(not check_row(WS['/ws/v5/private channel orders'], item) for item in events)
        strategy = armed(ex)
        assert (strategy['tpTriggerPx'], strategy['slTriggerPx']) == ('103.95', '97.02')
        assert strategy['ordType'] == 'oco'
        assert strategy['reduceOnly'] == 'true'
        fill(ex, '103.95', '4')
        assert not ex.positions('a')
        assert armed(ex)['actualSide'] == 'tp'
        assert fmt(ex.balance('a', 'USDT').available) == '10014.85'
        check(ex)


def test_short_arms_for_partially_filled_size_on_cancel_after_restart(tmp_path: Path):
    path = tmp_path / 'ratio.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex, initial_limit='0.06')
        ex.place_order('b', SYM, mode='cross', side='buy', price='102', size='1')
        oid = new(ex, SHORT, dict(ENTRY, side='sell'))
        assert not private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        ex.store.rebuild()
    with Exchange(path, clock=clock) as ex:
        ex.cancel_order('a', oid)
        s = armed(ex)
        assert (s['sz'], s['side'], s['tpTriggerPx'], s['slTriggerPx']) == (
            '1',
            'buy',
            '96.9',
            '104.04',
        )
        sell(ex, '104.04', '2')
        ex.place_order('c', SYM, side='buy', price='104.04', size='1', mode='cross')
        assert armed(ex)['actualSide'] == 'sl'
        assert not ex.positions('a')
        check(ex)


def test_change_between_price_and_ratio_and_remove_in_a_batch():
    with Exchange() as ex:
        setup(ex)
        oid = new(ex, dict(BOTH, tpOrdPx='-1', slOrdPx='-1'), ENTRY)

        def edit(**changes: str) -> str:
            payload = {
                'instId': SYM,
                'ordId': oid,
                'attachAlgoOrds': [{'attachAlgoClOrdId': 'protect', **changes}],
            }
            return trade_request(ex, 'a', BASE + 'amend-batch-orders', [payload])['data'][0][
                'sCode'
            ]

        assert edit(newTpTriggerRatio='0.03', newSlTriggerRatio='-0.04') == '0'
        (record,) = parent(ex, oid, SYM)['attachAlgoOrds']
        assert record['slTriggerRatio'] == '-0.04'
        assert 'tpTriggerPx' not in record
        assert edit(newTpTriggerRatio='-0.03') == '54078'
        assert edit(newTpTriggerPx='103', newTpTriggerRatio='0.02') == '51000'
        assert parent(ex, oid, SYM)['attachAlgoOrds'] == [record]
        assert edit(newSlTriggerRatio='0', newTpTriggerPx='106') == '0'
        (remaining,) = parent(ex, oid, SYM)['attachAlgoOrds']
        assert not any(k.startswith('sl') or k.endswith('Ratio') for k in remaining)
        assert remaining['tpTriggerPx'] == '106'
        sell(ex, '100', '3')
        assert armed(ex, 'protect')['tpTriggerPx'] == '106'
        check(ex)


def test_delete_last_dynamic_leg_releases_client_id():
    with Exchange() as ex:
        setup(ex)
        item = {'attachAlgoClOrdId': 'last', 'tpTriggerRatio': '0.05', 'tpOrdPx': '-1'}
        oid = new(ex, item, ENTRY)
        change = {'attachAlgoClOrdId': 'last', 'newTpTriggerRatio': '0'}
        assert (
            trade_request(ex, 'a', EDIT, {'instId': SYM, 'ordId': oid, 'attachAlgoOrds': [change]})[
                'code'
            ]
            == '0'
        )
        assert not parent(ex, oid, SYM)['attachAlgoOrds']
        assert new(ex, item, dict(ENTRY, clOrdId='next')) != oid


def test_split_ratios_and_breakeven_guard():
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.06')
        take = {'tpTriggerRatio': '0.05', 'tpOrdPx': '-1', 'sz': '1'}
        next_leg = dict(take, sz='2')
        guard = {
            'slTriggerRatio': '-0.04',
            'slOrdPx': '-1',
            'attachAlgoClOrdId': 'guard',
            'amendPxOnTriggerType': '1',
        }
        entry = dict(ENTRY, attachAlgoOrds=[take, next_leg, guard])
        assert trade_request(ex, 'a', ORDER, entry)['data'][0]['sCode'] == '51081'
        next_leg['tpTriggerRatio'] = '0.1'
        sell(ex, '100', '3')
        assert trade_request(ex, 'a', BASE + 'batch-orders', [entry])['code'] == '0'
        assert armed(ex, 'guard')['slTriggerPx'] == '96'
        fill(ex, '105', '2')
        assert armed(ex, 'guard')['slTriggerPx'] == '100'
        assert fmt(ex.positions('a')[0].size) == '2'
        check(ex)


def test_round_once_on_a_half_tick_with_decimals():
    with Exchange() as ex:
        setup(ex)
        sell(ex, '100.1', '3')
        new(ex, LONG, dict(ENTRY, px='101'))
        assert armed(ex)['tpTriggerPx'] == '105.11'
        assert armed(ex)['slTriggerPx'] == '98.1'


@pytest.mark.parametrize(
    ('data', 'entry', 'code'),
    [
        (LONG, BUY, '54079'),
        (SHORT, ENTRY, '54078'),
        (LONG, dict(ENTRY, side='sell'), '54078'),
        (dict(LONG, tpTriggerRatio='0'), ENTRY, '54078'),
        (dict(LONG, slTriggerRatio='-1'), ENTRY, '54078'),
        (dict(LONG, slTriggerRatio='0.0001'), ENTRY, '54078'),
        (dict(LONG, tpTriggerRatio='0.00101'), ENTRY, '54078'),
        (dict(LONG, tpTriggerRatio='-0'), ENTRY, '54078'),
        (dict(LONG, tpTriggerRatio='nan'), ENTRY, '54078'),
        (dict(LONG, tpTriggerPx='101'), ENTRY, '51000'),
        (dict(LONG, slTriggerPx='97'), ENTRY, '51000'),
        (dict(LONG, tpOrdKind='limit'), ENTRY, '54079'),
        (dict(LONG, slOrdPx='95'), ENTRY, '54079'),
        (dict(LONG, slTriggerPxType='mark'), ENTRY, '54079'),
        (dict(LONG, tpTriggerPxType='index'), ENTRY, '54079'),
        (dict(LONG, tpTriggerRatio=True), ENTRY, '51000'),
    ],
)
def test_invalid_entry_does_not_claim_protection_or_consume_depth(
    data: dict[str, Any], entry: dict[str, str], code: str
):
    with Exchange() as ex:
        setup(ex)
        sell(ex, '100', '3')
        ex.credit('a', 'BTC', '1')
        before = ex.order_book(SYM)
        result = trade_request(ex, 'a', ORDER, dict(entry, attachAlgoOrds=[data]))
        assert result['data'][0]['sCode'] == code
        assert ex.order_book(SYM) == before
        assert not ex.orders('a')
        assert not ex.positions('a')
        assert new(ex, LONG, ENTRY)
        check(ex)


def test_hedged_entry_guard_uses_filled_side_and_ordinary_order_id():
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        sell(ex, '100', '3')
        oid = new(
            ex,
            dict(LONG, tpTriggerRatio='0.0001', slTriggerRatio='-0.9999'),
            dict(ENTRY, posSide='long', tdMode='isolated'),
        )
        linked = armed(ex)
        assert linked['posSide'] == 'long'
        assert linked['tdMode'] == 'isolated'
        assert (linked['tpTriggerPx'], linked['slTriggerPx']) == ('100.01', '0.01')
        assert linked['algoId'] != oid
        check(ex)


def test_invalid_batch_item_keeps_neighbor_and_partial_update_rolls_back():
    with Exchange() as ex:
        setup(ex)
        valid = dict(ENTRY, attachAlgoOrds=[LONG])
        bad = dict(valid, clOrdId='bad', attachAlgoOrds=[dict(SHORT, attachAlgoClOrdId='bad')])
        rows = trade_request(ex, 'a', BASE + 'batch-orders', [valid, bad])['data']
        assert [r['sCode'] for r in rows] == ['0', '54078']
        oid = rows[0]['ordId']
        (detail,) = parent(ex, oid, SYM)['attachAlgoOrds']
        changes = {
            'attachAlgoId': detail['attachAlgoId'],
            'newTpTriggerRatio': '0.01',
            'newSlTriggerRatio': '-0.005',
        }
        assert (
            trade_request(
                ex, 'a', EDIT, {'instId': SYM, 'ordId': oid, 'attachAlgoOrds': [changes]}
            )['code']
            == '0'
        )
        sell(ex, '100', '1')
        ex.cancel_order('a', oid)
        stop = armed(ex)
        assert (stop['tpTriggerPx'], stop['slTriggerPx'], stop['sz']) == ('101', '99.5', '1')
        check(ex)
