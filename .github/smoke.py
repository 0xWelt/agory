"""Smoke-test the installed distribution outside the source tree."""

import json
import os
import re
import runpy
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from websockets.sync.client import ClientConnection, connect

from agory import Exchange
from agory.identity import Identity


if TYPE_CHECKING:
    from collections.abc import Generator

    from examples.local_client import LocalClient


type Row = dict[str, Any]


def get(path: str) -> bytes:
    with urlopen(f'http://127.0.0.1:{port}{path}', timeout=3) as response:
        return response.read()


@contextmanager
def serve(path: Path) -> Generator[None]:
    process = subprocess.Popen([cli, 'serve', '--port', str(port), '--db', str(path)])  # noqa: S603
    try:
        for _ in range(100):
            try:
                health = get('/health')
            except URLError:
                if process.poll() is not None:
                    raise
                time.sleep(0.1)
            else:
                break
        else:
            raise RuntimeError('Agory did not start')
        assert json.loads(health) == {'status': 'ok'}
        yield
    finally:
        process.terminate()
        process.wait(timeout=10)


def check_bundle() -> None:
    html = get('/').decode()
    assert '<title>Agory</title>' in html
    assert b'<svg' in get('/agory.svg')
    assets = re.findall(r'"(/assets/[^"]+)"', html)
    assert assets
    assert all(get(asset) for asset in assets)
    for route in ('/admin', '/keys'):
        assert get(route).decode() == html
    schema = json.loads(get('/openapi.json'))
    assert '/api/v5/account/positions' in schema['paths']
    assert schema['paths']['/api/v5/trade/order']['post']['requestBody']['required']
    for market, symbol in [('SPOT', 'BTC-USDT'), ('SWAP', 'BTC-USDT-SWAP')]:
        listing = json.loads(get('/api/v5/public/instruments?instType=' + market))
        assert listing['data'][0]['instId'] == symbol
    assert json.loads(get('/api/session'))['setup']
    try:
        get('/api/v5/account/balance')
    except HTTPError as exc:
        with exc:
            status = exc.code
            rejection = json.loads(exc.read())
    else:
        raise AssertionError('Unsigned balance request was not rejected with HTTP 401')
    assert status == 401
    assert rejection['code'] == '50103'
    assert rejection['data'] == []


def seed(path: Path) -> tuple[LocalClient, LocalClient]:
    # Only the fixture uses Python internals. Both clients use the installed HTTP/WS server.
    with Exchange.open(path) as ex:
        identity = Identity(ex)
        for name in ('A', 'B'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '1000')
        ex.credit('A', 'BTC', '10')

        def agent(name: str) -> LocalClient:
            key = identity.new_key(name, 'local', trade=True)
            return LocalClient(key['apiKey'], key['secretKey'], key['passphrase'], port=port)

        return agent('A'), agent('B')


def one(client: LocalClient, target: str, body: Row | None = None) -> Row:
    reply = client.request('/api/v5/' + target, body)
    assert reply['code'] == '0'
    (row,) = reply['data']
    if target == 'trade/order' and body is not None:
        assert row['sCode'] == '0'
    return row


def receive(ws: ClientConnection) -> Row:
    return json.loads(ws.recv(timeout=5))


@contextmanager
def orders(client: LocalClient) -> Generator[ClientConnection]:
    with connect(f'ws://127.0.0.1:{port}/ws/v5/private', proxy=None) as ws:
        ws.send(json.dumps(client.login_frame()))
        login = receive(ws)
        assert login['event'] == 'login'
        assert login['code'] == '0'
        arg = {'channel': 'orders', 'instType': 'SPOT'}
        ws.send(json.dumps({'op': 'subscribe', 'args': [arg]}))
        ack = receive(ws)
        assert ack['event'] == 'subscribe'
        assert ack['arg'] == arg
        assert receive(ws)['event'] == 'channel-conn-count'
        yield ws


def trade(a: LocalClient, b: LocalClient, ws: ClientConnection) -> str:
    spot = {'instId': 'BTC-USDT', 'tdMode': 'cash', 'ordType': 'limit', 'px': '100'}
    code = one(a, 'public/instruments?instType=SPOT')['instIdCode']
    assert type(code) is int
    # Discard the submission reply. Recover by client ID without sending a second sell.
    a.request('/api/v5/trade/order', dict(spot, side='sell', sz='10', clOrdId='ask'))
    live = receive(ws)['data'][0]
    ask = one(a, 'trade/order?instId=BTC-USDT&clOrdId=ask')
    assert live['clOrdId'] == ask['clOrdId'] == 'ask'
    assert live['state'] == ask['state'] == 'live'
    assert live['ordId'] == ask['ordId']
    one(b, 'trade/order', dict(spot, side='buy', sz='4'))
    fill = receive(ws)['data'][0]
    assert fill['ordId'] == ask['ordId']
    assert fill['state'] == 'partially_filled'
    assert fill['accFillSz'] == '4'
    coin = one(a, 'account/balance?ccy=BTC')['details'][0]
    assert coin['frozenBal'] == '6'
    assert coin['availBal'] == '0'
    cancel = {'instIdCode': code, 'ordId': ask['ordId']}
    ws.send(json.dumps({'op': 'cancel-order', 'id': 'cancel', 'args': [cancel]}))
    # A command receipt and the matching order update may arrive in either order.
    reply, update = sorted((receive(ws), receive(ws)), key=lambda f: 'op' not in f)
    assert reply['op'] == 'cancel-order'
    assert reply['id'] == 'cancel'
    assert reply['code'] == reply['data'][0]['sCode'] == '0'
    assert reply['data'][0]['ordId'] == update['data'][0]['ordId'] == ask['ordId']
    assert update['data'][0]['state'] == 'canceled'

    swap = {'instId': 'BTC-USDT-SWAP', 'tdMode': 'isolated', 'ordType': 'limit', 'px': '100'}
    one(b, 'trade/order', dict(swap, side='sell', sz='3'))
    one(a, 'trade/order', dict(swap, side='buy', sz='3'))
    one(b, 'trade/order', dict(swap, side='buy', sz='1', px='101', reduceOnly=True))
    close = {'instId': swap['instId'], 'mgnMode': 'isolated', 'clOrdId': 'exit1'}
    receipt = one(a, 'trade/close-position', close)
    assert receipt == {'instId': swap['instId'], 'posSide': 'net', 'clOrdId': 'exit1', 'tag': ''}
    return fill['tradeId']


def reconcile(a: LocalClient, b: LocalClient, trade_id: str) -> tuple[str, str, str]:
    ask = one(a, 'trade/order?instId=BTC-USDT&clOrdId=ask')
    assert ask['state'] == 'canceled'
    assert ask['accFillSz'] == '4'
    fill = one(a, 'trade/fills?instType=SPOT')
    assert fill['tradeId'] == trade_id
    assert fill['ordId'] == ask['ordId']
    assert fill['fillSz'] == '4'
    assert fill['fillPx'] == '100'
    assert fill['fee'] == '0'
    coin = one(a, 'account/balance?ccy=BTC')['details'][0]
    assert coin['availBal'] == '6'
    assert coin['frozenBal'] == '0'
    assert one(b, 'account/balance?ccy=BTC')['details'][0]['availBal'] == '4'
    close = one(a, 'trade/order?instId=BTC-USDT-SWAP&clOrdId=exit1')
    assert close['state'] == 'partially_filled'
    assert close['ordType'] == 'market'
    assert close['px'] == '98'
    assert close['sz'] == '3'
    assert close['cancelSource'] == ''
    assert close['accFillSz'] == '1'
    exit_fill = one(a, 'trade/fills?instType=SWAP&ordId=' + close['ordId'])
    assert exit_fill['fillSz'] == '1'
    assert exit_fill['fillPx'] == '101'
    position = one(a, 'account/positions?instType=SWAP')
    assert position['pos'] == '2'
    assert position['posId']
    assert one(b, 'account/positions?instType=SWAP')['pos'] == '-2'
    assert exit_fill['tradeId']
    assert trade_id
    pending = one(a, 'trade/orders-pending')
    assert pending['ordId'] == close['ordId']
    assert pending['accFillSz'] == '1'
    other = b.request('/api/v5/trade/orders-pending')
    assert other['code'] == '0'
    assert other['data'] == []
    return close['ordId'], exit_fill['tradeId'], position['posId']


cli = str(Path(sys.executable).with_name('agory'))
expected = os.environ.get('VERSION') or version('agory')
assert subprocess.check_output([cli, '--version'], text=True).strip() == expected  # noqa: S603
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
examples = Path(__file__).resolve().parents[1] / 'examples'
if not TYPE_CHECKING:
    LocalClient = runpy.run_path(str(examples / 'local_client.py'))['LocalClient']
with TemporaryDirectory() as directory:
    db = Path(directory) / 'market.sqlite3'
    first, second = seed(db)
    with serve(db):
        check_bundle()
        with orders(first) as private:
            match = trade(first, second, private)
        before_restart = reconcile(first, second, match)
    with serve(db), orders(first) as private:
        private.send('ping')
        assert private.recv(timeout=5) == 'pong'
        assert reconcile(first, second, match) == before_restart
        ref = {'instId': 'BTC-USDT-SWAP', 'ordId': before_restart[0]}
        assert one(first, 'trade/cancel-order', ref)['sCode'] == '0'
        closed = one(first, 'trade/order?instId=BTC-USDT-SWAP&clOrdId=exit1')
        assert closed['state'] == 'canceled'
        assert closed['cancelSource'] == '1'
        assert closed['accFillSz'] == '1'
        for client in (first, second):
            pending = client.request('/api/v5/trade/orders-pending')
            assert pending['code'] == '0'
            assert pending['data'] == []

# Execute with -I, resolving agory from the installed wheel or source distribution.
runpy.run_path(str(examples / 'two_agents.py'), run_name='__main__')
