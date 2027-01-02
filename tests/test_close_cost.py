"""Marked taker fees contribute to liquidation risk, independently of charged fees."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange
from agory.models import UNIT, fixed
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize('mode', ['isolated', 'cross'])
def test_fee_changes_breach_even_when_equity_still_exceeds_mmr(mode: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, fee='0.001')
        ex.set_leverage('a', SYM, 100, mode=mode)
        if mode == 'cross':
            ex.transfer('a', 'b', 'USDT', '9998.9')
        trade(ex, mode=mode)
        ex.place_order('c', SYM, mode='cross', side='buy', price='100', size='1')
        wallet = ex.balance('a', 'USDT')
        spot(ex, '98.92')
        (p,) = ex.positions('a')
        assert p.mark_price == fixed('99.46')
        assert p.mmr == fixed('0.39784')
        assert p.margin + p.upl == fixed('0.46')
        assert p.requirement == fixed('0.4973')
        assert p.mmr < p.margin + p.upl < p.requirement
        assert p.margin_ratio == fixed('0.46') * UNIT // fixed('0.4973')
        assert ex.balance('a', 'USDT') == wallet
        ex.tick()
        assert ex.liquidations('a')[0].filled == UNIT
        assert ex.balance('a', 'USDT').total == wallet.total - fixed('0.49784')
        check(ex)


def open_eth(ex: Exchange, mode: str) -> None:
    ex.add_spot('ETH-USDT')
    ex.add_swap('ETH-USDT-SWAP', taker_fee='0.002')
    ex.credit('seller', 'ETH', '1')
    ex.place_order('seller', 'ETH-USDT', side='sell', price='200', size='1')
    ex.place_order('buyer', 'ETH-USDT', side='buy', price='200', size='1')
    ex.set_leverage('a', 'ETH-USDT-SWAP', 10, mode=mode)
    for owner, side in [('b', 'sell'), ('a', 'buy')]:
        ex.place_order(owner, 'ETH-USDT-SWAP', mode=mode, side=side, price='200', size='1')


def test_cross_currency_and_position_agree_on_all_legs(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'fees.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex, fee='0.001')
        ex.transfer('a', 'c', 'USDT', '9950')
        ex.set_leverage('a', SYM, 10)
        trade(ex, mode='cross')
        open_eth(ex, 'cross')
        # (50 - 0.1 - 0.4) / (0.4 + 0.1 + 0.8 + 0.4)
        (wallet,) = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT'})
        (usdt,) = wallet['details']
        assert (usdt['mmr'], usdt['mgnRatio']) == ('1.2', '29.11764705')
        sub = Subscription({'channel': 'account', 'ccy': 'USDT'})
        assert sub.read(ex, 'a')[0]['data'][0]['details'] == [usdt]
        positions = private_data(ex, 'a', ACCOUNT + 'positions', {})
        assert len(positions) == 2
        assert {p['mgnRatio'] for p in positions} == {usdt['mgnRatio']}
        px = {p['instId']: p['liqPx'] for p in positions}
        # Solve cash equity plus this leg's PnL against both close costs.
        assert px[SYM] == '51.95979899'
        assert px['ETH-USDT-SWAP'] == '151.91146881'
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        assert private_data(ex, 'a', ACCOUNT + 'positions', {}) == positions
        clock.time += MAX_AGE + 1
        spot(ex)
        (wallet,) = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT'})
        assert wallet['details'][0]['mgnRatio'] == ''
        assert all(
            row['mgnRatio'] == row['liqPx'] == ''
            for row in private_data(ex, 'a', ACCOUNT + 'positions', {})
        )
        check(ex)


def test_stale_isolated_position_does_not_hide_cross_ratio():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, fee='0.001')
        trade(ex, mode='cross')
        open_eth(ex, 'isolated')
        clock.time += MAX_AGE + 1
        spot(ex)
        (wallet,) = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT'})
        (row,) = wallet['details']
        assert row['eq'] == ''
        assert row['mmr'] == '0.4'
        assert row['mgnRatio'] == '19959'
        check(ex)


def test_isolated_preview_includes_taker_rate_and_leaves_cross_fields_empty():
    with Exchange(clock=Clock()) as ex:
        setup(ex, fee='0.001')
        trade(ex)
        params = {'instType': 'SWAP', 'instId': SYM, 'mgnMode': 'isolated', 'lever': '10'}
        (preview,) = private_data(ex, 'a', ACCOUNT + 'adjust-leverage-info', params)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        (row,) = private_data(ex, 'a', ACCOUNT + 'positions', {})
        assert row['liqPx'] == preview['estLiqPx'] == '90.4522613'
        assert row['mgnRatio'] == '20'
        (wallet,) = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT'})
        assert wallet['details'][0]['mgnRatio'] == wallet['details'][0]['mmr'] == ''
        check(ex)


def test_sell_side_preview_uses_taker_even_for_a_maker_entry():
    with Exchange(clock=Clock()) as ex:
        ex.add_spot('BTC-USDT')
        ex.add_swap(SYM, taker_fee='0.001', maker_fee='0.0001')
        for name in ('a', 'b', 'seller', 'buyer'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '10000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        ex.set_leverage('b', SYM, 10, mode='isolated')
        trade(ex)
        (p,) = private_data(ex, 'b', ACCOUNT + 'positions', {})
        assert p['fee'] == '-0.01'
        assert p['mgnRatio'] == '20'
        assert p['mmr'] == '0.4'
        assert p['liqPx'] == '109.45273631'
        check(ex)
