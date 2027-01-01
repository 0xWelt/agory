"""Business-channel periods and public push timers under a controllable exchange clock."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.market import public_data
from agory.server import create_app
from agory.streams import MarketCursor, market_update
from agory.ws import Subscription

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


# Explicit channel lists in the OKX candle, index-candle and mark-price-candle
# tables. The 2022-12-28 change log retires 1Yutc despite a residual EN example.
BARS = '1m 3m 5m 15m 30m 1H 2H 4H 6H 12H 1D 2D 3D 5D 1W 1M 3M 6Hutc 12Hutc 1Dutc 2Dutc 3Dutc 5Dutc 1Wutc 1Mutc 3Mutc'


@pytest.mark.parametrize(('prefix', 'symbol'), [('', SPOT), ('index-', SPOT), ('mark-price-', SYM)])
def test_business_candle_intervals_are_not_rest_history(prefix: str, symbol: str) -> None:
    clock = Clock(1704067200000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        for bar in BARS.split() + ([] if prefix else ['1s']):
            arg = {'channel': prefix + 'candle' + bar, 'instId': symbol}
            (frame,) = market_update(ex, arg, MarketCursor())
            row = frame['data'][0]
            assert len(row) == (6 if prefix else 9)
            assert row[1:5] == ['100'] * 4
            assert row[-1] == '0'
            if bar == '1Dutc':
                assert int(row[0]) == clock.time
            if bar == '1D':
                assert int(row[0]) == clock.time - 28800000
        for invalid in ['1Yutc', '6Mutc', '1Hutc', '5d', ''] + (['1s'] if prefix else []):
            with pytest.raises(ExchangeError):
                market_update(
                    ex, {'channel': prefix + 'candle' + invalid, 'instId': symbol}, MarketCursor()
                )
        for kind in ('', 'history-'):
            with pytest.raises(ExchangeError):
                public_data(
                    ex,
                    '/api/v5/market/' + kind + prefix + 'candles',
                    {'instId': symbol, 'bar': '5Dutc'},
                )


def test_business_candle_omits_duplicate_and_closes_before_successor() -> None:
    clock = Clock(1704067200000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': 'mark-price-candle3Mutc', 'instId': SYM})
        assert sub.read(ex, '')[0]['data'][0][-1] == '0'
        assert not sub.read(ex, '')
        clock.time = 1711929600000
        spot(ex)
        closed, opened = sub.read(ex, '')
        assert closed['data'][0][-1] == '1'
        assert opened['data'][0][-1] == '0'
        assert opened['data'][0][0] == str(clock.time)
        assert not sub.read(ex, '')


@pytest.mark.parametrize(
    ('channel', 'symbol', 'period'),
    [('mark-price', SYM, 10000), ('index-tickers', SPOT, 60000), ('funding-rate', SYM, 30000)],
)
def test_quiet_reference_heartbeats(channel: str, symbol: str, period: int) -> None:
    clock = Clock(1005)
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': channel, 'instId': symbol})
        (first,) = sub.read(ex, '')
        clock.time += period - 1
        assert not sub.read(ex, '')
        clock.time += 1
        (heartbeat,) = sub.read(ex, '')
        assert heartbeat['arg'] == first['arg']
        assert set(heartbeat['data'][0]) == set(first['data'][0])
        assert not sub.read(ex, '')


def test_invalid_channel_product_or_period_does_not_expose_rest_error_codes() -> None:
    with TestClient(create_app()) as client, client.websocket_connect('/ws/v5/business') as ws:
        for channel, symbol in [
            ('mark-price-candle1m', SPOT),
            ('index-candle1s', SPOT),
            ('candle1m', 'BAD'),
            ('candle6M', SPOT),
        ]:
            ws.send_json(
                {'id': 'bad', 'op': 'subscribe', 'args': [{'channel': channel, 'instId': symbol}]}
            )
            event = ws.receive_json()
            assert event['id'] == 'bad'
            assert event['code'] == '60018'
            assert event['event'] == 'error'
        ws.send_text('ping')
        assert ws.receive_text() == 'pong'


def test_market_change_pacing_preserves_first_eligible_update() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': 'open-interest', 'instId': SYM})
        assert sub.read(ex, '')[0]['data'][0]['oi'] == '0'
        trade(ex)
        clock.time += 2999
        assert not sub.read(ex, '')
        clock.time += 1
        assert sub.read(ex, '')[0]['data'][0]['oi'] == '1'
        clock.time += 3000
        assert not sub.read(ex, '')


@pytest.mark.parametrize(
    ('channel', 'period'), [('books', 100), ('books5', 100), ('bbo-tbt', 10), ('tickers', 100)]
)
def test_fast_clients_cannot_bypass_depth_and_ticker_period(channel: str, period: int) -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': channel, 'instId': SPOT})
        assert sub.read(ex, '')
        ex.place_order('seller', SPOT, side='sell', price='118', size='1')
        clock.time += period - 1
        assert not sub.read(ex, '')
        clock.time += 1
        (frame,) = sub.read(ex, '')
        row = frame['data'][0]
        assert (row['askPx'] if channel == 'tickers' else row['asks'][0][0]) == '118'


@pytest.mark.parametrize(
    ('channel', 'symbol', 'period'),
    [('index-tickers', SPOT, 100), ('mark-price', SYM, 200), ('candle1m', SPOT, 1000)],
)
def test_changed_reference_or_bar_cannot_skip_push_period(
    channel: str, symbol: str, period: int
) -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': channel, 'instId': symbol})
        assert sub.read(ex, '')
        spot(ex, '104')
        clock.time += period - 1
        assert not sub.read(ex, '')
        clock.time += 1
        (frame,) = sub.read(ex, '')
        row = frame['data'][0]
        if channel == 'candle1m':
            assert row[4] == '104'
        else:
            assert row.get('markPx', row.get('idxPx')) == '102'
