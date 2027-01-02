"""Check the HTTP descriptions against an external reference and exercise real wire bytes."""

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.routing import WebSocketRoute

from agory import funding
from agory.server import create_app
from agory.ws import OPS

from tests.okx import CANDLES, EXAMPLE_FIELDS, EXPIRING, REST, WS, check_row, fields, required
from tests.test_move_api import ROOT, instruction, seed_http
from tests.test_private_http import signed
from tests.test_ratios import seed_top


if TYPE_CHECKING:
    from agory import Exchange
    from agory.identity import Identity

    from tests.okx import Case, Row


OBJECTS = {'R61', 'R92'}
SERIES = {'R93', 'R94', 'R95', 'R96', 'R97', 'R98', 'R99', 'R100'}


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
    expected = {case['id'] for case in [*REST.values(), *WS.values()]}
    assert set(EXAMPLE_FIELDS) | CANDLES | {'R33', 'R59'} == expected
    for group, prefix in ((REST, 'R'), (WS, 'W')):
        assert {entry['id'] for entry in group.values()} == {
            f'{prefix}{i:02}' for i in range(1, len(group) + 1)
        }
        for entry in group.values():
            assert entry['reference']
            assert fields(entry['data'])
            assert EXAMPLE_FIELDS.get(entry['id'], set()) <= fields(entry['data']).keys()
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


def _schema_fields(case: Case, columns: Row, section: str, spec: Row) -> None:
    allowed = fields(case[section])
    assert columns.keys() <= allowed.keys(), (case['id'], section, columns.keys() - allowed.keys())
    if section == 'data':
        assert EXAMPLE_FIELDS.get(case['id'], set()) <= columns.keys(), case['id']
    for name, info in columns.items():
        schema: Row = info
        if section == 'unmatchedInfoCheck' and name == 'posList':
            assert schema == {'type': 'array', 'items': {'type': 'string'}}
            continue
        if case['id'] == 'R62' and name in ('mgnBf', 'mgnAft'):
            assert schema['type'] == ['object', 'null']
            schema = {**schema, 'type': 'object'}
        assert schema['type'] == allowed[name], (case['id'], section, name)
        if name in case and schema['type'] in ('array', 'object'):
            nested = schema.get('items', schema)
            if '$ref' in nested:
                nested = spec['components']['schemas'][nested['$ref'].split('/')[-1]]
            assert nested['type'] == 'object'
            _schema_fields(case, nested.get('properties', {}), name, spec)
        elif name in ('bids', 'asks'):
            assert schema['items']['type'] == 'array'
            assert schema['items']['items']['type'] == 'string'
        elif schema['type'] == 'array':
            assert schema['items']['type'] == 'string'


def _envelope(name: str, *, post: bool) -> set[str]:
    if (
        post
        and name.startswith('trade/')
        and name
        not in (
            'trade/close-position',
            'trade/cancel-all-after',
            'trade/order-algo',
            'trade/cancel-algos',
            'trade/amend-algos',
        )
    ):
        return {'code', 'msg', 'data', 'inTime', 'outTime'}
    return {'code', 'msg', 'data'}


@pytest.mark.parametrize('operation', REST)
def test_declared_fields(operation: str, spec: dict[str, Any]) -> None:
    case = REST[operation]
    key = case['id']
    method, path = operation.split()
    api = spec['paths'][path][method.lower()]
    params = api.get('parameters', [])
    headers = {p['name'] for p in params if p['in'] == 'header'}
    assert len(params) == len({p['name'] for p in params})
    if method == 'POST':
        body = api['requestBody']['content']['application/json']['schema']
        batch = 'batch-' in path or key == 'R51'
        assert body['type'] == ('array' if batch else 'object')
        if batch:
            assert (body['minItems'], body['maxItems']) == (1, 10 if key == 'R51' else 20)
            body = body['items']
        assert all(p['in'] == 'header' and p['schema']['type'] == 'string' for p in params)
        inputs = body['properties']
        mandatory = set(body.get('required', []))
        expected = {'expTime'} if path.split('/')[-1] in EXPIRING else set()
        if key == 'R104':
            expected = {'x-simulated-trading'}
            assert params[0]['required']
            assert params[0]['schema']['const'] == '1'
        assert headers == expected
    else:
        assert not headers
        assert all(p['in'] == 'query' for p in params)
        inputs = {p['name']: p['schema'] for p in params}
        mandatory = {p['name'] for p in params if p['required']}
    _schema_fields(case, inputs, 'params', spec)
    expected_required = required(case['params'])
    if key in ('R07', 'R41', 'R65'):
        # For the supported SWAP mode, leverage is set or queried by
        # instrument. The currency alternative belongs to margin borrowing.
        expected_required.add('instId')
    if key in ('R66', 'R70'):
        expected_required.add('instFamily')
    if key == 'R50':
        assert {'oneOf': [{'required': ['sz']}, {'required': ['closeFraction']}]} in body['allOf']
    assert mandatory == expected_required, key
    result = api['responses']['200']['content']['application/json']['schema']
    envelope = result['properties']
    assert envelope.keys() == _envelope(path.removeprefix('/api/v5/'), post=method == 'POST')
    assert envelope['data']['type'] == ('object' if key in OBJECTS else 'array')
    assert all(schema['type'] == 'string' for name, schema in envelope.items() if name != 'data')
    row = envelope['data'] if key in OBJECTS else envelope['data']['items']
    if '$ref' in row:
        row = spec['components']['schemas'][row['$ref'].split('/')[-1]]
    if key == 'R59':
        # The documented underlying example returns data: [[...]], without an object wrapper.
        assert fields(case['data']) == {'uly': 'array'}
        assert row == {'type': 'array', 'items': {'type': 'string'}}
    elif key in CANDLES or key in SERIES:
        assert row['type'] == 'array'
        assert row['items']['type'] == 'string'
        assert row['minItems'] == row['maxItems'] == len(fields(case['data']))
    else:
        assert row['type'] == 'object'
        _schema_fields(case, row['properties'], 'data', spec)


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
            if name.startswith(('trade/', 'account/', 'asset/', 'users/'))
            else {}
        )
        if key == 'R104':
            headers['x-simulated-trading'] = '1'
        res = self.web.request(method, target, content=body, headers=headers)
        reply = res.json()
        assert res.status_code == 200, key
        assert reply['code'] == '0', (key, reply)
        assert reply['msg'] == ''
        assert set(reply) == _envelope(name, post=post)
        if 'inTime' in reply:
            assert isinstance(reply['inTime'], str)
            assert isinstance(reply['outTime'], str)
            assert 10**15 <= int(reply['inTime']) <= int(reply['outTime']) < 10**16
        data = reply['data']
        if key in OBJECTS:
            assert isinstance(data, dict)
            data = [data]
        assert isinstance(data, list)
        if key == 'R33':
            assert data == []
        else:
            assert data, name
        descriptor = self.schema['paths'][path][method.lower()]['responses']['200']['content'][
            'application/json'
        ]['schema']['properties']['data']
        if key not in OBJECTS:
            descriptor = descriptor['items']
        if '$ref' in descriptor:
            descriptor = self.schema['components']['schemas'][descriptor['$ref'].split('/')[-1]]
        extra = set()
        for row in data:
            if key == 'R59':
                assert row == [SPOT]
            elif key in CANDLES or key in SERIES:
                assert len(row) == len(fields(case['data']))
                assert all(isinstance(v, str) for v in row)
                assert len(row[0]) == 13
                assert row[0].isdigit()
                if key in CANDLES:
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


def _strategies(wire: Wire) -> None:
    place = {
        'instId': SPOT,
        'side': 'buy',
        'sz': '2',
        'tdMode': 'cash',
        'ordType': 'trigger',
        'triggerPx': '107',
        'orderPx': '106',
    }
    send = wire.send
    oid = send('trade/order-algo', place, post=True)['algoId']
    ref = {'algoId': oid, 'instId': SPOT}
    send('trade/amend-algos', dict(ref, newTriggerPx='106', newOrdPx='105'), post=True)
    send('trade/order-algo', {'algoId': oid})
    send('trade/orders-algo-pending', {'ordType': 'trigger'})
    send('trade/cancel-algos', [ref], post=True)
    send('trade/orders-algo-history', {'ordType': 'trigger', 'state': 'canceled'})


def _settings_and_spot(wire: Wire) -> None:
    send = wire.send
    send('account/set-account-switch-precheck', {'acctLv': '1'})
    send('account/set-account-level', {'acctLv': '1'}, post=True)
    send('account/set-fee-type', {'feeType': '1'}, post=True)
    _spot_orders(wire)
    send('account/set-account-level', {'acctLv': '2'}, post=True)
    send('trade/cancel-all-after', {'timeOut': '0'}, post=True)
    send('account/set-position-mode', {'posMode': 'net_mode'}, post=True)


def _seed_funding(ex: Exchange, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as clock:
        past = ex.store.clock() - 60_000
        clock.setattr(ex.store, 'clock', lambda: past)
        funding.move(ex, 'maker', {'ccy': 'BTC', 'amt': '1', 'from': '18', 'to': '6'})


def _subaccounts(wire: Wire, ex: Exchange) -> None:
    child = wire.send(
        'users/subaccount/create-subaccount', {'subAcct': 'alpha01', 'type': '1'}, post=True
    )
    assert wire.send('users/subaccount/list')['uid'] == child['uid']
    target = {'subAcct': child['subAcct']}
    wire.send(
        'asset/transfer',
        target | {'type': '1', 'from': '18', 'to': '18', 'ccy': 'USDT', 'amt': '100'},
        post=True,
    )
    assert wire.send('asset/subaccount/bills', target)['type'] == '0'
    funding.move(ex, child['subAcct'], {'ccy': 'USDT', 'amt': '25', 'from': '18', 'to': '6'})
    balance = wire.send('account/subaccount/balances', target)
    assert balance['details'][0]['cashBal'] == '75'
    assert wire.send('asset/subaccount/balances', target)['bal'] == '25'
    assert wire.send('account/subaccount/max-withdrawal', target)['maxWd'] == '75'
    path = 'users/subaccount/'
    credentials = wire.send(
        path + 'apikey', target | {'label': 'sample1', 'passphrase': 'Sample123!'}, post=True
    )
    ref = target | {'apiKey': credentials['apiKey']}
    assert wire.send(path + 'apikey', ref)['perm'] == 'read_only'
    assert (
        wire.send(path + 'modify-apikey', ref | {'perm': 'trade'}, post=True)['perm']
        == 'read_only,trade'
    )
    assert wire.send(path + 'delete-apikey', ref, post=True) == target
    ex.create_account('beta001', master='maker')
    assert wire.send(path + 'set-transfer-out', target, post=True)['canTransOut'] is True
    assert wire.send(
        'asset/subaccount/transfer',
        {
            'ccy': 'USDT',
            'amt': '1',
            'from': '6',
            'to': '6',
            'fromSubAccount': child['subAcct'],
            'toSubAccount': 'beta001',
        },
        post=True,
    )['transId'].isdigit()


def _funding(wire: Wire) -> None:
    send = wire.send
    moved = send(
        'asset/transfer',
        {'ccy': 'USDT', 'amt': '1', 'from': '18', 'to': '6', 'clientId': 'sample'},
        post=True,
    )
    assert send('asset/transfer-state', {'transId': moved['transId']})['state'] == 'success'
    assert send('asset/balances', {'ccy': 'USDT'})['bal'] == '1'
    value = send('asset/asset-valuation', {'ccy': 'USDT'})
    assert value['details']['funding'] == '101'
    assert send('asset/bills', {'clientId': 'sample'})['type'] == '130'
    assert send('asset/bills-history', {'ccy': 'BTC'})['bal'] == '1'


def _move_examples(wire: Wire, ex: Exchange, auth: Identity) -> None:
    pos = seed_http(ex)
    master = Wire(wire.web, auth.new_key(ROOT, 'moves', trade=True))
    receipt = master.send('account/move-positions', instruction(pos), post=True)
    master.send('account/move-positions-history', {'blockTdId': receipt['blockTdId']})
    wire.seen.update(master.seen)


def _top_examples(wire: Wire, ex: Exchange) -> None:
    symbol = seed_top(ex)
    for endpoint in (
        'long-short-account-ratio-contract-top-trader',
        'long-short-position-ratio-contract-top-trader',
    ):
        wire.send('rubik/stat/contracts/' + endpoint, {'instId': symbol})


def _read_examples(wire: Wire, ex: Exchange) -> None:
    live = ex.place_order('maker', SPOT, side='sell', price='102', size='1').order_id
    values = {
        'module': '1',
        'dateAggrType': 'daily',
        'begin': '1756656000000',
        'end': '1756656000000',
        'index': SPOT,
        'ccy': 'BTC',
        'lever': '5',
        'sz': '1',
        'instId': SWAP,
        'instType': 'SWAP',
        'mgnMode': 'isolated',
        'tdMode': 'isolated',
    }
    for operation, case in REST.items():
        if not operation.startswith('GET '):
            continue
        endpoint = operation.removeprefix('GET /api/v5/')
        if (
            endpoint in ('public/funding-rate-history', 'account/move-positions-history')
            or endpoint.endswith('-top-trader')
            or case['id'] in wire.seen
        ):
            continue
        query = {k: values[k] for k in required(case['params'])}
        if 'index-' in endpoint and endpoint != 'market/index-components':
            query['instId'] = SPOT
        if endpoint == 'trade/order':
            query.update(instId=SPOT, ordId=live)
        if endpoint in ('account/leverage-info', 'account/adjust-leverage-info'):
            query.update(instId=SWAP)
        if endpoint.startswith(('trade/orders-history', 'trade/fills-history')):
            query.update(instType='SPOT')
        query.update(
            {
                'rubik/stat/taker-volume': {'instType': 'SPOT'},
                'public/insurance-fund': {'instFamily': SPOT},
                'public/position-tiers': {'instFamily': SPOT, 'tier': '1'},
            }.get(endpoint, {})
        )
        wire.send(endpoint, query)


def test_signed_rest_examples(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(demo_adjustments=True)
    with TestClient(app, client=('127.0.0.1', 2345)) as web:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.create_account('other')
        ex.credit('maker', 'BTC', '40')
        for name in ('maker', 'other'):
            ex.credit(name, 'USDT', '10000')
        _seed_funding(ex, monkeypatch)
        creds = app.state.identity.new_key('maker', 'wire', trade=True, ip='127.0.0.1')
        wire = Wire(web, creds)
        send = wire.send
        period = {'year': '2023', 'quarter': 'Q1', 'type': '1,2'}
        assert send('account/bills-history-archive', period, post=True)['result'] == 'false'
        assert send('account/bills-history-archive', period)['state'] == 'ongoing'
        _settings_and_spot(wire)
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
        _strategies(wire)
        _funding(wire)
        _subaccounts(wire, ex)
        _read_examples(wire, ex)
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
        _move_examples(wire, ex, app.state.identity)
        _top_examples(wire, ex)
        send(
            'account/demo-adjust-balance',
            {
                'type': 'increase',
                'adjustments': [{'ccy': 'BTC', 'amt': '0.5'}, {'ccy': 'USDT', 'amt': '3000'}],
            },
            post=True,
        )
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
