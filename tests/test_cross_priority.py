"""Cross liquidation prioritizes the liquid contract, regardless of position creation order."""

from typing import TYPE_CHECKING

import pytest

from agory import Exchange
from agory.models import UNIT, fixed
from agory.swap import MAX_AGE

from tests.test_swap import SYM, Clock, check, setup, spot


if TYPE_CHECKING:
    from pathlib import Path

ETH = 'ETH-USDT-SWAP'


def two_markets(ex: Exchange, *, reverse: bool = False, short: bool = False, large: bool = False):
    setup(ex, initial_limit='0.4')
    ex.transfer('a', 'b', 'USDT', '7760' if large else '9979.9')
    if large:
        ex.credit('b', 'USDT', '200000')
        ex.credit('c', 'USDT', '20000')
    ex.add_spot('ETH-USDT')
    ex.add_swap(ETH, initial_limit='0.4')
    ex.credit('seller', 'ETH', '1')
    ex.place_order('seller', 'ETH-USDT', side='sell', price='100', size='1')
    ex.place_order('buyer', 'ETH-USDT', side='buy', price='100', size='1')
    for symbol in (ETH, SYM) if reverse else (SYM, ETH):
        ex.set_leverage('a', symbol, 50 if large and symbol == SYM else 10)
        size = {SYM: '1100', ETH: '4'}[symbol] if large else '1'
        for owner, side in [('b', 'buy' if short else 'sell'), ('a', 'sell' if short else 'buy')]:
            ex.place_order(owner, symbol, mode='cross', side=side, price='100', size=size)
    check(ex)


def offer(
    ex: Exchange,
    symbol: str,
    amount: str,
    *,
    short: bool = False,
    px: str = '101',
) -> str:
    return ex.place_order(
        'c', symbol, mode='cross', side='sell' if short else 'buy', size=amount, price=px
    ).order_id


def move(ex: Exchange, px: str = '80.4'):
    spot(ex, px)
    spot(ex, px)
    assert all(p.margin_ratio < UNIT for p in ex.positions('a'))


@pytest.mark.parametrize('reverse', [True, False])
@pytest.mark.parametrize('short', [True, False])
@pytest.mark.parametrize('liquid', [ETH, SYM])
def test_deeper_side_first_then_stop_if_safe(reverse: bool, short: bool, liquid: str):
    with Exchange(clock=Clock()) as ex:
        two_markets(ex, reverse=reverse, short=short)
        shallow = ETH if liquid == SYM else SYM
        px = '99' if short else '101'
        deep = offer(ex, liquid, '2', short=short, px=px)
        untouched = offer(ex, shallow, '0.4', short=short, px=px)
        # A much larger resting quote on the wrong side must not affect the choice.
        opposite = offer(ex, shallow, '8', short=not short, px='90' if short else '110')
        move(ex, '119.6' if short else '80.4')
        ex.tick()
        check(ex)
        (closed,) = ex.liquidations('a')
        assert closed.symbol == liquid
        assert closed.filled == UNIT
        (safe,) = ex.positions('a')
        assert safe.symbol == shallow
        assert safe.margin_ratio > UNIT
        assert ex.get_order('c', deep).remaining == UNIT
        assert ex.get_order('c', untouched).remaining == fixed('0.4')
        assert ex.get_order('c', opposite).remaining == 8 * UNIT


def test_empty_side_cannot_block_recovery_or_emit_spurious_liquidations(tmp_path: Path):
    db = tmp_path / 'two.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        two_markets(ex, reverse=True)
        offer(ex, ETH, '2')
        move(ex)
        ex.tick()
        assert [(i.symbol, i.state) for i in ex.liquidations('a')] == [(ETH, 'filled')]
        ex.store.rebuild()
    with Exchange(db, clock=clock) as ex:
        ex.tick()
        assert len(ex.liquidations('a')) == 1
        assert ex.positions('a')[0].symbol == SYM
        check(ex)


def test_incomplete_book_does_not_starve_the_other_underwater_leg():
    with Exchange(clock=Clock()) as ex:
        two_markets(ex)
        offer(ex, ETH, '0.8', px='100')
        offer(ex, SYM, '0.7', px='80.4')
        move(ex)
        ex.tick()
        check(ex)
        assert [(i.symbol, i.filled) for i in ex.liquidations('a')] == [
            (SYM, fixed('0.7')),
            (ETH, fixed('0.8')),
        ]
        ex.tick()
        ex.tick()
        assert len([i for i in ex.liquidations('a') if i.state == 'no_liquidity']) == 2


def test_other_mark_expired_prevents_any_cross_sweep():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        two_markets(ex)
        offer(ex, SYM, '2')
        clock.time += MAX_AGE + 1
        spot(ex, '70')
        ex.tick()
        assert not ex.liquidations('a')
        assert len(ex.positions('a')) == 2
        check(ex)


def test_ranking_changes_after_a_single_tier_step():
    with Exchange(clock=Clock()) as ex:
        two_markets(ex, large=True)
        btc = offer(ex, SYM, '120', px='98.35')
        eth = offer(ex, ETH, '50', px='110')
        spot(ex, '96.7')
        assert all(p.margin_ratio < UNIT for p in ex.positions('a'))
        ex.tick()
        check(ex)
        second, first = ex.liquidations('a')
        assert (first.symbol, first.filled) == (SYM, 100 * UNIT)
        assert (second.symbol, second.filled) == (ETH, 4 * UNIT)
        (left,) = ex.positions('a')
        assert left.symbol == SYM
        assert left.size == 1000 * UNIT
        assert left.margin_ratio > UNIT
        assert ex.get_order('c', btc).remaining == 20 * UNIT
        assert ex.get_order('c', eth).remaining == 46 * UNIT
