"""Account groups affect self-trade checks, never wallet or private-order ownership."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.identity import Identity
from agory.models import UNIT, SubAccount
from agory.trading import ACCOUNT, order_row, private_data

from tests.test_algo import detail, place
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


def group(ex: Exchange):
    setup(ex)
    for user in ('left', 'right'):
        ex.create_account(user, master='a', label='local ' + user)
        ex.credit(user, 'BTC', '7')
        ex.credit(user, 'USDT', '3000')
    ex.credit('a', 'BTC', '1')


@pytest.mark.parametrize('symbol', [SPOT, SYM])
@pytest.mark.parametrize(('maker', 'taker'), [('left', 'a'), ('a', 'right'), ('right', 'left')])
@pytest.mark.parametrize('policy', ['cancel_maker', 'cancel_taker', 'cancel_both'])
def test_shared_group_mixed_sweep(symbol: str, maker: str, taker: str, policy: str):
    with Exchange() as ex:
        group(ex)
        mode = 'cross' if symbol == SYM else 'cash'

        def ask(user: str, px: str) -> str:
            return ex.place_order(user, symbol, mode=mode, side='sell', size='1', price=px).order_id

        ask('seller', '99')
        oid = ask(maker, '100')
        ask('seller', '101')
        ex.set_stp_mode('a', policy)
        cfg = private_data(ex, taker, ACCOUNT + 'config', {})[0]
        assert (cfg['uid'], cfg['mainUid'], cfg['acctStpMode']) == (taker, 'a', policy)
        receipt = ex.place_order(taker, symbol, mode=mode, side='buy', size='2', price='101')
        top = ex.get_order(maker, oid)
        incoming = ex.get_order(taker, receipt.order_id)
        assert top.main_uid == incoming.main_uid == 'a'
        assert top.active == (policy == 'cancel_taker')
        assert incoming.stp == policy
        assert fmt(incoming.filled) == ('2' if policy == 'cancel_maker' else '1')
        assert order_row(ex, incoming)['cancelSource'] == ('' if policy == 'cancel_maker' else '32')
        assert not ex.fills(maker)
        with pytest.raises(ExchangeError):
            ex.get_order(taker, oid)
        check(ex)


def test_rebuild_and_amendment_preserve_group_with_independent_balances(tmp_path: Path):
    db = tmp_path / 'group.db'
    with Exchange(db) as ex:
        group(ex)
        offer = ex.place_order('left', SPOT, side='sell', price='100', size='1').order_id
        bid = ex.place_order(
            'right', SPOT, side='buy', price='90', size='1', stp='cancel_taker'
        ).order_id
        ex.store.rebuild()
    with Exchange(db) as ex:
        assert len(ex.store.records(SubAccount, owner='a')) == 2
        ex.amend_order('right', bid, price='100')
        assert ex.get_order('right', bid).reason == 'self_trade'
        assert ex.get_order('left', offer).active
        assert ex.balance('right', 'USDT').available == 3000 * UNIT
        assert ex.balance('left', 'BTC').frozen == UNIT
        assert ex.balance('a', 'BTC').frozen == 0
        assert ex.balance('a', 'USDT').available == 10000 * UNIT
        other = ex.create_account('other', master='b')
        assert other.main_uid == 'b'
        ex.credit('other', 'USDT', '100')
        ex.place_order('other', SPOT, side='buy', price='100', size='1')
        assert ex.get_order('left', offer).state == 'filled'
        assert ex.balance('other', 'BTC').available == UNIT
        assert not ex.orders('a')
        assert not ex.fills('b')
        check(ex)


def test_strategy_trigger_and_market_close_use_latest_master_policy():
    with Exchange() as ex:
        group(ex)
        strategy = place(ex, 'left', triggerPx='101', orderPx='103', sz='1')
        ask = ex.place_order('right', SPOT, side='sell', price='103', size='1').order_id
        ex.set_stp_mode('a', 'cancel_taker')
        spot(ex, '102')
        child = ex.get_order('left', detail(ex, strategy, 'left')['ordId'])
        assert child.reason == 'self_trade'
        assert ex.get_order('right', ask).active
        trade(ex, buyer='left')
        bid = ex.place_order('a', SYM, mode='isolated', side='buy', price='100', size='1').order_id
        close = ex.close_position('left', SYM, 'isolated')
        assert ex.get_order('left', close.order_id).reason == 'self_trade'
        assert ex.get_order('a', bid).active
        check(ex)


def test_grouped_makers_do_not_supply_liquidation_depth():
    with Exchange(clock=Clock()) as ex:
        group(ex)
        ex.set_leverage('left', SYM, 10, mode='isolated')
        trade(ex, buyer='left')
        related = ex.place_order('right', SYM, mode='cross', side='buy', size='1', price='80')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert ex.liquidations('left')[0].state == 'no_liquidity'
        assert ex.positions('left')[0].size == UNIT
        assert not ex.positions('right')
        assert ex.get_order('right', related.order_id).active
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='80')
        ex.tick()
        assert not ex.positions('left')
        assert not ex.positions('right')
        assert ex.positions('c')[0].size == UNIT
        check(ex)


def test_group_switch_does_not_bypass_index_reversal_filter():
    with Exchange(clock=Clock()) as ex:
        group(ex)
        ex.place_order('left', SPOT, side='sell', size='1', price='102')
        ex.place_order('buyer', SPOT, side='buy', size='1', price='102')
        assert ex.swap_status(SYM).index_price == 101 * UNIT
        ex.place_order('buyer', SPOT, side='sell', size='1', price='104')
        ex.place_order('right', SPOT, side='buy', size='1', price='104')
        assert ex.fills('right')[0].price == 104 * UNIT
        assert ex.swap_status(SYM).index_price == 101 * UNIT


def test_links_cannot_be_nested_reassigned_or_silently_reactivated():
    with Exchange() as ex:
        auth = Identity(ex)
        auth.create('admin', 'local-admin', admin=True)
        auth.create('master', 'local-master')
        ex.create_account('child', master='master')
        with pytest.raises(ExchangeError):
            ex.create_account('grandchild', master='child')
        with pytest.raises(ExchangeError):
            ex.create_account('child', master='admin')
        with pytest.raises(ExchangeError):
            ex.set_stp_mode('child', 'cancel_both')
        with pytest.raises(ExchangeError):
            auth.enabled('master', value=False)
        key = auth.new_key('child', 'trade', trade=True)
        auth.enabled('child', value=False)
        auth.enabled('master', value=False)
        with pytest.raises(ExchangeError):
            auth.enabled('child', value=True)
        assert not ex.store.records(SubAccount, owner='master', active=True)
        auth.enabled('master', value=True)
        auth.enabled('child', value=True)
        with pytest.raises(ExchangeError):
            auth.active_key(key['apiKey'])
        assert ex.account('child').main_uid == 'master'
