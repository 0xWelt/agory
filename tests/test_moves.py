"""Move SWAP exposure without crossing a book or minting collateral."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError
from agory.history import DAY
from agory.models import UNIT, fixed
from agory.moves import DAILY, MINUTE, Leg, PositionTransfer, move_price, transfer
from agory.swap_prices import record_price
from agory.trading import ACCOUNT, TRADE, private_data
from agory.ws import Subscription

from tests.test_swap import SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


ROOT = 'prime'
CHILD = 'member01'
PEER = 'member02'


def prepare(
    ex: Exchange,
    clock: Clock,
    *,
    side: str = 'buy',
    mode: str = 'cross',
    size: str = '2',
    warm: bool = True,
) -> Leg:
    setup(ex, fee='0.001')
    ex.create_account(ROOT, vip=6)
    ex.create_account(CHILD, master=ROOT)
    ex.create_account(PEER, master=ROOT)
    ex.credit(ROOT, 'USDT', '10000')
    ex.credit(CHILD, 'USDT', '10000')
    trade(
        ex,
        size=size,
        mode=mode,
        buyer=ROOT if side == 'buy' else 'b',
        seller='b' if side == 'buy' else ROOT,
    )
    if warm:
        # Real matches populate the minute closes, including the already seeded minute.
        for _ in range(59):
            clock.time += MINUTE
            spot(ex)
        clock.time += MINUTE
    return Leg(ex.positions(ROOT)[0].id, 'sell' if side == 'buy' else 'buy', UNIT)


def rejected(
    ex: Exchange, leg: Leg, code: str, source: str = '0', dest: str = CHILD, *, master: str = ROOT
):
    before = ex.store.sequence
    with pytest.raises(ExchangeError) as err:
        transfer(ex, master, source, dest, (leg,), 'failed')
    assert err.value.code == code
    assert ex.store.sequence == before


@pytest.mark.parametrize(('side', 'src', 'dst'), [('buy', '328', '326'), ('sell', '329', '327')])
def test_owner_legs_fills_bills_and_replay(tmp_path: Path, side: str, src: str, dst: str):
    path = tmp_path / 'moved.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        request = prepare(ex, clock, side=side)
        clients = [Subscription({'channel': k}) for k in ('balance_and_position', 'fills')]
        for channel in clients:
            channel.read(ex, CHILD)
        prior = ex.trades(SYM), ex.orders(ROOT), ex.swap_status(SYM), ex.balance(ROOT, 'USDT').total
        moved = transfer(ex, ROOT, '0', CHILD, (request,), 'test1')
        (item,) = moved.legs
        assert item.price == 100 * UNIT
        assert item.leg.pos_side == 'net'
        assert prior == (
            ex.trades(SYM),
            ex.orders(ROOT),
            ex.swap_status(SYM),
            ex.balance(ROOT, 'USDT').total,
        )
        assert not ex.orders(CHILD)
        assert ex.balance(CHILD, 'USDT').total == 10000 * UNIT
        assert (
            ex.positions(CHILD)[0].size
            == ex.positions(ROOT)[0].size
            == (UNIT if side == 'buy' else -UNIT)
        )
        for owner, kind in [(ROOT, src), (CHILD, dst)]:
            (bill,) = private_data(ex, owner, ACCOUNT + 'bills', {'type': '32'})
            (fill,) = private_data(ex, owner, TRADE + 'fills', {'subType': kind})
            assert bill['tradeId'] == fill['tradeId'] == item.trade_id
            assert bill['subType'] == kind
            assert bill['ordId'] == fill['ordId'] == fill['execType'] == ''
            assert bill['fee'] == fill['fee'] == '0'
            assert bill['px'] == fill['fillPx'] == '100'
            assert private_data(ex, owner, ACCOUNT + 'positions', {})[0]['tradeId'] == item.trade_id
            assert kind in {
                s['subType']
                for s in private_data(ex, owner, ACCOUNT + 'subtypes', {'type': '32'})[0][
                    'subTypeDetails'
                ]
            }
        assert not clients[1].read(ex, CHILD)
        (frame,) = clients[0].read(ex, CHILD)
        assert frame['data'][0]['posData'][0]['tradeId'] == item.trade_id
        assert frame['data'][0]['trades'] == [{'instId': SYM, 'tradeId': item.trade_id}]
        check(ex)
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        assert ex.store.get(PositionTransfer, moved.id) == moved
        assert ex.positions(CHILD)[0].size == ex.positions(ROOT)[0].size
        assert private_data(ex, CHILD, ACCOUNT + 'positions', {})[0]['tradeId'] == item.trade_id
        check(ex)


def test_clock_rollback_cannot_mask_a_gap_with_a_duplicate_minute(tmp_path: Path):
    clock = Clock()
    path = tmp_path / 'rollback.db'
    with Exchange(path, clock=clock) as ex:
        leg = prepare(ex, clock, warm=False)
        with ex.store.transaction(write=True):
            # The initial close plus 59 more bars, but minute 10 is missing
            # and minute 58 occurs twice in non-adjacent runs.
            for minute in (*range(1, 10), *range(11, 60), 58):
                record_price(ex, SYM, minute * MINUTE, 100 * UNIT)
        clock.time += 60 * MINUTE
        spot(ex)
        rejected(ex, leg, '70065')
        assert not ex.positions(CHILD)
    with Exchange(path, clock=clock) as ex:
        ex.store.rebuild()
        rejected(ex, leg, '70065')
        for _ in range(60):
            clock.time += MINUTE
            spot(ex)
        result = transfer(ex, ROOT, '0', CHILD, (leg,), 'covered')
        assert result.legs[0].price == 100 * UNIT
        check(ex)


def test_per_minute_close_excludes_live_minute_and_fails_closed_on_gaps():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        request = prepare(ex, clock, warm=False)
        rejected(ex, request, '70065')
        market = ex.instrument(SYM)
        with ex.store.transaction(write=True):
            for i in range(1, 60):
                # The second print of each minute replaces the previous close.
                record_price(ex, SYM, i * MINUTE, 150 * UNIT)
                record_price(ex, SYM, i * MINUTE + 5, (101 if i <= 30 else 100) * UNIT)
        clock.time += 60 * MINUTE
        spot(ex)
        with ex.store.transaction(write=True):
            record_price(ex, SYM, clock.time, 900 * UNIT)
        assert move_price(ex, market, clock.time) == fixed('100.5')
        # The move at a premium realizes part of the source PnL.
        result = transfer(ex, ROOT, '0', CHILD, (request,), 'abc')
        assert result.legs[0].price == fixed('100.5')
        assert ex.positions(CHILD)[0].avg_price == fixed('100.5')
        assert ex.positions(ROOT)[0].realized_pnl == fixed('0.5')
        assert ex.fills(ROOT)[0].pnl == fixed('0.5')
        clock.time += MINUTE
        rejected(ex, request, '51006')
        clock.time += MINUTE
        rejected(ex, request, '70065')
        check(ex)


def test_gate_account_mode_and_invalid_legs_are_atomic():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock)
        rejected(ex, leg, '50030', master='a')
        rejected(ex, leg, '59500', master=CHILD)
        rejected(ex, leg, '70060', dest='nonexistent')
        rejected(ex, leg, '70060', dest='a')
        rejected(ex, leg, '70060', dest='0')
        rejected(ex, leg, '70064', source=CHILD, dest='0')
        rejected(ex, replace(leg, size=3 * UNIT), '70061')
        rejected(ex, replace(leg, side='buy'), '70061')
        rejected(ex, replace(leg, mode='cash'), '51000')
        rejected(ex, replace(leg, pos_side='long'), '51000')
        rejected(ex, replace(leg, currency='BTC'), '51000')
        rejected(ex, leg, '51008', dest=PEER)
        with ex.store.transaction(write=True):
            ex.store.put(PEER, replace(ex.account(PEER), level='1'), owner=PEER)
        rejected(ex, leg, '70066', dest=PEER)
        before = ex.store.sequence
        for legs in [(), (leg,) * 31, (leg, replace(leg, position_id='invalid'))]:
            with pytest.raises(ExchangeError):
                transfer(ex, ROOT, '0', CHILD, legs, 'batch')
            assert ex.store.sequence == before
            assert ex.positions(CHILD) == []
        check(ex)


def test_hedge_default_close_choice_and_competing_reduction():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock, mode='isolated')
        ex.set_position_mode(CHILD, 'long_short_mode')
        rejected(ex, replace(leg, pos_side='net'), '51000')
        held = ex.place_order(
            ROOT, SYM, side='sell', mode='isolated', price='100.5', size='2', reduce_only=True
        )
        rejected(ex, leg, '51112')
        ex.cancel_order(ROOT, held.order_id)
        item = transfer(ex, ROOT, '0', CHILD, (replace(leg, mode='isolated'),), 'group1')
        assert item.legs[0].leg.pos_side == 'long'
        long = ex.positions(CHILD)[0]
        assert long.pos_side == 'long'
        assert long.mode == 'isolated'
        back = Leg(long.id, 'sell', UNIT, 'isolated')
        transfer(ex, ROOT, CHILD, '0', (back,), 'group2')
        assert ex.positions(CHILD) == []
        assert ex.positions(ROOT)[0].size == 2 * UNIT
        check(ex)


def test_success_quota_is_per_source_and_releases_at_24_hours():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock, size='20')
        for i in range(DAILY):
            rejected(ex, replace(leg, side='buy'), '70061')
            transfer(ex, ROOT, '0', CHILD, (leg,), f'move{i}')
        rejected(ex, leg, '70062')
        back = Leg(ex.positions(CHILD)[0].id, 'sell', UNIT)
        transfer(ex, ROOT, CHILD, '0', (back,), 'back')
        clock.time += DAY - 1
        rejected(ex, leg, '70062')
        clock.time += 1
        with ex.store.transaction(write=True):
            for minute in range(1, 61):
                record_price(ex, SYM, clock.time - minute * MINUTE, 100 * UNIT)
        spot(ex)
        transfer(ex, ROOT, '0', CHILD, (leg,), 'renew')
        check(ex)


def test_two_requests_cannot_each_move_the_same_last_contract():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock, size='1')

        def submit(name: str) -> str:
            try:
                transfer(ex, ROOT, '0', CHILD, (leg,), name)
            except ExchangeError as exc:
                return exc.code
            return 'filled'

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(submit, ['x', 'y'])) == ['70064', 'filled']
        check(ex)


def test_two_sided_position_can_be_reduced_instead_of_opening():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock)
        ex.set_position_mode(CHILD, 'long_short_mode')
        ex.place_order(
            CHILD, SYM, side='sell', price='100', size='1', pos_side='short', mode='cross'
        )
        ex.place_order('c', SYM, side='buy', price='100', size='1', mode='cross')
        short = replace(leg, pos_side='short', currency='USDT')
        transfer(ex, ROOT, '0', CHILD, (short,), 'close')
        assert not ex.positions(CHILD)
        assert ex.positions(ROOT)[0].size == UNIT
        assert private_data(ex, CHILD, TRADE + 'fills', {'instType': 'SWAP'})[0]['subType'] == '329'
        check(ex)


def test_two_reductions_consume_one_request_and_produce_distinct_receipts():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock)
        request = transfer(ex, ROOT, '0', CHILD, (leg, leg), 'two')
        assert len(request.legs) == 2
        assert len(ex.store.records(PositionTransfer, owner=ROOT)) == 1
        assert len({r.trade_id for r in request.legs}) == 2
        assert not ex.positions(ROOT)
        assert ex.positions(CHILD)[0].size == 2 * UNIT
        assert len(private_data(ex, CHILD, ACCOUNT + 'bills', {'type': '32'})) == 2
        check(ex)


def test_multi_symbol_rollback_then_success_when_funded():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock, warm=False)
        eth = 'ETH-USDT-SWAP'
        ex.add_spot('ETH-USDT')
        ex.add_swap(eth)
        ex.credit('seller', 'ETH', '100')
        ex.credit('buyer', 'USDT', '30000')
        for who, side in [('seller', 'sell'), ('buyer', 'buy')]:
            ex.place_order(who, 'ETH-USDT', side=side, size='1', price='200')
        for who, side in [('a', 'sell'), (ROOT, 'buy')]:
            ex.place_order(who, eth, side=side, size='1', price='200', mode='isolated')
        for _ in range(59):
            clock.time += MINUTE
            spot(ex)
            for who, side in [('seller', 'sell'), ('buyer', 'buy')]:
                ex.place_order(who, 'ETH-USDT', side=side, size='1', price='200')
        clock.time += MINUTE
        eth_id = ex.positions(ROOT, eth)[0].id
        move_both = (leg, Leg(eth_id, 'sell', UNIT, mode='isolated'))
        before = ex.positions(ROOT), ex.balance(ROOT, 'USDT'), ex.fills(ROOT)
        ex.credit(PEER, 'USDT', '150')
        cursor = ex.store.sequence
        with pytest.raises(ExchangeError) as exc:
            transfer(ex, ROOT, '0', PEER, move_both, 'two')
        assert exc.value.code == '51008'
        assert ex.store.sequence == cursor
        assert not ex.fills(PEER)
        assert (ex.positions(ROOT), ex.balance(ROOT, 'USDT'), ex.fills(ROOT)) == before
        assert not ex.store.records(PositionTransfer)
        ex.credit(PEER, 'USDT', '150')
        moved = transfer(ex, ROOT, '0', PEER, move_both, 'two')
        assert [item.price for item in moved.legs] == [100 * UNIT, 200 * UNIT]
        assert ex.balance(PEER, 'USDT').frozen == 300 * UNIT
        assert {p.symbol for p in ex.positions(PEER)} == {SYM, eth}
        assert not ex.positions(ROOT, eth)
        check(ex)
