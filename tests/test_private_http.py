import base64
import hmac
import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from agory.server import create_app

from tests.test_identity import ADMIN, LOCAL


TRADE = '/api/v5/trade/'
ORDER = TRADE + 'order'
ACCOUNT = '/api/v5/account/'
BAL = ACCOUNT + 'balance'
LIMIT = {
    'instId': 'BTC-USDT',
    'tdMode': 'cash',
    'ordType': 'limit',
    'side': 'sell',
    'sz': '10',
    'px': '100',
}


def signed(key: dict[str, str], method: str, target: str, body: bytes = b'') -> dict[str, str]:
    ts = datetime.now(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    proof = hmac.digest(key['secretKey'].encode(), (ts + method + target).encode() + body, 'sha256')
    return {
        'OK-ACCESS-KEY': key['apiKey'],
        'OK-ACCESS-SIGN': base64.b64encode(proof).decode(),
        'OK-ACCESS-TIMESTAMP': ts,
        'OK-ACCESS-PASSPHRASE': key['passphrase'],
        'Content-Type': 'application/json',
    }


def test_rest_two_agents() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        auth = app.state.identity
        for name in ('A', 'B'):
            ex.create_account(name)
        a = auth.new_key('A', 'maker', trade=True)
        b = auth.new_key('B', 'taker', trade=True)
        readonly = auth.new_key('B', 'data', trade=False)
        ex.credit('A', 'BTC', '10')
        ex.credit('B', 'USDT', '1000')
        raw = json.dumps(LIMIT).encode()
        assert (
            web.post(ORDER, content=raw, headers=signed(readonly, 'POST', ORDER, raw)).json()[
                'code'
            ]
            == '50120'
        )
        assert (
            web.post(ORDER, content=raw + b' ', headers=signed(a, 'POST', ORDER, raw)).json()[
                'code'
            ]
            == '50113'
        )
        assert (
            web.post(
                ORDER, content=raw, headers=signed(a, 'POST', ORDER, raw) | {'expTime': '1'}
            ).json()['code']
            == '50037'
        )
        reply = web.post(ORDER, content=raw, headers=signed(a, 'POST', ORDER, raw)).json()
        assert reply['code'] == '0'
        assert len(ex.orders()) == 1
        oid = reply['data'][0]['ordId']
        batch = TRADE + 'batch-orders'
        body = json.dumps(
            [LIMIT | {'side': 'buy', 'px': '101', 'sz': '4'}, LIMIT | {'side': 'buy', 'sz': '20'}]
        ).encode()
        mixed = web.post(batch, headers=signed(b, 'POST', batch, body), content=body).json()
        assert mixed['code'] == '2'
        assert [r['sCode'] for r in mixed['data']] == ['0', '51008']
        get = ORDER + '?instId=BTC-USDT&ordId=' + oid
        assert web.get(get, headers=signed(b, 'GET', get)).json()['code'] == '51603'
        assert (
            web.get(get, headers=signed(a, 'GET', get)).json()['data'][0]['state']
            == 'partially_filled'
        )
        cancel = TRADE + 'cancel-order'
        body = json.dumps({'instId': 'BTC-USDT', 'ordId': oid}).encode()
        assert (
            web.post(cancel, content=body, headers=signed(a, 'POST', cancel, body)).json()['code']
            == '0'
        )
        query = BAL + '?ccy=USDT'
        assert (
            web.get(query, headers=signed(readonly, 'GET', query)).json()['data'][0]['details'][0][
                'availBal'
            ]
            == '600'
        )
        assert ex.balance('A', 'BTC').frozen == 0
        auth.revoke('B', readonly['apiKey'])
        assert web.get(query, headers=signed(readonly, 'GET', query)).json()['code'] == '50119'


def test_session_never_masks_a_bad_signature() -> None:
    with TestClient(create_app(), client=LOCAL) as web:
        assert web.get(BAL).json()['code'] == '50103'
        assert web.post('/api/session', json=ADMIN).status_code == 200
        assert web.get(BAL).json()['code'] == '50103'
        key = web.post('/api/keys', json={'label': 'signed', 'trade': True}).json()['data'][0]
        for raw in (b'{', b'{"instId":"x","instId":"y"}', b'x' * 140000):
            res = web.post(ORDER, content=raw, headers=signed(key, 'POST', ORDER, raw))
            assert res.status_code == 400
            assert res.json()['code'] == '51000'
        url = BAL + '?ccy=BTC&ccy=ETH'
        assert web.get(url, headers=signed(key, 'GET', url)).json()['code'] == '51000'
        assert (
            web.post(ORDER, json=LIMIT, headers={'Origin': 'https://another.invalid'}).json()[
                'code'
            ]
            == '50103'
        )


def test_lost_receipt_reconcile_before_retry() -> None:
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('seller')
        ex.credit('seller', 'BTC', '40')
        key = app.state.identity.new_key('seller', 'local', trade=True)
        raw = json.dumps(dict(LIMIT, clOrdId='attempt1')).encode()
        headers = signed(key, 'POST', ORDER, raw) | {'Idempotency-Key': 'old'}
        web.post(ORDER, content=raw, headers=headers)
        query = ORDER + '?instId=BTC-USDT&clOrdId=attempt1'
        order = web.get(query, headers=signed(key, 'GET', query)).json()['data'][0]
        assert order['state'] == 'live'
        retry = web.post(ORDER, content=raw, headers=headers).json()
        assert retry['data'][0]['sCode'] == '51016'
        assert len(ex.orders()) == 1
        cancel = TRADE + 'cancel-order'
        data = json.dumps({'instId': 'BTC-USDT', 'ordId': order['ordId']}).encode()
        reply = web.post(
            cancel,
            content=data,
            headers=signed(key, 'POST', cancel, data) | {'expTime': '1', 'Idempotency-Key': 'old'},
        ).json()
        assert reply['code'] == '0'
        again = web.post(ORDER, content=raw, headers=headers).json()
        assert again['data'][0]['ordId'] != order['ordId']
        assert len(ex.orders()) == 1
