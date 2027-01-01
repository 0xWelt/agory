"""Smoke-test the installed distribution outside the source tree."""

import json
import os
import re
import runpy
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def get(path: str) -> bytes:
    with urlopen(f'http://127.0.0.1:{port}{path}', timeout=3) as response:
        return response.read()


cli = str(Path(sys.executable).with_name('agory'))
expected = os.environ.get('VERSION') or version('agory')
assert subprocess.check_output([cli, '--version'], text=True).strip() == expected  # noqa: S603
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
process = subprocess.Popen([cli, 'serve', '--port', str(port), '--db', ':memory:'])  # noqa: S603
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
finally:
    process.terminate()
    process.wait(timeout=10)

# Execute with -I, resolving agory from the installed wheel or source distribution.
demo = Path(__file__).resolve().parents[1] / 'examples' / 'two_agents.py'
runpy.run_path(str(demo), run_name='__main__')
