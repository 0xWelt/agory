"""The public guide must stay aligned with the routes and the local signing example."""

import json
import re
import runpy
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient

from agory.market import PUBLIC_PATHS
from agory.server import create_app
from agory.trading import ACCOUNT, PRIVATE_GET, PRIVATE_POST

from tests.test_ws import PRIVATE


ROOT = Path(__file__).resolve().parents[1]


def test_reference_lists_all_supported_operations_once():
    guide = (ROOT / 'docs' / 'API.md').read_text()
    listed = re.findall(r'^\| `(GET|POST) (/api/v5/[a-z0-9/-]+)` \|', guide, flags=re.MULTILINE)
    expected = {('GET', url) for url in (*PUBLIC_PATHS, *PRIVATE_GET)} | {
        ('POST', url) for url in PRIVATE_POST
    }
    assert len(listed) == len(expected)
    assert set(listed) == expected


def test_local_client_signs_the_actual_request_and_socket_login():
    signer = runpy.run_path(str(ROOT / 'examples' / 'local_client.py'))['LocalClient']
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('reader')
        ex.credit('reader', 'USDT', '99')
        key = app.state.identity.new_key('reader', 'test', trade=False)
        agent = signer(key['apiKey'], key['secretKey'], key['passphrase'])
        connection = Mock()
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{}'
        agent.request.__globals__['HTTPConnection'] = connection
        agent.request(ACCOUNT + 'balance?ccy=USDT')
        connection.assert_called_once_with('127.0.0.1', 8000, timeout=5)
        args, kwargs = connection.return_value.request.call_args
        data = web.request(*args, headers=kwargs['headers'], content=kwargs['body']).json()
        assert data['data'][0]['details'][0]['availBal'] == '99'
        with web.websocket_connect(PRIVATE) as ws:
            ws.send_text(json.dumps(agent.login_frame()))
            assert ws.receive_json()['event'] == 'login'
