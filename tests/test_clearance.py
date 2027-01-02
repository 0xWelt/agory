"""Liquidation fees and net security fund settlements in USDT perpetuals."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, fund
from agory.ledger import FEES, INSURANCE
from agory.models import UNIT, fixed, fmt
from agory.swap import clearance_rate
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_fund import read
from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ('owner', 'mode', 'mark', 'price', 'penalty', 'fee', 'realized', 'deposit'),
    [
        ('a', 'isolated', '80', '95', '-0.32', '-0.195', '-5.515', '0.415'),
        ('b', 'isolated', '120', '109', '-0.48', '-0.209', '-9.689', '0.589'),
        ('a', 'cross', '80', '95', '-0.32', '-0.195', '-5.515', '0.415'),
    ],
)
def test_ledger_history_and_streams_agree(
    *,
    owner: str,
    mode: str,
    mark: str,
    price: str,
    penalty: str,
    fee: str,
    realized: str,
    deposit: str,
):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, fee='0.001', initial_limit='0.4')
        ex.set_leverage(owner, SYM, 10, mode=mode)
        if mode == 'cross':
            ex.transfer(owner, 'seller', 'USDT', '9989.9')
        before = ex.balance(owner, 'USDT').total
        trade(ex, mode=mode)
        private = Subscription({'channel': 'positions', 'instType': 'SWAP'})
        public = Subscription({'channel': 'liquidation-orders', 'instType': 'SWAP'})
        assert private.read(ex, owner)[0]['data'][0]['liqPenalty'] == ''
        assert not public.read(ex, '')
        side = 'sell' if owner == 'b' else 'buy'
        ex.place_order('c', SYM, mode='cross', side=side, price=price, size='1')
        spot(ex, mark)
        spot(ex, mark)
        ex.tick()
        check(ex)
        clock.time += 100
        (history,) = private_data(ex, owner, ACCOUNT + 'positions-history', {})
        (event,) = private.read(ex, owner)[0]['data']
        for row in (event, history):
            assert (row['liqPenalty'], row['fee'], row['realizedPnl']) == (penalty, fee, realized)
        assert history['type'] == '3'
        assert event['pos'] == '0'
        assert public.read(ex, '')[0]['data'][0]['details'][0]['bkLoss'] == '0'
        assert ex.balance(owner, 'USDT').total == before - fixed(realized[1:])
        assert ex.balance(INSURANCE, 'USDT').total == fixed(deposit)
        assert ex.balance(FEES, 'USDT').total == fixed('0.2') + fixed(price) // 1000
        assert ex.fills(owner)[0].fee == fixed(price) // 1000
        (bill,) = private_data(ex, owner, ACCOUNT + 'bills', {'type': '5'})
        assert bill['fee'] == fmt(-(fixed(price) // 1000))
        assert bill['balChg'] == fmt(fixed('0.1') - fixed(realized[1:]))
        clock.time = fund.CLOSE
        assert read(ex, type='bankruptcy_loss')['details'] == []
        assert read(ex)['details'] == [
            {
                'type': 'liquidation_balance_deposit',
                'balance': deposit,
                'ccy': 'USDT',
                'amt': deposit,
                'ts': str(fund.CLOSE),
            }
        ]


def test_split_fills_use_one_initial_mark_and_one_rounding_step(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'clear.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex, fee='0.001', initial_limit='0.4')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        for price, size in [('95', '0.333333'), ('93', '0.666667')]:
            ex.place_order('c', SYM, mode='cross', side='buy', price=price, size=size)
        spot(ex, '80.01')
        spot(ex, '80.01')
        ex.tick()
        assert len(ex.position_history('a')) == 2
        (row,) = private_data(ex, 'a', ACCOUNT + 'positions-history', {})
        assert row['liqPenalty'] == '-0.32004'
        assert row['realizedPnl'] == '-6.84704066'
        assert ex.balance('a', 'USDT').total == fixed('9993.15295934')
        assert read(ex)['total'] == '0.41370666'
        ex.store.rebuild()
        check(ex)
    with Exchange(db, clock=clock) as ex:
        ex.tick()
        assert private_data(ex, 'a', ACCOUNT + 'positions-history', {}) == [row]
        assert read(ex)['total'] == '0.41370666'
        check(ex)


def test_partial_close_dry_book_and_reopen():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, initial_limit='0.4')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', price='95', size='0.5')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        ex.tick()
        (position,) = private_data(ex, 'a', ACCOUNT + 'positions', {})
        assert (position['liqPenalty'], position['realizedPnl']) == ('-0.16', '-2.66')
        assert read(ex)['total'] == '0.16'
        # A voluntary close after recovery pays no further liquidation fee.
        spot(ex, '100')
        spot(ex, '100')
        trade(ex, '100', '0.5', seller='a', buyer='b')
        (history,) = private_data(ex, 'a', ACCOUNT + 'positions-history', {})
        assert history['liqPenalty'] == '-0.16'
        assert history['type'] == '2'
        trade(ex)
        (fresh,) = private_data(ex, 'a', ACCOUNT + 'positions', {})
        assert fresh['liqPenalty'] == ''
        assert fresh['realizedPnl'] == '0'
        assert read(ex)['total'] == '0.16'
        check(ex)


def test_bankruptcy_covers_only_the_net_loss():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, fee='0.001')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert ex.liquidations('a')[0].insurance == 10 * UNIT
        assert ex.balance('a', 'USDT').total == fixed('9989.9')
        clock.time = fund.CLOSE
        (loss,) = read(ex)['details']
        assert loss['type'] == 'bankruptcy_loss'
        assert loss['amt'] == '-10'
        check(ex)


def test_charge_takes_the_tier_of_the_liquidated_quantity():
    mark = 80 * UNIT
    assert clearance_rate(SYM, mark, 1000 * UNIT) == mark * fixed('0.004')
    assert clearance_rate(SYM, mark, 1001 * UNIT) == mark * fixed('0.005')
