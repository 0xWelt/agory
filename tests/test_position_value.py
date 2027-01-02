"""Linear SWAP display values must agree across REST, risk and private snapshots."""

import pytest

from agory import Exchange
from agory.models import UNIT, fixed, fmt
from agory.swap import MAX_AGE
from agory.trading import ACCOUNT, account_row, private_data
from agory.ws import Subscription

from tests.test_swap import SYM, Clock, setup, spot, trade
from tests.test_swap_streams import POS


def leg(ex: Exchange, name: str = 'a') -> dict[str, str]:
    return private_data(ex, name, ACCOUNT + 'positions', {})[0]


def test_marked_cross_requirement_and_valuation_do_not_move_cash():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        for name in ('a', 'b'):
            ex.set_leverage(name, SYM, '2.5', mode='cross')
        trade(ex, mode='cross', size='2')
        spot(ex, '104')
        before = ex.balance('a', 'USDT'), ex.store.sequence
        for name, sign in [('a', ''), ('b', '-')]:
            row = leg(ex, name)
            assert row['markPx'] == '102'
            assert row['last'] == '100'
            assert row['usdPx'] == '1'
            assert row['notionalUsd'] == '204'
            assert row['imr'] == '81.6'
            assert row['upl'] == sign + '4'
            assert row['uplRatio'] == sign + '0.0490196'
            assert row['uplLastPx'] == row['uplRatioLastPx'] == '0'
            assert row == Subscription(POS).read(ex, name)[0]['data'][0]
            assert account_row(ex, name)['details'][0]['imr'] == row['imr']
            risk = private_data(ex, name, ACCOUNT + 'account-position-risk', {})[0]['posData'][0]
            assert risk['notionalUsd'] == row['notionalUsd']
            assert risk['notionalCcy'] == '2'
        assert before == (ex.balance('a', 'USDT'), ex.store.sequence)


def test_adding_isolated_funds_never_rebases_returns():
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 5, mode='isolated')
        trade(ex)
        spot(ex, '104')
        first = leg(ex)
        assert first['imr'] == ''
        assert first['margin'] == '20'
        assert first['upl'] == '2'
        assert first['uplRatio'] == '0.1'
        ex.adjust_margin('a', SYM, '20')
        second = leg(ex)
        assert second['margin'] == '40'
        assert second['uplRatio'] == first['uplRatio']
        assert first['liqPx'] != second['liqPx']


@pytest.mark.parametrize('mode', ['isolated', 'cross'])
def test_last_trade_with_stale_reference_and_close(mode: str):
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 5, mode=mode)
        trade(ex, mode=mode)
        viewer = Subscription(POS)
        viewer.read(ex, 'a')
        # Keep the independent spot pair available to restore an expired mark.
        ex.create_account('another')
        ex.credit('another', 'USDT', '10000')
        trade(ex, '101', mode=mode, buyer='c', seller='another')
        row = leg(ex)
        assert row['last'] == '101'
        assert row['uplLastPx'] == '1'
        assert leg(ex, 'b')['uplLastPx'] == '-1'
        assert row['upl'] != row['uplLastPx']
        if mode == 'isolated':
            assert row['uplRatioLastPx'] == '0.05'
        else:
            assert row['uplRatioLastPx'] == fmt(UNIT**2 // fixed(row['imr']))
        clock.time += MAX_AGE + 1
        stale = leg(ex)
        assert stale['last'] == '101'
        assert stale['uplLastPx'] == '1'
        assert stale['notionalUsd'] == stale['upl'] == stale['uplRatio'] == stale['imr'] == ''
        assert stale['uplRatioLastPx'] == ('0.05' if mode == 'isolated' else '')
        assert viewer.read(ex, 'a')[0]['data'][0] == stale
        spot(ex)
        clock.time += 100
        trade(ex, '99', buyer='b', seller='a', mode=mode)
        close = viewer.read(ex, 'a')[0]['data'][0]
        flat = private_data(ex, 'a', ACCOUNT + 'positions', {'posId': row['posId']})[0]
        for closed in (close, flat):
            assert closed['last'] == '99'
            assert (
                closed['pos']
                == closed['upl']
                == closed['uplLastPx']
                == closed['notionalUsd']
                == '0'
            )
            assert closed['uplRatioLastPx'] == closed['uplRatio'] == ''
