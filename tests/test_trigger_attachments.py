"""Protection must outlive the armed trigger and follow only its own executed child."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, attached, fmt
from agory.account_mode import SWITCH
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_algo import AMEND, BODY, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_attached import BOTH, BUY, ORDER, parent
from tests.test_dynamic import LONG, armed
from tests.test_split import sell
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

PLAN = dict(BODY, algoClOrdId='main', attachAlgoOrds=[BOTH])
DERIV = dict(
    PLAN,
    instId=SYM,
    tdMode='isolated',
    posSide='long',
    triggerPxType='index',
    triggerPx='102',
    orderPx='100',
    attachAlgoOrds=[LONG],
)


def submit(ex: Exchange, body: dict[str, Any] = PLAN) -> str:
    result = trade_request(ex, 'a', NEW, body)
    assert result['code'] == '0', result
    return result['data'][0]['algoId']


def test_trigger_then_entry_then_cancel_remainder_restores_protection_on_restart(tmp_path: Path):
    db = tmp_path / 'trigger.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': 'orders-algo', 'instType': 'SPOT'})
        assert not sub.read(ex, 'a')
        oid = submit(ex)
        event = sub.read(ex, 'a')[0]['data'][0]
        assert event['attachAlgoOrds'] == [BOTH]
        assert not check_row(WS['/ws/v5/business channel orders-algo'], event)
        assert detail(ex, oid)['attachAlgoOrds'] == [BOTH]
        (pending,) = private_data(ex, 'a', PENDING, {'ordType': 'trigger'})
        assert pending['attachAlgoOrds'] == [BOTH]
        assert not check_row(REST['GET ' + PENDING], pending)
        assert attached.reserved(ex, 'a', 'protect')
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        assert (
            trade_request(ex, 'a', ORDER, dict(BUY, attachAlgoOrds=[BOTH]))['data'][0]['sCode']
            == '51068'
        )
        assert (
            trade_request(ex, 'a', NEW, dict(BODY, algoClOrdId='protect'))['data'][0]['sCode']
            == '51068'
        )
        assert trade_request(ex, 'b', NEW, PLAN)['code'] == '0'
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        spot(ex, '105')
        result = detail(ex, oid)
        assert result['state'] == 'effective'
        child = result['ordId']
        assert parent(ex, child)['attachAlgoOrds'][0]['attachAlgoId'].isdigit()
        assert attached.reserved(ex, 'a', 'protect')
        (history,) = private_data(ex, 'a', HISTORY, {'ordType': 'trigger', 'algoId': oid})
        assert history['attachAlgoOrds'] == [BOTH]
        assert not check_row(REST['GET ' + HISTORY], history)
        ex.place_order('seller', SPOT, side='sell', size='1', price='104')
        assert not private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        ex.cancel_order('a', child)
        assert not attached.reserved(ex, 'a', 'protect')
        (cover,) = private_data(ex, 'a', PENDING, {'ordType': 'oco'})
        assert (cover['sz'], cover['side'], cover['algoClOrdId']) == ('1', 'sell', 'protect')
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        check(ex)


def test_swap_trigger_amends_ratio_activates_only_on_actual_entry():
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.08')
        ex.set_position_mode('a', 'long_short_mode')
        oid = submit(ex, DERIV)
        edit = {
            'instId': SYM,
            'algoId': oid,
            'newTriggerPx': '101',
            'newOrdPx': '100',
            'newTriggerPxType': 'index',
            'attachAlgoOrds': [{'newTpTriggerRatio': '0.06', 'newTpOrdPx': '-1'}],
        }
        assert trade_request(ex, 'a', AMEND, edit)['code'] == '0'
        assert detail(ex, oid)['attachAlgoOrds'] == [dict(LONG, tpTriggerRatio='0.06')]
        sell(ex, '99', '1')
        sell(ex, '100', '1')
        spot(ex, '102')
        entry = parent(ex, detail(ex, oid)['ordId'], SYM)
        assert entry['avgPx'] == '99.5'
        assert entry['posSide'] == 'long'
        assert entry['algoId'] == oid
        child = armed(ex)
        assert child['tpTriggerPx'] == '105.47'
        assert child['slTriggerPx'] == '97.51'
        assert child['sz'] == '2'
        assert child['posSide'] == 'long'
        assert child['tdMode'] == 'isolated'
        assert child['reduceOnly'] == 'true'
        assert not attached.reserved(ex, 'a', 'stop')
        check(ex)


def test_trigger_trailing_attachment_edits_and_inherits_filled_quantity():
    with Exchange() as ex:
        setup(ex)
        raw = {'callbackSpread': '2', 'attachAlgoClOrdId': 'trail'}
        oid = submit(ex, dict(PLAN, attachAlgoOrds=[raw]))
        params = {
            'instId': SPOT,
            'algoId': oid,
            'newTriggerPx': '104',
            'newOrdPx': '103',
            'attachAlgoOrds': [{'newCallbackSpread': '1'}],
        }
        assert trade_request(ex, 'a', AMEND, params)['code'] == '0'
        spot(ex, '104')
        ex.place_order('seller', SPOT, side='sell', size='2', price='103')
        (cover,) = private_data(ex, 'a', PENDING, {'ordType': 'move_order_stop'})
        assert cover['sz'] == '2'
        assert cover['callbackSpread'] == '1'
        assert cover['algoClOrdId'] == 'trail'
        check(ex)


@pytest.mark.parametrize(
    'reason', ['cancel', 'failure', 'amend-delete', 'amend-fail', 'ioc', 'failed-kept']
)
def test_protection_name_lifetime(reason: str):
    with Exchange() as ex:
        setup(ex)
        oid = submit(ex, dict(PLAN, advanceOrdType='ioc' if reason == 'ioc' else ''))
        ref = {'instId': SPOT, 'algoId': oid}
        if reason == 'cancel':
            assert trade_request(ex, 'a', CANCEL, [ref])['code'] == '0'
        elif reason in ('failure', 'ioc'):
            if reason == 'failure':
                ex.transfer('a', 'b', 'USDT', '10000')
            spot(ex, '105')
            result = detail(ex, oid)
            if reason == 'failure':
                assert result['state'] == 'order_failed'
                assert result['failCode'] == '51008'
            else:
                assert parent(ex, result['ordId'])['state'] == 'canceled'
        else:
            delete = reason == 'amend-delete'
            changes = (
                {'newTpTriggerPx': '0', 'newSlTriggerPx': '0'}
                if delete
                else {'newTpTriggerPx': '101', 'newTpOrdPx': '101'}
            )
            ack = trade_request(
                ex,
                'a',
                AMEND,
                dict(
                    ref,
                    newTriggerPx='105',
                    newOrdPx='104',
                    attachAlgoOrds=[changes],
                    cxlOnFail=reason == 'amend-fail',
                ),
            )
            assert (ack['code'] == '0') == delete
            if delete:
                assert not detail(ex, oid)['attachAlgoOrds']
            if reason == 'failed-kept':
                assert attached.reserved(ex, 'a', 'protect')
                assert detail(ex, oid)['attachAlgoOrds'] == [BOTH]
                trade_request(ex, 'a', CANCEL, [ref])
        assert not attached.reserved(ex, 'a', 'protect')
        assert submit(ex, dict(BODY, algoClOrdId='protect', triggerPx='111'))
        check(ex)


@pytest.mark.parametrize(
    'extra',
    [
        {'attachAlgoOrds': []},
        {'attachAlgoOrds': [BOTH, BOTH]},
        {'attachAlgoOrds': [dict(BOTH, sz='1')]},
        {'attachAlgoOrds': [dict(BOTH, tpOrdKind='condition')]},
        {'attachAlgoOrds': [dict(BOTH, attachAlgoId='3')]},
        {'attachAlgoOrds': [{'unknown': 1}]},
        {'attachAlgoOrds': [dict(BOTH, attachAlgoClOrdId='main')]},
        {'ordType': 'conditional'},
        {'advanceOrdType': 'chase', 'advChaseParams': [{}]},
    ],
)
def test_refuse_unsupported_trigger_attachments_without_leaking_names(extra: dict[str, Any]):
    with Exchange() as ex:
        setup(ex)
        result = trade_request(ex, 'a', NEW, PLAN | extra)
        assert result['code'] == '1'
        assert not attached.reserved(ex, 'a', 'protect')
        assert not private_data(ex, 'a', PENDING, {'ordType': 'trigger'})
        assert fmt(ex.balance('a', 'USDT').available) == '10000'


def test_reject_closing_order_and_spot_account_without_futures_mode():
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        assert trade_request(ex, 'a', NEW, dict(DERIV, side='sell'))['data'][0]['sCode'] == '51333'
        assert trade_request(ex, 'b', SWITCH, {'acctLv': '1'})['code'] == '0'
        assert trade_request(ex, 'b', NEW, PLAN)['data'][0]['sCode'] == '51010'


def test_market_entry_uses_its_bbo_for_absolute_protection_and_ignores_prior_prices():
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.08')
        ex.set_position_mode('a', 'long_short_mode')
        # The temporary band exceeds 104, while the best ask is only 100.
        cover = dict(BOTH, tpTriggerPx='104', tpOrdPx='-1', slOrdPx='-1')
        oid = submit(ex, dict(DERIV, orderPx='-1', attachAlgoOrds=[cover]))
        sell(ex, '100', '2')
        spot(ex, '104')
        result = detail(ex, oid)
        assert result['state'] == 'effective'
        assert parent(ex, result['ordId'], SYM)['state'] == 'filled'
        assert armed(ex, 'protect')['tpTriggerPx'] == '104'
        assert not attached.reserved(ex, 'a', 'protect')
        check(ex)


def test_plain_trigger_amend_cannot_introduce_attachments_or_claim_existing_id():
    with Exchange() as ex:
        setup(ex)
        oid = submit(ex, BODY)
        params = {
            'instId': SPOT,
            'algoId': oid,
            'newTriggerPx': '110',
            'newOrdPx': '109',
            'attachAlgoOrds': [{'newSlTriggerPx': '90', 'newSlOrdPx': '-1'}],
        }
        assert trade_request(ex, 'a', AMEND, params)['data'][0]['sCode'] == '51538'
        assert detail(ex, oid)['triggerPx'] == '105'
        assert not detail(ex, oid)['attachAlgoOrds']
        assert not ex.orders('a')
