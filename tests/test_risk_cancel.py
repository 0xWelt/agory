"""Pre-liquidation cancels affected orders and strategies before evaluating risk again."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange, attached
from agory.conditions import Trigger
from agory.models import UNIT
from agory.ws import Subscription

from tests.test_algo import BODY, detail, place
from tests.test_attached import BUY, new, parent
from tests.test_dynamic import LONG, SHORT
from tests.test_iceberg import book
from tests.test_iceberg import create as iceberg
from tests.test_stops import submit
from tests.test_swap import SYM, Clock, check, setup, spot, trade
from tests.test_take_profit import PAIR
from tests.test_twap import create as twap
from tests.test_twap import timed


if TYPE_CHECKING:
    from pathlib import Path


def shock(ex: Exchange, price: str = '80'):
    spot(ex, price)
    spot(ex, price)
    ex.tick()
    check(ex)


def test_isolated_cancels_only_related_strategies_and_releases_claims(tmp_path: Path):
    clock = Clock()
    db = tmp_path / 'risk.db'
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        ex.set_leverage('a', SYM, 10, mode='isolated', pos_side='long')
        trade(ex, pos='long')
        pending = submit(
            ex, dict(BODY, instId=SYM, tdMode='isolated', posSide='long', attachAlgoOrds=[LONG])
        )
        assert attached.reserved(ex, 'a', 'stop')
        keep = place(ex, instId=SYM, tdMode='cross', posSide='long')
        cash = place(ex)
        other = submit(
            ex,
            {
                'instId': SYM,
                'tdMode': 'isolated',
                'ordType': 'conditional',
                'side': 'buy',
                'sz': '1',
                'slTriggerPx': '110',
                'slOrdPx': '-1',
            },
            owner='b',
        )
        sub = Subscription({'channel': 'orders-algo', 'instType': 'SWAP'})
        sub.read(ex, 'a')
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        shock(ex)
        assert detail(ex, pending)['state'] == 'canceled'
        assert not attached.reserved(ex, 'a', 'stop')
        assert not ex.positions('a')
        changes = [v for frame in sub.read(ex, 'a') for v in frame['data']]
        assert [(v['algoId'], v['state']) for v in changes] == [(pending, 'canceled')]
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        assert detail(ex, keep)['state'] == detail(ex, cash)['state'] == 'live'
        assert detail(ex, other, owner='b')['state'] == 'live'
        assert detail(ex, pending)['state'] == 'canceled'
        check(ex)


def test_cross_recovery_preserves_isolated_algos_and_ordinary_closing_orders():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.transfer('a', 'c', 'USDT', '9960')
        ex.set_leverage('a', SYM, 10)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex, mode='cross')
        trade(ex, mode='isolated', buyer='b', seller='a')
        stop = {
            'instId': SYM,
            'ordType': 'conditional',
            'sz': '1',
            'side': 'buy',
            'slTriggerPx': '110',
            'slOrdPx': '-1',
        }
        pending = submit(ex, dict(stop, tdMode='cross'))
        independent = submit(ex, dict(stop, tdMode='isolated'))
        opening = ex.place_order(
            'a', SYM, mode='isolated', side='sell', price='110', size='1.5'
        ).order_id
        close = ex.place_order(
            'a', SYM, mode='isolated', side='buy', price='75', size='1', reduce_only=True
        ).order_id
        # Releasing 16.5 on the isolated opening order restores cross equity.
        shock(ex, '80')
        assert parent(ex, opening, SYM)['cancelSource'] == '3'
        assert detail(ex, pending)['state'] == 'canceled'
        assert detail(ex, independent)['state'] == 'live'
        assert ex.get_order('a', close).active
        assert not ex.liquidations('a')
        assert all(p.margin_ratio > UNIT for p in ex.positions('a'))


def test_hedge_cross_only_cancels_isolated_stop_loss_for_opening():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.transfer('a', 'c', 'USDT', '9980')
        ex.set_position_mode('a', 'long_short_mode')
        ex.set_leverage('a', SYM, 10)
        trade(ex, mode='cross', pos='long')
        base = {
            'instId': SYM,
            'tdMode': 'isolated',
            'ordType': 'conditional',
            'posSide': 'long',
            'sz': '1',
            'slOrdPx': '-1',
        }
        opening = submit(ex, dict(base, side='buy', slTriggerPx='110'))
        close = submit(ex, dict(base, side='sell', slTriggerPx='95'))
        strategy = place(ex, instId=SYM, tdMode='isolated', posSide='long')
        ex.place_order(
            'a', SYM, mode='isolated', pos_side='long', side='buy', price='90', size='0.1'
        )
        shock(ex, '82')
        assert detail(ex, opening)['state'] == 'canceled'
        assert detail(ex, close)['state'] == detail(ex, strategy)['state'] == 'live'
        assert not ex.liquidations('a')
        assert not ex.orders('a')


def test_partial_entry_cancellation_does_not_rearm_its_protection():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        ex.place_order('b', SYM, mode='cross', side='sell', price='100', size='1')
        order = new(ex, LONG, dict(BUY, instId=SYM, tdMode='isolated'))
        assert attached.reserved(ex, 'a', 'stop')
        assert parent(ex, order, SYM)['state'] == 'partially_filled'
        shock(ex)
        assert parent(ex, order, SYM)['cancelSource'] == '3'
        assert not attached.reserved(ex, 'a', 'stop')
        assert not ex.store.records(Trigger, owner='a')
        assert not ex.orders('a')
        assert ex.liquidations('a')[0].state == 'no_liquidity'


@pytest.mark.parametrize('strategy', ['iceberg', 'twap'])
def test_advanced_parents_do_not_restore_quotes_after_liquidation(strategy: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, initial_limit='0.4')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        book(ex, SYM)
        params = {'instId': SYM, 'tdMode': 'isolated'}
        oid = iceberg(ex, **params) if strategy == 'iceberg' else twap(ex, **params, pxLimit='90')
        ex.tick()
        assert ex.store.records(Trigger, owner='a', active=True)
        if strategy == 'iceberg':
            assert ex.orders('a')
        else:
            assert timed(ex)
        shock(ex)
        assert detail(ex, oid)['state'] == 'canceled'
        assert not ex.orders('a')
        assert not timed(ex)
        assert not ex.store.records(Trigger, owner='a', active=True)
        clock.time += 15000
        ex.tick()
        assert not ex.orders('a')
        check(ex)


def test_cross_release_keeps_protection_for_actual_isolated_fill():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.transfer('a', 'c', 'USDT', '9960')
        ex.set_leverage('a', SYM, 10)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex, mode='cross')
        ex.place_order('c', SYM, mode='cross', side='buy', price='100', size='1')
        entry = new(ex, SHORT, dict(BUY, instId=SYM, tdMode='isolated', side='sell', sz='2.5'))
        assert parent(ex, entry, SYM)['accFillSz'] == '1'
        shock(ex)
        assert parent(ex, entry, SYM)['cancelSource'] == '3'
        assert not ex.liquidations('a')
        (protection,) = ex.store.records(Trigger, owner='a', active=True)
        assert protection.size == UNIT
        assert protection.side == 'buy'
        assert protection.mode == 'isolated'
        assert protection.reduce_only
        assert not attached.reserved(ex, 'a', 'stop')


def test_linked_limit_and_stop_retire_once_before_the_position_closes():
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.1')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        stop = submit(ex, PAIR)
        take = detail(ex, stop)['linkedOrd']['ordId']
        sub = Subscription({'channel': 'orders-algo', 'instType': 'SWAP'})
        sub.read(ex, 'a')
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        shock(ex)
        assert not ex.positions('a')
        assert not ex.orders('a')
        info = parent(ex, take, SYM)
        assert info['cancelSource'] == '3'
        assert 'Risk cancellation was triggered' in info['cancelSourceReason']
        assert detail(ex, stop)['state'] == 'canceled'
        changes = [r for frame in sub.read(ex, 'a') for r in frame['data']]
        assert [(r['algoId'], r['state']) for r in changes] == [(stop, 'canceled')]
