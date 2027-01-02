"""Attached strategy instructions are reserved with the parent but armed on a final fill."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.market import inst_id_code
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_algo import BASE, CANCEL, FILTER, NEW, PENDING
from tests.test_swap import SPOT, SYM, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

BUY = {
    'instId': SPOT,
    'tdMode': 'cash',
    'side': 'buy',
    'ordType': 'limit',
    'px': '100',
    'sz': '3',
    'clOrdId': 'main',
}
BOTH = {
    'attachAlgoClOrdId': 'protect',
    'tpTriggerPx': '110',
    'tpOrdPx': '109',
    'slTriggerPx': '95',
    'slOrdPx': '96',
}
ORDER = BASE + 'order'
EDIT = BASE + 'amend-order'


def new(ex: Exchange, protection: dict[str, str], entry: dict[str, Any] = BUY) -> str:
    result = trade_request(ex, 'a', ORDER, dict(entry, attachAlgoOrds=[protection]))
    assert result['code'] == '0', result
    return result['data'][0]['ordId']


def parent(ex: Exchange, oid: str, symbol: str = SPOT) -> dict[str, Any]:
    data = private_data(ex, 'a', ORDER, {'instId': symbol, 'ordId': oid})[0]
    assert not check_row(REST['GET ' + ORDER], data)
    return data


def test_partial_cancel_arms_only_executed_size_after_restart(tmp_path: Path) -> None:
    db = tmp_path / 'market.db'
    with Exchange(db) as ex:
        setup(ex)
        oid = new(ex, BOTH)
        (item,) = parent(ex, oid)['attachAlgoOrds']
        assert item['attachAlgoId'].isdigit()
        assert item['attachAlgoClOrdId'] == 'protect'
        ex.place_order('seller', SPOT, side='sell', size='1', price='100')
        assert not private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        with pytest.raises(ExchangeError, match='does not exist'):
            private_data(ex, 'a', NEW, {'algoClOrdId': 'protect'})
        ex.store.rebuild()
    with Exchange(db) as ex:
        ex.cancel_order('a', oid)
        protection = private_data(ex, 'a', NEW, {'algoClOrdId': 'protect'})[0]
        assert (protection['side'], protection['sz'], protection['ordType']) == ('sell', '1', 'oco')
        assert protection['algoId'] != item['attachAlgoId']
        assert protection['clOrdId'] == ''
        assert not private_data(ex, 'b', PENDING, {'ordType': 'oco'})
        assert ex.balance('a', 'USDT').frozen == 0
        spot(ex, '110')
        child = ex.orders('a')[0]
        assert child.side == 'sell'
        assert child.source == '7'
        assert fmt(child.size) == '1'
        assert child.algo_client == 'protect'
        assert child.algo_id == protection['algoId']
        check(ex)


def test_no_fill_discards_and_releases_client_namespace() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = new(ex, BOTH)
        duplicate = dict(BUY, clOrdId='other', attachAlgoOrds=[BOTH])
        assert trade_request(ex, 'a', ORDER, duplicate)['data'][0]['sCode'] == '51068'
        other = {
            'instId': SPOT,
            'tdMode': 'cash',
            'ordType': 'trigger',
            'side': 'buy',
            'sz': '1',
            'triggerPx': '110',
            'orderPx': '109',
            'algoClOrdId': 'protect',
        }
        assert trade_request(ex, 'a', NEW, other)['data'][0]['sCode'] == '51068'
        ex.cancel_order('a', oid)
        assert not private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        active = trade_request(ex, 'a', NEW, other)['data'][0]['algoId']
        assert active
        trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': active}])
        assert new(ex, BOTH) != oid


def test_edit_by_both_ids_then_arm_on_maker_fill() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = new(ex, BOTH)
        item = parent(ex, oid)['attachAlgoOrds'][0]
        ref = {'instId': SPOT, 'ordId': oid}
        changes = {
            'attachAlgoId': item['attachAlgoId'],
            'newTpTriggerPx': '112',
            'newTpOrdPx': '111',
        }
        assert trade_request(ex, 'a', EDIT, dict(ref, attachAlgoOrds=[changes]))['code'] == '0'
        remove = {'attachAlgoClOrdId': 'protect', 'newSlOrdPx': '0'}
        assert (
            trade_request(
                ex, 'a', BASE + 'amend-batch-orders', [dict(ref, attachAlgoOrds=[remove])]
            )['code']
            == '0'
        )
        ex.place_order('seller', SPOT, side='sell', size='3', price='100')
        (strategy,) = private_data(ex, 'a', PENDING, {'ordType': 'conditional'})
        assert strategy['tpTriggerPx'] == '112'
        assert strategy['slTriggerPx'] == ''
        assert strategy['sz'] == '3'
        assert not private_data(ex, 'a', PENDING, FILTER)


def test_earlier_prices_in_entry_sweep_do_not_trigger_the_attachment() -> None:
    with Exchange() as ex:
        setup(ex)
        # The first fill is below the 95 stop. The whole sweep stays inside
        # the 5% price guard, so the final fill must still arm the attachment.
        ex.place_order('seller', SPOT, side='sell', price='94', size='1')
        ex.place_order('seller', SPOT, side='sell', price='100', size='2')
        feed = Subscription({'channel': 'orders', 'instType': 'SPOT'})
        feed.read(ex, 'a')
        oid = new(ex, BOTH)
        events = [f['data'][0] for f in feed.read(ex, 'a')]
        assert [r['state'] for r in events] == ['live', 'partially_filled', 'filled']
        assert all(not check_row(WS['/ws/v5/private channel orders'], row) for row in events)
        assert [r['fillSz'] for r in events[1:]] == ['1', '2']
        assert parent(ex, oid)['state'] == 'filled'
        assert not ex.orders('a')
        assert len(private_data(ex, 'a', PENDING, {'ordType': 'oco'})) == 1
        spot(ex, '94')
        assert ex.orders('a')[0].source == '7'
        check(ex)


def test_swap_trail_ioc_and_no_early_trigger() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.05')
        ex.set_position_mode('a', 'long_short_mode')
        ex.place_order('b', SYM, mode='cross', side='sell', size='1', price='100')
        entry = dict(BUY, tdMode='cross', instId=SYM, posSide='long', ordType='ioc')
        oid = new(ex, {'callbackSpread': '3', 'attachAlgoClOrdId': 'follow'}, entry)
        assert parent(ex, oid, SYM)['state'] == 'canceled'
        (strategy,) = private_data(ex, 'a', PENDING, {'ordType': 'move_order_stop'})
        assert strategy['moveTriggerPx'] == '97'
        assert strategy['sz'] == '1'
        assert strategy['posSide'] == 'long'
        assert strategy['algoClOrdId'] == 'follow'
        ex.place_order('b', SYM, mode='cross', side='buy', size='2', price='96')
        ex.place_order('c', SYM, mode='cross', side='sell', size='1', price='96')
        assert not ex.positions('a')
        check(ex)


def test_failure_to_arm_does_not_reverse_parent_fill() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('seller', SPOT, side='sell', price='90', size='3')
        oid = new(ex, BOTH)
        record = parent(ex, oid)
        assert record['state'] == 'filled'
        assert record['attachAlgoOrds'][0]['failCode'] == '51280'
        assert fmt(ex.balance('a', 'BTC').available) == '3'
        assert not private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        check(ex)


@pytest.mark.parametrize(
    ('patch', 'code'),
    [
        ({'tpTriggerPx': '99'}, '51046'),
        ({'slTriggerPx': '101'}, '51047'),
        ({'slTriggerPxType': 'index'}, '51415'),
        ({'callbackSpread': '1'}, '51000'),
        ({'attachAlgoId': '2'}, '51000'),
        ({'tpOrdPx': 42}, '51000'),
    ],
)
def test_invalid_attachment_rejected_before_matching(patch: dict[str, Any], code: str) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('seller', SPOT, side='sell', size='3', price='100')
        result = trade_request(ex, 'a', ORDER, dict(BUY, attachAlgoOrds=[BOTH | patch]))
        assert result['data'][0]['sCode'] == code
        assert not ex.orders('a')
        assert not ex.fills('a')
        assert ex.orders('seller')[0].filled == 0


def test_rest_batch_and_ws_do_not_share_unsupported_fields() -> None:
    with Exchange() as ex:
        setup(ex)
        body = dict(BUY, attachAlgoOrds=[BOTH])
        bad = dict(BUY, clOrdId='bad', attachAlgoOrds=[{'slTriggerPx': '80'}])
        result = trade_request(ex, 'a', BASE + 'batch-orders', [body, bad])
        assert result['code'] == '2'
        assert result['data'][0]['sCode'] == '0'
        assert len(ex.orders('a')) == 1
        del body['instId']
        assert (
            trade_request(
                ex, 'a', ORDER, dict(body, instIdCode=inst_id_code(SPOT)), websocket=True
            )['code']
            == '1'
        )


def test_remove_by_id_and_rearm_an_independent_strategy() -> None:
    with Exchange() as ex:
        setup(ex)
        oid = new(ex, {'slTriggerPx': '90', 'slOrdPx': '-1', 'attachAlgoClOrdId': 'leg'})
        row = parent(ex, oid)
        seq = row['attachAlgoOrds'][0]['attachAlgoId']
        changes = {
            'ordId': oid,
            'instId': SPOT,
            'attachAlgoOrds': [{'attachAlgoId': seq, 'newSlTriggerPx': '0'}],
        }
        assert trade_request(ex, 'a', EDIT, changes)['code'] == '0'
        assert not parent(ex, oid)['attachAlgoOrds']
        ex.place_order('seller', SPOT, side='sell', price='100', size='3')
        assert not private_data(ex, 'a', PENDING, {'ordType': 'conditional'})
        assert new(ex, dict(BOTH, attachAlgoClOrdId='leg'), dict(BUY, clOrdId='another'))


def test_hedge_close_cannot_attach_and_no_extra_reservations() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        invalid = dict(BUY, instId=SYM, tdMode='cross', posSide='short', attachAlgoOrds=[BOTH])
        before = ex.store.sequence
        assert trade_request(ex, 'a', ORDER, invalid)['data'][0]['sCode'] == '51333'
        assert ex.store.sequence == before
