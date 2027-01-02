"""Funding bill lookups must preserve balances at posting and scope every cursor."""

from datetime import UTC, datetime

import pytest

from agory import Exchange, funding
from agory.asset_bills import HISTORY, RECENT
from agory.models import ExchangeError
from agory.trading import private_data

from tests.test_funding import BACK, OUT
from tests.test_swap import Clock, check, setup


def at(date: str) -> int:
    return int(datetime.fromisoformat(date).replace(tzinfo=UTC).timestamp() * 1000)


def rows(ex: Exchange, path: str = RECENT, **p: str) -> list[dict[str, str]]:
    return private_data(ex, 'a', path, p)


def clients(ex: Exchange, path: str = RECENT, **p: str) -> list[str]:
    return [r['clientId'] for r in rows(ex, path, **p)]


def test_wallet_journal_sign_and_zero_balance_after_rebuild():
    clock = Clock(at('2025-05-01') + 3)
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        funding.move(ex, 'a', dict(OUT, amt='10'))
        funding.move(ex, 'b', dict(OUT, amt='20'))
        funding.move(ex, 'a', dict(OUT, ccy='BTC', amt='2', clientId='C'))
        funding.move(ex, 'a', dict(BACK, amt='10'))
        out, into = page = rows(ex, ccy='USDT')
        assert [r['clientId'] for r in page] == ['B1', 'A1']
        assert (out['balChg'], out['bal'], out['type']) == ('-10', '0', '131')
        assert (into['balChg'], into['bal'], into['type']) == ('10', '10', '130')
        assert out['ts'] == into['ts'] == str(clock.time)
        assert out['billId'].isdigit()
        assert int(out['billId']) > int(into['billId'])
        assert out['notes'] == ''
        assert rows(ex, clientId='A1') == [into]
        assert rows(ex, clientId='a1') == []
        assert rows(ex, type='131', thirdPartyType='5') == [out]
        assert rows(ex, type='1') == []
        assert rows(ex, type='130', ccy='BTC')[0]['bal'] == '2'
        assert not rows(ex, HISTORY)
        clock.time += 29_996
        assert not rows(ex, HISTORY)
        clock.time += 1
        assert rows(ex, HISTORY, ccy='USDT') == page
        assert rows(ex, HISTORY, after=out['billId'], pagingType='2') == rows(ex)[1:]
        assert not rows(ex, HISTORY, after=out['ts'])
        assert not rows(ex, HISTORY, before=out['ts'], pagingType='2')
        assert private_data(ex, 'b', HISTORY, {})[0]['bal'] == '20'
        ex.store.rebuild()
        assert rows(ex, HISTORY, ccy='USDT') == page
        check(ex)


def test_month_end_and_history_start():
    clock = Clock(at('2021-02-01') - 1)
    with Exchange(clock=clock) as ex:
        setup(ex)
        funding.move(ex, 'a', OUT)
        clock.time += 1
        funding.move(ex, 'a', BACK)
        clock.time = at('2021-02-28')
        funding.move(ex, 'a', dict(OUT, clientId='C'))
        clock.time = at('2021-03-31')
        assert clients(ex) == ['C']
        clock.time += 1
        assert clients(ex) == []
        assert clients(ex, HISTORY) == ['C', 'B1']


def test_cursors_limit_and_empty_id():
    clock = Clock(at('2026-01-01'))
    with Exchange(clock=clock) as ex:
        setup(ex)
        start = clock.time
        for n in range(113):
            funding.move(ex, 'a', dict(OUT, clientId=str(n)))
            clock.time += 1
        funding.move(ex, 'a', {k: v for k, v in BACK.items() if k != 'clientId'})
        assert len(rows(ex)) == 100
        assert clients(ex, limit='2') == ['', '112']
        assert clients(ex, limit='2', after=str(start + 3)) == ['2', '1']
        assert clients(ex, limit='2', before=str(start + 5)) == ['7', '6']
        assert clients(ex, limit='2', after=str(start + 10), before=str(start + 6)) == ['9', '8']
        assert not rows(ex, before='99999999999999999999')
        clock.time += 30_000
        first = rows(ex, HISTORY)
        second = rows(ex, HISTORY, pagingType='2', after=first[-1]['billId'])
        assert len(first) == 100
        assert len(second) == 14
        assert len({r['billId'] for r in first + second}) == 114
        assert second[-1]['clientId'] == '0'


@pytest.mark.parametrize(
    ('path', 'p'),
    [
        (RECENT, {'pagingType': '1'}),
        (RECENT, {'begin': '3'}),
        (HISTORY, {'pagingType': '0'}),
        (RECENT, {'ccy': 'USDT,BTC'}),
        (HISTORY, {'clientId': 'not-alnum'}),
        (RECENT, {'limit': '101'}),
        (RECENT, {'type': 'abc'}),
        (HISTORY, {'thirdPartyType': '4'}),
        (RECENT, {'after': '-3'}),
    ],
)
def test_bad_filters(path: str, p: dict[str, str]):
    with Exchange() as ex:
        setup(ex)
        with pytest.raises(ExchangeError) as exc:
            rows(ex, path, **p)
        assert exc.value.code == '51000'
