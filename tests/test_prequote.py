"""Crossed spot books are displayed, reserved and opened without double settlement."""

import sqlite3
from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, PreQuote, account_mode, caa, fmt
from agory.market import public_data
from agory.models import OPEN_WINDOW, Balance, fixed
from agory.risk import RiskDriver
from agory.streams import MarketCursor, market_update
from agory.trading import private_data, trade_request

from tests.test_bands import ORDER
from tests.test_swap import Clock


if TYPE_CHECKING:
    from pathlib import Path

SYMBOL = 'LIST-USDT'
END = 61000
INSTRUMENTS = '/api/v5/public/instruments'
ARGS = {'instType': 'SPOT', 'instId': SYMBOL}
ARG = {'instId': SYMBOL}


def listed(ex: Exchange, *, fees: bool = False):
    ex.add_spot(
        SYMBOL,
        pre_quote=PreQuote(END, '110', '85'),
        maker_fee='0.001' if fees else '0',
        taker_fee='0.002' if fees else '0',
    )
    for owner in ('a', 'b', 'c'):
        ex.create_account(owner)
        ex.credit(owner, 'USDT', '80000')
        ex.credit(owner, 'LIST', '400')


def buy(ex: Exchange, px: str = '100', qty: str = '1', owner: str = 'a') -> str:
    return ex.place_order(owner, SYMBOL, price=px, side='buy', size=qty).order_id


def sell(ex: Exchange, px: str = '95', qty: str = '1', owner: str = 'b') -> str:
    return ex.place_order(owner, SYMBOL, price=px, side='sell', size=qty).order_id


def audit(ex: Exchange):
    for ccy in ('USDT', 'LIST'):
        balances = [b for b in ex.store.records(Balance) if b.currency == ccy]
        assert sum(b.total for b in balances) == 0
        for b in balances:
            if not b.owner.startswith('@'):
                assert b.frozen == sum(
                    o.held for o in ex.orders(b.owner) if o.buying == (ccy == 'USDT')
                )


def info(ex: Exchange) -> dict[str, object]:
    (row,) = public_data(ex, INSTRUMENTS, ARGS)
    assert isinstance(row, dict)
    return row


def test_prequote_discovery_and_visible_crossed_book_through_restart(tmp_path: Path):
    db = tmp_path / 'opening.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        listed(ex)
        row = info(ex)
        assert (
            row['state'],
            row['openType'],
            row['listTime'],
            row['contTdSwTime'],
            row['auctionEndTime'],
        ) == ('live', 'pre_quote', '1000', str(END), '')
        assert (
            private_data(ex, 'a', '/api/v5/account/instruments', ARGS)[0]['openType'] == 'pre_quote'
        )
        ask = sell(ex, '98', '1')
        best = sell(ex, '95', '2', 'c')
        bid = buy(ex, '105', '2.5')
        assert not ex.trades(SYMBOL)
        assert not ex.fills('a')
        assert ex.balance('a', 'USDT').frozen == fixed('262.5')
        assert ex.balance('c', 'LIST').frozen == fixed('2')
        arg = {'channel': 'tickers', **ARG}
        ticker = market_update(ex, arg, MarketCursor())[0]['data'][0]
        assert (ticker['bidPx'], ticker['askPx'], ticker['last']) == ('105', '95', '')
        book = market_update(ex, {'channel': 'books', **ARG}, MarketCursor())[0]['data'][0]
        assert book['asks'][0][:2] == ['95', '2']
        assert book['bids'][0][:2] == ['105', '2.5']
        clock.time = END - 1
        driver = RiskDriver(ex)
        driver.step()
        assert driver.due == END
        assert not ex.trades(SYMBOL)
        ex.store.rebuild()
        audit(ex)
    with Exchange(db, clock=clock) as ex:
        clock.time = END
        RiskDriver(ex).step()
        assert [(fmt(t.price), fmt(t.size)) for t in reversed(ex.trades(SYMBOL))] == [
            ('95', '2'),
            ('98', '0.5'),
        ]
        assert ex.get_order('b', ask).remaining == fixed('0.5')
        assert ex.get_order('c', best).state == 'filled'
        assert ex.get_order('a', bid).state == 'filled'
        assert ex.balance('a', 'USDT').available == fixed('79761')
        assert info(ex)['maxLmtAmt'] == info(ex)['maxMktAmt'] == '10000'
        assert ex.store.next_opening == END + OPEN_WINDOW
        ex.tick()
        ex.store.rebuild()
        audit(ex)
    with Exchange(db, clock=clock) as ex:
        clock.time = END + OPEN_WINDOW
        ex.tick()
        assert info(ex)['maxLmtAmt'] == ''
        assert not ex.store.next_opening
        assert len(ex.trades(SYMBOL)) == 2
        audit(ex)


def test_cancel_modify_and_stp_follow_time_priority():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        old = buy(ex)
        second = buy(ex, owner='c')
        ex.amend_order('a', old, size='2')
        withdrawn = sell(ex)
        ex.cancel_order('b', withdrawn)
        sell(ex)
        assert not ex.fills('b')
        clock.time = END
        ex.tick()
        assert ex.get_order('c', second).state == 'filled'
        assert ex.get_order('a', old).remaining == fixed('2')
        assert ex.trades(SYMBOL)[0].price == fixed('100')
        audit(ex)
    clock.time = 1000
    with Exchange(clock=clock) as ex:
        listed(ex)
        own = buy(ex)
        sell(ex, owner='a')
        clock.time = END
        ex.tick()
        assert ex.get_order('a', own).reason == 'self_trade'
        assert not ex.fills('a')
        audit(ex)


def test_new_cash_orders_cannot_jump_the_opening_or_its_amount_guard():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        ex.set_order_amounts(SYMBOL, limit='20000', market='3000')
        left = sell(ex, '100', '110')
        bid = buy(ex, '100', '110')
        clock.time = END
        with pytest.raises(ExchangeError) as err:
            ex.cancel_order('b', left)
        assert err.value.code == '51400'
        assert ex.get_order('a', bid).state == 'filled'
        assert info(ex)['maxMktAmt'] == '3000'
        with pytest.raises(ExchangeError) as err:
            buy(ex, '100', '100.000001')
        assert err.value.code == '51185'
        buy(ex, '100', '100')
        clock.time += OPEN_WINDOW
        buy(ex, '100', '110')
        assert info(ex)['maxLmtAmt'] == '20000'
        audit(ex)


def test_price_limits_and_order_types_before_switch():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        (band,) = public_data(ex, '/api/v5/public/price-limit', ARG)
        assert isinstance(band, dict)
        assert (band['enabled'], band['buyLmt'], band['sellLmt']) == (True, '110', '85')
        for kind in ['post_only', 'ioc', 'fok', 'market']:
            body = {'instId': SYMBOL, 'tdMode': 'cash', 'ordType': kind, 'side': 'buy', 'sz': '1'}
            if kind != 'market':
                body['px'] = '95'
            assert trade_request(ex, 'a', ORDER, body)['data'][0]['sCode'] == '51196'
        for side, px in [('buy', '110.01'), ('sell', '84.99')]:
            with pytest.raises(ExchangeError) as rejected:
                ex.place_order('a', SYMBOL, side=side, price=px, size='1')
            assert rejected.value.code == '51006'
        assert not ex.orders()
        buy(ex, '110')
        sell(ex, '85')
        assert not ex.trades(SYMBOL)
        clock.time = END
        ex.tick()
        assert not ex.orders()
        sell(ex, '100')
        ex.place_order('a', SYMBOL, side='buy', kind='market', size='100')
        assert len(ex.trades(SYMBOL)) == 2
        audit(ex)


@pytest.mark.parametrize('offer_first', [False, True])
def test_partial_quote_fee_reserve_follows_actual_role(offer_first: bool):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex, fees=True)
        account_mode.switch(ex, 'a', {'acctLv': '1'})
        account_mode.set_fee_type(ex, 'a', {'feeType': '1'})
        if offer_first:
            sell(ex, '90')
        oid = buy(ex, '100', '3')
        if not offer_first:
            sell(ex, '90')
        assert ex.balance('a', 'USDT').frozen == fixed('300.6')
        clock.time = END
        ex.tick()
        assert ex.get_order('a', oid).fee == fixed('0.18' if offer_first else '0.1')
        assert ex.balance('a', 'USDT').frozen == fixed('200.2')
        ex.cancel_order('a', oid)
        assert ex.balance('a', 'USDT').available == fixed('79909.82' if offer_first else '79899.9')
        audit(ex)


def test_delayed_driver_preserves_prior_countdown_and_skips_elapsed_guard():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        bid = buy(ex)
        sell(ex)
        caa.configure(ex, 'a', {'timeOut': '10'})
        clock.time = END + OPEN_WINDOW + 1
        ex.tick()
        assert ex.get_order('a', bid).reason == 'cancel_all_after'
        assert not ex.trades(SYMBOL)
        assert not ex.store.next_opening
        assert not info(ex)['maxLmtAmt']
        audit(ex)


@pytest.mark.parametrize(
    ('end', 'hi', 'lo'), [(1000, '100', '99'), (END, '90', '100'), (END, '110.001', '90')]
)
def test_invalid_schedule_is_not_published(end: int, hi: str, lo: str):
    with Exchange(clock=Clock()) as ex:
        with pytest.raises(ValueError, match='future USDT'):
            ex.add_spot(SYMBOL, pre_quote=PreQuote(end, hi, lo))
        assert ex.store.sequence == 0
        assert not ex.store.next_opening


def test_opening_rollback_and_late_batch_cannot_execute_twice():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        sell(ex, '97')
        sell(ex, '98', owner='c')
        old = buy(ex, qty='2')
        before = ex.store.sequence
        clock.time = END
        ex.store.db.execute("""
            CREATE TEMP TRIGGER abort_second BEFORE INSERT ON events
            WHEN NEW.kind='Trade' AND json_extract(NEW.payload,'$.price')=9800000000
            BEGIN SELECT RAISE(ABORT,'second trade'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match='second trade'):
            ex.tick()
        ex.store.db.execute('DROP TRIGGER abort_second')
        assert ex.store.next_opening == END
        assert ex.store.sequence == before
        assert ex.instrument(SYMBOL).collecting
        assert len(ex.orders()) == 3
        assert not ex.trades(SYMBOL)
        audit(ex)
        with pytest.raises(RuntimeError, match='outer rollback'), ex.store.order_group():
            buy(ex)
            assert len(ex.trades(SYMBOL)) == 2
            raise RuntimeError('outer rollback')
        assert ex.store.next_opening == END
        assert ex.store.sequence == before
        with ex.store.order_group():
            with pytest.raises(ExchangeError) as denied:
                ex.amend_order('a', old, price='101')
            assert denied.value.code == '51503'
            buy(ex)
            sell(ex)
        assert [fmt(t.price) for t in ex.trades(SYMBOL)] == ['100', '98', '97']
        assert ex.store.next_opening == END + OPEN_WINDOW
        audit(ex)


def test_multiple_listings_leave_earlier_limits_and_later_quotes_independent():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        ex.add_spot('SECOND-USDT', pre_quote=PreQuote(END + 1000, '11', '9'))
        listed(ex)
        sell(ex)
        buy(ex)
        ex.credit('a', 'SECOND', '1')
        ex.place_order('a', 'SECOND-USDT', side='sell', price='10', size='1')
        ex.place_order('b', 'SECOND-USDT', side='buy', price='10', size='1')
        clock.time = END
        ex.tick()
        assert len(ex.trades(SYMBOL)) == 1
        assert not ex.trades('SECOND-USDT')
        assert ex.store.next_opening == END + 1000
        clock.time += 1000
        ex.tick()
        assert len(ex.trades('SECOND-USDT')) == 1
        assert ex.store.next_opening == END + OPEN_WINDOW
        clock.time = END + OPEN_WINDOW
        ex.tick()
        assert ex.store.next_opening == END + OPEN_WINDOW + 1000
        clock.time += 1000
        ex.tick()
        assert ex.store.next_opening is None
        audit(ex)


def test_opening_reuses_spot_price_protection_before_touching_makers():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        listed(ex)
        low = sell(ex, '90')
        high = sell(ex, '105', owner='c')
        oid = buy(ex, '110', '2')
        clock.time = END
        ex.tick()
        assert ex.get_order('a', oid).reason == 'price_protection'
        assert not ex.balance('a', 'USDT').frozen
        assert ex.get_order('b', low).remaining == fixed('1')
        assert ex.get_order('c', high).remaining == fixed('1')
        assert not ex.trades(SYMBOL)
        audit(ex)
