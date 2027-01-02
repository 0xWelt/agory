"""Explicit selectors can identify a flat position or an emptied balance."""

import pytest

from agory import Exchange, ExchangeError
from agory.history import DAY
from agory.trading import ACCOUNT, private_data

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


POSITIONS = ACCOUNT + 'positions'
HISTORY = ACCOUNT + 'positions-history'


def test_empty_balance_requires_prior_ownership_and_an_explicit_currency() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.transfer('a', 'b', 'USDT', '10000')
        assert private_data(ex, 'a', ACCOUNT + 'balance', {})[0]['details'] == []
        (coin,) = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'USDT,BTC,USDT'})[0]['details']
        assert coin['ccy'] == 'USDT'
        assert coin['cashBal'] == coin['availBal'] == coin['eq'] == '0'


@pytest.mark.parametrize('age', [30 * DAY - 1, 30 * DAY, 30 * DAY + 1])
def test_closed_position_visibility_and_id_reuse_at_expiry(age: int) -> None:
    clock = Clock(1704067200000)
    with Exchange(clock=clock) as ex:
        setup(ex, '0.001', initial_limit='0.05')
        trade(ex)
        (start,) = private_data(ex, 'a', POSITIONS, {})
        key = start['posId']
        assert start['tradeId'] == ex.trades(SYM)[0].id
        assert start['fee'] == '-0.1'
        clock.time += 1000
        trade(ex, '105', buyer='b', seller='a')
        assert private_data(ex, 'a', POSITIONS, {}) == []
        assert private_data(ex, 'a', POSITIONS, {'instType': 'SWAP'}) == []
        clock.time += age
        for arg in ({'posId': key}, {'instId': SYM}, {'instId': SYM, 'posId': key}):
            rows = private_data(ex, 'a', POSITIONS, arg)
            if age > 30 * DAY:
                assert not rows
            else:
                (flat,) = rows
                assert flat['posId'] == key
                assert flat['pos'] == flat['fee'] == '0'
                assert flat['tradeId'] == ex.trades(SYM)[0].id
        assert not private_data(ex, 'b', POSITIONS, {'posId': key})
        assert not private_data(ex, 'c', POSITIONS, {'instId': SYM})
        (past,) = private_data(ex, 'a', HISTORY, {'posId': key})
        assert past['fee'] == '-0.205'
        assert past['pnl'] == '5'
        spot(ex)
        trade(ex)
        (opened,) = private_data(ex, 'a', POSITIONS, {})
        assert (opened['posId'] == key) is (age <= 30 * DAY)
        assert opened['cTime'] == str(clock.time)
        assert opened['pnl'] == '0'
        assert opened['fee'] == '-0.1'
        assert opened['tradeId'] == ex.trades(SYM)[0].id


def test_positions_qualified_by_instrument_mode_and_trade() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        with pytest.raises(ExchangeError):
            private_data(ex, 'a', POSITIONS, {'instType': 'SWAP', 'instId': SPOT})
        trade(ex)
        isolated = ex.trades(SYM)[0].id
        trade(ex, mode='cross')
        cross = ex.trades(SYM)[0].id
        rows = private_data(ex, 'a', POSITIONS, {'instId': SYM})
        assert len({row['posId'] for row in rows}) == 2
        assert {row['mgnMode']: row['tradeId'] for row in rows} == {
            'isolated': isolated,
            'cross': cross,
        }
        trade(ex, buyer='b', seller='a')
        assert len(private_data(ex, 'a', POSITIONS, {})) == 1
        assert len(private_data(ex, 'a', POSITIONS, {'instId': SYM})) == 2


def test_history_separates_full_closures_even_at_the_same_millisecond() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex, initial_limit='0.05')
        trade(ex, size='3')
        trade(ex, '102', '2', buyer='b', seller='a')
        trade(ex, '105', '1', buyer='b', seller='a')
        trade(ex, size='2')
        trade(ex, '104', '1', buyer='b', seller='a')
        later, prior = private_data(ex, 'a', HISTORY, {})
        assert later['posId'] == prior['posId']
        assert (later['type'], later['closeTotalPos'], later['pnl']) == ('1', '1', '4')
        assert (prior['type'], prior['closeTotalPos'], prior['pnl']) == ('2', '3', '9')
        assert prior['closeAvgPx'] == '103'
        assert {x['posId'] for x in private_data(ex, 'a', POSITIONS, {})} == {prior['posId']}
