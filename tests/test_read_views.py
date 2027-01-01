"""File-backed projections must never publish uncommitted or mixed revisions."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, private
from agory.book import Order
from agory.market import public_data
from agory.models import Trade, fixed
from agory.server import create_app

from tests.test_private_http import LIMIT, ORDER, signed
from tests.test_ws import BOOK, PUBLIC


if TYPE_CHECKING:
    from pathlib import Path

BOOKS = '/api/v5/market/books?instId=BTC-USDT'
PENDING = '/api/v5/trade/orders-pending?instType=SPOT'


def test_wal_views_are_read_only_and_follow_the_writer_clock(tmp_path: Path) -> None:
    app = create_app(tmp_path / 'market #交易.sqlite3')
    with TestClient(app) as client:
        ex = app.state.exchange
        readers = [app.state.market_reader, app.state.account_reader]
        assert len({ex.store.db, *(r.store.db for r in readers)}) == 3
        for reader in readers:
            with pytest.raises(sqlite3.OperationalError, match='readonly'):
                reader.store.db.execute('DELETE FROM events')
            with pytest.raises(RuntimeError, match='transaction'):
                reader.store.pin()
        clock = ex.store.clock()
        ex.store.clock = lambda: clock
        assert client.get(BOOKS).json()['data'][0]['ts'] == str(clock)
        assert readers[1].store.clock() == clock
    for reader in readers:
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            reader.store.db.execute('SELECT 1')


def test_memory_exchange_uses_one_connection() -> None:
    app = create_app()
    with TestClient(app):
        assert app.state.market_reader is app.state.account_reader is app.state.exchange


def test_public_snapshot_never_sees_a_rolled_back_order(tmp_path: Path) -> None:
    app = create_app(tmp_path / 'orders.db')
    with TestClient(app) as client:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '10')
        transient = Order('999', 'a', 'BTC-USDT', 'sell', 1, 1, 999, 1, 1)
        with pytest.raises(RuntimeError, match='rollback'), ex.store.transaction(write=True):
            ex.store.put('999', transient, owner='a', symbol=transient.symbol)
            assert client.get(BOOKS).json()['data'][0]['asks'] == []
            raise RuntimeError('rollback')
        with client.websocket_connect(PUBLIC) as ws:
            ws.send_json({'op': 'subscribe', 'args': [BOOK]})
            assert ws.receive_json()['event'] == 'subscribe'
            assert ws.receive_json()['data'][0]['asks'] == []
            ex.place_order('a', 'BTC-USDT', side='sell', price='25', size='1')
            assert ws.receive_json()['data'][0]['asks'][0][:2] == ['25', '1']
        assert client.get(BOOKS).json()['data'][0]['asks'][0][:2] == ['25', '1']


def test_signed_snapshot_stays_pinned_while_an_order_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(tmp_path / 'account.db')
    entered = threading.Event()
    release = threading.Event()
    original = private.private_data

    def read(*args, **kwargs) -> Any:
        entered.set()
        assert release.wait(4)
        return original(*args, **kwargs)

    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        ex = app.state.exchange
        ex.create_account('a')
        ex.credit('a', 'BTC', '10')
        key = app.state.identity.new_key('a', 'rw', trade=True)
        monkeypatch.setattr(private, 'private_data', read)
        pending = pool.submit(client.get, PENDING, headers=signed(key, 'GET', PENDING))
        try:
            assert entered.wait(3)
            raw = json.dumps(LIMIT).encode()
            order = client.post(ORDER, content=raw, headers=signed(key, 'POST', ORDER, raw))
            assert order.json()['code'] == '0'
        finally:
            release.set()
        assert pending.result().json()['data'] == []
        live = client.get(PENDING, headers=signed(key, 'GET', PENDING)).json()['data']
        assert live[0]['ordId'] == order.json()['data'][0]['ordId']
        app.state.identity.revoke('a', key['apiKey'])
        assert client.get(PENDING, headers=signed(key, 'GET', PENDING)).json()['code'] == '50119'


def test_recent_page_is_bounded_detached_and_revision_scoped() -> None:
    pair = 'BTC-USDT'
    path = '/api/v5/market/trades'

    with Exchange() as ex:
        ex.add_spot(pair)

        def read(limit: int) -> list[str]:
            rows = public_data(ex, path, {'instId': pair, 'limit': str(limit)})
            return [str(row['px']) for row in rows if isinstance(row, dict)]

        def emit(price: str) -> None:
            key = str(ex.store.sequence + 1)
            trade = Trade(key, pair, ex.store.clock(), fixed(price), fixed('1'), 'buy')
            ex.store.put(key, trade, symbol=pair)

        assert not read(1)
        with ex.store.transaction(write=True):
            emit('101')
            emit('102')
        assert read(1) == ['102']
        assert read(20) == ['102', '101']
        page = ex.recent[pair]
        result = public_data(ex, path, {'instId': pair})
        assert isinstance(result[0], dict)
        result[0]['px'] = '0'
        assert read(1) == ['102']
        assert ex.recent[pair].rows == page.rows
        ex.create_account('other')
        current = ex.recent[pair]
        assert read(2) == ['102', '101']
        assert ex.recent[pair] is current
        with pytest.raises(RuntimeError, match='abort'), ex.store.transaction(write=True):
            emit('103')
            assert read(1) == ['103']
            raise RuntimeError('abort')
        assert read(1) == ['102']
        with ex.store.transaction(write=True):
            emit('104')
        assert read(2) == ['104', '102']
        assert len(ex.recent) == 1
        assert len(ex.recent[pair].rows) == 2
