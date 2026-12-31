from collections import defaultdict
from random import Random
from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, fmt
from agory.ledger import FEES
from agory.models import Balance, fixed, multiply


if TYPE_CHECKING:
    from pathlib import Path

PAIR = 'BTC-USDT'


def setup(ex: Exchange, *, fees: bool = False) -> None:
    ex.add_spot(
        PAIR,
        lot_size='0.01',
        maker_fee='0.0005' if fees else '0',
        taker_fee='0.001' if fees else '0',
    )
    ex.create_account('A')
    ex.create_account('B')
    ex.credit('A', 'BTC', '10')
    ex.credit('B', 'USDT', '1000')


def audit(ex: Exchange) -> None:
    locked: dict[tuple[str, str], int] = defaultdict(int)
    for order in ex.orders():
        market = ex.instrument(order.symbol)
        ccy = market.quote if order.buying else market.base
        assert order.remaining > 0
        assert order.held == (
            multiply(order.price, order.remaining) if order.buying else order.remaining
        )
        locked[order.owner, ccy] += order.held
    totals: dict[str, int] = defaultdict(int)
    for balance in ex.store.records(Balance):
        totals[balance.currency] += balance.total
        assert balance.frozen == locked.pop((balance.owner, balance.currency), 0)
    assert not locked
    assert not any(totals.values())
    book = ex.order_book(PAIR)
    if book['bids'] and book['asks']:
        assert book['bids'][0][0] < book['asks'][0][0]


def test_restart_partial_fill_cancel(tmp_path: Path) -> None:
    path = tmp_path / 'spot.db'
    with Exchange.open(path) as ex:
        setup(ex)
        ask = ex.place_order(
            'A', PAIR, side='sell', price='100', size='10', client_id='abc', command_id='a'
        )
        bid = ex.place_order('B', PAIR, side='buy', price='101', size='4', command_id='b')
        assert ex.get_order('B', bid.order_id).state == 'filled'
        assert ex.get_order('A', client_id='abc').state == 'partially_filled'
        assert ex.balance('B', 'USDT').available == fixed('600')
        assert ex.balance('A', 'BTC').frozen == fixed('6')
        assert ex.trades(PAIR)[0].price == fixed('100')
        assert ex.fills('A')[0].maker
        assert ex.fills('A')[0].trade_id == ex.fills('B')[0].trade_id
        assert len(ex.trades(PAIR)) == 1
        audit(ex)
    with Exchange.open(path) as ex:
        ex.store.rebuild()
        assert ex.place_order('B', PAIR, side='buy', price='101', size='4', command_id='b') == bid
        with pytest.raises(ExchangeError, match='does not exist'):
            ex.cancel_order('B', ask.order_id)
        cancel = ex.cancel_order('A', ask.order_id, command_id='c')
        assert ex.cancel_order('A', ask.order_id, command_id='c') == cancel
        with pytest.raises(ExchangeError, match='completed'):
            ex.cancel_order('A', ask.order_id)
        order = ex.get_order('A', ask.order_id)
        assert (order.state, order.filled, order.held) == ('canceled', fixed('4'), 0)
        assert ex.balance('A', 'BTC').available == fixed('6')
        assert ex.balance('A', 'USDT').available == fixed('400')
        assert ex.balance('B', 'BTC').available == fixed('4')
        audit(ex)


def test_incoming_asset_fee() -> None:
    with Exchange() as ex:
        setup(ex, fees=True)
        ex.place_order('A', PAIR, side='sell', price='100', size='10')
        ex.place_order('B', PAIR, side='buy', price='101', size='4')
        assert ex.balance('A', 'USDT').total == fixed('399.80')
        assert ex.balance('B', 'BTC').total == fixed('3.996')
        assert ex.balance(FEES, 'USDT').total == fixed('0.20')
        assert ex.balance(FEES, 'BTC').total == fixed('0.004')
        audit(ex)


def test_multiple_prices_and_shared_funds() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.place_order('A', PAIR, side='sell', price='100', size='2')
        ex.place_order('A', PAIR, side='sell', price='101', size='3')
        bid = ex.place_order('B', PAIR, side='buy', price='102', size='6')
        assert ex.balance('B', 'USDT').frozen == fixed('102')
        assert ex.balance('B', 'USDT').available == fixed('395')
        with pytest.raises(ExchangeError, match='Insufficient'):
            ex.place_order('B', 'ETH-USDT', side='buy', price='400', size='1')
        ex.cancel_order('B', bid.order_id)
        assert ex.balance('B', 'USDT').available == fixed('497')
        audit(ex)


@pytest.mark.parametrize(
    ('kind', 'expected'),
    [
        ('ioc', 'canceled'),
        ('post_only', 'canceled'),
        ('fok', 'canceled'),
        ('limit', 'partially_filled'),
    ],
)
def test_order_types(kind: str, expected: str) -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('A', PAIR, side='sell', price='100', size='1')
        result = ex.place_order('B', PAIR, side='buy', price='100', size='2', kind=kind)
        order = ex.get_order('B', result.order_id)
        assert order.state == expected
        assert order.filled == (fixed('1') if kind in ('limit', 'ioc') else 0)
        audit(ex)


def test_market_budget() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.place_order('A', PAIR, side='sell', price='100', size='5')
        result = ex.place_order('B', PAIR, side='buy', kind='market', size='411.50')
        bid = ex.get_order('B', result.order_id)
        assert (bid.budget, bid.filled, bid.state) == (fixed('411.50'), fixed('4.11'), 'filled')
        assert ex.balance('B', 'USDT').available == fixed('589')
        with pytest.raises(ExchangeError):
            ex.place_order('B', PAIR, side='buy', kind='market', size='0.50')
        rest = ex.place_order('B', PAIR, side='buy', kind='market', size='500')
        assert ex.get_order('B', rest.order_id).state == 'canceled'
        assert ex.balance('B', 'USDT').available == fixed('500')
        audit(ex)


def test_client_id_and_stp() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.credit('A', 'USDT', '500')
        ask = ex.place_order('A', PAIR, side='sell', price='100', size='2', client_id='one')
        with pytest.raises(ExchangeError, match='already in use'):
            ex.place_order('A', PAIR, side='sell', price='102', size='1', client_id='one')
        ex.place_order('A', PAIR, side='buy', price='101', size='1')
        assert not ex.trades(PAIR)
        assert ex.get_order('A', ask.order_id).reason == 'self_trade'
        ex.place_order('A', PAIR, side='sell', price='102', size='1', client_id='one')
        assert ex.get_order('A', client_id='one').active
        audit(ex)


def test_random_market() -> None:
    rng = Random(43)
    with Exchange() as ex:
        setup(ex, fees=True)
        for _ in range(300):
            who = rng.choice(['A', 'B'])
            active = ex.orders(who)
            if active and rng.random() < 0.3:
                ex.cancel_order(who, rng.choice(active).id)
            else:
                try:
                    ex.place_order(
                        who,
                        PAIR,
                        side=rng.choice(['buy', 'sell']),
                        price=str(rng.randint(98, 102)),
                        size=fmt(rng.randint(1, 60) * 1_000_000),
                        kind=rng.choice(['ioc', 'limit', 'post_only', 'fok']),
                    )
                except ExchangeError as err:
                    if err.code != '51008':
                        raise
            audit(ex)
