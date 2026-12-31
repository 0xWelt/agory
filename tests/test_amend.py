import pytest

from agory import Exchange, ExchangeError
from agory.models import fixed


def test_reduce_and_reprice_partially_filled() -> None:
    with Exchange() as ex:
        ex.add_spot('BTC-USDT')
        ex.create_account('alice')
        ex.create_account('bob')
        ex.credit('alice', 'BTC', '10')
        ex.credit('bob', 'USDT', '1000')
        oid = ex.place_order('alice', 'BTC-USDT', side='sell', size='10', price='100').order_id
        ex.place_order('bob', 'BTC-USDT', side='buy', size='4', price='100')
        ex.amend_order('alice', oid, size='7')
        assert ex.balance('alice', 'BTC').frozen == fixed('3')
        assert ex.get_order('alice', oid).filled == fixed('4')
        ex.place_order('bob', 'BTC-USDT', side='buy', size='2', price='90')
        ex.amend_order('alice', oid, price='89', request_id='change')
        order = ex.get_order('alice', oid)
        assert order.request_id == 'change'
        assert order.remaining == fixed('1')
        assert order.value == fixed('580')
        assert ex.balance('alice', 'BTC').frozen == fixed('1')
        ex.amend_order('alice', oid, size='6')
        assert ex.balance('alice', 'BTC').frozen == 0
        assert not ex.orders('alice')


def test_failed_change_is_atomic_and_scoped() -> None:
    with Exchange() as ex:
        ex.add_spot('BTC-USDT')
        ex.create_account('alice')
        ex.create_account('bob')
        ex.credit('alice', 'USDT', '100')
        oid = ex.place_order('alice', 'BTC-USDT', side='buy', size='1', price='90').order_id
        before = ex.store.sequence
        with pytest.raises(ExchangeError, match='does not exist'):
            ex.amend_order('bob', oid, price='200', cancel_on_fail=True)
        with pytest.raises(ExchangeError, match='Insufficient'):
            ex.amend_order('alice', oid, price='200')
        assert ex.store.sequence == before
        assert ex.balance('alice', 'USDT').frozen == fixed('90')
        for _ in range(2):
            with pytest.raises(ExchangeError, match='Insufficient'):
                ex.amend_order('alice', oid, price='200', cancel_on_fail=True, command_id='repeat')
        assert ex.balance('alice', 'USDT').available == fixed('100')
        assert ex.get_order('alice', oid).reason == 'amend_failed'


@pytest.mark.parametrize(('new_size', 'winner'), [('1', 'alice'), ('3', 'bob')])
def test_queue_priority(new_size: str, winner: str) -> None:
    with Exchange() as ex:
        ex.add_spot('BTC-USDT')
        for name in ('alice', 'bob', 'carol'):
            ex.create_account(name)
            ex.credit(name, 'BTC', '5')
        ex.credit('carol', 'USDT', '100')
        oid = ex.place_order('alice', 'BTC-USDT', side='sell', size='2', price='100').order_id
        ex.place_order('bob', 'BTC-USDT', side='sell', size='2', price='100')
        ex.amend_order('alice', oid, size=new_size)
        ex.place_order('carol', 'BTC-USDT', side='buy', size='1', price='100')
        assert ex.balance(winner, 'USDT').available == fixed('100')
