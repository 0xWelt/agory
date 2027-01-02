"""Ledger evidence for master-initiated and member-initiated transfers."""

import sqlite3
from typing import TYPE_CHECKING

import pytest

from agory import Exchange, ExchangeError, asset_bills, funding
from agory.asset_bills import MEMBERS
from agory.funding import STATUS, move, wallet
from agory.models import UNIT
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, private_data
from agory.ws import Subscription

from tests.test_swap import SPOT, Clock, check, setup, trade


if TYPE_CHECKING:
    from pathlib import Path

START = 1_664_323_200_000
USER = 'member01'
BODY = {'ccy': 'USDT', 'amt': '1', 'type': '1', 'from': '18', 'to': '18', 'subAcct': USER}


def group(ex: Exchange):
    setup(ex)
    ex.create_account(USER, master='a')
    ex.credit(USER, 'USDT', '100')
    ex.create_account('foreign', master='b')


@pytest.mark.parametrize('origin', ['6', '18'])
@pytest.mark.parametrize('dest', ['6', '18'])
@pytest.mark.parametrize('kind', ['1', '2', '3'])
def test_ledger_legs_and_transfer_state(kind: str, origin: str, dest: str):
    with Exchange(clock=Clock(START)) as ex:
        group(ex)
        actor = USER if kind == '3' else 'a'
        sender, receiver = ('a', USER) if kind == '1' else (USER, 'a')
        if origin == '6':
            move(ex, sender, {'from': '18', 'to': '6', 'ccy': 'USDT', 'amt': '5'})
        source = sender if origin == '18' else wallet(sender)
        target = receiver if dest == '18' else wallet(receiver)
        before = ex.balance(source, 'USDT').total, ex.balance(target, 'USDT').total
        body = BODY | {'type': kind, 'from': origin, 'to': dest, 'clientId': 'test1'}
        if kind == '3':
            del body['subAcct']
        receipt = move(ex, actor, body)
        assert ex.balance(source, 'USDT').total == before[0] - UNIT
        assert ex.balance(target, 'USDT').total == before[1] + UNIT
        params = {'type': kind, 'transId': receipt['transId']}
        (state,) = private_data(ex, actor, STATUS, params)
        assert (state['subAcct'], state['type'], state['state']) == (USER, kind, 'success')
        assert not private_data(ex, 'b', STATUS, params)
        assert not private_data(ex, actor, STATUS, {'clientId': 'test1'})
        (index,) = private_data(ex, 'a', MEMBERS, {})
        master_leg = ex.bills(source if kind == '1' else target, limit=1)[0]
        assert index == {
            'type': '0' if kind == '1' else '1',
            'ccy': 'USDT',
            'subAcct': USER,
            'amt': '1',
            'ts': str(START),
            'billId': master_leg.id,
        }
        assert master_leg.reference == receipt['transId']
        for account, code, sign in [(sender, origin, '-1'), (receiver, dest, '1')]:
            if code == '6':
                expected = {'a': {'-1': '20', '1': '21'}, USER: {'-1': '22', '1': '23'}}[account][
                    sign
                ]
                (leg,) = private_data(ex, account, asset_bills.RECENT, {'type': expected})
                assert (leg['type'], leg['balChg']) == (expected, sign)
            else:
                leg = private_data(ex, account, ACCOUNT + 'bills', {'type': '1'})[0]
                assert leg['balChg'] == sign
        check(ex)


def test_history_clock_client_ids_and_both_streams(tmp_path: Path):
    path = tmp_path / 'group.db'
    clock = Clock(START - 1)
    with Exchange(path, clock=clock) as ex:
        group(ex)
        move(ex, 'a', BODY)
        clock.time = START
        watchers = {
            user: Subscription({'channel': 'balance_and_position'}) for user in ('a', USER, 'b')
        }
        for user, sub in watchers.items():
            sub.read(ex, user)
        move(ex, 'a', dict(BODY, clientId='grant'))
        clock.time += 1
        move(
            ex,
            USER,
            {'type': '3', 'from': '18', 'to': '18', 'ccy': 'USDT', 'amt': '1', 'clientId': 'grant'},
        )
        for user, wanted in [('a', ['9998', '9999']), (USER, ['102', '101']), ('b', [])]:
            messages = [r for f in watchers[user].read(ex, user) for r in f['data']]
            assert [r['eventType'] for r in messages] == ['transferred'] * len(wanted)
            assert [r['balData'][0]['cashBal'] for r in messages] == wanted
        ex.store.rebuild()
    with Exchange(path, clock=clock) as ex:

        def page(**p: str) -> list[str]:
            return [r['type'] for r in private_data(ex, 'a', MEMBERS, p)]

        assert page() == ['1', '0']
        assert page(ccy='USDT', subAcct=USER, type='0') == ['0']
        assert page(ccy='BTC') == page(subAcct='foreign') == []
        assert page(before=str(START)) == ['1']
        assert page(after=str(START + 1)) == ['0']
        assert page(limit='1') == ['1']
        assert not private_data(ex, 'b', MEMBERS, {})
        with pytest.raises(ExchangeError, match='main account'):
            private_data(ex, USER, MEMBERS, {})
        for p in (
            {'after': 'bad'},
            {'type': '2'},
            {'ccy': 'BTC,USDT'},
            {'limit': '101'},
            {'clientId': 'grant'},
        ):
            with pytest.raises(ExchangeError):
                private_data(ex, 'a', MEMBERS, p)
        clock.time += funding.WINDOW + 1
        assert page() == ['1', '0']
        assert not private_data(ex, 'a', STATUS, {'type': '1', 'clientId': 'grant'})


@pytest.mark.parametrize(
    ('actor', 'patch', 'code'),
    [
        ('a', {'subAcct': 'foreign'}, '58115'),
        ('a', {'subAcct': 'missing'}, '58115'),
        ('a', {'subAcct': ''}, '50014'),
        (USER, {'type': '2'}, '58128'),
        ('a', {'type': '3'}, '58127'),
        (USER, {'type': '3'}, '58129'),
        ('a', {'type': '2', 'amt': '101'}, '58116'),
    ],
)
def test_wrong_direction_account_or_amount_has_no_effect(
    actor: str, patch: dict[str, str], code: str
):
    with Exchange() as ex:
        group(ex)
        seq = ex.store.sequence
        with pytest.raises(ExchangeError) as failed:
            move(ex, actor, BODY | patch)
        assert failed.value.code == code
        assert ex.store.sequence == seq


def test_risk_applies_to_debited_member_and_index_failure_rolls_back():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        group(ex)
        ex.place_order(USER, SPOT, side='buy', size='0.1', price='90')
        with pytest.raises(ExchangeError, match='available'):
            move(ex, 'a', dict(BODY, type='2', amt='92'))
        trade(ex, size='0.1', mode='cross', buyer=USER)
        clock.time += MAX_AGE + 1
        with pytest.raises(ExchangeError, match='risk'):
            move(ex, 'a', dict(BODY, type='2'))
        seq = ex.store.sequence
        ex.store.db.execute(
            "CREATE TEMP TRIGGER fail_index BEFORE INSERT ON events WHEN NEW.kind='MemberBill' "
            "BEGIN SELECT RAISE(ABORT,'member bill failed'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match='member bill failed'):
            move(ex, 'a', BODY)
        assert ex.store.sequence == seq
        assert not private_data(ex, 'a', MEMBERS, {})
        check(ex)
