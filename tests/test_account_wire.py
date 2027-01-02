"""Account projections and amounts use the units of the individual v5 operation."""

from typing import Any

import pytest

from agory import Exchange, ExchangeError
from agory.market import public_data
from agory.trading import ACCOUNT, private_data, trade_request

from tests.test_swap import SPOT, SYM, setup, trade


def test_risk_is_a_compact_snapshot_and_zero_balances_are_omitted() -> None:
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        risk = private_data(ex, 'a', ACCOUNT + 'account-position-risk', {})[0]
        assert set(risk['balData'][0]) == {'ccy', 'eq', 'disEq'}
        assert len(risk['posData']) == 1
        leg = risk['posData'][0]
        assert leg['notionalCcy'] == '1'
        assert leg['posId'] == ex.positions('a')[0].id
        assert 'margin' not in leg
        config = private_data(ex, 'a', ACCOUNT + 'config', {})[0]
        assert config['acctStpMode'] == 'cancel_maker'
        assert 'stpMode' not in config
        coins = private_data(ex, 'a', ACCOUNT + 'balance', {'ccy': 'BTC,USDT,BTC'})[0]
        assert [b['ccy'] for b in coins['details']] == ['USDT']
        ex.transfer('c', 'a', 'USDT', '10000')
        assert private_data(ex, 'c', ACCOUNT + 'balance', {})[0]['details'] == []


def test_fee_group_matches_the_instrument_and_mode() -> None:
    with Exchange() as ex:
        setup(ex, '0.001')
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP', maker_fee='0.0005', taker_fee='0.001')
        requested = {'instType': 'SWAP', 'instId': SYM}
        market = public_data(ex, '/api/v5/public/instruments', requested)[0]
        (listed,) = private_data(ex, 'a', ACCOUNT + 'instruments', requested)
        assert isinstance(market, dict)
        assert market['groupId'] == listed['groupId']
        assert listed['groupId'] in ('4', '5')
        assert private_data(ex, 'a', ACCOUNT + 'instruments', {'instType': 'SPOT', 'instId': SPOT})[
            0
        ]['tradeQuoteCcyList'] == ['USDT']

        def rates(**params: str) -> dict[str, Any]:
            return private_data(ex, 'a', ACCOUNT + 'trade-fee', {'instType': 'SWAP', **params})[0]

        assert len(rates()['feeGroup']) == 2
        ex.set_market_enabled(SYM, enabled=False)
        ex.set_market_enabled(SYM, enabled=True)
        ex.store.rebuild()
        assert (
            private_data(ex, 'a', ACCOUNT + 'instruments', requested)[0]['groupId']
            == listed['groupId']
        )
        selected = rates(instFamily=SPOT)
        assert selected['feeGroup'] == rates(groupId=listed['groupId'])['feeGroup']
        assert selected['feeGroup'][0]['maker'] == '-0.001'
        assert selected['makerU'] == selected['takerU'] == '-0.001'
        assert selected['maker'] == ''
        assert not {'instId', 'instFamily'} & selected.keys()
        for bad in ({'instId': SYM}, {'instFamily': SPOT, 'groupId': '4'}, {'uly': SPOT}):
            with pytest.raises(ExchangeError):
                rates(**bad)


def test_amounts_have_distinct_units_and_limits() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.credit('a', 'BTC', '3')
        assert private_data(
            ex, 'a', ACCOUNT + 'max-size', {'tdMode': 'cash', 'instId': SPOT, 'px': '25'}
        ) == [{'instId': SPOT, 'ccy': 'BTC', 'maxBuy': '400', 'maxSell': '75'}]
        available = private_data(
            ex, 'a', ACCOUNT + 'max-avail-size', {'tdMode': 'cash', 'instId': SPOT + ',ETH-USDT'}
        )
        assert [r['availSell'] for r in available] == ['3', '0']
        assert available[0]['availBuy'] == '10000'
        args = {'tdMode': 'isolated', 'instId': SYM}
        assert private_data(ex, 'a', ACCOUNT + 'max-avail-size', args) == [
            {'instId': SYM, 'availBuy': '10000', 'availSell': '10000'}
        ]
        assert (
            private_data(ex, 'a', ACCOUNT + 'max-size', args | {'leverage': '4'})[0]['maxSell']
            == '408.163265'
        )
        for bad in (
            {'instId': ','.join([SPOT] * 6)},
            {'instId': SPOT + ',' + SYM},
            {'instId': SYM, 'leverage': '3'},
        ):
            with pytest.raises(ExchangeError):
                private_data(ex, 'a', ACCOUNT + 'max-avail-size', args | bad)


def test_margin_and_leverage_responses_are_distinct() -> None:
    with Exchange() as ex:
        setup(ex)
        ex.set_position_mode('a', 'long_short_mode')
        params = {'instId': SYM, 'mgnMode': 'cross'}
        row = trade_request(ex, 'a', ACCOUNT + 'set-leverage', params | {'lever': '4'})['data'][0]
        assert set(row) == {'instId', 'mgnMode', 'lever', 'posSide'}
        sides = private_data(ex, 'a', ACCOUNT + 'leverage-info', params)
        assert [(r['posSide'], r['lever'], r['ccy']) for r in sides] == [
            ('long', '4', ''),
            ('short', '4', ''),
        ]
        ex.set_position_mode('a', 'net_mode')
        trade(ex)
        with pytest.raises(ExchangeError):
            trade_request(
                ex,
                'a',
                ACCOUNT + 'position/margin-balance',
                {'instId': SYM, 'type': 'add', 'amt': '30'},
            )
