"""Funding assets are outside the matching wallet. Every movement is all-or-nothing."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, funding
from agory.funding import BALANCES, STATUS, TRANSFER
from agory.models import UNIT, ExchangeError, fixed
from agory.server import create_app
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_limits import get, post
from tests.test_private_http import signed
from tests.test_swap import SPOT, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

OUT = {'ccy': 'USDT', 'amt': '0.00000001', 'from': '18', 'to': '6', 'clientId': 'A1'}
BACK = {'ccy': 'USDT', 'amt': '0.00000001', 'from': '6', 'to': '18', 'clientId': 'B1'}


def error(ex: Exchange, body: object, code: str) -> None:
    with pytest.raises(ExchangeError) as exc:
        funding.move(ex, 'a', body)
    assert exc.value.code == code


def test_signed_wallet_round_trip_and_scope(tmp_path: Path):
    db = tmp_path / 'funding.db'
    app = create_app(db)
    with TestClient(app) as web:
        ex = app.state.exchange
        for name in ('a', 'b'):
            ex.create_account(name)
            ex.credit(name, 'USDT', '10')
        auth = app.state.identity
        a = auth.new_key('a', 'wallet', trade=True)
        other = auth.new_key('b', 'other', trade=True)
        observer = auth.new_key('a', 'scope', trade=False)
        assert not get(web, observer, BALANCES)['data']
        assert post(web, observer, TRANSFER, OUT)['code'] == '50120'
        raw = json.dumps(OUT).encode()
        assert (
            web.post(TRANSFER, content=raw + b' ', headers=signed(a, 'POST', TRANSFER, raw)).json()[
                'code'
            ]
            == '50113'
        )
        reply = post(web, a, TRANSFER, OUT)
        assert reply['code'] == '0'
        (receipt,) = reply['data']
        tx = receipt['transId']
        assert tx.isdecimal()
        assert receipt == {**OUT, 'transId': tx}
        query = STATUS + '?transId=' + tx
        result = get(web, observer, query)
        assert result['data'] == [
            {
                **receipt,
                'subAcct': '',
                'type': '0',
                'state': 'success',
                'instId': '',
                'toInstId': '',
            }
        ]
        assert get(web, observer, query + '&clientId=another') == result
        assert get(web, observer, STATUS + '?clientId=A1') == result
        assert get(web, other, query)['data'] == []
        assert get(web, other, BALANCES)['data'] == []
        assert post(web, other, TRANSFER, OUT)['data'][0]['transId'] != tx
        assert get(web, observer, BALANCES + '?ccy=BTC,USDT,USDT')['data'] == [
            {'ccy': 'USDT', 'bal': '0.00000001', 'availBal': '0.00000001', 'frozenBal': '0'}
        ]
        assert ex.balance('a', 'USDT').total == fixed('9.99999999')
        ex.store.rebuild()
        check(ex)
    with TestClient(create_app(db)) as web:
        assert get(web, observer, query) == result
        assert post(web, a, TRANSFER, OUT)['code'] == '58404'
        assert post(web, a, TRANSFER, BACK)['code'] == '0'
        assert not get(web, observer, BALANCES)['data']
        account = get(web, observer, ACCOUNT + 'balance?ccy=USDT')['data'][0]['details']
        assert account[0]['availBal'] == '10'
        raw = json.dumps(dict(BACK, clientId='B2')).encode()
        limited = web.post(TRANSFER, content=raw, headers=signed(a, 'POST', TRANSFER, raw))
        assert limited.status_code == 429
        assert limited.json()['code'] == '58102'


def test_currency_limit_and_validation_do_not_mix_users_or_assets():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        clock = Clock()
        app.state.limits.clock = clock
        ex.create_account('a')
        for ccy in ('BTC', 'USDT', 'X'):
            ex.credit('a', ccy, '1')
        auth = app.state.identity
        a = auth.new_key('a', 'x', trade=True)
        b = auth.new_key('a', 'y', trade=True)
        assert post(web, a, TRANSFER, OUT)['code'] == '0'
        assert post(web, b, TRANSFER, BACK)['code'] == '0'
        assert post(web, a, TRANSFER, OUT)['code'] == '58102'
        assert post(web, a, TRANSFER, dict(OUT, ccy='BTC', clientId='Two'))['code'] == '0'
        assert post(web, b, TRANSFER, dict(OUT, ccy='X', clientId='Three'))['code'] == '0'
        clock.time += 1000
        assert post(web, a, TRANSFER, dict(OUT, clientId='Four'))['code'] == '0'
        balances = get(web, a, BALANCES)['data']
        assert {item['ccy'] for item in balances} == {'USDT', 'BTC', 'X'}
        assert get(web, a, BALANCES + '?ccy=' + ','.join(['BTC'] * 21))['code'] == '51000'
        assert get(web, a, BALANCES + '?instType=SWAP')['code'] == '51000'
        assert get(web, b, STATUS)['code'] == '51000'
        check(ex)


def test_history_cutoff_and_private_wallet_events():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription({'channel': 'balance_and_position'})
        sub.read(ex, 'a')
        funding.move(ex, 'a', dict(OUT, amt='100', loanTrans=False, omitPosRisk='false', type='0'))
        funding.move(ex, 'a', dict(BACK, amt='30'))
        changes = [event for frame in sub.read(ex, 'a') for event in frame['data']]
        assert [r['eventType'] for r in changes] == ['transferred', 'transferred']
        assert [r['balData'][0]['cashBal'] for r in changes] == ['9900', '9930']
        bills = private_data(ex, 'a', ACCOUNT + 'bills', {'type': '1', 'ccy': 'USDT'})
        assert [(b['subType'], b['balChg']) for b in bills[:2]] == [('11', '30'), ('12', '-100')]
        clock.time += funding.WINDOW - 1
        assert private_data(ex, 'a', STATUS, {'clientId': 'A1'})[0]['state'] == 'success'
        clock.time += 2
        assert not private_data(ex, 'a', STATUS, {'clientId': 'A1'})
        assert funding.balances(ex, 'a')[0]['bal'] == '70'
        check(ex)


def test_frozen_position_loss_and_stale_price_are_not_spendable():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.place_order('a', SPOT, side='buy', price='90', size='1')
        error(ex, dict(OUT, amt='9911'), '58116')
        trade(ex, mode='cross')
        spot(ex, '96')
        error(ex, dict(OUT, amt='9809'), '58121')
        funding.move(ex, 'a', dict(OUT, amt='1'))
        clock.time += MAX_AGE + 1
        error(ex, dict(OUT, clientId='new'), '58121')
        funding.move(ex, 'a', dict(BACK, amt='1'))
        assert not funding.balances(ex, 'a')
        check(ex)


def test_failure_after_posting_rolls_back_both_wallets_and_receipt():
    with Exchange() as ex:
        setup(ex)
        seq = ex.store.sequence
        ex.store.db.execute(
            "CREATE TEMP TRIGGER fail_link BEFORE INSERT ON events WHEN NEW.kind='TransferClient' "
            "BEGIN SELECT RAISE(ABORT,'link failed'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match='link failed'):
            funding.move(ex, 'a', OUT)
        assert ex.store.sequence == seq
        assert ex.balance('a', 'USDT').total == 10000 * UNIT
        assert not funding.balances(ex, 'a')
        assert not private_data(ex, 'a', STATUS, {'clientId': 'A1'})
        ex.store.db.execute('DROP TRIGGER fail_link')
        assert funding.move(ex, 'a', OUT)['transId'] == str(seq + 1)
        check(ex)


def test_duplicate_and_concurrent_requests_cannot_overdraw():
    with Exchange(clock=Clock()) as ex:
        setup(ex)

        def send(n: int) -> str:
            try:
                funding.move(ex, 'a', dict(OUT, amt='6000', clientId='id' + str(n % 2)))
            except ExchangeError as exc:
                return exc.code
            return '0'

        with ThreadPoolExecutor(max_workers=4) as pool:
            res = list(pool.map(send, range(20)))
        assert res.count('0') == 1
        assert res.count('58404') == 9
        assert res.count('58116') == 10
        assert ex.balance('a', 'USDT').total == 4000 * UNIT
        assert len(ex.store.records(funding.Transfer)) == 1
        assert funding.balances(ex, 'a')[0]['bal'] == '6000'
        check(ex)


@pytest.mark.parametrize(
    ('changes', 'code'),
    [
        ({'from': '6'}, '58123'),
        ({'from': '2'}, '51000'),
        ({'amt': '-1'}, '58114'),
        ({'amt': '0'}, '58114'),
        ({'ccy': ''}, '50014'),
        ({'amt': 10}, '51000'),
        ({'amt': '0.000000001'}, '51000'),
        ({'clientId': 'bad-name'}, '51000'),
        ({'clientId': 'x' * 33}, '51000'),
        ({'type': '5'}, '51000'),
        ({'omitPosRisk': 'true'}, '51000'),
        ({'loanTrans': True}, '51000'),
        ({'loanTrans': 0}, '51000'),
        ({'to': '18', 'subAcct': 'a'}, '51000'),
        ({'balance': '1'}, '51000'),
    ],
)
def test_invalid_payloads_have_no_effect(changes: dict[str, object], code: str):
    with Exchange() as ex:
        setup(ex)
        seq = ex.store.sequence
        error(ex, OUT | changes, code)
        assert ex.store.sequence == seq
