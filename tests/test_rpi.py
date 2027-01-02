"""Matching cases for the dedicated price-improvement queues."""

from typing import TYPE_CHECKING, Any

import pytest

from agory import Exchange, ExchangeError, fmt, rpi
from agory.book import Attachment, Order, depth, plan
from agory.market import public_data
from agory.models import fixed
from agory.streams import MarketCursor, market_update
from agory.trading import order_row

from tests.test_market import MARKET
from tests.test_swap import SPOT, SYM, Clock, check, setup


if TYPE_CHECKING:
    from pathlib import Path


def seed(ex: Exchange, symbol: str = SPOT, **rules: Any) -> None:
    setup(ex, initial_limit='0.1')
    ex.credit('a', 'BTC', '100')
    ex.credit('b', 'BTC', '100')
    ex.credit('c', 'BTC', '100')
    ex.configure_rpi(symbol, ('a', 'b'), **rules)


def place(
    ex: Exchange,
    owner: str,
    side: str,
    px: str,
    size: str = '6',
    *,
    symbol: str = SPOT,
    kind: str = 'rpi',
    **options: Any,
) -> Order:
    receipt = ex.place_order(
        owner,
        symbol,
        side=side,
        price=px,
        kind=kind,
        size=size,
        mode='cash' if symbol == SPOT else 'cross',
        **options,
    )
    return ex.get_order(owner, receipt.order_id)


def test_organic_price_then_time_precedence_quote_budget_and_recovery(tmp_path: Path):
    path = tmp_path / 'depth.db'
    clock = Clock()
    with Exchange(path, clock=clock) as ex:
        seed(ex)
        first = place(ex, 'a', 'sell', '100')
        second = place(ex, 'b', 'sell', '100')
        organic = place(ex, 'seller', 'sell', '100', '1', kind='limit')
        assert ex.order_book(SPOT)['asks'] == [(fixed('100'), fixed('1'), 1)]
        assert depth(ex.orders('a'))['asks'] == []
        ex.store.rebuild()
    with Exchange(path, clock=clock) as ex:
        assert ex.instrument(SPOT).rpi
        stream = MarketCursor()
        arg = {'channel': 'trades', 'instId': SPOT}
        assert market_update(ex, arg, stream) == []
        receipt = ex.place_order(
            'c', SPOT, side='buy', kind='market', size='850', rpi_taker_access=True
        )
        assert ex.get_order('c', receipt.order_id).state == 'filled'
        assert ex.get_order('seller', organic.id).state == 'filled'
        assert ex.get_order('a', first.id).state == 'filled'
        assert fmt(ex.get_order('b', second.id).remaining) == '4.5'
        assert not ex.order_book(SPOT)['asks']
        assert [t.rpi for t in ex.trades(SPOT)[:3]] == [True, True, False]
        for endpoint in ('trades', 'history-trades'):
            rows = public_data(ex, MARKET + endpoint, {'instId': SPOT})
            assert [r['source'] for r in rows[:3] if isinstance(r, dict)] == ['1', '1', '0']
        updates = market_update(ex, arg, stream)
        values = [r for f in updates for r in f['data']]
        assert [(v['source'], v['count'], v['sz']) for v in values] == [
            ('0', '1', '1'),
            ('1', '2', '7.5'),
        ]
        ex.cancel_order('b', second.id)
        assert not ex.balance('b', 'BTC').frozen
        check(ex)


@pytest.mark.parametrize('kind', ['limit', 'ioc', 'market', 'fok'])
@pytest.mark.parametrize('symbol', [SPOT, SYM])
def test_hidden_liquidity_remains_executable_but_cannot_move_the_mark(kind: str, symbol: str):
    with Exchange(clock=Clock()) as ex:
        seed(ex, symbol)
        hidden = place(ex, 'a', 'sell', '99', '51', symbol=symbol)
        bid = place(ex, 'buyer', 'buy', '100', '1', kind='limit', symbol=symbol)
        assert bid.active
        assert not ex.fills('a')
        with ex.store.transaction():
            book = ex.store.book(symbol)
            assert rpi.visible(book) == (0, 1)
        assert not ex.order_book(symbol)['asks']
        before = ex.swap_status(SYM)
        if kind == 'market':
            receipt = ex.place_order(
                'c',
                symbol,
                side='buy',
                kind='market',
                size='1',
                target='base_ccy' if symbol == SPOT else '',
                mode='cash' if symbol == SPOT else 'cross',
                rpi_taker_access=True,
            )
            result = ex.get_order('c', receipt.order_id)
        else:
            result = place(
                ex, 'c', 'buy', '101', '1', kind=kind, symbol=symbol, rpi_taker_access=True
            )
        assert result.state == 'filled'
        assert fmt(ex.get_order('a', hidden.id).remaining) == '50'
        assert ex.trades(symbol)[0].price == fixed('99')
        assert ex.trades(symbol)[0].rpi
        assert ex.swap_status(SYM).index_price == before.index_price
        assert ex.swap_status(SYM).mark_price == before.mark_price
        assert ex.order_book(symbol) == {'asks': [], 'bids': [(fixed('100'), fixed('1'), 1)]}
        check(ex)


def test_crossed_improvement_orders_are_hidden_until_the_overlap_goes_away():
    with Exchange() as ex:
        seed(ex, levels=0)
        ask = place(ex, 'b', 'sell', '99')
        left = place(ex, 'buyer', 'buy', '100', kind='limit')
        bid = place(ex, 'a', 'buy', '101')
        assert bid.active
        ex.cancel_order('buyer', left.id)
        with ex.store.transaction():
            book = ex.store.book(SPOT)
            assert rpi.visible(book) == (1, 1)
            assert not book.bids.prices
            assert not book.asks.prices
        ex.cancel_order('b', ask.id)
        with ex.store.transaction():
            book = ex.store.book(SPOT)
            assert rpi.visible(book) == (0, 0)
        assert ex.get_order('a', bid.id).active
        check(ex)


def test_access_is_per_instruction_and_no_opt_in_on_amend_drops_it():
    with Exchange() as ex:
        seed(ex)
        place(ex, 'a', 'sell', '100')
        order = place(ex, 'c', 'buy', '98', '1', kind='limit', rpi_taker_access=True)
        ex.amend_order('c', order.id, price='101')
        assert ex.get_order('c', order.id).active
        assert not ex.get_order('c', order.id).rpi_access
        assert ex.order_book(SPOT)['bids'] == [(fixed('101'), fixed('1'), 1)]
        ex.amend_order('c', order.id, price='102', rpi_taker_access=True)
        assert ex.get_order('c', order.id).state == 'filled'
        assert fmt(ex.fills('c')[0].price) == '100'
        check(ex)


def test_combined_queues_preserve_fok_stp_and_reference_planner():
    with Exchange() as ex:
        seed(ex)
        own = place(ex, 'a', 'sell', '100')
        other = place(ex, 'b', 'sell', '101')
        taker = Order(
            'k', 'a', SPOT, 'buy', fixed('102'), fixed('9'), 100, 0, 0, kind='fok', rpi_access=True
        )
        with ex.store.transaction():
            book = ex.store.book(SPOT)
            assert plan(taker, book, 1) == plan(taker, book.orders.values(), 1)
            assert not plan(taker, book, 1).actions
        outcome = place(ex, 'a', 'buy', '102', '9', kind='fok', rpi_taker_access=True)
        assert outcome.state == 'canceled'
        assert ex.get_order('a', own.id).active
        success = place(ex, 'a', 'buy', '102', '3', kind='ioc', rpi_taker_access=True)
        assert success.state == 'filled'
        assert ex.get_order('a', own.id).reason == 'self_trade'
        assert fmt(ex.get_order('b', other.id).remaining) == '3'
        check(ex)


@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_price_checks_consider_both_organic_and_visible_rpi_with_strict_bps(side: str):
    with Exchange() as ex:
        seed(ex)
        other = 'buy' if side == 'sell' else 'sell'
        place(ex, 'seller', other, '100', '1', kind='limit')
        place(ex, 'b', other, '101' if side == 'buy' else '99')
        # Only one organic level in the gap. Exactly 20 bps is insufficient.
        at_limit = '99.8' if side == 'buy' else '100.2'
        blocked = place(ex, 'a', side, at_limit)
        assert blocked.state == 'canceled'
        assert blocked.reason == 'rpi_price'
        assert order_row(ex, blocked)['cancelSource'] == '45'
        rounded = place(ex, 'a', side, at_limit, rpi_px_round=True)
        assert rounded.active
        assert rounded.rpi_rounded
        assert fmt(rounded.price) == ('99.79' if side == 'buy' else '100.21')
        assert not ex.fills('a')
        assert not ex.fills('b')
        with pytest.raises(ExchangeError) as rejected:
            ex.amend_order('a', rounded.id, price='100')
        assert rejected.value.code == '51511'
        assert ex.get_order('a', rounded.id) == rounded
        ex.amend_order('a', rounded.id, price='100', rpi_px_round=True)
        assert ex.get_order('a', rounded.id).rpi_rounded
        check(ex)


def test_four_organic_levels_suffice_even_inside_the_band():
    with Exchange() as ex:
        seed(ex, bps=900)
        place(ex, 'b', 'sell', '104')
        for px in ['101', '102']:
            place(ex, 'seller', 'sell', px, '1', kind='limit')
        for px in ['98', '99']:
            place(ex, 'buyer', 'buy', px, '1', kind='limit')
        assert place(ex, 'a', 'buy', '98').state == 'canceled'
        assert place(ex, 'a', 'buy', '97').active
        rounded = place(ex, 'a', 'buy', '102', rpi_px_round=True)
        assert fmt(rounded.price) == '97.99'
        check(ex)


def test_quantity_but_not_price_only_amend_rechecks_the_minimum():
    with Exchange() as ex:
        seed(ex)
        maker = place(ex, 'a', 'buy', '100', '5')
        ex.amend_order('a', maker.id, price='99')
        before = ex.get_order('a', maker.id)
        assert fmt(before.held) == '495'
        with pytest.raises(ExchangeError) as error:
            ex.amend_order('a', maker.id, size='5')
        assert error.value.code == '54051'
        assert ex.get_order('a', maker.id) == before
        ex.amend_order('a', maker.id, size='6')
        assert fmt(ex.balance('a', 'USDT').frozen) == '594'
        check(ex)


@pytest.mark.parametrize(('symbol', 'minimum'), [(SPOT, 5), (SYM, 50)])
def test_local_roster_and_minimum_notional(symbol: str, minimum: int):
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        with pytest.raises(ExchangeError) as disabled:
            place(ex, 'a', 'buy', '100', str(minimum), symbol=symbol)
        assert disabled.value.code == '54041'
        with pytest.raises(ExchangeError) as off:
            place(ex, 'a', 'buy', '100', '1', kind='limit', symbol=symbol, rpi_taker_access=True)
        assert off.value.code == '54044'
        ex.configure_rpi(symbol, ('a',), limit=1, excluded=('c',))
        ex.configure_rpi(symbol, ('a',), limit=1, excluded=('c',))
        with pytest.raises(ExchangeError) as maker:
            place(ex, 'b', 'buy', '100', str(minimum), symbol=symbol)
        assert maker.value.code == '54042'
        with pytest.raises(ExchangeError) as taker:
            place(ex, 'c', 'buy', '100', '1', kind='limit', symbol=symbol, rpi_taker_access=True)
        assert taker.value.code == '54046'
        with pytest.raises(ExchangeError) as small:
            place(ex, 'a', 'buy', '100', str(minimum - 1), symbol=symbol)
        assert small.value.code == '54051'
        oid = place(ex, 'a', 'buy', '100', str(minimum), symbol=symbol).id
        with pytest.raises(ExchangeError) as capacity:
            place(ex, 'a', 'buy', '100', str(minimum), symbol=symbol)
        assert capacity.value.code == '54043'
        with pytest.raises(ValueError, match='Cancel resting'):
            ex.configure_rpi(symbol, None)
        ex.cancel_order('a', oid)
        ex.configure_rpi(symbol, None)
        assert ex.instrument(symbol).rpi is None
        check(ex)


def test_invalid_maker_qualifiers_and_disabled_replay():
    with Exchange() as ex:
        seed(ex, SYM)
        with pytest.raises(ExchangeError) as reduced:
            place(ex, 'a', 'sell', '100', '50', symbol=SYM, reduce_only=True)
        assert reduced.value.code == '54039'
        with pytest.raises(ExchangeError) as protected:
            place(ex, 'a', 'sell', '100', '50', symbol=SYM, attachments=(Attachment('', ()),))
        assert protected.value.code == '54040'
        with pytest.raises(ValueError, match='nonnegative'):
            ex.configure_rpi(SPOT, (), levels=-1)
        with pytest.raises(ValueError, match='nonnegative'):
            ex.configure_rpi(SPOT, (), bps=10000)
        ex.add_spot('ETH-BTC')
        with pytest.raises(ValueError, match='USDT market'):
            ex.configure_rpi('ETH-BTC', ('a',))
        with pytest.raises(ExchangeError):
            ex.configure_rpi(SPOT, ('missing',))
        maker = place(ex, 'b', 'sell', '100', '50', symbol=SYM, command_id='maker')
        assert place(ex, 'b', 'sell', '100', '50', symbol=SYM, command_id='maker').id == maker.id
        with pytest.raises(ExchangeError):
            place(ex, 'b', 'sell', '100', '50', symbol=SYM, command_id='maker', rpi_px_round=True)
        assert len(ex.orders('b')) == 1
        check(ex)


def test_strict_amend_keeps_snapshot_including_its_own_hidden_cross():
    with Exchange() as ex:
        seed(ex)
        ask = place(ex, 'a', 'sell', '100')
        assert place(ex, 'b', 'buy', '101').state == 'canceled'
        bid = place(ex, 'buyer', 'buy', '101', kind='limit')
        own = place(ex, 'b', 'buy', '102')
        assert own.active
        ex.cancel_order('buyer', bid.id)
        ex.amend_order('a', ask.id, price='101')
        assert ex.get_order('a', ask.id).active
        with ex.store.transaction():
            assert rpi.visible(ex.store.book(SPOT)) == (1, 1)
        check(ex)


@pytest.mark.parametrize(
    ('side', 'contra', 'blocked', 'rounded'),
    [('buy', '101', '101', '100.99'), ('sell', '99', '99', '99.01')],
)
def test_no_visible_rpi_still_checks_organic_price(
    side: str, contra: str, blocked: str, rounded: str
):
    with Exchange() as ex:
        seed(ex)
        place(ex, 'seller', 'sell' if side == 'buy' else 'buy', contra, '1', kind='limit')
        assert place(ex, 'a', side, blocked).reason == 'rpi_price'
        quote = place(ex, 'a', side, blocked, rpi_px_round=True)
        assert quote.active
        assert fmt(quote.price) == rounded
        assert not ex.fills('a')
        check(ex)
