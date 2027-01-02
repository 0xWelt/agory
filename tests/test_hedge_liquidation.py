"""Cross hedge liquidation transfers do not print artificial trades or consume unrelated depth."""

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, fund, swap
from agory.market import public_data
from agory.models import UNIT, HedgeOffset, fixed
from agory.trading import ACCOUNT, TRADE, private_data
from agory.ws import Subscription

from tests.test_fund import read
from tests.test_swap import SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

    from agory.book import Order


def hedge(ex: Exchange, *, larger: str = 'long', small: str = '1'):
    setup(ex)
    ex.transfer('a', 'c', 'USDT', '9970')
    ex.set_position_mode('a', 'long_short_mode')
    ex.set_leverage('a', SYM, 10)
    for leg in ('long', 'short'):
        long = leg == 'long'
        qty = '2' if leg == larger else small
        ex.place_order(
            'b' if long else 'c',
            SYM,
            mode='cross',
            side='sell' if long else 'buy',
            price='100',
            size=qty,
        )
        ex.place_order(
            'a',
            SYM,
            side='buy' if long else 'sell',
            mode='cross',
            pos_side=leg,
            price='100',
            size=qty,
        )
    check(ex)


def mark(ex: Exchange, px: str = '70'):
    spot(ex, px)
    spot(ex, px)


@pytest.mark.parametrize(
    ('larger', 'px', 'penalty'), [('long', '70', '0.56'), ('short', '130', '1.04')]
)
def test_pair_first_no_external_liquidity_and_replay(
    tmp_path: Path, larger: str, px: str, penalty: str
):
    db = tmp_path / 'offset.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        hedge(ex, larger=larger)
        trades = ex.trades(SYM)
        candles = '/api/v5/market/candles'
        bars = public_data(ex, candles, {'instId': SYM})
        assert bars
        pub = Subscription({'channel': 'trades', 'instId': SYM})
        orders = Subscription({'channel': 'orders', 'instType': 'SWAP'})
        liq = Subscription({'channel': 'liquidation-orders', 'instType': 'SWAP'})
        assert not pub.read(ex, '')
        assert not liq.read(ex, '')
        assert not orders.read(ex, 'a')
        mark(ex, px)
        ex.tick()
        check(ex)
        (left,) = ex.positions('a')
        assert abs(left.size) == UNIT
        assert left.pos_side == larger
        assert len(ex.store.records(HedgeOffset)) == 2
        assert ex.trades(SYM) == trades
        assert public_data(ex, candles, {'instId': SYM}) == bars
        clock.time += 2000
        assert not pub.read(ex, '')
        assert len(liq.read(ex, '')) == 2
        forced = [v for f in orders.read(ex, 'a') for v in f['data'] if v['state'] == 'filled']
        assert len(forced) == 2
        assert {o['category'] for o in forced} == {'partial_liquidation', 'full_liquidation'}
        assert all(o['execType'] == '' and o['fillPx'] == px for o in forced)
        bills = private_data(ex, 'a', ACCOUNT + 'bills', {'type': '5'})
        assert len({b['tradeId'] for b in bills}) == 2
        assert all(b['execType'] == '' for b in bills)
        for name in ('fills', 'fills-history'):
            fills = private_data(ex, 'a', TRADE + name, {'instType': 'SWAP'})
            assert all(not f['execType'] for f in fills[:2])
            assert {f['execType'] for f in fills[2:]} == {'T'}
        history = private_data(ex, 'a', ACCOUNT + 'positions-history', {})
        assert {o['type'] for o in history} == {'3', '4'}
        assert read(ex)['total'] == penalty
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        ex.tick()
        assert ex.trades(SYM) == trades
        assert len(ex.store.records(HedgeOffset)) == 2
        assert private_data(ex, 'a', ACCOUNT + 'positions-history', {}) == history
        clock.time = fund.CLOSE
        (row,) = read(ex)['details']
        assert row['type'] == 'liquidation_balance_deposit'
        assert row['amt'] == penalty
        check(ex)


def test_only_the_unhedged_leg_trades_with_customer_liquidity():
    with Exchange(clock=Clock()) as ex:
        hedge(ex)
        oid = ex.place_order('c', SYM, mode='cross', side='buy', size='2', price='70').order_id
        pub = Subscription({'channel': 'trades-all', 'instId': SYM})
        assert not pub.read(ex, '')
        mark(ex)
        ex.tick()
        check(ex)
        assert not ex.positions('a')
        assert ex.get_order('c', oid).remaining == UNIT
        assert len(ex.trades(SYM)) == 3
        (frame,) = pub.read(ex, '')
        assert frame['data'][0]['sz'] == '1'
        assert frame['data'][0]['px'] == '70'
        assert read(ex)['total'] == '0'
        assert ex.liquidations('a')[0].insurance == fixed('0.56')
        assert ex.balance('a', 'USDT').total == 0
        assert private_data(ex, 'c', TRADE + 'fills', {})[0]['execType'] == 'M'
        assert private_data(ex, 'a', TRADE + 'fills', {})[0]['execType'] == ''


def test_second_side_failure_rolls_back_both_legs():
    with Exchange(clock=Clock()) as ex:
        hedge(ex)
        mark(ex)
        original = ex.store.sequence, ex.positions('a'), ex.balance('a', 'USDT')
        real = swap.pay
        calls = 0

        def fail(*args, **kwargs) -> Order:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError('second leg')
            return real(*args, **kwargs)

        with (
            patch.object(swap, 'pay', side_effect=fail),
            pytest.raises(RuntimeError, match='second leg'),
        ):
            ex.tick()
        assert original == (ex.store.sequence, ex.positions('a'), ex.balance('a', 'USDT'))
        assert not ex.store.records(HedgeOffset)
        assert not ex.liquidations('a')
        ex.tick()
        assert len(ex.store.records(HedgeOffset)) == 2
        check(ex)


def test_sub_tick_mark_is_not_a_public_trade():
    with Exchange(clock=Clock()) as ex:
        hedge(ex, small='0.999999')
        mark(ex, '69.99')
        spot(ex, '70')
        assert ex.swap_status(SYM).mark_price == fixed('69.995')
        ex.tick()
        offsets = ex.store.records(HedgeOffset)
        assert len(offsets) == 2
        assert offsets[0].notional == offsets[1].notional == fixed('69.99493000')
        assert ex.trades(SYM)[0].price == fixed('100')
        history = private_data(ex, 'a', TRADE + 'orders-history', {'instType': 'SWAP'})
        assert [r['avgPx'] for r in history if r['category'] != 'normal'] == ['69.995', '69.995']
        check(ex)
