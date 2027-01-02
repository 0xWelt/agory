"""Order amounts are in USD, independent of lot and contract quantities."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.market import inst_id_code
from agory.models import fixed
from agory.server import create_app
from agory.trading import TRADE, trade_request

from tests.test_bands import BID, ORDER
from tests.test_limits import get, post
from tests.test_spot import PAIR, audit
from tests.test_spot import setup as spot_market
from tests.test_swap import SYM, check, setup
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from pathlib import Path


def test_caps_are_opt_in_durable_and_unit_scoped(tmp_path: Path):
    db = tmp_path / 'amounts.db'
    with Exchange(db) as ex:
        setup(ex)
        ex.add_spot('ETH-BTC')
        with pytest.raises(ValueError, match='USDT'):
            ex.set_order_amounts('ETH-BTC', limit='10', market=None)
        with pytest.raises(ValueError, match='spot-only'):
            ex.set_order_amounts(SYM, limit='100', market='100')
        with pytest.raises(ExchangeError):
            ex.set_order_amounts(PAIR, limit='1', market='0')
        assert not ex.instrument(PAIR).limit_amount
        ex.set_order_amounts(PAIR, limit='200.001', market='50.12345678')
        ex.store.rebuild()
    with Exchange(db) as ex:
        market = ex.instrument(PAIR)
        assert market.limit_amount == fixed('200.001')
        assert market.market_amount == fixed('50.12345678')
        seq = ex.store.sequence
        ex.set_order_amounts(PAIR, limit='200.001', market='50.12345678')
        assert ex.store.sequence == seq
        ex.set_order_amounts(PAIR, limit=None, market=None)
        assert not ex.instrument(PAIR).limit_amount
        assert not ex.instrument(PAIR).market_amount


@pytest.mark.parametrize('kind', ['limit', 'post_only', 'fok', 'ioc'])
def test_one_tick_over_the_ceiling_fails_even_without_depth(kind: str):
    with Exchange() as ex:
        spot_market(ex)
        ex.set_order_amounts(PAIR, limit='20', market=None)
        with pytest.raises(ExchangeError) as error:
            ex.place_order('A', PAIR, side='sell', kind=kind, price='10.01', size='2')
        assert error.value.code == '51185'
        assert not ex.orders()
        oid = ex.place_order('A', PAIR, side='sell', kind=kind, price='10', size='2').order_id
        original = ex.get_order('A', oid)
        if original.active:
            with pytest.raises(ExchangeError) as error:
                ex.amend_order('A', oid, size='2.01')
            assert error.value.code == '51185'
            assert ex.get_order('A', oid) == original
        audit(ex)


@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_multilevel_market_rejects_the_whole_plan(side: str):
    with Exchange() as ex:
        spot_market(ex)
        maker, taker = ('A', 'B') if side == 'buy' else ('B', 'A')
        for px in ('99', '100'):
            ex.place_order(maker, PAIR, side='sell' if side == 'buy' else 'buy', price=px, size='1')
        ex.set_order_amounts(PAIR, limit=None, market='198.99999999')
        orders = ex.orders()
        with pytest.raises(ExchangeError) as error:
            ex.place_order(taker, PAIR, side=side, kind='market', size='2', target='base_ccy')
        assert error.value.code == '51185'
        assert ex.orders() == orders
        assert not ex.trades(PAIR)
        audit(ex)
        ex.set_order_amounts(PAIR, limit=None, market='199')
        ex.place_order(taker, PAIR, side=side, kind='market', size='2', target='base_ccy')
        assert len(ex.trades(PAIR)) == 2
        audit(ex)


def test_swap_limit_uses_accepted_price_and_full_order_notional():
    with Exchange() as ex:
        setup(ex)
        ex.set_order_amounts(SYM, limit='102', market=None)
        body = dict(BID, pxAmendType='1')
        assert trade_request(ex, 'a', ORDER, dict(body, sz='1.01'))['data'][0]['sCode'] == '51185'
        assert trade_request(ex, 'a', ORDER, body)['code'] == '0'
        assert ex.orders('a')[0].price == fixed('102')
        ex.place_order('b', SYM, side='sell', size='2', mode='cross', kind='market')
        assert ex.positions('b')
        check(ex)


def test_signed_batch_quote_limit_and_private_socket_agree():
    app = create_app()
    with TestClient(app) as web, web.websocket_connect(PRIVATE) as ws:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'USDT', '50')
        key = app.state.identity.new_key('a', 'agent', trade=True)
        ex.set_order_amounts(PAIR, limit='20', market='18')
        for group in ('account', 'public'):
            row = get(web, key, f'/api/v5/{group}/instruments?instType=SPOT&instId={PAIR}')['data'][
                0
            ]
            assert (row['maxLmtAmt'], row['maxMktAmt']) == ('20', '18')
            assert row['maxLmtSz'] == row['maxMktSz'] == ''
        args = {'tdMode': 'cash', 'side': 'buy', 'sz': '18.01', 'ordType': 'market'}
        reply = post(
            web,
            key,
            TRADE + 'batch-orders',
            [dict(args, instId=PAIR), dict(args, instId=PAIR, ordType='limit', sz='2', px='10')],
        )
        assert [r['sCode'] for r in reply['data']] == ['51185', '0']
        login(ws, key, ex.store.clock())
        ws.send_json(
            {'id': 'over', 'op': 'order', 'args': [dict(args, instIdCode=inst_id_code(PAIR))]}
        )
        assert ws.receive_json()['data'][0]['sCode'] == '51185'
        assert ex.balance('a', 'USDT').frozen == fixed('20')


def test_partially_filled_amendment_checks_total_and_rolls_back_the_reserve():
    with Exchange() as ex:
        spot_market(ex)
        ex.set_order_amounts(PAIR, limit='100', market=None)
        oid = ex.place_order('B', PAIR, side='buy', price='10', size='10').order_id
        ex.place_order('A', PAIR, side='sell', price='10', size='6')
        before = ex.get_order('B', oid)
        assert before.remaining == fixed('4')
        with pytest.raises(ExchangeError) as rejected:
            ex.amend_order('B', oid, price='11')
        assert rejected.value.code == '51185'
        assert ex.get_order('B', oid) == before
        assert ex.balance('B', 'USDT').frozen == fixed('40')
        ex.amend_order('B', oid, price='11', size='9')
        assert ex.balance('B', 'USDT').frozen == fixed('33')
        audit(ex)
