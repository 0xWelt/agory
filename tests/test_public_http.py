from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from agory.market import PUBLIC_PATHS
from agory.server import create_app


if TYPE_CHECKING:
    from pathlib import Path


def test_market_transport(tmp_path: Path) -> None:
    app = create_app(tmp_path / 'spot.db')
    with TestClient(app) as client:
        assert set(PUBLIC_PATHS) <= client.get('/openapi.json').json()['paths'].keys()
        t = client.get('/api/v5/market/ticker?instId=BTC-USDT').json()
        assert t['data'][0]['last'] == ''
        assert client.get('/api/v5/market/books?instId=BTC-USDT&sz=abc').json()['code'] == '51000'
        assert client.get('/api/v5/market/trades?instId=BAD').json()['code'] == '51001'
        ex = app.state.exchange
        ex.create_account('maker')
        ex.credit('maker', 'BTC', '1')
        ex.place_order('maker', 'BTC-USDT', side='sell', price='100', size='1')
    with TestClient(app) as client:
        book = client.get('/api/v5/market/books?instId=BTC-USDT')
        assert book.headers['Cache-Control'] == 'no-store'
        assert book.json()['data'][0]['asks'] == [['100', '1', '0', '1']]
        assert 'maker' not in book.text
