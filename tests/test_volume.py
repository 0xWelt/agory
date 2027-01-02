"""Rolling, single-count order-book quote turnover across markets."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.history import DAY
from agory.market import public_data
from agory.models import UNIT, Trade
from agory.moves import transfer
from agory.server import create_app
from agory.swap_prices import MAX_AGE

from tests.test_moves import CHILD, ROOT, prepare
from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


PATH = '/api/v5/market/platform-24-volume'


def verify(ex: Exchange, usd: str, cny: str = ''):
    assert public_data(ex, PATH, {}) == [
        {'volUsd': usd, 'volCny': cny, 'ts': str(ex.store.clock())}
    ]


def test_perpetual_quote_turnover_survives_ticker_units_and_partial_minute_expiry():
    clock = Clock(3 * DAY + 100)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        verify(ex, '0', '0')
        spot(ex)
        verify(ex, '100')
        clock.time += 4
        trade(ex, size='2')
        (ticker,) = public_data(ex, '/api/v5/market/ticker', {'instId': SYM})
        assert isinstance(ticker, dict)
        assert ticker['volCcy24h'] == '2'
        verify(ex, '300')
        clock.time += DAY - 4
        verify(ex, '300')
        clock.time += 1
        verify(ex, '200')
        clock.time += 4
        verify(ex, '0', '0')


def test_no_double_counting_transfers_or_unexecuted_orders():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        leg = prepare(ex, clock)
        verify(ex, '6200')
        transfer(ex, ROOT, '0', CHILD, (leg,), 'transfer')
        ex.place_order('a', SYM, side='buy', mode='cross', price='99.99', size='1')
        verify(ex, '6200')
        ex.store.rebuild()
        verify(ex, '6200')


def test_value_crosses_in_local_currency_or_report_missing_rate():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.add_spot('ETH-BTC')
        ex.credit('seller', 'ETH', '1')
        ex.place_order('seller', 'ETH-BTC', side='sell', size='1', price='0.05')
        ex.place_order('buyer', 'ETH-BTC', side='buy', size='1', price='0.05')
        verify(ex, '105')
        ex.add_spot('CNY-USDT')
        ex.credit('seller', 'CNY', '1')
        ex.place_order('seller', 'CNY-USDT', side='sell', size='1', price='0.2')
        ex.place_order('buyer', 'CNY-USDT', side='buy', size='1', price='0.2')
        verify(ex, '105.2', '526')
        clock.time += MAX_AGE + 1
        verify(ex, '', '')
        spot(ex)
        verify(ex, '205.2')


def test_rolled_back_trade_never_populates_the_shared_ticker():
    with Exchange(clock=Clock()) as ex:
        setup(ex, cold=True)
        verify(ex, '0', '0')
        with pytest.raises(RuntimeError, match='abort'), ex.store.transaction(write=True):
            uid = str(ex.store.sequence + 1)
            ex.store.put(
                uid, Trade(uid, SPOT, ex.store.clock(), 80 * UNIT, UNIT, 'buy'), symbol=SPOT
            )
            verify(ex, '80')
            raise RuntimeError('abort')
        verify(ex, '0', '0')
        spot(ex, '81')
        verify(ex, '81')
        ex.set_market_enabled(SYM, enabled=False)
        ex.set_market_enabled(SPOT, enabled=False)
        verify(ex, '81')
        with pytest.raises(ExchangeError) as err:
            public_data(ex, PATH, {'instId': SYM})
        assert err.value.code == '51000'


def test_unauthenticated_ip_limit():
    app = create_app()
    clock = Clock()
    with TestClient(app) as web:
        app.state.market_limits.clock = clock
        assert web.get(PATH).json()['data'][0]['volUsd'] == '0'
        assert web.get(PATH).json()['code'] == '0'
        assert web.get(PATH).json()['code'] == '50011'
        clock.time += 2000
        assert web.get(PATH).json()['code'] == '0'
