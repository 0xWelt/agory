"""Signed SWAP position transfers, independent receipts and private history."""

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.history import DAY
from agory.models import UNIT
from agory.move_api import HISTORY, PATH, history, move
from agory.moves import MINUTE
from agory.server import create_app
from agory.swap_prices import record_price

from tests.test_limits import get, post
from tests.test_swap import Clock


if TYPE_CHECKING:
    from pathlib import Path

ROOT = 'prime'
CHILD = 'member01'
SPOT = 'TST-USDT'
SYM = SPOT + '-SWAP'


def seed_http(ex: Exchange) -> str:
    """Populate a separate market with 60 closed minutes and a current live mark."""
    ex.add_spot(SPOT)
    ex.add_swap(SYM)
    ex.create_account(ROOT, vip=6)
    ex.create_account(CHILD, master=ROOT)
    ex.create_account('outside')
    for name in (ROOT, CHILD, 'outside'):
        ex.credit(name, 'USDT', '10000')
    ex.credit('outside', 'TST', '20')
    with ex.store.lock:
        with ex.store.transaction(write=True):
            minute = ex.store.clock() // MINUTE
            for i in range(60, 0, -1):
                record_price(ex, SYM, (minute - i) * MINUTE + 1, 100 * UNIT)
        ex.place_order('outside', SPOT, side='sell', size='1', price='100')
        ex.place_order(ROOT, SPOT, side='buy', size='1', price='100')
        ex.place_order('outside', SYM, side='sell', mode='cross', size='2', price='100')
        ex.place_order(ROOT, SYM, side='buy', mode='cross', size='2', price='100')
    return ex.positions(ROOT)[0].id


def instruction(pos: str) -> dict[str, Any]:
    return {
        'fromAcct': '0',
        'toAcct': CHILD,
        'clientId': 'MoveA1',
        'legs': [{'from': {'posId': pos, 'side': 'sell', 'sz': '1'}, 'to': {}}],
    }


def test_signed_receipt_history_and_master_rate_limits():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        clock = Clock()
        app.state.limits.clock = clock
        pos = seed_http(ex)
        auth = app.state.identity
        a = auth.new_key(ROOT, 'one', trade=True)
        b = auth.new_key(ROOT, 'two', trade=True)
        read = auth.new_key(ROOT, 'reader', trade=False)
        payload = instruction(pos)
        assert post(web, read, PATH, payload)['code'] == '50120'
        reply = post(web, a, PATH, payload)
        assert reply['code'] == '0', reply
        (record,) = reply['data']
        common = {'instId': SYM, 'px': '100', 'sz': '1'}
        sender = dict(common, posId=pos, side='sell')
        target = dict(common, side='buy', posSide='net', tdMode='cross', ccy='')
        ok = {'sCode': '0', 'sMsg': ''}
        assert record['legs'] == [{'from': sender | ok, 'to': target | ok}]
        assert post(web, b, PATH, payload)['code'] == '50011'
        ident = record['blockTdId']
        assert ident.isdigit()
        assert record['ts'].isdigit()
        historic = {**record, 'legs': [{'from': sender, 'to': target}]}
        assert get(web, read, HISTORY + '?blockTdId=' + ident)['data'] == [historic]
        assert get(web, b, HISTORY + '?clientId=movea1')['data'] == []
        assert get(web, a, HISTORY)['code'] == '50011'
        clock.time += 1000
        wrong = instruction(pos)
        wrong['legs'][0]['to'] = {'posSide': 'short'}
        error = post(web, b, PATH, wrong)
        assert error['code'] == '51000'
        assert error['data'] == []
        assert get(web, read, HISTORY)['code'] == '50011'
        clock.time += 1000
        assert get(web, b, HISTORY)['data'] == [historic]
        assert get(web, b, HISTORY + '?state=pending')['data'] == []
        assert ex.positions(ROOT)[0].size == UNIT


def test_only_eligible_masters_can_send_and_read():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        body = instruction(seed_http(ex))
        for owner, code in ((CHILD, '59500'), ('outside', '50030')):
            key = app.state.identity.new_key(owner, 'own', trade=True)
            assert post(web, key, PATH, body)['code'] == get(web, key, HISTORY)['code'] == code
        ex.create_account('otherdesk', vip=9)
        owner = app.state.identity.new_key(ROOT, 'master', trade=True)
        other = app.state.identity.new_key('otherdesk', 'foreign', trade=True)
        (row,) = post(web, owner, PATH, body)['data']
        assert post(web, other, PATH, body)['code'] == '70060'
        assert get(web, other, HISTORY + '?blockTdId=' + row['blockTdId'])['data'] == []


def test_inclusive_window_and_replay(tmp_path: Path):
    clock = Clock(10 * DAY + 1)
    db = tmp_path / 'move.db'
    with Exchange(db, clock=clock) as ex:
        body = instruction(seed_http(ex))
        a = move(ex, ROOT, body)
        clock.time += 1000
        b = move(ex, ROOT, body | {'clientId': 'b2'})
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        (first,) = history(
            ex,
            ROOT,
            {'beginTs': a['ts'], 'endTs': a['ts'], 'clientId': 'MoveA1', 'state': 'filled'},
        )
        assert first['blockTdId'] == a['blockTdId']
        assert history(ex, ROOT, {'limit': '1'})[0]['blockTdId'] == b['blockTdId']
        assert not history(ex, ROOT, {'blockTdId': a['blockTdId'], 'clientId': 'b2'})
        clock.time += 3 * DAY
        assert len(history(ex, ROOT, {})) == 1
        clock.time += 1
        assert not history(ex, ROOT, {'beginTs': '0'})


def test_invalid_filters_and_body_shapes_do_not_change_positions():
    with Exchange(clock=Clock(10 * DAY)) as ex:
        body = instruction(seed_http(ex))
        leg = body['legs'][0]
        before = ex.store.sequence
        for invalid in (
            None,
            [],
            {},
            body | {'clientId': '-bad'},
            body | {'extra': True},
            body | {'fromAcct': 0},
            *(
                body | {'legs': bad}
                for bad in (
                    [],
                    {},
                    [leg] * 31,
                    [None],
                    [{'to': {}}],
                    [leg | {'to': {'sz': '1'}}],
                    [leg | {'from': leg['from'] | {'sz': 1}}],
                )
            ),
        ):
            with pytest.raises(ExchangeError) as err:
                move(ex, ROOT, invalid)
            assert err.value.code in ('51000', '50014')
        for query in (
            {'limit': '101'},
            {'beginTs': '-1'},
            {'state': 'failed'},
            {'clientId': ' '},
            {'blockTdId': ''},
            {'after': '1'},
        ):
            with pytest.raises(ExchangeError) as err:
                history(ex, ROOT, query)
            assert err.value.code == '51000'
        assert ex.store.sequence == before
