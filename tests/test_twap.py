"""TWAP orders schedule IOC slices on the same exchange clock and book."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, fmt, twap
from agory.conditions import Slices
from agory.models import fixed
from agory.risk import RiskDriver
from agory.trading import private_data, trade_request
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_algo import AMEND, CANCEL, HISTORY, NEW, PENDING, detail
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

BODY = {
    'instId': SPOT,
    'tdMode': 'cash',
    'side': 'buy',
    'ordType': 'twap',
    'algoClOrdId': 'twapA',
    'sz': '5',
    'szLimit': '2',
    'pxSpread': '2',
    'pxLimit': '102',
    'timeInterval': '10',
}
FILTER = {'ordType': 'twap'}


def create(ex: Exchange, **kw: Any) -> str:
    row = trade_request(ex, 'a', NEW, BODY | kw)
    assert row['code'] == '0', row
    return row['data'][0]['algoId']


def timed(ex: Exchange) -> list[tuple[int, int]]:
    return [tuple(row) for row in ex.store.db.execute('SELECT id,due FROM timed ORDER BY due,id')]


def seed(ex: Exchange, symbol: str = SPOT, qty: str = '10'):
    setup(ex)
    mode = 'cash' if symbol == SPOT else 'cross'
    ex.place_order('buyer', symbol, mode=mode, side='buy', price='99', size=qty)
    ex.place_order('seller', symbol, mode=mode, side='sell', price='101', size=qty)


def test_published_example_and_final_lot(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(twap, '_ratio', lambda: 6300)
    with Exchange() as ex:
        ex.add_spot(SPOT)
        market = ex.add_swap(SYM, lot_size='1')
        s = Slices(fixed('0.01'), 0, fixed('500'), fixed('10500'), 20, 0)
        assert fmt(twap._limit(s, True, fixed('10029.99'), market.tick)) == '10130.29'
        assert fmt(twap._size(s, fixed('775'), fixed('10000'), market)) == '488'
        assert fmt(twap._size(s, fixed('1000'), fixed('10000'), market)) == '315'
        assert twap._size(s, 0, fixed('1'), market) == 0
        assert twap._size(s, fixed('1'), fixed('1'), market) == fixed('1')
        with_minimum = replace(market, minimum=fixed('5'))
        assert twap._size(s, fixed('12'), fixed('10'), with_minimum) == fixed('10')
        assert twap._size(s, fixed('8'), fixed('9'), with_minimum) == 0
        assert twap._size(s, fixed('8'), fixed('10'), with_minimum) == fixed('5')


@pytest.mark.parametrize('symbol', [SPOT, SYM])
@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_signed_amounts_fill_in_three_distinct_slices_and_recover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbol: str, side: str
):
    monkeypatch.setattr(twap, '_ratio', lambda: 10000)
    db = tmp_path / 'schedule.db'
    clock = Clock()
    mode = 'cash' if symbol == SPOT else 'isolated'
    cap = '101' if side == 'buy' else '99'
    with Exchange(db, clock=clock) as ex:
        seed(ex, symbol)
        ex.credit('a', 'BTC', '10')
        oid = create(ex, instId=symbol, side=side, tdMode=mode, pxLimit=cap, pxSpread='4')
        assert not ex.orders('a')
        pending = private_data(ex, 'a', PENDING, FILTER)
        assert pending[0]['state'] == 'live'
        assert pending[0]['ordIdList'] == []
        assert timed(ex) == [(int(oid), clock.time)]
        driver = RiskDriver(ex)
        driver.step()
        first = detail(ex, oid)
        assert first['actualSz'] == '2'
        assert first['actualPx'] == cap
        child = ex.get_order('a', first['ordId'])
        assert child.kind == 'ioc'
        assert child.source == '13'
        assert fmt(child.price) == cap
        assert child.algo_id == oid
        assert child.algo_client == 'twapA'
        assert driver.due == clock.time + 10000
        assert not ex.orders('a')
        clock.time += 9999
        driver.step()
        assert len(ex.fills('a')) == 1
        ex.store.rebuild()
        assert timed(ex) == [(int(oid), clock.time + 1)]
    with Exchange(db, clock=clock) as ex:
        clock.time += 1
        ex.tick()
        assert detail(ex, oid)['actualSz'] == '4'
        assert len(ex.fills('a')) == 2
        ex.tick()
        assert len(ex.fills('a')) == 2
        clock.time += 10000
        ex.tick()
        result = detail(ex, oid)
        assert result['actualSz'] == '5'
        assert result['actualPx'] == cap
        assert result['state'] == 'effective'
        assert not timed(ex)
        assert not private_data(ex, 'a', PENDING, FILTER)
        assert private_data(ex, 'a', HISTORY, dict(FILTER, state='effective')) == [result]
        assert [fmt(f.size) for f in ex.fills('a')] == ['1', '2', '2']
        assert len({f.order_id for f in ex.fills('a')}) == 3
        assert all(o.state == 'filled' for o in ex.orders('a', active=False))
        assert not ex.orders('a')
        check(ex)


def test_paused_orders_stay_unique_queryable_and_cancelable(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(twap, '_ratio', lambda: 5000)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        oid = create(ex, pxLimit='99')
        ex.tick()
        row = detail(ex, oid)
        assert row['state'] == 'pause'
        assert private_data(ex, 'a', PENDING, FILTER) == [row]
        assert trade_request(ex, 'a', NEW, BODY)['data'][0]['sCode'] == '51065'
        edit = {'instId': SPOT, 'algoId': oid}
        assert trade_request(ex, 'a', AMEND, dict(edit, newSz='2'))['data'][0]['sCode'] == '51506'
        assert trade_request(ex, 'b', CANCEL, [edit])['code'] == '1'
        seq = ex.store.sequence
        clock.time += 5000
        ex.tick()
        assert ex.store.sequence == seq
        assert timed(ex) == [(int(oid), clock.time + 5000)]
        assert trade_request(ex, 'a', CANCEL, [edit])['code'] == '0'
        assert detail(ex, oid)['state'] == 'canceled'
        assert not timed(ex)
        assert not ex.orders('a')


def test_advance_channel_snapshot_pause_and_resume_after_skipping_intervals(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(twap, '_ratio', lambda: 5000)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        oid = create(ex, pxLimit='99')
        sub = Subscription({'channel': 'algo-advance', 'instType': 'SPOT'})
        ordinary = Subscription({'channel': 'orders-algo', 'instType': 'ANY'})
        assert not ordinary.read(ex, 'a')

        def read() -> dict[str, Any]:
            (frame,) = sub.read(ex, 'a')
            (result,) = frame['data']
            assert not check_row(WS['/ws/v5/business channel algo-advance'], result)
            return result

        assert read()['count'] == '0'
        ex.tick()
        assert read()['state'] == 'pause'
        clock.time += 5000
        spot(ex, '98')
        ex.tick()
        assert read()['state'] == 'live'
        seq = ex.store.sequence
        clock.time += 5000
        ex.tick()
        assert not sub.read(ex, 'a')
        assert ex.store.sequence == seq
        ex.place_order('buyer', SPOT, side='buy', price='97', size='10')
        ex.place_order('seller', SPOT, side='sell', price='99', size='10')
        clock.time += 200000
        ex.tick()
        row = read()
        assert row['count'] == '1'
        assert row['actualSz'] == '1'
        assert row['actualPx'] == '99'
        assert not ordinary.read(ex, 'a')
        assert len(ex.fills('a')) == 1
        assert trade_request(ex, 'a', CANCEL, [{'instId': SPOT, 'algoId': oid}])['code'] == '0'
        assert read()['state'] == 'canceled'
        check(ex)


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        ({'timeInterval': '0'}, '51269'),
        ({'timeInterval': '1.5'}, '51269'),
        ({'timeInterval': '99999999999999999'}, '51269'),
        ({'szLimit': '5'}, '51274'),
        ({'szLimit': '6'}, '51274'),
        ({'pxVar': '0.01'}, '51000'),
        ({'orderPx': '99'}, '51000'),
        ({'pxSpread': '-1'}, '51000'),
        ({'pxLimit': '-1'}, '51000'),
        ({'reduceOnly': True}, '51000'),
        ({'advanceOrdType': 'ioc'}, '51000'),
    ],
)
def test_invalid_twap_aborts_before_scheduling(change: dict[str, Any], error: str):
    with Exchange() as ex:
        setup(ex)
        before = ex.store.sequence
        result = trade_request(ex, 'a', NEW, BODY | change)
        assert result['data'][0]['sCode'] == error
        assert ex.store.sequence == before
        assert not timed(ex)


def test_price_variance_and_non_twap_parameters():
    with Exchange() as ex:
        setup(ex)
        template = dict(BODY)
        del template['pxSpread']
        for raw in ['0', '0.00001', '0.010001']:
            result = trade_request(ex, 'a', NEW, dict(template, pxVar=raw))
            assert result['data'][0]['sCode'] == '51270'
        assert trade_request(ex, 'a', NEW, template)['code'] == '1'
        assert trade_request(ex, 'a', NEW, dict(BODY, ordType='trigger'))['code'] == '1'
        for i, raw in enumerate(('0.0001', '0.01')):
            result = trade_request(
                ex, 'a', NEW, dict(template, pxVar=raw, algoClOrdId=f'volume{i}')
            )
            assert result['code'] == '0'
            row = detail(ex, result['data'][0]['algoId'])
            assert row['pxVar'] == raw
            assert row['pxSpread'] == ''


def test_insufficient_balance_rolls_back_only_the_failed_slice(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(twap, '_ratio', lambda: 10000)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        seed(ex)
        ex.transfer('a', 'b', 'USDT', '9798')
        oid = create(ex)
        ex.tick()
        assert fmt(ex.balance('a', 'USDT').available) == '0'
        assert detail(ex, oid)['actualSz'] == '2'
        previous = ex.order_book(SPOT)
        clock.time += 10_000
        ex.tick()
        failed = detail(ex, oid)
        assert failed['state'] == 'order_failed'
        assert failed['failCode'] == '51008'
        assert ex.order_book(SPOT) == previous
        assert len(ex.fills('a')) == 1
        assert not timed(ex)
        assert not ex.orders('a')
        assert fmt(ex.balance('a', 'BTC').available) == '2'
        check(ex)


def test_price_pause_and_real_partial_ioc_with_stp(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(twap, '_ratio', lambda: 10000)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_stp_mode('a', 'cancel_taker')
        ex.credit('a', 'BTC', '3')
        ex.place_order('buyer', SPOT, side='buy', price='99', size='1')
        ex.place_order('seller', SPOT, side='sell', price='100', size='1')
        own = ex.place_order('a', SPOT, side='sell', price='101', size='2')
        ex.place_order('seller', SPOT, side='sell', price='103', size='3')
        oid = create(ex, pxSpread='5')
        ex.tick()
        first = detail(ex, oid)
        assert first['actualSz'] == '1'
        child = ex.get_order('a', first['ordId'])
        assert child.state == 'canceled'
        assert child.reason == 'self_trade'
        assert fmt(child.filled) == '1'
        assert not child.held
        ex.cancel_order('a', own.order_id)
        seq = ex.store.sequence
        clock.time += 10_000
        ex.tick()
        assert ex.store.sequence == seq
        assert detail(ex, oid)['actualSz'] == '1'
        check(ex)


def test_new_slices_never_open_beyond_the_swap_band(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(twap, '_ratio', lambda: 10000)
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        ex.place_order('c', SYM, side='buy', mode='cross', price='100', size='10')
        ex.place_order('b', SYM, side='sell', mode='cross', price='102.01', size='10')
        oid = create(ex, instId=SYM, tdMode='cross', posSide='long', pxSpread='8', pxLimit='120')
        ex.tick()
        assert not ex.orders('a')
        assert not ex.fills('a')
        ex.place_order('seller', SYM, side='sell', mode='cross', price='102', size='2')
        clock.time += 10_000
        ex.tick()
        child = ex.get_order('a', detail(ex, oid)['ordId'])
        assert fmt(child.price) == '102'
        assert child.pos_side == 'long'
        assert fmt(child.filled) == '2'
        assert ex.orders('b')[0].active
        check(ex)
