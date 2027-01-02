"""Local quarterly statement grants, key lifecycle and private HTTP boundaries."""

import csv
import io
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError, statements
from agory.server import create_app
from agory.sessions import COOKIE
from agory.statement_links import LIFETIME
from agory.trading import STATEMENTS, private_data, trade_request

from tests.okx import REST
from tests.test_private_http import signed
from tests.test_statements import Q3, START
from tests.test_swap import Clock


if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO


LOCAL = ('127.0.0.1', 4321)
QUERY = STATEMENTS + '?' + urlencode(Q3)


def test_both_methods_read_permission_and_independent_quotas():
    app = create_app()
    with TestClient(app) as web:
        clock = Clock()
        app.state.limits.clock = clock
        auth = app.state.identity
        for who in ('a', 'b'):
            auth.ex.create_account(who)
        a = auth.new_key('a', 'first', trade=False)
        second = auth.new_key('a', 'second', trade=True)
        b = auth.new_key('b', 'other', trade=True)

        def submit(key: dict[str, str]) -> dict[str, Any]:
            raw = json.dumps(Q3).encode()
            return web.post(
                STATEMENTS, content=raw, headers=signed(key, 'POST', STATEMENTS, raw)
            ).json()

        assert web.post(STATEMENTS, json=Q3).status_code == 401
        assert web.get(QUERY).status_code == 401
        assert web.get(QUERY, headers=signed(a, 'GET', QUERY)).json()['code'] == '51604'
        result = submit(a)['data'][0]
        assert result['result'] == 'false'
        assert submit(second)['code'] == '50011'
        assert web.get(QUERY, headers=signed(b, 'GET', QUERY)).json()['code'] == '51604'
        assert submit(b)['data'][0]['result'] == 'false'
        result_expected = {'ts': result['ts'], 'state': 'ongoing', 'fileHref': ''}
        for _ in range(9):
            assert web.get(QUERY, headers=signed(second, 'GET', QUERY)).json()['data'] == [
                result_expected
            ]
        assert web.get(QUERY, headers=signed(a, 'GET', QUERY)).json()['code'] == '50011'
        clock.time += 9999
        assert submit(second)['code'] == '50011'
        clock.time += 1
        assert submit(second)['code'] == '51607'
        assert not auth.db.execute('SELECT 1 FROM statement_links').fetchone()


def test_download_and_grant_lifetime(tmp_path: Path):
    db = tmp_path / 'archive.sqlite'
    clock = Clock(START)
    with Exchange(db, clock=clock) as ex:
        for user, amount in [('a', '1'), ('b', '999')]:
            ex.create_account(user)
            ex.credit(user, 'BTC', amount)
    app = create_app(db)
    with TestClient(app, client=LOCAL) as web:
        ex = app.state.exchange
        auth = app.state.identity
        a = auth.new_key('a', 'reader', trade=False, ip=LOCAL[0])
        b = auth.new_key('b', 'other', trade=True)
        clock.time = ex.store.clock() - statements.PROCESSING
        ex.store.clock = clock
        request = statements.apply(ex, 'a', Q3)
        clock.time += statements.PROCESSING
        raw = json.dumps(Q3).encode()
        res = web.post(STATEMENTS, content=raw, headers=signed(a, 'POST', STATEMENTS, raw)).json()
        assert res['data'] == [{'result': 'true', 'ts': request['ts']}]
        status = web.get(QUERY, headers=signed(a, 'GET', QUERY)).json()['data'][0]
        url = status['fileHref']
        assert status['state'] == 'finished'
        assert status['ts'] == request['ts']
        assert urlsplit(url).netloc == 'testserver'
        token = urlsplit(url).path.rsplit('/', 1)[-1].removesuffix('.zip')
        assert len(token) == 43
        assert not auth.db.execute(
            'SELECT 1 FROM events WHERE instr(payload,?)>0', (token,)
        ).fetchone()
        assert a['apiKey'] not in url
        assert web.get(QUERY, headers=signed(b, 'GET', QUERY)).json()['code'] == '51604'
        assert web.get(url, headers={'OK-ACCESS-KEY': b['apiKey']}).status_code == 404
        assert web.get(url.replace(token, 'x' * 43)).status_code == 404
        assert web.get(url.replace(token, 'invalid')).status_code == 404
        res_file = web.get(url)
        assert 'no-store' in res_file.headers['cache-control']
        assert res_file.headers['content-type'] == 'application/zip'
        with ZipFile(io.BytesIO(res_file.content)) as z, z.open(z.namelist()[0]) as f:
            table = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            assert table.fieldnames == REST['GET ' + STATEMENTS]['csv'].split()
            (row,) = table
            assert row['ccy'] == 'BTC'
            assert row['balChg'] == '1'
    with TestClient(create_app(db), client=('192.0.2.5', 9012)) as web:
        assert web.get(url).status_code == 404
    next_app = create_app(db)
    with TestClient(next_app, client=LOCAL) as web:
        ex = next_app.state.exchange
        ex.store.clock = clock
        assert web.get(url).content == res_file.content
        second = web.get(QUERY, headers=signed(a, 'GET', QUERY)).json()['data'][0]['fileHref']
        assert web.get(second).content == res_file.content
        clock.time += LIFETIME - 1
        assert web.get(url).status_code == 200
        clock.time += 1
        assert web.get(url).status_code == 404
        clock.time -= LIFETIME
        next_app.state.identity.revoke('a', a['apiKey'])
        assert web.get(second).status_code == 404


def test_download_denies_another_sessions_view_and_revocation_during_export(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    with TestClient(app) as web:
        auth = app.state.identity
        auth.ex.create_account('a')
        auth.create('someone', 'another-owner-session', admin=True)
        a = auth.new_key('a', 'reader', trade=False)
        clock = Clock(auth.store.clock() - statements.PROCESSING)
        auth.store.clock = clock
        statements.apply(auth.ex, 'a', Q3)
        clock.time += statements.PROCESSING
        link = web.get(QUERY, headers=signed(a, 'GET', QUERY)).json()['data'][0]['fileHref']
        web.cookies.set(COOKIE, auth.login('someone', 'another-owner-session'))
        assert web.get(link).status_code == 404
        web.cookies.clear()
        assert web.get(link).status_code == 200
        original = statements.write

        def revoked(ex: Exchange, statement: statements.Statement, dest: BinaryIO) -> int:
            result = original(ex, statement, dest)
            auth.revoke('a', a['apiKey'])
            return result

        monkeypatch.setattr(statements, 'write', revoked)
        assert web.get(link).status_code == 404


def test_statement_requires_a_signed_http_context():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('a')
        key = app.state.identity.new_key('a', 'reader', trade=False)
        with pytest.raises(ExchangeError):
            private_data(ex, 'a', STATEMENTS, Q3)
        with pytest.raises(ExchangeError):
            trade_request(ex, 'a', STATEMENTS, Q3)
        duplicate = QUERY + '&year=2024'
        assert web.get(duplicate, headers=signed(key, 'GET', duplicate)).status_code == 400
        for path, payload in ((QUERY, b'{}'), (STATEMENTS, b'{'), (STATEMENTS, b'[]')):
            res = web.post(path, content=payload, headers=signed(key, 'POST', path, payload))
            assert res.status_code == 400
        assert not ex.store.records(statements.Statement)
