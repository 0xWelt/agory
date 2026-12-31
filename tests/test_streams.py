import json
from zlib import crc32

import pytest

from agory import Exchange, ExchangeError
from agory.streams import MarketCursor, market_update

from tests.test_spot import PAIR, setup


def subscription(channel: str) -> dict[str, str]:
    return {'channel': channel, 'instId': PAIR}


def test_depth_recovery():
    with Exchange(clock=lambda: 123) as ex:
        setup(ex)
        arg = subscription('books')
        cursor = MarketCursor()
        ex.place_order('B', PAIR, side='buy', price='9', size='1')
        for i in range(401):
            ex.place_order('A', PAIR, side='sell', price=str(10 + i), size='0.01')
        (snap,) = market_update(ex, arg, cursor)
        assert snap['action'] == 'snapshot'
        row = json.loads(json.dumps(snap))['data'][0]
        assert row['prevSeqId'] == -1
        levels = {v[0]: v for v in row['asks']}
        assert len(levels) == 400
        parts = ['9', '1']
        for price in range(10, 35):
            parts.extend([str(price), '0.01'])
        assert row['checksum'] & 0xFFFFFFFF == crc32(':'.join(parts).encode())
        ex.credit('A', 'BTC', '1')
        assert market_update(ex, arg, cursor) == []
        ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        (frame,) = market_update(ex, arg, cursor)
        assert frame['action'] == 'update'
        delta = frame['data'][0]
        assert delta['prevSeqId'] == row['seqId']
        assert delta['seqId'] > row['seqId']
        assert delta['asks'] == [['10', '0', '0', '0'], ['410', '0.01', '0', '1']]
        assert delta['bids'] == []
        for value in delta['asks']:
            if value[1] == '0':
                del levels[value[0]]
            else:
                levels[value[0]] = value
        fresh = market_update(ex, arg, MarketCursor())[0]['data'][0]
        assert fresh['prevSeqId'] == -1
        assert fresh['checksum'] == delta['checksum']
        assert levels == {v[0]: v for v in fresh['asks']}


@pytest.mark.parametrize(('channel', 'depth'), [('books5', 5), ('bbo-tbt', 1)])
def test_snapshot_depth(channel: str, depth: int):
    with Exchange() as ex:
        setup(ex)
        arg = subscription(channel)
        cursor = MarketCursor()
        assert market_update(ex, arg, cursor)[0]['data'][0]['asks'] == []
        for price in range(1, 7):
            ex.place_order('A', PAIR, side='sell', price=str(price), size='1')
        (frame,) = market_update(ex, arg, cursor)
        assert frame['action'] == 'snapshot'
        assert len(frame['data'][0]['asks']) == depth
        ex.place_order('A', PAIR, side='sell', price='7', size='1')
        assert market_update(ex, arg, cursor) == []


def test_trade_backlog_and_bar_close():
    now = 1704067200000
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        trades = subscription('trades')
        candle = subscription('candle1s')
        tc = MarketCursor()
        cc = MarketCursor()
        assert market_update(ex, candle, cc) == []
        ex.place_order('A', PAIR, side='sell', price='10', size='2')
        ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        assert market_update(ex, trades, tc) == []
        assert market_update(ex, candle, cc)[0]['data'][0][-1] == '0'
        now += 1000
        for _ in range(101):
            ex.place_order('B', PAIR, side='buy', price='10', size='0.01')
        frames = market_update(ex, trades, tc)
        assert [f['data'][0]['tradeId'] for f in frames] == [
            t.id for t in reversed(ex.trades(PAIR, limit=101))
        ]
        assert market_update(ex, trades, tc) == []
        closed, live = market_update(ex, candle, cc)
        assert closed['data'][0][-1] == '1'
        assert live['data'][0][5:] == ['1.01', '10.1', '10.1', '0']
        assert market_update(ex, candle, cc) == []
        now += 1000
        assert market_update(ex, candle, cc)[0]['data'][0][-1] == '1'


def test_snapshots_and_validation():
    now = 1000
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        ticker = subscription('tickers')
        instruments = {'channel': 'instruments', 'instType': 'SPOT'}
        tc = MarketCursor()
        ic = MarketCursor()
        assert market_update(ex, ticker, tc)[0]['data'][0]['last'] == ''
        assert len(market_update(ex, instruments, ic)[0]['data']) == 1
        now += 1000
        assert market_update(ex, ticker, tc) == []
        assert market_update(ex, instruments, ic) == []
        ex.add_spot('ETH-USDT')
        assert len(market_update(ex, instruments, ic)[0]['data']) == 2
        ex.place_order('B', PAIR, side='buy', price='9', size='1')
        assert market_update(ex, ticker, tc)[0]['data'][0]['bidPx'] == '9'
        with pytest.raises(ExchangeError):
            market_update(ex, subscription('books'), tc)
        for arg in (
            {},
            {'channel': 'books'},
            subscription('bad'),
            subscription('candle9m'),
            subscription('instruments'),
            dict(ticker, instId='BAD'),
            dict(ticker, extra='x'),
        ):
            with pytest.raises(ExchangeError):
                market_update(ex, arg, MarketCursor())
