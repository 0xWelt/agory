"""Offline matching, collateral, replay and risk tests."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from agory.exchange import Exchange
from agory.identity import Identity
from agory.ledger import CLEARING, FEES, INSURANCE
from agory.models import UNIT, Balance, ExchangeError, fixed
from agory.swap import INTERVAL, MAX_AGE, Position


if TYPE_CHECKING:
    from pathlib import Path

SYM = 'BTC-USDT-SWAP'
SPOT = 'BTC-USDT'


@dataclass
class Clock:
    time: int = 1000

    def __call__(self) -> int:
        return self.time


def setup(ex: Exchange, fee: str = '0', *, cold: bool = False, initial_limit: str = '0.02') -> None:
    ex.add_spot(SPOT)
    ex.add_swap(SYM, maker_fee=fee, taker_fee=fee, initial_limit=initial_limit)
    for name in ('a', 'b', 'c', 'buyer', 'seller'):
        ex.create_account(name)
        ex.credit(name, 'USDT', '10000')
    for name in ('seller', 'buyer'):
        ex.credit(name, 'BTC', '100')
    if not cold:
        spot(ex)


def check(ex: Exchange) -> None:
    balances = ex.store.records(Balance)
    for currency in ('BTC', 'USDT'):
        assert sum(b.total for b in balances if b.currency == currency) == 0
    positions = ex.store.records(Position, active=True)
    assert sum(p.size for p in positions) == 0
    for b in balances:
        if b.owner.startswith('@') or b.currency != 'USDT':
            continue
        assert b.available >= 0
        assert b.frozen == sum(p.margin for p in positions if p.owner == b.owner) + sum(
            o.held for o in ex.orders(b.owner) if o.buying or o.mode != 'cash'
        )


def trade(
    ex: Exchange,
    price: str = '100',
    size: str = '1',
    *,
    mode: str = 'isolated',
    pos: str = 'net',
    buyer: str = 'a',
    seller: str = 'b',
) -> None:
    ex.place_order(seller, SYM, mode=mode, side='sell', price=price, size=size)
    receipt = ex.place_order(
        buyer, SYM, mode=mode, side='buy', pos_side=pos, kind='market', size=size
    )
    assert ex.get_order(buyer, receipt.order_id).state == 'filled'
    check(ex)


def spot(ex: Exchange, price: str = '100', *, reverse: bool = False) -> None:
    seller, buyer = ('buyer', 'seller') if reverse else ('seller', 'buyer')
    ex.place_order(seller, SPOT, side='sell', price=price, size='1')
    ex.place_order(buyer, SPOT, side='buy', price=price, size='1')


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_net_reversal_and_fees(mode: str) -> None:
    with Exchange() as ex:
        setup(ex, '0.001', initial_limit='0.3')
        ex.set_leverage('a', SYM, 5, mode=mode)
        trade(ex, mode=mode)
        trade(ex, '120', mode=mode)
        (p,) = ex.positions('a')
        assert (p.avg_price, p.margin, p.size) == (110 * UNIT, 44 * UNIT, 2 * UNIT)
        trade(ex, '130', '0.5', mode=mode, buyer='b', seller='a')
        (p,) = ex.positions('a')
        assert (p.margin, p.realized_pnl) == (fixed('33'), 10 * UNIT)
        trade(ex, '90', '2', mode=mode, buyer='b', seller='a')
        (p,) = ex.positions('a')
        assert (p.size, p.avg_price, p.margin) == (-UNIT // 2, 90 * UNIT, fixed('9'))
        assert ex.fills('a')[0].pnl == -30 * UNIT
        trade(ex, '80', '0.5', mode=mode)
        assert ex.positions('a') == []
        assert ex.balance(CLEARING, 'USDT').total == 0
        assert ex.balance(FEES, 'USDT').total == fixed('1.01')
        assert ex.balance('a', 'USDT').total == fixed('9984.495')


def test_hedged_partial_and_locked_close() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        ex.set_position_mode('a', 'long_short_mode')
        trade(ex, pos='long')
        ex.place_order(
            'a', SYM, side='sell', mode='isolated', pos_side='short', price='101', size='2'
        )
        ex.place_order('c', SYM, side='buy', mode='cross', price='101', size='2')
        assert {p.size for p in ex.positions('a')} == {UNIT, -2 * UNIT}
        receipt = ex.place_order(
            'a', SYM, side='sell', mode='isolated', pos_side='long', price='110', size='0.8'
        )
        assert not ex.get_order('a', receipt.order_id).held
        with pytest.raises(ExchangeError, match='unreserved'):
            ex.place_order(
                'a', SYM, side='sell', mode='isolated', pos_side='long', price='111', size='0.3'
            )
        with pytest.raises(ExchangeError, match='mix'):
            ex.place_order('a', SYM, side='sell', mode='isolated', price='111', size='1')
        ex.place_order('b', SYM, side='buy', mode='isolated', price='110', size='0.3')
        ex.cancel_order('a', receipt.order_id)
        ex.place_order(
            'a',
            SYM,
            side='sell',
            mode='isolated',
            pos_side='long',
            price='110',
            size='0.7',
            reduce_only=True,
        )
        check(ex)


def test_index_liquidation_and_insurance() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', size='0.4', price='80')
        clock.time += MAX_AGE + 1
        ex.tick()
        assert not ex.swap_status(SYM).valid
        spot(ex)
        spot(ex, '70', reverse=True)
        assert ex.swap_status(SYM).mark_price == 100 * UNIT
        ex.tick()
        assert ex.positions('a')[0].size == UNIT
        spot(ex, '80')
        clock.time += MAX_AGE + 1
        ex.tick()
        assert ex.positions('a')[0].size == UNIT
        spot(ex, '80')
        spot(ex, '80')
        assert ex.positions('a')[0].margin_ratio < 0
        ex.tick()
        check(ex)
        assert ex.positions('a')[0].size == fixed('0.6')
        assert ex.get_order('a', ex.fills('a')[0].order_id).liquidation
        ex.tick()
        assert ex.positions('a')[0].size == fixed('0.6')
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='80')
        ex.tick()
        assert not ex.positions('a')
        assert ex.balance(INSURANCE, 'USDT').total == -10 * UNIT
        assert ex.balance('a', 'USDT').total == 9990 * UNIT
        check(ex)


@pytest.mark.parametrize('mode', ['isolated', 'cross'])
def test_restart_funding(tmp_path: Path, mode: str) -> None:
    path = tmp_path / 'swap.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex)
        trade(ex, mode=mode)
        clock.time = INTERVAL
        spot(ex)
        ex.tick()
        before = ex.positions('a')
        assert before[0].funding == -fixed('0.01')
        assert ex.positions('b')[0].funding == fixed('0.01')
        check(ex)
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        ex.tick()
        assert ex.positions('a') == before
        clock.time += INTERVAL
        ex.tick()
        assert ex.positions('a')[0].funding == before[0].funding
        check(ex)


def test_rejection_and_replay() -> None:
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            ex.place_order(
                'a', SYM, mode='cross', side='sell', size='1', price='100', reduce_only=True
            )
        with pytest.raises(ExchangeError):
            ex.place_order('a', SYM, mode='cross', side='buy', size='101', price='100')

        def place() -> str:
            return ex.place_order(
                'a', SYM, mode='cross', side='buy', size='1', price='100', command_id='x'
            ).order_id

        first = place()
        assert place() == first
        with pytest.raises(ExchangeError):
            ex.set_leverage('a', SYM, 10)
        ex.cancel_order('a', first)
        assert ex.balance('a', 'USDT').frozen == 0
        check(ex)


def test_bankrupt_voluntary_close_rolls_back_both_sides() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.2')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        seq = ex.store.sequence
        with pytest.raises(ExchangeError, match='bankruptcy'):
            ex.place_order(
                'a', SYM, mode='isolated', side='sell', kind='market', size='1', reduce_only=True
            )
        assert ex.store.sequence == seq
        assert not ex.positions('c')
        assert not ex.bills(INSURANCE)
        check(ex)


def test_sweep_reserves_actual_levels_and_partial_optimal_ioc() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.create_account('small')
        ex.credit('small', 'USDT', '201')
        for owner, price in [('a', '100'), ('b', '101')]:
            ex.place_order(owner, SYM, mode='cross', side='sell', price=price, size='1')
        result = ex.place_order(
            'small', SYM, mode='cross', side='buy', kind='optimal_limit_ioc', size='50'
        )
        assert ex.get_order('small', result.order_id).state == 'canceled'
        (p,) = ex.positions('small')
        assert (p.avg_price, p.margin) == (fixed('100.5'), 201 * UNIT)
        assert not ex.balance('small', 'USDT').available
        check(ex)


def test_cross_wallet_and_isolated_collateral_are_separate() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.create_account('small')
        ex.credit('small', 'USDT', '115')
        ex.set_leverage('small', SYM, 10)
        trade(ex, mode='cross', buyer='small')
        trade(ex, buyer='small')
        spot(ex, '90')
        ex.tick()
        assert len(ex.positions('small')) == 2
        spot(ex, '80')
        spot(ex, '80')
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        ex.tick()
        (remaining,) = ex.positions('small')
        assert (remaining.mode, remaining.margin) == ('isolated', 100 * UNIT)
        assert ex.balance(INSURANCE, 'USDT').total == -5 * UNIT
        check(ex)


def test_stale_cross_component_disables_portfolio_liquidation() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP')
        ex.set_leverage('a', SYM, 10)
        ex.set_leverage('b', SYM, 10)
        trade(ex, size='500', mode='cross')
        ex.credit('seller', 'ETH', '1')
        for owner, side in [('seller', 'sell'), ('buyer', 'buy')]:
            ex.place_order(owner, 'ETH-USDT', side=side, price='1', size='1')
        for owner, side in [('a', 'buy'), ('b', 'sell')]:
            ex.place_order(owner, 'ETH-USDT-SWAP', mode='cross', side=side, price='1', size='1')
        clock.time += MAX_AGE + 1
        spot(ex, '60')
        spot(ex, '60')
        ex.place_order('c', SYM, mode='cross', side='buy', price='60', size='1')
        ex.tick()
        assert ex.positions('a', SYM)[0].size == 500 * UNIT
        check(ex)


@pytest.mark.parametrize('kind', ['fok', 'ioc', 'post_only'])
def test_non_executable_orders_leave_no_holds(kind: str) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('a', SYM, mode='cross', side='sell', price='100', size='1')
        result = ex.place_order(
            'b',
            SYM,
            mode='cross',
            side='buy',
            price='100' if kind != 'ioc' else '90',
            size='2',
            kind=kind,
        )
        assert ex.get_order('b', result.order_id).state == 'canceled'
        assert not ex.balance('b', 'USDT').frozen
        assert not ex.trades(SYM)
        check(ex)


def test_liquidation_skips_insolvent_close_and_replays_sweep_once() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.7')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        ex.set_leverage('c', SYM, 10, mode='isolated')
        trade(ex)
        spot(ex, '50')
        spot(ex, '50')
        trade(ex, '50', seller='c', buyer='b')
        for owner, price, size in [
            ('buyer', '85', '0.2'),
            ('c', '80', '0.4'),
            ('seller', '75', '0.8'),
        ]:
            ex.place_order(owner, SYM, mode='isolated', side='buy', price=price, size=size)
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert [f.size for f in ex.fills('a', SYM, limit=2)] == [fixed('0.8'), fixed('0.2')]
        assert not ex.positions('a')
        assert any(o.reason == 'insufficient_margin' for o in ex.orders('c', active=None))
        check(ex)


def test_leverage_adjustment_and_net_reduction() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        trade(ex, mode='cross')
        spot(ex)
        ex.set_leverage('a', SYM, 10)
        assert ex.positions('a')[0].margin == 10 * UNIT
        ex.set_leverage('a', SYM, 5)
        assert ex.positions('a')[0].margin == 20 * UNIT
        ex.place_order(
            'a', SYM, mode='cross', side='sell', price='110', size='0.6', reduce_only=True
        )
        with pytest.raises(ExchangeError, match='competing'):
            ex.place_order('a', SYM, mode='cross', side='sell', price='109', size='0.5')
        ex.place_order(
            'b', SYM, mode='cross', side='buy', price='110', size='0.6', reduce_only=True
        )
        assert ex.positions('a')[0].size == fixed('0.4')
        check(ex)


def test_no_index_from_self_trade_or_derivative_print() -> None:
    with Exchange() as ex:
        setup(ex, cold=True)
        with pytest.raises(ExchangeError, match='fresh'):
            trade(ex)
        for side in ['sell', 'buy']:
            ex.place_order('seller', SPOT, side=side, price='10', size='1')
        assert not ex.swap_status(SYM).valid
        assert not ex.trades(SPOT)
        ex.tick()
        assert not ex.positions('a')
        check(ex)


@pytest.mark.parametrize('value', [0, -1, 101, True])
def test_leverage_bounds(value: int) -> None:
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            ex.set_leverage('a', SYM, value)


def test_split_funding_has_no_rounding_residual() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for seller in ('b', 'c'):
            trade(ex, size='0.000001', seller=seller)
        clock.time = INTERVAL
        spot(ex, '50')
        spot(ex, '50')
        ex.tick()
        assert ex.positions('a')[0].funding == -1
        assert ex.balance(CLEARING, 'USDT').total == 0
        check(ex)


def test_cross_releases_orders_before_liquidating() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.create_account('small')
        ex.credit('small', 'USDT', '30')
        ex.set_leverage('small', SYM, 10)
        trade(ex, mode='cross', buyer='small')
        spot(ex, '100')
        ex.place_order('small', SPOT, side='buy', price='10', size='1')
        ex.place_order('small', SYM, mode='cross', side='buy', price='50', size='1')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert not ex.orders('small')
        assert ex.positions('small')[0].margin_ratio > UNIT
        with pytest.raises(ExchangeError, match='collateral'):
            ex.place_order('small', SPOT, side='buy', price='10', size='1')
        check(ex)


def test_cross_can_use_other_cross_margin() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.2')
        ex.create_account('small')
        ex.credit('small', 'USDT', '110')
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP')
        ex.set_leverage('small', SYM, 10)
        trade(ex, mode='cross', buyer='small')
        ex.credit('seller', 'ETH', '1')
        for owner, side in [('seller', 'sell'), ('buyer', 'buy')]:
            ex.place_order(owner, 'ETH-USDT', side=side, price='100', size='1')
        for owner, side in [('small', 'buy'), ('c', 'sell')]:
            ex.place_order(owner, 'ETH-USDT-SWAP', mode='cross', side=side, price='100', size='1')
        trade(ex, '80', mode='cross', buyer='b', seller='small')
        assert ex.positions('small')[0].margin == 90 * UNIT
        assert not ex.balance(INSURANCE, 'USDT').total
        check(ex)


def test_contract_and_parameter_validation() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            ex.add_swap(SYM)
        with pytest.raises(ExchangeError):
            ex.add_swap('BTC-USD-SWAP')
        with pytest.raises(ExchangeError):
            ex.swap_status(SPOT)
        with pytest.raises(ExchangeError):
            ex.place_order('a', SYM, side='buy', price='100', size='1')
        with pytest.raises(ExchangeError):
            ex.place_order('a', SPOT, mode='isolated', side='buy', price='100', size='1')
        with pytest.raises(ExchangeError):
            ex.place_order(
                'a', SYM, mode='cross', side='buy', kind='market', target='quote_ccy', size='1'
            )
        trade(ex)
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError, match='release'):
            ex.set_leverage('a', SYM, 10, mode='isolated')
        spot(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        ex.set_leverage('a', SYM, 5, mode='isolated')
        check(ex)


def test_index_path_rejects_single_spike_and_confirms_jump() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        spot(ex)
        clock.time += 100
        spot(ex, '500')
        assert ex.swap_status(SYM).index_price == 100 * UNIT
        assert ex.swap_status(SYM).time == 1000
        spot(ex, '104')
        assert ex.swap_status(SYM).index_price == 102 * UNIT
        spot(ex, '106')
        assert ex.swap_status(SYM).index_price == 104 * UNIT
        spot(ex, '70')
        assert ex.swap_status(SYM).index_price == 104 * UNIT
        spot(ex, '72')
        assert ex.swap_status(SYM).index_price == 71 * UNIT
        clock.time += MAX_AGE + 1
        spot(ex, '5')
        assert not ex.swap_status(SYM).valid


def test_one_sweep_cannot_confirm_its_own_outlier() -> None:
    with Exchange() as ex:
        setup(ex)
        spot(ex)
        for price in ('60', '61'):
            ex.place_order('seller', SPOT, side='sell', size='1', price=price)
        ex.place_order('buyer', SPOT, side='buy', size='2', price='61')
        assert ex.swap_status(SYM).mark_price == 100 * UNIT


@pytest.mark.parametrize(('price', 'sign'), [('90', -1), ('110', 1)])
def test_bounded_basis_and_signed_funding(tmp_path: Path, price: str, sign: int) -> None:
    clock = Clock(INTERVAL - 1000)
    path = tmp_path / 'funding.db'
    with Exchange(path, clock=clock) as ex:
        setup(ex, initial_limit='0.1')
        spot(ex)
        trade(ex, price)
        assert ex.swap_status(SYM).basis == sign * fixed('0.005')
        assert ex.swap_status(SYM).mark_price == 100 * UNIT + sign * UNIT // 2
        for _ in range(5):
            trade(ex, price)
        status = ex.swap_status(SYM)
        assert fixed('0.005') < sign * status.basis <= fixed('0.02')
        assert status.funding_rate == sign * fixed('0.001')
        clock.time = INTERVAL
        ex.tick()
        (history,) = ex.funding_history(SYM)
        assert history.mark_price == status.mark_price
        (a,) = ex.funding_entries('a')
        (b,) = ex.funding_entries('b')
        assert a.amount == -b.amount
        assert a.amount * sign < 0
        assert any(bill.reference == a.id and bill.reason == 'funding' for bill in ex.bills('a'))
        check(ex)
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        ex.tick()
        assert ex.funding_history(SYM) == [history]
        assert ex.funding_entries('a', SYM) == [a]
        assert ex.swap_status(SYM).basis == status.basis
        clock.time += MAX_AGE + 1
        spot(ex)
        assert ex.swap_status(SYM).basis == 0
        check(ex)


def test_adjust_margin_partial_close_and_reverse_history() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, initial_limit='0.2')
        ex.set_leverage('a', SYM, 5, mode='isolated')
        trade(ex)
        ex.adjust_margin('a', SYM, '10', command_id='add')
        ex.adjust_margin('a', SYM, '10', command_id='add')
        assert ex.positions('a')[0].margin == 30 * UNIT
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError):
            ex.adjust_margin('a', SYM, '1', add=False)
        spot(ex, '90')
        with pytest.raises(ExchangeError):
            ex.adjust_margin('a', SYM, '6', add=False)
        ex.adjust_margin('a', SYM, '5', add=False)
        trade(ex, '105', '0.4', buyer='b', seller='a')
        trade(ex, '110', '1', buyer='b', seller='a')
        last, first = ex.position_history('a')
        assert (first.remaining, first.realized_pnl) == (fixed('0.6'), 2 * UNIT)
        assert (last.remaining, last.realized_pnl) == (0, 6 * UNIT)
        assert ex.position_history('a', SYM, before=int(last.id)) == [first]
        assert ex.positions('a')[0].realized_pnl == 0
        check(ex)


def test_cross_loss_blocks_transfer_and_spot_even_before_maintenance_breach() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode='cross')
        spot(ex, '90')
        assert ex.positions('a')[0].upl == -5 * UNIT
        with pytest.raises(ExchangeError, match='collateral'):
            ex.transfer('a', 'b', 'USDT', '9896')
        with pytest.raises(ExchangeError, match='collateral'):
            ex.place_order('a', SPOT, side='buy', price='9896', size='1')
        ex.transfer('a', 'b', 'USDT', '9895')
        assert ex.balance('a', 'USDT').available == 5 * UNIT
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError, match='fresh'):
            ex.transfer('a', 'b', 'USDT', '1')
        check(ex)


def test_liquidation_history_no_duplicate_when_dry(tmp_path: Path) -> None:
    path = tmp_path / 'dry.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        (dry,) = ex.liquidations('a')
        assert dry.state == 'no_liquidity'
        assert not dry.order_id
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        ex.tick()
        assert ex.liquidations('a') == [dry]
        ex.place_order('c', SYM, side='buy', price='80', size='1', mode='cross')
        ex.tick()
        event = ex.liquidations('a', SYM)[0]
        assert event.state == 'filled'
        assert event.insurance == 10 * UNIT
        assert ex.get_order('a', event.order_id).liquidation
        assert ex.position_history('a')[0].liquidation
        assert ex.swap_status(SYM).basis == 0
        check(ex)


def test_cross_loss_rechecks_old_spot_bid_and_other_symbols() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP', funding_rate='-0.0002')
        ex.credit('seller', 'ETH', '10')
        for owner, side in [('seller', 'sell'), ('buyer', 'buy')]:
            ex.place_order(owner, 'ETH-USDT', side=side, price='50', size='1')
        trade(ex, mode='cross')
        spot(ex)
        assert ex.swap_status('ETH-USDT-SWAP').funding_rate == -fixed('0.0002')
        ex.place_order('a', 'ETH-USDT', side='buy', price='9899', size='1')
        spot(ex, '90')
        assert ex.positions('a')[0].upl == -5 * UNIT
        ex.place_order('seller', 'ETH-USDT', side='sell', price='9899', size='1')
        assert not ex.orders('a')
        assert ex.orders('a', active=False)[0].reason == 'insufficient_margin'
        assert ex.swap_status('ETH-USDT-SWAP').index_price == 50 * UNIT
        assert len(ex.trades('ETH-USDT')) == 1
        check(ex)


def test_premium_uses_one_observation_per_taker_and_excludes_round_trip() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.1')
        spot(ex)
        for price in ('102', '103'):
            ex.place_order('a', SYM, side='sell', mode='cross', price=price, size='1')
        ex.place_order('b', SYM, side='buy', mode='cross', kind='market', size='2')
        assert ex.swap_status(SYM).basis == fixed('0.005')
        trade(ex, '90', mode='cross')
        assert ex.swap_status(SYM).basis == fixed('0.005')
        check(ex)


def test_invalid_adjustments_and_funding_cap() -> None:
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            ex.adjust_margin('a', SYM, '1')
        with pytest.raises(ExchangeError):
            ex.transfer('a', 'a', 'USDT', '1')
        ex.add_spot('ETH-USDT')
        with pytest.raises(ExchangeError):
            ex.add_swap('ETH-USDT-SWAP', funding_rate='0.01')


def test_no_liquidity_is_recorded_again_after_recovery() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        ex.tick()
        assert len(ex.liquidations('a')) == 1
        spot(ex, '100')
        spot(ex, '100')
        ex.tick()
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert len(ex.liquidations('a')) == 2


def test_swap_amend_releases_only_the_unfilled_margin_and_replays(tmp_path: Path) -> None:
    path = tmp_path / 'book.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10)
        oid = ex.place_order('a', SYM, side='buy', mode='cross', size='3', price='100').order_id
        ex.place_order('b', SYM, side='sell', mode='isolated', size='1', price='100')
        assert ex.balance('a', 'USDT').frozen == 30 * UNIT
        old = ex.get_order('a', oid)
        ex.amend_order('a', oid, size='2')
        assert ex.get_order('a', oid).priority == old.priority
        assert ex.balance('a', 'USDT').frozen == 20 * UNIT
        before = ex.amend_order('a', oid, price='101', command_id='amend')
        assert ex.get_order('a', oid).held == fixed('10.1')
        with pytest.raises(ExchangeError):
            ex.amend_order('a', oid, price='1000000000')
        assert ex.balance('a', 'USDT').frozen == fixed('20.1')
        check(ex)
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        assert ex.amend_order('a', oid, price='101', command_id='amend') == before
        assert ex.get_order('a', oid).priority > old.priority
        assert ex.positions('a')[0].margin == fixed('10')
        ex.amend_order('a', oid, size='1')
        assert ex.balance('a', 'USDT').frozen == fixed('10')
        assert ex.get_order('a', oid).reason == 'amend_to_filled'
        check(ex)


def test_cross_hedge_legs_share_leverage_but_isolated_legs_do_not() -> None:
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            ex.set_position_mode('a', 'dual')
        ex.set_position_mode('a', 'long_short_mode', command_id='hedge')
        ex.set_position_mode('a', 'long_short_mode')
        ex.set_leverage('a', SYM, 5)
        ex.set_leverage('a', SYM, 3, mode='isolated', pos_side='long')
        assert ex.leverage('a', SYM, 'isolated', 'long') == 3
        assert ex.leverage('a', SYM, 'isolated', 'short') == 1
        with pytest.raises(ExchangeError):
            ex.set_leverage('a', SYM, 7, mode='isolated')
        trade(ex, mode='cross', pos='long')
        ex.place_order('a', SYM, mode='cross', pos_side='short', side='sell', price='100', size='2')
        with pytest.raises(ExchangeError, match='active orders'):
            ex.set_leverage('a', SYM, 6)
        ex.place_order('c', SYM, mode='cross', side='buy', price='100', size='2')
        with pytest.raises(ExchangeError, match='Close positions'):
            ex.set_position_mode('a', 'net_mode')
        assert {p.leverage for p in ex.positions('a')} == {5}
        ex.set_leverage('a', SYM, 10)
        assert {p.leverage for p in ex.positions('a')} == {10}
        assert ex.balance('a', 'USDT').frozen == 30 * UNIT
        assert ex.leverage('a', SYM, 'cross', 'short') == 10
        check(ex)


def test_atomic_close_automatically_cancels_competing_closers() -> None:
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        oid = ex.place_order(
            'a', SYM, mode='isolated', side='sell', price='102', size='0.2', reduce_only=True
        ).order_id
        ex.amend_order('a', oid, size='0.7')
        with pytest.raises(ExchangeError, match='unreserved'):
            ex.amend_order('a', oid, size='2')
        with pytest.raises(ExchangeError, match='Cancel closing'):
            ex.close_position('a', SYM, 'isolated')
        ex.place_order(
            'b', SYM, mode='isolated', side='buy', price='101', size='1', reduce_only=True
        )
        pos_id = ex.positions('a')[0].id
        receipt = ex.close_position('a', SYM, 'isolated', auto_cancel=True, command_id='close')
        assert (
            ex.close_position('a', SYM, 'isolated', auto_cancel=True, command_id='close') == receipt
        )
        assert ex.get_order('a', oid).reason == 'close_position'
        assert ex.get_order('a', receipt.order_id).reduce_only
        assert not ex.positions('a')
        assert ex.position_history('a')[0].position_id == pos_id
        assert ex.balance('a', 'USDT').available == 10001 * UNIT
        with pytest.raises(ExchangeError, match='does not exist'):
            ex.close_position('a', SYM, 'isolated')
        ex.set_position_mode('a', 'long_short_mode')
        check(ex)


def test_expiry_forbids_opening_on_either_side_but_allows_paired_close() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        bid = ex.place_order('c', SYM, mode='cross', side='buy', price='99', size='1')
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError, match='fresh'):
            ex.place_order('a', SYM, mode='isolated', side='buy', price='100', size='1')
        with pytest.raises(ExchangeError, match='fresh'):
            ex.close_position('a', SYM, 'isolated')
        assert ex.positions('a')[0].size == UNIT
        ex.cancel_order('c', bid.order_id)
        ex.place_order(
            'b', SYM, mode='isolated', side='buy', price='100', size='1', reduce_only=True
        )
        ex.close_position('a', SYM, 'isolated')
        assert not ex.positions('a')
        assert not ex.positions('b')
        check(ex)


def test_no_opening_below_maintenance_and_no_partial_sweep_on_failure() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.5')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        for owner, price in [('b', '100'), ('c', '150')]:
            ex.place_order(owner, SYM, mode='cross', side='sell', price=price, size='1')
        with pytest.raises(ExchangeError, match='bankruptcy'):
            ex.place_order('a', SYM, mode='isolated', side='buy', kind='market', size='2')
        assert not ex.trades(SYM)
        assert not ex.positions('a')
        assert len(ex.orders(symbol=SYM)) == 2
        check(ex)


def test_invalid_maker_removal_replans_fok_without_double_fill() -> None:
    with Exchange() as ex:
        setup(ex, initial_limit='0.15')
        ex.set_leverage('b', SYM, 10, mode='isolated')
        for owner, price in [('c', '86'), ('b', '87'), ('seller', '100')]:
            ex.place_order(owner, SYM, mode='isolated', side='sell', price=price, size='1')
        ex.place_order('a', SYM, mode='cross', side='buy', kind='fok', price='100', size='2')
        assert [t.price for t in ex.trades(SYM)] == [100 * UNIT, 86 * UNIT]
        assert ex.orders('b', active=False)[0].reason == 'insufficient_margin'
        assert len(ex.fills('c')) == 1
        assert ex.positions('a')[0].avg_price == 93 * UNIT
        check(ex)


def test_suspension_cannot_strand_an_open_position() -> None:
    with Exchange() as ex:
        setup(ex)
        auth = Identity(ex)
        auth.create('root', 'admin-test', admin=True)
        auth.create('managed', 'managed-test')
        ex.credit('managed', 'USDT', '200')
        trade(ex, buyer='managed')
        with pytest.raises(ExchangeError, match='Close positions'):
            auth.enabled('managed', value=False)
        assert ex.account('managed').enabled
        trade(ex, buyer='b', seller='managed')
        auth.enabled('managed', value=False)
        with pytest.raises(ExchangeError, match='unavailable'):
            ex.account('managed')
        check(ex)


def test_book_priority_and_exposure_survive_restart(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / 'fifo.db'
    with Exchange(path, clock=clock) as ex:
        setup(ex, '0.001')
        trade(ex, mode='cross')
        offers = [
            ex.place_order(owner, SYM, side='sell', price='101', size='1', mode='cross').order_id
            for owner in ('b', 'c')
        ]
        state = (ex.positions('b'), ex.balance('b', 'USDT'), ex.order_book(SYM))
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        assert (ex.positions('b'), ex.balance('b', 'USDT'), ex.order_book(SYM)) == state
        ex.place_order('a', SYM, side='buy', size='1.5', mode='cross', kind='market')
        assert ex.get_order('b', offers[0]).state == 'filled'
        assert ex.get_order('c', offers[1]).remaining == UNIT // 2
        check(ex)
