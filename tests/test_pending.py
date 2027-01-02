"""Pending admission includes live TP/SL and the current transaction's prior instructions."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, pending
from agory.trading import trade_request

from tests.test_algo import BASE, NEW, detail, place
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path


def bid(ex: Exchange, owner: str = 'a', symbol: str = SPOT) -> str:
    return ex.place_order(
        owner,
        symbol,
        side='buy',
        price='90',
        size='0.01',
        mode='cash' if symbol != SYM else 'cross',
    ).order_id


def test_symbol_boundary_owner_isolation_recovery_and_existing_amendment(tmp_path: Path):
    with Exchange(tmp_path / 'limits.db', clock=Clock()) as ex:
        setup(ex)
        first = bid(ex)
        for _ in range(499):
            bid(ex)
        before = ex.store.sequence
        with pytest.raises(ExchangeError) as rejected:
            bid(ex)
        assert rejected.value.code == '51174'
        assert ex.store.sequence == before
        ex.amend_order('a', first, price='80')
        bid(ex, symbol=SYM)
        bid(ex, owner='b')
        ex.store.rebuild()
        with pytest.raises(ExchangeError, match='500'):
            bid(ex)
        ex.cancel_order('a', first)
        bid(ex)
        assert len(ex.orders('a', SPOT)) == 500
        check(ex)


def test_batch_charges_each_successful_item_and_cancel_frees_account_capacity(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(pending, 'ACCOUNT_LIMIT', 2)
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        oid = bid(ex, symbol=SYM)
        body = {
            'instId': SPOT,
            'tdMode': 'cash',
            'side': 'buy',
            'sz': '0.01',
            'px': '95',
            'ordType': 'limit',
        }
        result = trade_request(ex, 'a', BASE + 'batch-orders', [body, body])
        assert [item['sCode'] for item in result['data']] == ['0', '51174']
        ex.cancel_order('a', oid)
        bid(ex)
        check(ex)


def test_oco_replaces_its_single_slot_but_trigger_needs_capacity(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pending, 'SYMBOL_LIMIT', 1)
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        payload = {
            'instId': SPOT,
            'tdMode': 'cash',
            'side': 'buy',
            'sz': '1',
            'ordType': 'oco',
            'tpTriggerPx': '95',
            'tpOrdPx': '94',
            'slTriggerPx': '105',
            'slOrdPx': '104',
        }
        oco = trade_request(ex, 'a', NEW, payload)['data'][0]['algoId']
        assert oco
        with pytest.raises(ExchangeError, match='limit'):
            bid(ex)
        assert trade_request(ex, 'a', NEW, payload)['data'][0]['sCode'] == '51174'
        trigger = place(ex, triggerPx='103')
        spot(ex, '103')
        assert detail(ex, trigger)['failCode'] == '51174'
        assert not ex.orders('a')
        spot(ex, '105')
        assert detail(ex, oco)['state'] == 'effective'
        assert len(ex.orders('a')) == 1
        check(ex)


def test_attachment_uses_slot_of_completed_parent(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pending, 'SYMBOL_LIMIT', 1)
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        body = {
            'instId': SPOT,
            'tdMode': 'cash',
            'side': 'buy',
            'sz': '1',
            'px': '100',
            'ordType': 'limit',
            'attachAlgoOrds': [{'tpTriggerPx': '110', 'tpOrdPx': '109'}],
        }
        oid = trade_request(ex, 'a', BASE + 'order', body)['data'][0]['ordId']
        ex.place_order('seller', SPOT, side='sell', price='100', size='1')
        entry = ex.get_order('a', oid)
        assert entry.state == 'filled'
        assert not entry.attachments[0].code
        with pytest.raises(ExchangeError, match='limit'):
            bid(ex)
        spot(ex, '110')
        assert len(ex.orders('a')) == 1
        assert ex.orders('a')[0].side == 'sell'
        check(ex)


def test_upgrade_recreates_live_index_and_ignores_dormant_triggers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = tmp_path / 'legacy.db'
    monkeypatch.setattr(pending, 'SYMBOL_LIMIT', 2)
    with Exchange(db, clock=Clock()) as ex:
        setup(ex)
        bid(ex)
        place(ex, triggerPx='110')
        place(ex, triggerPx='112')
        ex.store.db.execute('DROP INDEX live_order_counts')
    with Exchange(db, clock=Clock()) as ex:
        bid(ex)
        with pytest.raises(ExchangeError, match='limit'):
            bid(ex)
        check(ex)
