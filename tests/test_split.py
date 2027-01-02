"""Full-fill gating and conservation for multi-target perpetual protection."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, fmt
from agory.trading import private_data, trade_request

from tests.test_algo import NEW, PENDING
from tests.test_attached import BUY, EDIT, ORDER, parent
from tests.test_swap import SPOT, SYM, check, setup


if TYPE_CHECKING:
    from pathlib import Path

FIRST = {'tpTriggerPx': '105', 'tpOrdPx': '-1', 'sz': '1', 'attachAlgoClOrdId': 'first'}
SECOND = {'tpTriggerPx': '110', 'tpOrdPx': '-1', 'sz': '2', 'attachAlgoClOrdId': 'second'}
STOP = {
    'slTriggerPx': '95',
    'slOrdPx': '-1',
    'amendPxOnTriggerType': '1',
    'attachAlgoClOrdId': 'guard',
}
LEGS = [FIRST, SECOND, STOP]
ENTRY = dict(BUY, instId=SYM, tdMode='cross', attachAlgoOrds=LEGS)


def sell(ex: Exchange, price: str, qty: str = '1') -> None:
    ex.place_order('b', SYM, mode='cross', side='sell', price=price, size=qty)


def fill(ex: Exchange, price: str, depth: str) -> None:
    ex.place_order('b', SYM, mode='cross', side='buy', price=price, size=depth)
    ex.place_order('c', SYM, mode='cross', side='sell', price=price, size='1')


def test_first_tp_moves_sl_to_average_then_closes_remainder(tmp_path: Path) -> None:
    path = tmp_path / 'brackets.db'
    with Exchange(path) as ex:
        setup(ex, initial_limit='0.06')
        sell(ex, '97')
        sell(ex, '100', '2')
        placed = trade_request(ex, 'a', ORDER, ENTRY)
        assert placed['code'] == '0', placed
        main = parent(ex, placed['data'][0]['ordId'], SYM)
        assert main['avgPx'] == '99'
        assert len({row['attachAlgoId'] for row in main['attachAlgoOrds']}) == 3
        assert len(private_data(ex, 'a', PENDING, {'ordType': 'conditional'})) == 3
        fill(ex, '105', '2')
        assert fmt(ex.positions('a')[0].size) == '2'
        guard = private_data(ex, 'a', NEW, {'algoClOrdId': 'guard'})[0]
        assert guard['slTriggerPx'] == '99'
        assert guard['amendPxOnTriggerType'] == '1'
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'first'})[0]['actualSz'] == '1'
        ex.store.rebuild()
    with Exchange(path) as ex:
        fill(ex, '99', '3')
        assert not ex.positions('a')
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'guard'})[0]['actualSz'] == '2'
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'second'})[0]['state'] == 'canceled'
        assert not private_data(ex, 'a', PENDING, {'ordType': 'conditional'})
        assert fmt(ex.balance('a', 'USDT').available) == '10006'
        check(ex)


def test_partial_cancellation_never_arms_a_split_and_releases_ids() -> None:
    with Exchange() as ex:
        setup(ex)
        sell(ex, '100')
        placed = trade_request(ex, 'a', ORDER, ENTRY)
        oid = placed['data'][0]['ordId']
        ex.cancel_order('a', oid)
        assert parent(ex, oid, SYM)['accFillSz'] == '1'
        assert not private_data(ex, 'a', PENDING, {'ordType': 'conditional'})
        assert trade_request(ex, 'a', ORDER, ENTRY)['code'] == '0'
        check(ex)


def test_edit_is_atomic_by_attachment_id() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = trade_request(ex, 'a', ORDER, ENTRY)['data'][0]['ordId']
        first, second, _ = parent(ex, oid, SYM)['attachAlgoOrds']
        ref = {'instId': SYM, 'ordId': oid}
        update = {'attachAlgoId': first['attachAlgoId'], 'sz': '2'}
        duplicate = {'attachAlgoClOrdId': 'first', 'sz': '3'}
        bad = dict(ref, attachAlgoOrds=[update, duplicate])
        assert trade_request(ex, 'a', EDIT, bad)['data'][0]['sCode'] == '51539'
        assert trade_request(ex, 'a', EDIT, dict(ref, newSz='4'))['data'][0]['sCode'] == '51083'
        assert parent(ex, oid, SYM)['sz'] == '3'
        assert (
            trade_request(ex, 'a', EDIT, dict(ref, newSz='4', attachAlgoOrds=[update]))['code']
            == '0'
        )
        row = parent(ex, oid, SYM)
        assert row['sz'] == '4'
        assert row['attachAlgoOrds'][1] == second
        sell(ex, '100', '4')
        assert private_data(ex, 'a', NEW, {'algoClOrdId': 'first'})[0]['sz'] == '2'
        check(ex)


@pytest.mark.parametrize(
    ('items', 'code'),
    [
        ([dict(FIRST, slTriggerPx='95', slOrdPx='-1'), SECOND], '51076'),
        ([dict(FIRST, tpOrdPx='104'), SECOND], '51082'),
        ([FIRST, dict(SECOND, tpTriggerPx='105.0')], '51081'),
        ([dict(FIRST, tpTriggerPxType='mark'), SECOND], '51080'),
        ([dict(FIRST, sz='2'), SECOND], '51083'),
        ([dict(FIRST, sz=''), SECOND], '51089'),
        ([FIRST, STOP], '51085'),
        ([FIRST, SECOND, STOP, STOP], '51084'),
        ([FIRST] * 11, '51079'),
        ([FIRST] * 12, '51086'),
        ([FIRST, dict(SECOND, tpOrdKind='limit')], '51091'),
    ],
)
def test_split_errors_before_reserve(items: list[dict[str, str]], code: str) -> None:
    with Exchange() as ex:
        setup(ex)
        seq = ex.store.sequence
        result = trade_request(ex, 'a', ORDER, dict(ENTRY, attachAlgoOrds=items))
        assert result['data'][0]['sCode'] == code, result
        assert ex.store.sequence == seq


def test_spot_cannot_split_take_profits() -> None:
    with Exchange() as ex:
        setup(ex)
        request = dict(ENTRY, instId=SPOT, tdMode='cash')
        assert trade_request(ex, 'a', ORDER, request)['data'][0]['sCode'] == '51077'
