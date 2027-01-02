"""Smart iceberg visibility, child accounting and price triggers."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt
from agory.models import fixed
from agory.trading import TRADE, private_data, trade_request
from agory.ws import Subscription

from tests.okx import REST, WS, check_row
from tests.test_algo import AMEND, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

ICE = {
    'instId': SPOT,
    'tdMode': 'cash',
    'side': 'buy',
    'ordType': 'smart_iceberg',
    'sz': '8',
    'szLimit': '1',
    'lmtOrderNumber': '3',
    'aggressiveness': 'mid',
    'algoClOrdId': 'visible',
}
QUERY = {'ordType': 'smart_iceberg'}


def book(ex: Exchange, symbol: str = SPOT):
    for i in range(3):
        for name, side, px in [('buyer', 'buy', 99 - i), ('seller', 'sell', 101 + i)]:
            ex.place_order(
                name,
                symbol,
                side=side,
                mode='cash' if symbol == SPOT else 'cross',
                size='3',
                price=str(px),
            )


def create(ex: Exchange, **params: Any) -> str:
    reply = trade_request(ex, 'a', NEW, dict(ICE, **params))
    assert reply['code'] == '0', reply
    return reply['data'][0]['algoId']


def prices(ex: Exchange) -> list[str]:
    return sorted(fmt(o.price) for o in ex.orders('a'))


def cancel(ex: Exchange, oid: str, symbol: str = SPOT):
    result = trade_request(ex, 'a', CANCEL, [{'instId': symbol, 'algoId': oid}])
    assert result['code'] == '0', result


@pytest.mark.parametrize('symbol', [SPOT, SYM])
@pytest.mark.parametrize(
    ('side', 'policy', 'expected'),
    [
        ('buy', 'conservative', ['99', '98', '97']),
        ('sell', 'conservative', ['101', '102', '103']),
        ('buy', 'mid', ['100', '99', '98']),
        ('sell', 'mid', ['100', '101', '102']),
        ('buy', 'radical', ['100', '99']),
        ('sell', 'radical', ['100', '101']),
    ],
)
def test_price_ladders_never_hold_more_than_visible(
    symbol: str, side: str, policy: str, expected: list[str]
):
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '20')
        book(ex, symbol)
        mode = 'isolated' if symbol == SYM else 'cash'
        oid = create(ex, instId=symbol, side=side, aggressiveness=policy, tdMode=mode)
        ex.tick()
        assert prices(ex) == sorted(expected)
        assert len(ex.fills('a')) == int(policy == 'radical')
        assert len(ex.orders('a', active=None)) == 3
        assert all(
            o.algo_id == oid and o.kind == 'limit' and o.source == '13' for o in ex.orders('a')
        )
        assert all(o.algo_client == 'visible' for o in ex.orders('a'))
        before = ex.store.sequence
        ex.tick()
        if policy != 'radical':
            assert ex.store.sequence == before
        assert len(ex.orders('a')) <= 3
        assert sum(o.remaining for o in ex.orders('a')) + sum(
            f.size for f in ex.fills('a')
        ) <= fixed('8')
        cancel(ex, oid, symbol)
        assert not ex.orders('a')
        assert detail(ex, oid)['state'] == 'canceled'
        check(ex)


def test_partial_fill_book_change_and_rebuild_keep_total_bounded(tmp_path: Path):
    db = tmp_path / 'ice.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        book(ex)
        oid = create(ex, sz='4')
        ex.tick()
        ids = {o.id for o in ex.orders('a')}
        ex.place_order('seller', SPOT, side='sell', size='0.5', price='100')
        ex.tick()
        assert detail(ex, oid)['actualSz'] == '0.5'
        assert {o.id for o in ex.orders('a')} == ids
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        ex.tick()
        assert {o.id for o in ex.orders('a')} == ids
        ex.place_order('buyer', SPOT, side='buy', size='1', price='99.5')
        ex.tick()
        assert prices(ex) == sorted(['100.25', '99.5', '99'])
        for _ in range(5):
            live = ex.orders('a')
            if not live:
                break
            target = max(live, key=lambda o: o.price)
            # Other owners may have earlier priority at this exact price.
            depth = sum(size for px, size, _ in ex.order_book(SPOT)['bids'] if px >= target.price)
            ex.place_order('seller', SPOT, side='sell', size=fmt(depth), price=fmt(target.price))
            ex.tick()
            assert len(ex.orders('a')) <= 3
            assert sum(o.remaining for o in ex.orders('a')) + sum(
                f.size for f in ex.fills('a')
            ) <= fixed('4')
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        assert detail(ex, oid)['state'] == 'effective'
        assert detail(ex, oid)['actualSz'] == '4'
        assert not ex.store.db.execute('SELECT id FROM iceberg_quotes').fetchall()
        check(ex)


def test_user_cancel_and_self_trade_do_not_continuously_replace_a_rejected_child():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        book(ex)
        oid = create(ex)
        ex.tick()
        child = ex.orders('a')[0]
        assert (
            trade_request(ex, 'a', AMEND, {'instId': SPOT, 'algoId': oid, 'newSz': '2'})['data'][0][
                'sCode'
            ]
            == '51506'
        )
        assert (
            trade_request(
                ex, 'a', TRADE + 'amend-order', {'instId': SPOT, 'ordId': child.id, 'newSz': '2'}
            )['data'][0]['sCode']
            == '51506'
        )
        ex.cancel_order('a', child.id)
        ex.tick()
        assert not ex.orders('a')
        assert detail(ex, oid)['state'] == 'canceled'
        ex.set_stp_mode('a', 'cancel_taker')
        ex.credit('a', 'BTC', '1')
        ex.place_order('a', SPOT, side='sell', price='100', size='1')
        other = create(ex, aggressiveness='radical')
        ex.tick()
        ex.tick()
        assert detail(ex, other)['state'] == 'canceled'
        before = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == before
        assert len(ex.orders('a')) == 1
        assert not ex.fills('a')
        check(ex)


def test_price_activation_and_separate_read_surfaces():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        trigger = [{'triggerAction': 'start', 'triggerStrategy': 'price', 'triggerPx': '102'}]
        oid = create(ex, triggerParams=trigger, pxLimit='103')
        info = detail(ex, oid)
        assert 'triggerParams' not in info
        assert not info['ordId']
        (pending,) = private_data(ex, 'a', PENDING, QUERY)
        assert not check_row(REST['GET ' + PENDING], pending)
        assert pending['triggerParams'] == trigger
        assert pending['lmtOrderNumber'] == '3'
        sub = Subscription({'channel': 'algo-advance', 'instType': 'SPOT'})
        assert sub.read(ex, 'a')[0]['data'][0]['count'] == '0'
        assert not sub.read(ex, 'b')
        ex.store.rebuild()
        spot(ex, '101')
        ex.tick()
        assert not detail(ex, oid)['triggerTime']
        spot(ex, '102')
        assert detail(ex, oid)['triggerTime']
        book(ex)
        ex.tick()
        assert prices(ex) == sorted(['100', '99', '98'])
        events = [r['data'][0] for r in sub.read(ex, 'a')]
        assert events[-1]['count'] == '3'
        assert all(not check_row(WS['/ws/v5/business channel algo-advance'], e) for e in events)
        assert all('triggerParams' not in e for e in events)
        cancel(ex, oid)
        (history,) = private_data(ex, 'a', HISTORY, dict(QUERY, state='canceled'))
        assert history['triggerParams'] == trigger
        assert not check_row(REST['GET ' + HISTORY], history)
        assert not ex.orders('a')
        check(ex)


@pytest.mark.parametrize(
    'change',
    [
        {'szLimit': '0'},
        {'szLimit': '9'},
        {'szLimit': '0.001'},
        {'lmtOrderNumber': '0'},
        {'lmtOrderNumber': '6'},
        {'lmtOrderNumber': 2},
        {'aggressiveness': 'fast'},
        {'triggerParams': {}},
        {'triggerParams': [{}]},
        {'triggerParams': [{'triggerAction': 'start'}]},
        {'triggerParams': [{'triggerAction': 'start', 'triggerStrategy': 'price'}]},
        {
            'triggerParams': [
                {'triggerAction': 'start', 'triggerStrategy': 'instant', 'triggerPx': '99'}
            ]
        },
        {'triggerParams': [{'triggerAction': 'start', 'other': '1'}]},
        {'triggerParams': [{'triggerAction': 'stop'}]},
        {'timeInterval': '10'},
        {'ordType': 'twap'},
        {'ordType': 'conditional'},
        {'ordType': 'trigger'},
    ],
)
def test_invalid_settings_leave_no_visible_or_armed_orders(change: dict[str, Any]):
    with Exchange() as ex:
        setup(ex)
        before = ex.store.sequence
        assert trade_request(ex, 'a', NEW, ICE | change)['code'] == '1'
        assert ex.store.sequence == before
        assert not ex.store.db.execute('SELECT 1 FROM iceberg_quotes').fetchone()


def test_failed_refresh_does_not_leave_partial_reservations_or_change_other_quotes():
    with Exchange() as ex:
        setup(ex)
        book(ex)
        before = ex.order_book(SPOT)
        ex.transfer('a', 'b', 'USDT', '9800')
        oid = create(ex)
        ex.tick()
        assert ex.order_book(SPOT) == before
        assert not ex.orders('a', active=None)
        assert fmt(ex.balance('a', 'USDT').available) == '200'
        info = detail(ex, oid)
        assert info['state'] == 'order_failed'
        assert info['failCode'] == '51008'
        assert not info['ordId']
        assert not ex.store.db.execute('SELECT 1 FROM iceberg_quotes').fetchone()
        check(ex)


def test_one_sided_opposite_book_aggressive_execution_and_final_tail():
    with Exchange() as ex:
        setup(ex)
        ex.place_order('seller', SPOT, side='sell', price='101', size='10')
        oid = create(
            ex,
            aggressiveness='radical',
            sz='2.2',
            szLimit='1',
            lmtOrderNumber='1',
            triggerParams=[{'triggerAction': 'start', 'triggerStrategy': 'instant'}],
        )
        ex.tick()
        assert detail(ex, oid)['actualSz'] == '1'
        ex.tick()
        assert detail(ex, oid)['state'] == 'effective'
        assert [fmt(v.size) for v in ex.fills('a')] == ['1.2', '1']
        assert not ex.orders('a')
        check(ex)


def test_market_pause_drops_reservations_and_resume_never_exceeds_limit():
    with Exchange() as ex:
        setup(ex)
        book(ex)
        oid = create(ex, aggressiveness='conservative', pxLimit='100')
        ex.tick()
        assert len(ex.orders('a')) == 3
        ex.place_order('buyer', SPOT, side='buy', price='101', size='1')
        ex.tick()
        assert detail(ex, oid)['state'] == 'pause'
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        assert private_data(ex, 'a', PENDING, QUERY)[0]['state'] == 'pause'
        seq = ex.store.sequence
        ex.tick()
        assert ex.store.sequence == seq
        ex.place_order('seller', SPOT, side='sell', price='99', size='1')
        ex.tick()
        assert detail(ex, oid)['state'] == 'live'
        assert all(v.price <= fixed('100') for v in ex.orders('a'))
        assert len(ex.orders('a')) == 3
        cancel(ex, oid)
        check(ex)


def test_price_trigger_waiting_for_print_can_be_canceled_and_risk_pass_is_idle():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        oid = create(
            ex,
            triggerParams=[
                {'triggerAction': 'start', 'triggerStrategy': 'price', 'triggerPx': '96'}
            ],
        )
        cancel(ex, oid)
        spot(ex, '96')
        book(ex)
        ex.tick()
        assert not ex.orders('a')
        assert not detail(ex, oid)['triggerTime']
        assert not ex.store.db.execute('SELECT id FROM armed').fetchone()
        check(ex)


@pytest.mark.parametrize('pause', [False, True])
def test_below_minimum_remainder_keeps_priority_until_executed_or_paused(pause: bool):
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        pair = 'ETH-USDT'
        ex.add_spot(pair, min_size='1', lot_size='0.1')
        ex.credit('seller', 'ETH', '10')
        ex.place_order('buyer', pair, side='buy', size='1', price='99')
        ex.place_order('seller', pair, side='sell', size='1', price='101')
        oid = create(
            ex, instId=pair, sz='1.5', pxLimit='100' if pause else '101', lmtOrderNumber='1'
        )
        ex.tick()
        (child,) = ex.orders('a')
        ex.place_order('seller', pair, side='sell', size='1', price='100')
        ex.place_order('buyer', pair, side='buy', size='1', price='99.5')
        ex.tick()
        assert ex.orders('a')[0].id == child.id
        assert fmt(ex.orders('a')[0].remaining) == '0.5'
        if pause:
            ex.place_order('buyer', pair, side='buy', size='1', price='101')
            ex.tick()
            assert detail(ex, oid)['state'] == 'pause'
            ex.place_order('seller', pair, side='sell', size='1', price='99.5')
            ex.tick()
            assert detail(ex, oid)['state'] == 'order_failed'
            assert detail(ex, oid)['failCode'] == '51020'
        else:
            ex.place_order('seller', pair, side='sell', size='1', price='100')
            ex.tick()
            assert detail(ex, oid)['state'] == 'effective'
        assert not ex.orders('a')
        assert not ex.balance('a', 'USDT').frozen
        check(ex)
