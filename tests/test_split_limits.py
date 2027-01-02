"""Several passive targets must never duplicate a close or take over a sibling's guard."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.trading import private_data, trade_request

from tests.test_algo import CANCEL, NEW
from tests.test_attached import EDIT, ORDER, parent
from tests.test_split import ENTRY, FIRST, STOP, sell
from tests.test_swap import SYM, check, setup


if TYPE_CHECKING:
    from pathlib import Path

FIRST_TP = {'tpOrdKind': 'limit', 'tpOrdPx': '104', 'sz': '1', 'attachAlgoClOrdId': 'first'}
NEXT_TP = {'tpOrdKind': 'limit', 'tpOrdPx': '106', 'sz': '2', 'attachAlgoClOrdId': 'next'}
LEGS = [FIRST_TP, NEXT_TP, STOP]


def create(ex: Exchange, legs: list[dict[str, str]] | None = None, client: str = 'main') -> str:
    result = trade_request(ex, 'a', ORDER, dict(ENTRY, clOrdId=client, attachAlgoOrds=legs or LEGS))
    assert result['code'] == '0', result
    return result['data'][0]['ordId']


def guard(ex: Exchange, name: str = 'guard') -> dict[str, Any]:
    return private_data(ex, 'a', NEW, {'algoClOrdId': name})[0]


def take(ex: Exchange, px: str, qty: str):
    ex.place_order('c', SYM, mode='cross', side='buy', price=px, size=qty)


def test_first_partial_moves_cost_stop_then_stop_sweeps_only_remaining_group(tmp_path: Path):
    path = tmp_path / 'split.db'
    with Exchange(path) as ex:
        setup(ex, initial_limit='0.1')
        sell(ex, '97')
        sell(ex, '100', '2')
        main = create(ex)
        p = parent(ex, main, SYM)
        assert [r['attachAlgoClOrdId'] for r in p['attachAlgoOrds']] == ['first', 'next', 'guard']
        assert p['avgPx'] == '99'
        exits = ex.orders('a')
        assert {fmt(o.price): fmt(o.remaining) for o in exits} == {'104': '1', '106': '2'}
        assert all(o.tp_limit and o.reduce_only and not o.client_id for o in exits)
        assert guard(ex)['slTriggerPx'] == '95'
        take(ex, '104', '0.4')
        stop = guard(ex)
        assert stop['slTriggerPx'] == '99'
        assert stop['sz'] == '2.6'
        ex.store.rebuild()
    with Exchange(path) as ex:
        take(ex, '99', '3')
        sell(ex, '99', '0.4')
        stop = guard(ex)
        assert (stop['state'], stop['actualSide'], stop['actualSz']) == ('effective', 'sl', '2.6')
        assert not ex.positions('a')
        assert not ex.orders('a')
        assert all(parent(ex, o.id, SYM)['cancelSource'] == '36' for o in exits)
        check(ex)


def test_cancel_one_group_keeps_other_prices_stop_and_closing_capacity():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        sell(ex, '100', '6')
        first = create(ex)
        others = [dict(x, attachAlgoClOrdId=x['attachAlgoClOrdId'] + 'B') for x in LEGS]
        second = create(ex, list(reversed(others)), 'mainB')
        take(ex, '104', '1')
        assert guard(ex)['sz'] == '2'
        assert guard(ex, 'guardB')['sz'] == '3'
        assert guard(ex, 'guardB')['slTriggerPx'] == '95'
        old = next(o for o in ex.orders('a') if o.tp_group == first)
        result = trade_request(ex, 'a', CANCEL, [{'instId': SYM, 'algoId': guard(ex)['algoId']}])
        assert result['code'] == '0'
        assert parent(ex, old.id, SYM)['cancelSource'] == '37'
        assert [o.tp_group for o in ex.orders('a')] == [second, second]
        assert guard(ex, 'guardB')['state'] == 'live'
        check(ex)


def test_no_split_on_cancel_of_partially_filled_parent_and_ids_are_reusable():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        main = create(ex)
        sell(ex, '100')
        ex.cancel_order('a', main)
        assert not ex.orders('a')
        sell(ex, '100', '3')
        create(ex, [FIRST_TP, NEXT_TP])
        assert len(ex.orders('a')) == 2
        take(ex, '106', '3')
        assert not ex.orders('a')
        assert fmt(ex.positions('a')[0].size) == '1'
        check(ex)


def test_split_amend_revalidates_price_and_quantity_before_accepting():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        oid = create(ex)

        def amend(px: str) -> str:
            arg = {
                'instId': SYM,
                'ordId': oid,
                'attachAlgoOrds': [{'attachAlgoClOrdId': 'first', 'newTpOrdPx': px}],
            }
            return trade_request(ex, 'a', EDIT, arg)['data'][0]['sCode']

        assert amend('106') == '51092'
        assert amend('103') == '0'
        sell(ex, '100', '3')
        assert {fmt(t.price) for t in ex.orders('a')} == {'103', '106'}
        take(ex, '106', '3')
        assert not ex.positions('a')
        assert guard(ex)['state'] == 'canceled'
        check(ex)


@pytest.mark.parametrize(
    ('other', 'code'),
    [
        (dict(NEXT_TP, tpOrdPx='104.00'), '51092'),
        (dict(NEXT_TP, tpOrdPx='-1'), '51093'),
        (dict(NEXT_TP, sz='1'), '51083'),
        (dict(NEXT_TP, sz=''), '51089'),
        (dict(NEXT_TP, slTriggerPx='95', slOrdPx='-1'), '51076'),
        (dict(FIRST, sz='2'), '51091'),
    ],
)
def test_split_rejections_leave_no_reserved_names_or_exit(other: dict[str, str], code: str):
    with Exchange() as ex:
        setup(ex)
        initial = ex.store.sequence
        result = trade_request(ex, 'a', ORDER, dict(ENTRY, attachAlgoOrds=[FIRST_TP, other]))
        assert result['data'][0]['sCode'] == code
        assert ex.store.sequence == initial
