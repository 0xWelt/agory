from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from agory import Exchange
from agory.ledger import ISSUER
from agory.models import UNIT, ExchangeError, Movement, fixed, fmt, multiply


if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    'value', ['0', '-1', 'NaN', 'inf', '1.000000001', '-0', ' 3', '1e-4', '3.1.1']
)
def test_invalid_value(value: str) -> None:
    with pytest.raises(ExchangeError):
        fixed(value)


@pytest.mark.parametrize(
    ('value', 'text'),
    [
        (0, '0'),
        (10 * UNIT, '10'),
        (-10 * UNIT, '-10'),
        (-1, '-0.00000001'),
        (UNIT - 1, '0.99999999'),
        (UNIT + 10, '1.0000001'),
        (10**40 * UNIT, '1' + '0' * 40),
        (-(10**40 * UNIT + 1), '-1' + '0' * 40 + '.00000001'),
    ],
)
def test_exact_whole_and_fractional_text(value: int, text: str) -> None:
    assert fmt(value) == text


def test_precision_and_instruments() -> None:
    assert fmt(fixed('100000000000.00000001')) == '100000000000.00000001'
    assert fmt(-fixed('1.020')) == '-1.02'
    assert multiply(fixed('0.01'), fixed('0.000001')) == 1
    with Exchange() as ex:
        pair = ex.add_spot('BTC-USDT')
        assert ex.instrument(pair.symbol) == pair
        pair.validate(fixed('100'), fixed('0.01'))
        with pytest.raises(ExchangeError):
            pair.validate(fixed('99.999'), fixed('0.01'))
        for name in ('BTC-USDT', 'ETH-ETH', 'BTC', 'BTC-USD-SWAP'):
            with pytest.raises(ExchangeError):
                ex.add_spot(name)
        with pytest.raises(ExchangeError, match='precision'):
            ex.add_spot('ETH-USDT', lot_size='0.00000001')


def test_journal_and_retries(tmp_path: Path) -> None:
    path = tmp_path / 'test.db'
    with Exchange.open(path) as ex:
        ex.create_account('A')
        first = ex.credit('A', 'BTC', '10', command_id='fund')
        assert ex.credit('A', 'BTC', '10.000', command_id='fund') == first
        with pytest.raises(ExchangeError, match='already used'):
            ex.credit('A', 'BTC', '11', command_id='fund')
        with pytest.raises(ExchangeError):
            ex.create_account(ISSUER)
    with Exchange.open(path) as ex:
        ex.store.rebuild()
        assert ex.credit('A', 'BTC', '10', command_id='fund') == first
        assert ex.balance('A', 'BTC').available == fixed('10')
        assert ex.balance(ISSUER, 'BTC').total == -fixed('10')
        assert len(ex.bills('A')) == 1
        assert ex.bills('A')[0].available_change == fixed('10')


def test_rejection_and_atomicity() -> None:
    with Exchange() as ex:
        with pytest.raises(ExchangeError, match='unavailable'):
            ex.credit('A', 'BTC', '1', command_id='early')
        ex.create_account('A')
        with pytest.raises(ExchangeError, match='unavailable'):
            ex.credit('A', 'BTC', '1', command_id='early')
        seq = ex.store.sequence
        with pytest.raises(ExchangeError, match='Insufficient'), ex.store.transaction(write=True):
            ex._post('test', 'x', [Movement('A', 'BTC', 1), Movement('B', 'BTC', -1)])
        with pytest.raises(RuntimeError, match='Unbalanced'), ex.store.transaction(write=True):
            ex._post('test', 'x', [Movement('A', 'BTC', 1), Movement('B', 'ETH', -1)])
        assert ex.store.sequence == seq
        assert ex.bills('A') == []


def test_racing_commands(tmp_path: Path) -> None:
    path = tmp_path / 'test.db'
    with Exchange(path) as a, Exchange(path) as b, ThreadPoolExecutor(4) as threads:
        a.create_account('A')
        results = [
            threads.submit(ex.credit, 'A', 'USDT', '10', command_id='abc') for ex in (a, b) * 5
        ]
        assert len({item.result() for item in results}) == 1
        assert b.balance('A', 'USDT').total == fixed('10')
