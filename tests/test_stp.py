"""Taker defaults, per-order overrides and atomic self-trade cancellation."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, fmt
from agory.market import inst_id_code
from agory.models import fixed
from agory.server import create_app
from agory.trading import ACCOUNT, TRADE, order_row, private_data, trade_request

from tests.test_algo import detail, place
from tests.test_limits import post
from tests.test_swap import SPOT, SYM, check, setup, spot, trade
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path

ORDER = TRADE + 'order'
REQUEST = {
    'instId': SPOT,
    'tdMode': 'cash',
    'ordType': 'limit',
    'side': 'buy',
    'sz': '2',
    'px': '101',
}


@pytest.mark.parametrize('symbol', [SPOT, SYM])
@pytest.mark.parametrize(
    ('policy', 'filled', 'maker_left'),
    [('cancel_maker', '2', False), ('cancel_taker', '1', True), ('cancel_both', '1', False)],
)
def test_prevention_on_partial_sweep(symbol: str, policy: str, filled: str, *, maker_left: bool):
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '1')
        mode = 'cross' if symbol == SYM else 'cash'
        own = ''
        for name, px in [('seller', '99'), ('a', '100'), ('seller', '101')]:
            offer = ex.place_order(name, symbol, side='sell', mode=mode, size='1', price=px)
            if name == 'a':
                own = offer.order_id
        ex.set_stp_mode('a', policy)
        reply = trade_request(ex, 'a', ORDER, dict(REQUEST, instId=symbol, tdMode=mode))
        buy = ex.get_order('a', reply['data'][0]['ordId'])
        ask = ex.get_order('a', own)
        assert ask.stp == 'cancel_maker'
        assert ask.active == maker_left
        assert buy.stp == policy
        assert fmt(buy.filled) == filled
        assert order_row(ex, buy)['cancelSource'] == ('' if filled == '2' else '32')
        assert order_row(ex, ask)['cancelSource'] == ('' if maker_left else '32')
        assert all(fill.order_id == buy.id for fill in ex.fills('a'))
        check(ex)


@pytest.mark.parametrize('policy', ['cancel_taker', 'cancel_both', 'cancel_maker'])
def test_quote_sized_self_only_is_not_a_budget_error(policy: str):
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '1')
        ex.place_order('a', SPOT, side='sell', price='100', size='1')
        result = ex.place_order('a', SPOT, side='buy', kind='market', size='100', stp=policy)
        taker = ex.get_order('a', result.order_id)
        assert taker.state == 'canceled'
        assert not taker.filled
        assert not taker.held
        assert not ex.fills('a')
        assert bool(ex.orders('a')) == (policy == 'cancel_taker')
        if policy != 'cancel_maker':
            assert order_row(ex, taker)['cancelSource'] == '32'
        check(ex)


def test_account_preference_replay_and_order_override(tmp_path: Path):
    db = tmp_path / 'settings.db'
    with Exchange(db) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '1')
        with pytest.raises(ExchangeError):
            ex.set_stp_mode('a', 'disabled')
        ex.set_stp_mode('a', 'cancel_taker')
        before = ex.store.sequence
        ex.set_stp_mode('a', 'cancel_taker')
        assert before == ex.store.sequence
        ex.place_order('a', SPOT, side='sell', size='1', price='100')
        buy = trade_request(ex, 'a', ORDER, REQUEST, command_id='once')
        assert ex.get_order('a', buy['data'][0]['ordId']).reason == 'self_trade'
        ex.store.rebuild()
    with Exchange(db) as ex:
        assert private_data(ex, 'a', ACCOUNT + 'config', {})[0]['acctStpMode'] == 'cancel_taker'
        override = trade_request(ex, 'a', ORDER, dict(REQUEST, stpMode='cancel_maker'))
        assert ex.get_order('a', override['data'][0]['ordId']).active
        ex.set_stp_mode('a', 'cancel_both')
        retry = trade_request(ex, 'a', ORDER, REQUEST, command_id='once')
        assert retry['data'][0]['ordId'] == buy['data'][0]['ordId']
        conflict = trade_request(
            ex, 'a', ORDER, dict(REQUEST, stpMode='cancel_maker'), command_id='once'
        )
        assert conflict['data'][0]['sCode'] == '51011'
        assert len(ex.orders('a')) == 1
        check(ex)


def test_replay_original_default_receipt_is_compatible_but_other_changes_fail():
    with Exchange() as ex:
        setup(ex)
        original = [
            'place',
            SPOT,
            'buy',
            fixed('1'),
            fixed('100'),
            'limit',
            '',
            '',
            'cancel_maker',
            '',
        ]
        old = ex.store.execute('a', 'prior', original, lambda: 'old')
        ex.set_stp_mode('a', 'cancel_taker')
        for value in (None, 'cancel_maker'):
            assert (
                ex.place_order(
                    'a', SPOT, side='buy', size='1', price='100', stp=value, command_id='prior'
                )
                == old
            )
        with pytest.raises(ExchangeError, match='already used'):
            ex.place_order('a', SPOT, side='buy', size='1', price='99', command_id='prior')
        assert not ex.orders('a')


def test_strategy_child_and_market_close_observe_current_policy():
    with Exchange() as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        strategy = place(ex, triggerPx='101', orderPx='103', sz='1')
        ask = ex.place_order('a', SPOT, side='sell', price='103', size='1').order_id
        ex.set_stp_mode('a', 'cancel_taker')
        spot(ex, '102')
        child = ex.get_order('a', detail(ex, strategy)['ordId'])
        assert child.reason == 'self_trade'
        assert ex.get_order('a', ask).active
        trade(ex)
        bid = ex.place_order('a', SYM, mode='isolated', side='buy', price='100', size='1').order_id
        close = ex.close_position('a', SYM, 'isolated').order_id
        assert ex.get_order('a', close).reason == 'self_trade'
        assert ex.get_order('a', bid).active
        check(ex)


def test_fok_and_cancel_both_conflict_in_signed_batch_and_socket():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'USDT', '1000')
        key = app.state.identity.new_key('a', 'test', trade=True)
        bad = dict(REQUEST, ordType='fok', stpMode='cancel_both')
        placed = post(
            web, key, TRADE + 'batch-orders', [bad, REQUEST, dict(REQUEST, stpMode='invalid')]
        )
        assert [row['sCode'] for row in placed['data']] == ['50016', '0', '51000']
        login(ws, key, ex.store.clock())
        frame = dict(bad)
        del frame['instId']
        ws.send_json(
            {'op': 'order', 'id': 'fok', 'args': [dict(frame, instIdCode=inst_id_code(SPOT))]}
        )
        assert ws.receive_json()['data'][0]['sCode'] == '50016'
        assert len(ex.orders('a')) == 1
        check(ex)
