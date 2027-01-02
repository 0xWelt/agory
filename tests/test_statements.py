"""Statement visibility, quarter selection and a private replayable CSV."""

import csv
import io
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

from agory import Exchange, ExchangeError, statements
from agory.history import DAY
from agory.statements import PROCESSING, RETAIN, apply, lookup, selection

from tests.test_swap import SPOT, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path


Q3 = {'year': '2024', 'quarter': 'Q3'}
START = 1719792000000
END = 1727740800000


def read(ex: Exchange, stmt: statements.Statement) -> list[dict[str, str]]:
    buf = io.BytesIO()
    assert statements.write(ex, stmt, buf) == buf.tell()
    with ZipFile(buf) as z:
        (name,) = z.namelist()
        with z.open(name) as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8', newline=''))
            assert reader.fieldnames == statements.COLUMNS
            assert len(statements.COLUMNS) == 28
            return list(reader)


def test_request_isolation_replay_and_reverse_bill_id(tmp_path: Path):
    db = tmp_path / 'report.sqlite'
    clock = Clock(START - 1)
    with Exchange(db, clock=clock) as ex:
        setup(ex, cold=True)
        clock.time = START
        spot(ex)
        trade(ex)
        clock.time = END - 1
        ex.credit('buyer', 'USDT', '5')
        ex.credit('seller', 'USDT', '333')
        clock.time = END
        ex.credit('buyer', 'USDT', '9')
        out = apply(ex, 'buyer', Q3)
        assert out == {'result': 'false', 'ts': str(END)}
        report = lookup(ex, 'buyer', Q3)
        assert not report.ready(END + PROCESSING - 1)
        assert report.ready(END + PROCESSING)
        with pytest.raises(ExchangeError) as other:
            lookup(ex, 'seller', Q3)
        assert other.value.code == '51604'
        with pytest.raises(ExchangeError) as waiting:
            apply(ex, 'buyer', Q3)
        assert waiting.value.code == '51607'
        clock.time = START
        ex.credit('buyer', 'USDT', '21')
        clock.time = END + PROCESSING
        assert apply(ex, 'buyer', Q3) == {'result': 'true', 'ts': str(END)}
        rows = read(ex, report)
        assert [b['ts'] for b in rows] == list(map(str, [END - 1, START, START]))
        assert rows[0]['subType'] == '11'
        assert rows[0]['balChg'] == '5'
        assert {r['ccy'] for r in rows[1:]} == {'BTC', 'USDT'}
        assert all(r['instId'] == SPOT and r['subType'] == '1' for r in rows[1:])
        assert all(not r['fillPxUsd'] for r in rows)
        ids = [int(r['billId']) for r in rows]
        assert ids == sorted(ids, reverse=True)
    with Exchange(db, clock=clock) as ex:
        ex.store.rebuild()
        assert lookup(ex, 'buyer', Q3) == report
        assert rows == read(ex, report)
        clock.time = END + RETAIN - 1
        assert lookup(ex, 'buyer', Q3) == report
        clock.time += 1
        with pytest.raises(ExchangeError) as expired:
            lookup(ex, 'buyer', Q3)
        assert expired.value.code == '51604'
        assert apply(ex, 'buyer', Q3)['result'] == 'false'
        reissue = lookup(ex, 'buyer', Q3)
        assert reissue.seq > report.seq
        assert read(ex, reissue)[0]['balChg'] == '21'
        assert read(ex, report) == rows


def test_first_supported_quarter_and_bill_type_filter():
    clock = Clock(statements.EARLIEST - 1)
    q = {'year': '2021', 'quarter': 'Q1', 'type': '8,1'}
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        clock.time += 1
        spot(ex)
        ex.credit('buyer', 'USDT', '0.00000001')
        clock.time = START
        apply(ex, 'buyer', q)
        rows = read(ex, lookup(ex, 'buyer', q | {'type': '1,8,1'}))
        assert len(rows) == 1
        assert rows[0]['balChg'] == '0.00000001'
        assert rows[0]['ts'] == str(statements.EARLIEST)
        with pytest.raises(ExchangeError) as other:
            lookup(ex, 'buyer', q | {'type': '2'})
        assert other.value.code == '51604'


@pytest.mark.parametrize(
    ('params', 'code'),
    [
        ({'year': ''}, '50014'),
        ({'quarter': ''}, '50014'),
        ({'year': '\uff12\uff10\uff12\uff14'}, '51000'),
        ({'year': '2020'}, '51610'),
        ({'year': '2031'}, '51000'),
        ({'year': 2024}, '51000'),
        ({'quarter': 'Q4'}, '51611'),
        ({'quarter': '3'}, '51000'),
        ({'type': '1,'}, '51000'),
        ({'type': 1}, '51000'),
    ],
)
def test_bad_periods(params: dict[str, object], code: str):
    with pytest.raises(ExchangeError) as error:
        selection('owner', Q3 | params, END)
    assert error.value.code == code


def test_year_boundary_and_leap_day():
    with pytest.raises(ExchangeError) as future:
        selection('owner', Q3, START - 1)
    assert future.value.code == '51000'
    assert selection('owner', Q3, END).end == END
    assert selection('owner', Q3, END).start == START
    q4 = selection('owner', {'year': '2023', 'quarter': 'Q4'}, END)
    q1 = selection('owner', {'year': '2024', 'quarter': 'Q1'}, END)
    assert q4.end == q1.start
    assert q1.end - q1.start == 91 * DAY


def test_member_cannot_see_parent_bills_across_multiple_pages():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        ex.create_account('parent')
        ex.create_account('child01', master='parent')
        for _ in range(205):
            ex.credit('parent', 'USDT', '2')
            ex.credit('child01', 'BTC', '0.1')
        clock.time = END
        for account in ('child01', 'parent'):
            apply(ex, account, Q3)
        child = read(ex, lookup(ex, 'child01', Q3))
        assert len(child) == 205
        assert child[0]['bal'] == '20.5'
        assert all(row['ccy'] == 'BTC' for row in child)
        parent = read(ex, lookup(ex, 'parent', Q3))
        assert len(parent) == 205
        assert parent[0]['bal'] == '410'
        assert {row['billId'] for row in child}.isdisjoint(r['billId'] for r in parent)
