"""A filled entry can create a regular TP limit, with or without a linked SL."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.conditions import Trigger
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.test_attached import BOTH, BUY, EDIT, ORDER, new, parent
from tests.test_dynamic import ENTRY, armed
from tests.test_split import sell
from tests.test_swap import SYM, check, setup


if TYPE_CHECKING:
    from pathlib import Path

TP = {'tpOrdKind': 'limit', 'tpOrdPx': '104', 'attachAlgoClOrdId': 'limitA'}
BRACKET = dict(TP, slTriggerPx='96', slOrdPx='95')


def by_client(ex: Exchange, client: str = 'limitA') -> dict[str, Any]:
    return private_data(ex, 'a', ORDER, {'instId': SYM, 'clOrdId': client})[0]


@pytest.mark.parametrize('kind', ['market', 'limit', 'ioc', 'fok'])
def test_real_limit_follows_both_fills_preserving_order_event_adjacency(kind: str):
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        sell(ex, '99')
        sell(ex, '100', '2')
        entry = dict(ENTRY, ordType=kind)
        if kind == 'market':
            del entry['px']
        sub = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        assert sub.read(ex, 'a') == []
        oid = new(ex, TP, entry)
        take = by_client(ex)
        assert take['isTpLimit'] == 'true'
        assert take['ordId'] != oid
        assert take['sz'] == '3'
        assert take['px'] == '104'
        assert take['reduceOnly'] == 'true'
        assert take['state'] == 'live'
        assert not ex.store.records(Trigger, owner='a')
        updates = [frame['data'][0] for frame in sub.read(ex, 'a')]
        assert [(r['ordId'], r['state'], r['fillSz']) for r in updates] == [
            (oid, 'live', '0'),
            (oid, 'partially_filled', '1'),
            (oid, 'filled', '2'),
            (take['ordId'], 'live', '0'),
        ]
        assert ex.order_book(SYM)['asks'][0][2] == 1
        check(ex)


def test_partial_then_cancel_links_only_executed_size_and_resolves_by_client(tmp_path: Path):
    path = tmp_path / 'partial.db'
    with Exchange(path) as ex:
        setup(ex, initial_limit='0.1')
        oid = new(ex, BRACKET, ENTRY)
        sell(ex, '100')
        assert len(ex.orders('a')) == 1
        assert ex.orders('a')[0].id == oid
        ex.cancel_order('a', oid)
        ex.store.rebuild()
    with Exchange(path) as ex:
        take = by_client(ex)
        sl = armed(ex, 'limitA')
        assert sl['sz'] == take['sz'] == '1'
        assert take['linkedAlgoOrd'] == {'algoId': sl['algoId']}
        assert sl['linkedOrd'] == {'ordId': take['ordId']}
        assert parent(ex, oid, SYM)['attachAlgoOrds'][0]['failCode'] == ''
        ex.place_order('b', SYM, side='buy', price='104', size='1', mode='cross')
        assert not ex.positions('a')
        assert not ex.orders('a')
        assert armed(ex, 'limitA')['state'] == 'canceled'
        check(ex)


def test_amend_to_limit_clears_old_condition_and_preserves_stop():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        oid = new(ex, BOTH, ENTRY)

        def change(**kw: str) -> str:
            values = dict(attachAlgoClOrdId='protect', **kw)
            return trade_request(
                ex, 'a', EDIT, {'instId': SYM, 'ordId': oid, 'attachAlgoOrds': [values]}
            )['data'][0]['sCode']

        assert change(newTpOrdKind='limit', newTpOrdPx='-1') == '51093'
        assert change(newTpOrdKind='limit', newTpOrdPx='103') == '0'
        attachment = parent(ex, oid, SYM)['attachAlgoOrds'][0]
        assert 'tpTriggerPx' not in attachment
        assert attachment['tpOrdKind'] == 'limit'
        assert change(newTpOrdPx='106') == '0'
        sell(ex, '100', '3')
        assert by_client(ex, 'protect')['px'] == '106'
        assert armed(ex, 'protect')['slTriggerPx'] == '95'
        check(ex)


def test_unfilled_or_removed_attachment_does_not_place_exit():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        oid = new(ex, TP, ENTRY)
        ex.cancel_order('a', oid)
        assert not ex.orders('a')
        oid = new(ex, TP, ENTRY)
        body = {
            'instId': SYM,
            'ordId': oid,
            'attachAlgoOrds': [{'attachAlgoClOrdId': 'limitA', 'newTpOrdPx': '0'}],
        }
        assert trade_request(ex, 'a', EDIT, body)['code'] == '0'
        sell(ex, '100', '3')
        assert not ex.orders('a')
        assert not ex.store.records(Trigger, owner='a')


def test_invalid_take_is_isolated_from_the_fill_and_does_not_orphan_the_stop():
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        sell(ex, '100', '3')
        sub = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        assert sub.read(ex, 'a') == []
        # A price-band failure should not undo the fill or emit a duplicate.
        oid = new(ex, dict(BRACKET, tpOrdPx='50'), ENTRY)
        order = parent(ex, oid, SYM)
        assert order['state'] == 'filled'
        assert order['attachAlgoOrds'][0]['failCode'] == '51006'
        assert [f['data'][0]['state'] for f in sub.read(ex, 'a')] == ['live', 'filled']
        assert not ex.orders('a')
        assert not ex.store.records(Trigger, owner='a')
        assert fmt(ex.positions('a')[0].size) == '3'
        check(ex)


def test_limit_is_not_supported_for_spot_and_cannot_use_market_price():
    with Exchange() as ex:
        setup(ex)
        for order, leg, code in [
            (BUY, TP, '51094'),
            (ENTRY, dict(TP, tpOrdPx='-1'), '51093'),
            (ENTRY, dict(TP, tpTriggerRatio='0.05'), '54079'),
        ]:
            reply = trade_request(ex, 'a', ORDER, dict(order, attachAlgoOrds=[leg]))
            assert reply['data'][0]['sCode'] == code
        assert not ex.orders('a')
