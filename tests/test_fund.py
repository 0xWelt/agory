"""Market-specific daily security fund history from the local double-entry ledger."""

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, fund
from agory.history import DAY
from agory.ledger import INSURANCE
from agory.market import public_data
from agory.models import UNIT
from agory.server import create_app

from tests.okx import REST, check_row
from tests.test_swap import SPOT, SYM, Clock, check, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

QUERY = {'instType': 'SWAP', 'instFamily': SPOT}


def read(ex: Exchange, **params: str) -> dict[str, Any]:
    (row,) = public_data(ex, fund.PATH, QUERY | params)
    assert isinstance(row, dict)
    assert not check_row(REST['GET ' + fund.PATH], row)
    return row


def test_daily_rebalance_collapses_to_net_and_includes_history_before_window(tmp_path: Path):
    db = tmp_path / 'fund.db'
    clock = Clock()
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        first = fund.rebalance(ex, SYM, '200', command_id='reserve')
        assert fund.rebalance(ex, SYM, '200', command_id='reserve') == first
        assert read(ex)['details'] == []
        clock.time = fund.CLOSE
        assert read(ex)['details'] == [
            {
                'ts': str(fund.CLOSE),
                'type': 'rebalance',
                'amt': '200',
                'ccy': 'USDT',
                'balance': '200',
            }
        ]
        fund.rebalance(ex, SYM, '10')
        fund.rebalance(ex, SYM, '10', add=False)
        clock.time += DAY
        assert len(read(ex)['details']) == 1
        fund.rebalance(ex, SYM, '5')
        fund.rebalance(ex, SYM, '20.00000001', add=False)
        clock.time = fund.CLOSE + 30 * DAY
        before = read(ex)
        assert before['total'] == '184.99999999'
        assert before['details'] == [
            {
                'ts': str(fund.CLOSE + 2 * DAY),
                'type': 'rebalance',
                'ccy': 'USDT',
                'balance': '184.99999999',
                'amt': '-15.00000001',
            }
        ]
        ex.store.rebuild()
        check(ex)
    with Exchange(db, clock=clock) as ex:
        assert read(ex) == before
        clock.time += 2 * DAY
        assert read(ex)['details'] == []
        assert read(ex)['total'] == before['total']


def test_real_liquidation_loss_is_attributed_to_the_correct_family():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        ex.add_spot('ETH-USDT')
        ex.add_swap('ETH-USDT-SWAP')
        fund.rebalance(ex, 'ETH-USDT-SWAP', '70')
        fund.rebalance(ex, SYM, '100')
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side='buy', price='80', size='1')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        assert ex.liquidations('a')[0].insurance == 10 * UNIT
        assert ex.balance(INSURANCE, 'USDT').total == 160 * UNIT
        assert read(ex)['details'] == []
        clock.time = fund.CLOSE
        loss = read(ex, type='bankruptcy_loss')
        assert loss['total'] == '160'
        assert loss['details'] == [
            {
                'type': 'bankruptcy_loss',
                'balance': '90',
                'amt': '-10',
                'ccy': 'USDT',
                'ts': str(fund.CLOSE),
            }
        ]
        eth = read(ex, instFamily='ETH-USDT')
        assert eth['total'] == loss['total']
        assert len(eth['details']) == 1
        assert eth['details'][0]['balance'] == '70'
        assert read(ex, type='liquidation_balance_deposit')['details'] == []
        assert read(ex, type='rebalance')['details'][0]['balance'] == '90'
        with pytest.raises(ValueError, match='Insufficient'):
            fund.rebalance(ex, SYM, '91', add=False)
        assert read(ex, type='bankruptcy_loss') == loss
        check(ex)


def test_window_bounds_and_cursors_leave_balances_unchanged():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        for _ in range(33):
            fund.rebalance(ex, SYM, '1')
            clock.time += DAY
        rows = read(ex)['details']
        assert len(rows) == 30
        assert rows[0]['balance'] == '33'
        assert rows[-1]['balance'] == '4'
        assert read(ex, limit='2')['details'] == rows[:2]
        assert read(ex, after=rows[0]['ts'], before=rows[4]['ts'])['details'] == rows[1:4]
        assert read(ex, before=rows[0]['ts'])['details'] == []
        assert read(ex, after=rows[-1]['ts'])['details'] == []
        with pytest.raises(ValueError, match='perpetual'):
            fund.rebalance(ex, SPOT, '1')


def test_http_errors_and_public_ip_quota():
    app = create_app()
    with TestClient(app) as client:
        for extra, status, code in [
            ({'instType': ''}, 400, '50014'),
            ({'instFamily': ''}, 400, '50014'),
            ({'instFamily': 'MISSING-USDT'}, 200, '51014'),
            ({'type': 'platform_revenue'}, 400, '51000'),
            ({'type': 'adl'}, 400, '51000'),
            ({'before': 'broken'}, 400, '51000'),
            ({'limit': '101'}, 400, '51000'),
            ({'limit': '0'}, 400, '51000'),
            ({'instType': 'SPOT'}, 400, '51000'),
        ]:
            response = client.get(fund.PATH, params=QUERY | extra)
            assert (response.status_code, response.json()['code']) == (status, code)
        assert client.get(fund.PATH, params=QUERY).json()['data'] == [
            {**QUERY, 'total': '0', 'details': []}
        ]
        assert client.get(fund.PATH, params=QUERY).json()['code'] == '50011'
