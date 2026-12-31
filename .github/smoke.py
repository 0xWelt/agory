"""Smoke-test the installed distribution outside the source tree."""

import json
import os
import re
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from urllib.error import URLError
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
finally:
    process.terminate()
    process.wait(timeout=10)
