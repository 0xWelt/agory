"""Exercise the published examples and check that every v5 operation is described."""

import json
from copy import deepcopy
from typing import Any
from urllib.parse import urlencode

from fastapi.openapi.models import OpenAPI
from fastapi.testclient import TestClient

from agory import move_api
from agory.market import PUBLIC_PATHS
from agory.server import create_app
from agory.trading import ACCOUNT, PRIVATE_GET, PRIVATE_POST, TRADE

from tests.okx import EXPIRING
from tests.test_identity import ADMIN, LOCAL, SESSION
from tests.test_move_api import ROOT, seed_http
from tests.test_private_http import signed
from tests.test_swap import SPOT, SYM


type Schema = dict[str, Any]


def test_openapi_describes_raw_request_handlers():
    app = create_app()
    with TestClient(app) as web:
        schema = web.get('/openapi.json').json()
        assert OpenAPI.model_validate(schema).paths
        assert schema == app.openapi()
        assert schema == web.get('/openapi.json').json()
        found = {
            (method.upper(), path)
            for path, methods in schema['paths'].items()
            if path.startswith('/api/v5/')
            for method in methods
        }
        assert found == {('GET', p) for p in (*PUBLIC_PATHS, *PRIVATE_GET)} | {
            ('POST', p) for p in PRIVATE_POST
        }
        for method, path in found:
            op = schema['paths'][path][method.lower()]
            if path in PUBLIC_PATHS:
                assert not op.get('security')
            else:
                (headers,) = op['security']
                assert set(headers) == {
                    'OK-ACCESS-KEY',
                    'OK-ACCESS-SIGN',
                    'OK-ACCESS-TIMESTAMP',
                    'OK-ACCESS-PASSPHRASE',
                }
            if method == 'GET' and path.rsplit('/', 1)[1] not in (
                'time',
                'status',
                'config',
                'account-rate-limit',
                'platform-24-volume',
                'support-coin',
            ):
                assert op['parameters']
            if path.endswith('/max-withdrawal'):
                assert '20 comma-separated currencies' in op['description']
                assert 'instrument IDs' not in op['description']
            shape = op['responses']['200']['content']['application/json']['schema']
            assert set(shape['required']) == {'code', 'msg', 'data'}
            data = shape['properties']['data']
            if path.endswith('/support-coin'):
                assert data['type'] == 'object'
                assert set(data['properties']) == {'spot', 'contract', 'option'}
                continue
            if path.endswith('/index-components'):
                assert data['type'] == 'object'
                assert data['properties']['components']['type'] == 'array'
                continue
            items = data['items']
            assert (
                items.get('type') in ('array', 'object')
                or items['$ref'].split('/')[-1] in schema['components']['schemas']
            )


def _post_example(op: Schema, path: str, order_id: str) -> Any:
    headers = {v['name'] for v in op.get('parameters', [])}
    expected = {'expTime'} if path.rsplit('/', maxsplit=1)[-1] in EXPIRING else set()
    if path == ACCOUNT + 'demo-adjust-balance':
        expected = {'x-simulated-trading'}
    assert headers == expected
    definition = op['requestBody']['content']['application/json']
    example = deepcopy(definition['example'])
    shape = definition['schema']
    item = example
    if 'batch-' in path or path.endswith('cancel-algos'):
        assert shape['maxItems'] == (10 if path.endswith('cancel-algos') else 20)
        shape = shape['items']
        item = example[0]
    if path == move_api.PATH:
        item['legs'][0]['from']['posId'] = order_id
    elif order_id:
        item[next(k for k in ('apiKey', 'algoId', 'ordId') if k in item)] = order_id
    assert shape['properties'].keys() >= item.keys() >= set(shape.get('required', []))
    return example


def test_post_examples_in_order_and_batch_forms():
    app = create_app(demo_adjustments=True)
    with TestClient(app, client=LOCAL) as web:
        spec = app.openapi()['paths']
        assert web.post(SESSION, json=ADMIN).json()['admin']
        key = app.state.identity.new_key('admin', 'docs', trade=True, ip=LOCAL[0])
        ex = app.state.exchange
        ex.create_account('other')
        ex.credit('other', 'USDT', '10000')
        ex.credit('admin', 'USDT', '1000')
        ex.credit('admin', 'BTC', '100')
        seen = set()

        def send(path: str, order_id: str = '') -> dict[str, Any]:
            seen.add(path)
            op = spec[path]['post']
            example = _post_example(op, path, order_id)
            body = json.dumps(example).encode()
            headers = signed(key, 'POST', path, body)
            if path == ACCOUNT + 'demo-adjust-balance':
                headers['x-simulated-trading'] = '1'
            result = web.post(path, content=body, headers=headers).json()
            assert result['code'] == '0', result
            return result['data'][0]

        for suffix in ('order', 'batch-orders'):
            oid = send(TRADE + suffix)['ordId']
            send(TRADE + 'amend-' + suffix, oid)
            send(TRADE + 'cancel-' + suffix, oid)
        assert send(ACCOUNT + 'bills-history-archive')['result'] == 'false'
        assert send(ACCOUNT + 'set-fee-type') == {'feeType': '0'}
        assert send(ACCOUNT + 'set-account-level') == {'acctLv': '2'}
        send(ACCOUNT + 'set-position-mode')
        send(ACCOUNT + 'set-leverage')
        ex.place_order('admin', SPOT, side='sell', size='1', price='100')
        ex.place_order('other', SPOT, side='buy', size='1', price='100')
        ex.place_order('admin', SYM, side='buy', mode='isolated', size='1', price='100')
        ex.place_order('other', SYM, side='sell', mode='cross', size='1', price='100')
        assert send(TRADE + 'cancel-all-after')['tag'] == 'deskA'
        strategy = send(TRADE + 'order-algo')['algoId']
        send(TRADE + 'amend-algos', strategy)
        send(TRADE + 'cancel-algos', strategy)
        send(ACCOUNT + 'position/margin-balance')
        ex.place_order(
            'other', SYM, side='buy', mode='cross', size='1', price='101', reduce_only=True
        )
        assert send(TRADE + 'close-position') == {
            'instId': SYM,
            'posSide': 'net',
            'clOrdId': '',
            'tag': '',
        }
        assert not ex.positions('admin')
        assert send('/api/v5/asset/transfer')['transId'].isdigit()
        assert send('/api/v5/users/subaccount/create-subaccount')['subAcct'] == 'alpha01'
        issued = send('/api/v5/users/subaccount/apikey')['apiKey']
        assert send('/api/v5/users/subaccount/modify-apikey', issued)['label'] == 'example2'
        assert send('/api/v5/users/subaccount/delete-apikey', issued) == {'subAcct': 'alpha01'}
        ex.create_account('beta001', master='admin')
        ex.credit('alpha01', 'USDT', '2')
        assert send('/api/v5/users/subaccount/set-transfer-out')['canTransOut'] is True
        assert send('/api/v5/asset/subaccount/transfer')['transId'].isdigit()
        pos = seed_http(ex)
        key = app.state.identity.new_key(ROOT, 'moves', trade=True)
        assert send(move_api.PATH, pos)['state'] == 'filled'
        assert send(ACCOUNT + 'demo-adjust-balance')['remainCnt'] == '2'
        assert seen == set(PRIVATE_POST)


def test_all_documented_get_routes_accept_the_declared_parameters():
    app = create_app()
    with TestClient(app, client=LOCAL) as web:
        spec = app.openapi()['paths']
        assert web.post(SESSION, json=ADMIN).json()['admin']
        key = app.state.identity.new_key('admin', 'docs', trade=True)
        ex = app.state.exchange
        ex.credit('admin', 'BTC', '2')
        oid = ex.place_order('admin', SPOT, side='sell', price='100', size='1').order_id
        ex.create_account('other')
        ex.credit('other', 'USDT', '1000')
        ex.place_order('other', SPOT, side='buy', price='100', size='1')
        place = spec[TRADE + 'order-algo']['post']['requestBody']['content']['application/json'][
            'example'
        ]
        raw = json.dumps(place).encode()
        path = TRADE + 'order-algo'
        strategy = web.post(path, content=raw, headers=signed(key, 'POST', path, raw)).json()[
            'data'
        ][0]['algoId']
        transfer = '/api/v5/asset/transfer'
        raw = json.dumps(
            spec[transfer]['post']['requestBody']['content']['application/json']['example']
        ).encode()
        moved = web.post(transfer, content=raw, headers=signed(key, 'POST', transfer, raw)).json()
        assert moved['code'] == '0'
        ex.create_account('alpha01', master='admin')
        report = ACCOUNT + 'bills-history-archive'
        quarter = {'year': '2023', 'quarter': 'Q1'}
        raw = json.dumps(quarter).encode()
        assert (
            web.post(report, content=raw, headers=signed(key, 'POST', report, raw)).json()['code']
            == '0'
        )
        values = {
            **quarter,
            'module': '1',
            'dateAggrType': 'daily',
            'begin': '1756656000000',
            'end': '1756656000000',
            'subAcct': 'alpha01',
            'ccy': 'BTC',
            'ordType': 'trigger',
            'acctLv': '1',
            'instFamily': SPOT,
            'index': SPOT,
            'lever': '5',
            'sz': '1',
            'instId': SYM,
            'instType': 'SWAP',
            'mgnMode': 'isolated',
            'tdMode': 'isolated',
        }
        ex.create_account(ROOT, vip=6)
        vip = app.state.identity.new_key(ROOT, 'history', trade=False)
        for path in (*PUBLIC_PATHS, *PRIVATE_GET):
            op = spec[path]['get']
            parameters = {p['name']: p for p in op['parameters']}
            query = {k: values[k] for k, v in parameters.items() if v['required']}
            if path.endswith('/taker-volume'):
                query['instType'] = 'SPOT'
            if 'index-' in path and not path.endswith('/index-components'):
                query['instId'] = SPOT
            elif path == '/api/v5/asset/transfer-state':
                query.update(clientId=moved['data'][0]['clientId'])
            elif path == TRADE + 'order-algo':
                query.update(algoId=strategy)
            elif path == TRADE + 'orders-algo-history':
                query.update(state='canceled')
            elif path == TRADE + 'order':
                query.update(instId=SPOT, ordId=oid)
            elif path.endswith(('/max-avail-size', '/max-size')):
                query.update(instId=SYM)
            assert query.keys() <= parameters.keys()
            target = path + ('?' + urlencode(query) if query else '')
            headers = (
                signed(vip if path == move_api.HISTORY else key, 'GET', target)
                if path in PRIVATE_GET
                else {}
            )
            result = web.get(target, headers=headers).json()
            assert result['code'] == '0', (path, result)
            if path == '/api/v5/asset/transfer-state':
                assert result['data'][0]['transId'] == moved['data'][0]['transId']
            assert isinstance(
                result['data'],
                dict if path.endswith(('/index-components', '/support-coin')) else list,
            )
