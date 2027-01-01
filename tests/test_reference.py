"""Check the HTTP descriptions against an external reference and exercise real wire bytes."""

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.routing import WebSocketRoute

from agory.server import create_app
from agory.ws import OPS

from tests.okx import EXPIRING, REST, WS, check_row, fields, required
from tests.test_private_http import signed


if TYPE_CHECKING:
    from tests.okx import Row


def test_reference_inventory() -> None:
    app = create_app()
    declared = {
        method.upper() + ' ' + path
        for path, ops in app.openapi()['paths'].items()
        if path.startswith('/api/v5/')
        for method in ops
    }
    assert declared == REST.keys()
    assert OPS.keys() == {key.split()[-1] for key in WS if ' op ' in key}
    assert {route.path for route in app.routes if isinstance(route, WebSocketRoute)} == {
        s.split()[0] for s in WS
    }
    for group, prefix in ((REST, 'R'), (WS, 'W')):
        assert {entry['id'] for entry in group.values()} == {
            f'{prefix}{i:02}' for i in range(1, len(group) + 1)
        }
        for entry in group.values():
            assert entry['reference']
            assert fields(entry['data'])
            fields(entry['params'])


def test_wrong_method_on_a_known_path() -> None:
    # https://www.okx.com/docs-v5/en/#error-code-rest-api-public (50115)
    methods: dict[str, set[str]] = {}
    for operation in REST:
        method, path = operation.split()
        methods.setdefault(path, set()).add(method)
    app = create_app()
    with TestClient(app) as web:
        seq = app.state.exchange.store.sequence
        for path, allowed in methods.items():
            for method in sorted({'GET', 'POST', 'DELETE', 'PATCH', 'PUT', 'HEAD'} - allowed):
                rejected = web.request(method, path)
                assert rejected.status_code == 405, (method, path)
                if method == 'HEAD':
                    assert not rejected.content
                else:
                    assert rejected.json() == {
                        'code': '50115',
                        'msg': 'Invalid request method.',
                        'data': [],
                    }
                assert set(rejected.headers['Allow'].split(', ')) == allowed
        assert app.state.exchange.store.sequence == seq
        assert web.get('/api/v5/no-such-route').status_code == 404
        assert 'detail' in web.delete('/health').json()


@pytest.fixture(scope='module')
def spec() -> dict[str, Any]:
    return create_app().openapi()


@pytest.mark.parametrize('operation', REST)
def test_declared_fields(operation: str, spec: dict[str, Any]) -> None:
    case = REST[operation]
    key = case['id']
    method, path = operation.split()
    api = spec['paths'][path][method.lower()]
    params = api.get('parameters', [])
    headers = {p['name'] for p in params if p['in'] == 'header'}
    if method == 'POST':
        body = api['requestBody']['content']['application/json']['schema']
        body = body.get('items', body)
        inputs = set(body['properties'])
        mandatory = set(body.get('required', []))
        expected = {'expTime'} if path.split('/')[-1] in EXPIRING else set()
        assert headers == expected
    else:
        assert not headers
        inputs = {p['name'] for p in params}
        mandatory = {p['name'] for p in params if p['required']}
    assert inputs <= fields(case['params']).keys(), key
    assert required(case['params']) <= mandatory
    result = api['responses']['200']['content']['application/json']['schema']
    row = result['properties']['data']['items']
    if '$ref' in row:
        row = spec['components']['schemas'][row['$ref'].split('/')[-1]]
    if row['type'] == 'array':
        assert row['minItems'] == row['maxItems'] == len(fields(case['data']))
    else:
        delta = row['properties'].keys() - fields(case['data']).keys()
        assert not delta, (key, delta)


SPOT = 'BTC-USDT'
SWAP = 'BTC-USDT-SWAP'
_ORDER_BODY = {
    'instId': SPOT,
    'tdMode': 'cash',
    'side': 'sell',
    'ordType': 'limit',
    'px': '101',
    'sz': '2',
}


class Wire:
    def __init__(self, web: TestClient, creds: dict[str, str]) -> None:
        self.web = web
        self.schema = web.get('/openapi.json').json()
        self.creds = creds
        self.seen: set[str] = set()

    def send(self, name: str, payload: Any = None, *, post: bool = False) -> Row:
        method = 'POST' if post else 'GET'
        path = '/api/v5/' + name
        case = REST[method + ' ' + path]
        key = case['id']
        target = path + ('?' + urlencode(payload) if payload and not post else '')
        body = json.dumps(payload, separators=(',', ':')).encode() if post else b''
        headers = (
            signed(self.creds, method, target, body)
            if name.startswith(('trade/', 'account/'))
            else {}
        )
        res = self.web.request(method, target, content=body, headers=headers)
        reply = res.json()
        assert res.status_code == 200, key
        assert reply['code'] == '0', (key, reply)
        assert reply['msg'] == ''
        timed = post and name.startswith('trade/') and name != 'trade/close-position'
        assert set(reply) == (
            {'code', 'msg', 'data', 'inTime', 'outTime'} if timed else {'code', 'msg', 'data'}
        )
        if timed:
            assert 10**15 <= int(reply['inTime']) <= int(reply['outTime']) < 10**16
        data = reply['data']
        assert isinstance(data, list)
        assert data or name == 'system/status', name
        descriptor = self.schema['paths'][path][method.lower()]['responses']['200']['content'][
            'application/json'
        ]['schema']['properties']['data']['items']
        if '$ref' in descriptor:
            descriptor = self.schema['components']['schemas'][descriptor['$ref'].split('/')[-1]]
        extra = set()
        for row in data:
            if name.endswith('candles'):
                assert len(row) == len(fields(case['data']))
                assert all(isinstance(v, str) for v in row)
                assert len(row[0]) == 13
                assert row[0].isdigit()
                assert row[-1] in ('0', '1')
            else:
                assert row.keys() <= descriptor['properties'].keys(), (
                    key,
                    row.keys() - descriptor['properties'].keys(),
                )
                extra.update(check_row(case, row))
        assert not extra, (key, sorted(extra))
        self.seen.add(key)
        return data[0] if data and isinstance(data[0], dict) else {}


def _spot_orders(wire: Wire) -> None:
    send = wire.send
    for suffix in ('order', 'batch-orders'):

        def action(prefix: str, arg: Row, suffix: str = suffix) -> Row:
            ack = send(
                'trade/' + prefix + suffix,
                [arg] if suffix == 'batch-orders' else arg,
                post=True,
            )
            assert ack['sCode'] == '0'
            assert ack['ordId'].isdigit()
            assert len(ack['ts']) == 13
            return ack

        order_id = action('', _ORDER_BODY)['ordId']
        identity = {'instId': SPOT, 'ordId': order_id}
        assert action('amend-', identity | {'newSz': '1'})['ordId'] == order_id
        assert action('cancel-', identity)['ordId'] == order_id


def test_signed_rest_examples() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.create_account('other')
        ex.credit('maker', 'BTC', '40')
        for name in ('maker', 'other'):
            ex.credit(name, 'USDT', '10000')
        creds = app.state.identity.new_key('maker', 'wire', trade=True)
        wire = Wire(web, creds)
        send = wire.send
        _spot_orders(wire)
        send('account/set-position-mode', {'posMode': 'net_mode'}, post=True)
        isolated = {'instId': SWAP, 'mgnMode': 'isolated'}
        send('account/set-leverage', isolated | {'lever': '5'}, post=True)
        ex.place_order('maker', SPOT, side='sell', price='100', size='1')
        ex.place_order('other', SPOT, side='buy', price='100', size='1')
        for i in range(2):
            ex.place_order('maker', SWAP, side='buy', mode='isolated', size='1', price='100')
            ex.place_order('other', SWAP, side='sell', mode='cross', size='1', price='100')
            if not i:
                send(
                    'account/position/margin-balance',
                    {'instId': SWAP, 'posSide': 'net', 'type': 'add', 'amt': '10'},
                    post=True,
                )
                ex.place_order(
                    'other', SWAP, side='buy', mode='cross', size='1', price='101', reduce_only=True
                )
                send('trade/close-position', isolated | {'posSide': 'net'}, post=True)
                assert not ex.positions('maker')
        live = ex.place_order('maker', SPOT, side='sell', price='102', size='1').order_id
        values = {'instId': SWAP, 'instType': 'SWAP', 'mgnMode': 'isolated', 'tdMode': 'isolated'}
        for operation, case in REST.items():
            if not operation.startswith('GET '):
                continue
            endpoint = operation.removeprefix('GET /api/v5/')
            if endpoint == 'public/funding-rate-history':
                continue
            query = {k: values[k] for k in required(case['params'])}
            if 'index-' in endpoint:
                query['instId'] = SPOT
            if endpoint == 'trade/order':
                query.update(instId=SPOT, ordId=live)
            if endpoint == 'account/leverage-info':
                query.update(instId=SWAP)
            if endpoint.startswith(('trade/orders-history', 'trade/fills-history')):
                query.update(instType='SPOT')
            send(endpoint, query)
        with ex.store.lock:
            clock = ex.store.clock
            due = ex.swap_status(SWAP).next_funding_time
            try:
                ex.create_account('buyer')
                ex.credit('buyer', 'USDT', '200')
                ex.store.clock = lambda: due
                ex.place_order('maker', SPOT, side='sell', price='100', size='1')
                ex.place_order('buyer', SPOT, side='buy', price='100', size='1')
                ex.tick()
            finally:
                ex.store.clock = clock
        send('public/funding-rate-history', {'instId': SWAP})
        assert wire.seen == {case['id'] for case in REST.values()}


# /#error-code-rest-api-public, including the HTTP status, not just the JSON body.
@pytest.mark.parametrize(
    ('header', 'value', 'code'),
    [
        ('OK-ACCESS-TIMESTAMP', 'invalid', '50112'),
        ('OK-ACCESS-TIMESTAMP', '2020-01-01T00:00:00.000Z', '50102'),
        ('OK-ACCESS-PASSPHRASE', 'wrong', '50105'),
        ('OK-ACCESS-SIGN', 'wrong', '50113'),
    ],
)
def test_auth_errors(header: str, value: str, code: str) -> None:
    app = create_app()
    with TestClient(app) as web:
        app.state.exchange.create_account('reader')
        creds = app.state.identity.new_key('reader', 'wire', trade=False)
        target = '/api/v5/account/balance'
        headers = signed(creds, 'GET', target)
        headers[header] = value
        res = web.get(target, headers=headers)
        assert res.json()['code'] == code
        assert res.json()['data'] == []
        assert res.status_code == 401
