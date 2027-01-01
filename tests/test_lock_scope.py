"""The wire takes a detached snapshot while admission and validation stay atomic."""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from agory import private
from agory.server import create_app

from tests.test_private_http import LIMIT, ORDER, signed


if TYPE_CHECKING:
    import pytest


def test_deferred_parse_error_priority() -> None:
    app = create_app()
    with TestClient(app) as client:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '10')
        key = app.state.identity.new_key('a', 'rw', trade=True)
        read = app.state.identity.new_key('a', 'ro', trade=False)
        for raw in (b'{', b'{"sz": "1", "sz": "2"}', b'\xff'):
            auth = signed(key, 'POST', ORDER, raw)
            for headers, expected in (
                ({}, '50103'),
                (signed(read, 'POST', ORDER, raw), '50120'),
                (auth | {'expTime': '1'}, '50037'),
                (auth, '51000'),
            ):
                result = client.post(ORDER, content=raw, headers=headers)
                assert result.json()['code'] == expected
        assert not ex.orders()


def test_json_work_releases_store(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '10')
        key = app.state.identity.new_key('a', 'rw', trade=True)
        render, decode = JSONResponse.render, private.decode
        stages = []

        def other_reader() -> None:
            assert ex.store.lock.acquire(timeout=1)
            ex.store.lock.release()

        def encode(response: JSONResponse, content: Any) -> bytes:
            pool.submit(other_reader).result(timeout=2)
            stages.append('encode')
            return render(response, content)

        def parse(raw: bytes) -> Any:
            pool.submit(other_reader).result(timeout=2)
            stages.append('decode')
            return decode(raw)

        monkeypatch.setattr(JSONResponse, 'render', encode)
        monkeypatch.setattr(private, 'decode', parse)
        raw = json.dumps(LIMIT).encode()
        order = client.post(ORDER, content=raw, headers=signed(key, 'POST', ORDER, raw))
        assert order.json()['code'] == '0'
        assert order.headers['Cache-Control'] == 'no-store'
        path = '/api/v5/trade/orders-pending?instType=SPOT'
        orders = client.get(path, headers=signed(key, 'GET', path))
        assert orders.json()['data'][0]['ordId'] == order.json()['data'][0]['ordId']
        book = client.get('/api/v5/market/books?instId=BTC-USDT')
        assert book.json()['data'][0]['asks'][0][0] == '100'
        assert stages == ['decode', 'encode', 'encode', 'encode']
