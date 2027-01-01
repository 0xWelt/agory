from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, ExchangeError
from agory.book import Order

from tests.test_spot import PAIR, audit, setup


if TYPE_CHECKING:
    from pathlib import Path


ETH = 'ETH-USDT'


def test_client_lookup_uses_latest_order_for_this_owner_and_symbol(tmp_path: Path):
    path = tmp_path / 'orders.db'
    with Exchange(path) as ex:
        setup(ex)
        ex.add_spot(ETH)
        ex.credit('A', 'ETH', '3')
        first = ex.place_order('A', PAIR, side='sell', price='101', size='2', client_id='Same')
        ex.amend_order('A', first.order_id, price='100')
        other = ex.place_order('B', PAIR, side='buy', price='100', size='1', client_id='Same')
        assert ex.get_order('B', client_id='Same').id == other.order_id
        partial = ex.get_order('A', client_id='Same')
        assert partial == ex.get_order('A', first.order_id)
        assert partial.state == 'partially_filled'
        with pytest.raises(ExchangeError, match='already in use'):
            ex.place_order('A', ETH, side='sell', price='2', size='1', client_id='Same')
        ex.cancel_order('A', first.order_id)
        second = ex.place_order('A', ETH, side='sell', price='2', size='1', client_id='Same')
        lower = ex.place_order('A', ETH, side='sell', price='2', size='1', client_id='same')
        assert ex.get_order('A', client_id='Same').id == second.order_id
        assert ex.get_order('A', client_id='same').id == lower.order_id
        assert ex.get_order('A', client_id='Same', symbol=PAIR).state == 'canceled'
        assert ex.get_order('A', first.order_id, client_id='same').id == first.order_id
        for owner, name in [('B', 'same'), ('A', 'missing'), ('B', ''), ('unknown', 'Same')]:
            with pytest.raises(ExchangeError, match='does not exist'):
                ex.get_order(owner, client_id=name)
        ex.cancel_order('A', second.order_id)
        latest = ex.place_order('A', PAIR, side='sell', price='102', size='1', client_id='Same')
        # Simulate reopening a database created before the expression index.
        ex.store.db.execute('DROP INDEX IF EXISTS client_order')

    with Exchange(path) as ex:
        ex.store.rebuild()
        assert ex.get_order('A', client_id='Same', symbol=PAIR).id == latest.order_id
        assert ex.get_order('A', client_id='Same', symbol=ETH).id == second.order_id
        assert ex.get_order('B', client_id='Same').id == other.order_id
        audit(ex)


def test_lookup_and_rejection_do_not_materialize_the_book():
    with Exchange() as ex:
        setup(ex)
        order = ex.place_order('A', PAIR, side='sell', price='101', size='1', client_id='One')
        with patch.object(ex.store, 'records', wraps=ex.store.records) as records:
            assert ex.get_order('A', client_id='One').id == order.order_id
            with pytest.raises(ExchangeError, match='already in use'):
                ex.place_order('A', PAIR, side='sell', price='102', size='1', client_id='One')
            assert not any(call.args[0] is Order for call in records.call_args_list)
