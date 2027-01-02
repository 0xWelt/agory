"""USD equity across filtered views, trading and funding, marks and private snapshots."""

import pytest

from agory import Exchange, funding
from agory.models import UNIT, fmt
from agory.subaccounts import TRADING
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, account_row, private_data
from agory.valuation import PATH
from agory.ws import Subscription

from tests.test_account_mode import change
from tests.test_swap import SPOT, Clock, setup, spot, trade


def test_account_currency_filter_only_selects_rows():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.credit('a', 'BTC', '2')
        ex.place_order('a', SPOT, side='sell', price='107', size='1')
        funding.move(ex, 'a', {'from': '18', 'to': '6', 'amt': '12', 'ccy': 'USDT'})
        row = account_row(ex, 'a', 'BTC')
        assert row['totalEq'] == '10188'
        assert account_row(ex, 'a', 'NONEXISTENT')['totalEq'] == '10188'
        assert account_row(ex, 'a', 'USDT')['totalEq'] == '10188'
        assert (
            private_data(ex, 'a', PATH, {'ccy': 'USD'})[0]['details']['trading'] == row['totalEq']
        )
        (coin,) = row['details']
        assert coin['eq'] == '2'
        assert coin['eqUsd'] == '200'
        sub = Subscription({'channel': 'account', 'ccy': 'BTC'})
        assert sub.read(ex, 'a')[0]['data'] == [row]
        spot(ex, '104')
        clock.time += 5000
        update = sub.read(ex, 'a')[0]['data'][0]
        assert update['totalEq'] == '10192'
        assert update['details'][0]['eqUsd'] == '204'
        assert update == account_row(ex, 'a', 'BTC')


def test_member_views_and_cold_assets_do_not_hide_other_currencies():
    with Exchange(clock=Clock()) as ex:
        setup(ex, cold=True)
        ex.create_account('member01', master='a')
        ex.credit('member01', 'BTC', '0.25')
        ex.credit('member01', 'USDT', '5')
        request = {'subAcct': 'member01'}
        row = private_data(ex, 'a', TRADING, request)[0]
        assert row == account_row(ex, 'member01')
        assert row['totalEq'] == ''
        assert {c['ccy']: c['eqUsd'] for c in row['details']} == {'BTC': '', 'USDT': '5'}
        assert account_row(ex, 'a')['totalEq'] == '10000'
        spot(ex)
        assert private_data(ex, 'a', TRADING, request)[0]['totalEq'] == '30'


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_marked_equity_and_isolated_slice(mode: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, mode=mode)
        spot(ex, '102')
        (position,) = ex.positions('a')
        row = account_row(ex, 'a')
        (usdt,) = row['details']
        assert row['totalEq'] == usdt['eqUsd'] == usdt['eq'] == '10001'
        assert usdt['upl'] == '1'
        assert usdt['isoUpl'] == ('1' if mode == 'isolated' else '0')
        assert (
            row['isoEq']
            == usdt['isoEq']
            == (fmt(position.margin + UNIT) if mode == 'isolated' else '0')
        )
        assert (
            private_data(ex, 'a', ACCOUNT + 'account-position-risk', {})[0]['balData'][0]['eq']
            == '10001'
        )
        clock.time += MAX_AGE + 1
        stale = account_row(ex, 'a')
        assert stale['totalEq'] == stale['details'][0]['eqUsd'] == ''
        assert stale['details'][0]['cashBal'] == '10000'
        assert stale['isoEq'] == ('' if mode == 'isolated' else '0')


def test_spot_mode_and_zero_currency_tombstone():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        change(ex)
        row = account_row(ex, 'a')
        (usdt,) = row['details']
        assert usdt['eqUsd'] == row['totalEq'] == '10000'
        assert row['isoEq'] == ''
        assert all(usdt[key] == '' for key in ('isoUpl', 'upl', 'isoEq', 'imr', 'mmr', 'availEq'))
        sub = Subscription({'channel': 'account'})
        sub.read(ex, 'a')
        ex.transfer('a', 'b', 'USDT', '10000')
        clock.time += 50
        update = sub.read(ex, 'a')[0]['data'][0]
        assert update['totalEq'] == update['details'][0]['eqUsd'] == '0'
        assert account_row(ex, 'a')['details'] == []


def test_account_total_sums_unrounded_conversions_once():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.create_account('tiny')
        for code in ('ONE', 'TWO'):
            ex.credit('tiny', code, '0.00000001')
            ex.credit('seller', code, '1')
            symbol = code + '-USDT'
            ex.add_spot(symbol)
            ex.place_order('seller', symbol, side='sell', price='0.5', size='1')
            ex.place_order('buyer', symbol, side='buy', price='0.5', size='1')
        result = account_row(ex, 'tiny')
        assert all(row['eqUsd'] == '0' for row in result['details'])
        assert (
            result['totalEq']
            == private_data(ex, 'tiny', PATH, {'ccy': 'USD'})[0]['totalBal']
            == '0.00000001'
        )


def test_many_currencies_use_one_anchor_lookup_and_keep_missing_values_unknown():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for i in range(7):
            code = 'C' + str(i)
            symbol = code + '-USDT'
            ex.credit('a', code, '1.25')
            ex.credit('seller', code, '1')
            ex.add_spot(symbol)
            ex.place_order('seller', symbol, side='sell', price='2', size='1')
            ex.place_order('buyer', symbol, side='buy', price='2', size='1')
        queries: list[str] = []
        ex.store.db.set_trace_callback(queries.append)
        try:
            row = account_row(ex, 'a', 'C4,USDT,C4,C2')
        finally:
            ex.store.db.set_trace_callback(None)
        assert len([q for q in queries if 'IndexTrade' in q]) == 1
        assert [r['ccy'] for r in row['details']] == ['C4', 'USDT', 'C2']
        assert (
            row['totalEq']
            == private_data(ex, 'a', PATH, {'ccy': 'USDT'})[0]['totalBal']
            == '10017.5'
        )
        ex.credit('a', 'UNLISTED', '1')
        assert account_row(ex, 'a', 'C2')['totalEq'] == ''
        assert account_row(ex, 'a', 'C2')['details'][0]['eqUsd'] == '2.5'
        clock.time += MAX_AGE + 1
        assert account_row(ex, 'a', 'C2')['details'][0]['eqUsd'] == ''
        assert account_row(ex, 'a', 'USDT')['details'][0]['eqUsd'] == '10000'
