import pytest

from agory import Exchange, ExchangeError
from agory.market import PUBLIC_PATHS, inst_id_code, inst_type, public_data

from tests.test_spot import PAIR, setup


MARKET = '/api/v5/market/'
PARAMS = {'instId': PAIR}


def test_public_metadata():
    with Exchange(clock=lambda: 123) as ex:
        setup(ex)
        seq = ex.store.sequence
        assert len(set(PUBLIC_PATHS)) == 32
        assert public_data(ex, '/api/v5/public/time', {}) == [{'ts': '123'}]
        assert public_data(ex, '/api/v5/system/status', {}) == []
        path = '/api/v5/public/instruments'
        (row,) = public_data(ex, path, {'instType': 'SPOT'})
        assert isinstance(row, dict)
        assert row['instIdCode'] == inst_id_code(PAIR)
        assert row['lotSz'] == row['tickSz'] == row['minSz'] == '0.01'
        assert inst_type('BTC-USDT-SWAP') == 'SWAP'
        assert public_data(ex, path, {'instType': 'SWAP'}) == []
        (ticker,) = public_data(ex, MARKET + 'tickers', {'instType': 'SPOT'})
        assert isinstance(ticker, dict)
        assert ticker['last'] == ticker['bidPx'] == ticker['askPx'] == ''
        assert public_data(ex, MARKET + 'candles', PARAMS) == []
        assert ex.store.sequence == seq


def test_depth_and_ticker():
    with Exchange() as ex:
        setup(ex)
        for price in ('10.01', '10.01', '11'):
            ex.place_order('A', PAIR, side='sell', price=price, size='1')
        ex.place_order('B', PAIR, side='buy', price='10.01', size='0.03')
        (book,) = public_data(ex, MARKET + 'books', PARAMS)
        assert isinstance(book, dict)
        assert book['asks'] == [['10.01', '1.97', '0', '2']]
        (full,) = public_data(ex, MARKET + 'books-full', dict(PARAMS, sz='2'))
        assert isinstance(full, dict)
        assert full['asks'] == [['10.01', '1.97', '2'], ['11', '1', '1']]
        (ticker,) = public_data(ex, MARKET + 'ticker', PARAMS)
        assert isinstance(ticker, dict)
        assert ticker['last'] == ticker['askPx'] == '10.01'
        assert ticker['vol24h'] == '0.03'
        assert ticker['volCcy24h'] == '0.3003'


def test_history_and_bars():
    now = 1704067200000
    with Exchange(clock=lambda: now) as ex:
        setup(ex)
        for price in ('11', '10', '12'):
            ex.place_order('A', PAIR, side='sell', price=price, size='1')
            ex.place_order('B', PAIR, side='buy', price=price, size='1')
            if price == '10':
                now += 60000
        trades = public_data(ex, MARKET + 'trades', PARAMS)
        middle = trades[1]
        assert isinstance(middle, dict)
        path = MARKET + 'history-trades'
        assert public_data(ex, path, dict(PARAMS, after=str(middle['tradeId']))) == trades[2:]
        assert public_data(ex, path, dict(PARAMS, before=str(middle['tradeId']))) == trades[:1]
        assert public_data(ex, path, dict(PARAMS, type='2', after=str(now))) == trades[1:]
        bars = public_data(ex, MARKET + 'candles', PARAMS)
        assert bars == [
            [str(now), '12', '12', '12', '12', '1', '12', '12', '0'],
            [str(now - 60000), '11', '11', '10', '10', '2', '21', '21', '1'],
        ]
        path = MARKET + 'history-candles'
        assert public_data(ex, path, dict(PARAMS, after=str(now))) == bars[1:]
        assert public_data(ex, path, dict(PARAMS, before=str(now - 60000))) == bars[:1]
        for bar in ('1D', '1W', '1M', '3M', '6H', '12H'):
            for suffix, offset in (('', 28800000), ('utc', 0)):
                (row,) = public_data(ex, path, dict(PARAMS, bar=bar + suffix))
                assert isinstance(row, list)
                assert row[0] == str(now - 60000 - (offset if bar != '6H' else offset % 21600000))
        now += 86400001
        (ticker,) = public_data(ex, MARKET + 'ticker', PARAMS)
        assert isinstance(ticker, dict)
        assert ticker['last'] == '12'
        assert ticker['vol24h'] == '0'


@pytest.mark.parametrize(
    ('name', 'params'),
    [
        ('books', {'sz': '401'}),
        ('books-full', {'sz': '5001'}),
        ('trades', {'limit': '0'}),
        ('history-trades', {'limit': '101'}),
        ('candles', {'limit': '301'}),
        ('candles', {'bar': '1s'}),
        ('history-candles', {'bar': '1h'}),
        ('history-trades', {'type': '2', 'before': '1'}),
        ('ticker', {'instId': ''}),
        ('tickers', {}),
        ('bad', {}),
        ('history-candles', {'after': '-1'}),
    ],
)
def test_invalid(name: str, params: dict[str, str]):
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            public_data(ex, MARKET + name, PARAMS | params)
