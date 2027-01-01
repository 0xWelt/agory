from dataclasses import replace
from random import Random
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from agory import Exchange, ExchangeError, journal
from agory.book import Order, OrderBook, depth, plan
from agory.models import UNIT, fixed

from tests.test_book import order
from tests.test_spot import PAIR, audit, setup


if TYPE_CHECKING:
    from pathlib import Path


def test_incremental_book_agrees_with_full_sort():
    rng = Random(103)
    live: dict[str, Order] = {}
    book = OrderBook()
    for seq in range(1, 501):
        closed = []
        changed = []
        action = rng.randrange(5)
        if not live or action < 2:
            row = order(seq, rng.randint(98, 102), rng.randint(2, 6), rng.choice(['buy', 'sell']))
            live[row.id] = row
            changed.append(row)
        else:
            key = rng.choice(list(live))
            previous = live[key]
            if action == 2 or previous.remaining <= UNIT:
                del live[key]
                closed.append(key)
            else:
                if action == 3:
                    updated = replace(
                        previous, filled=previous.filled + UNIT, state='partially_filled'
                    )
                else:
                    updated = replace(previous, price=rng.randint(98, 102) * UNIT, priority=seq)
                changed.append(updated)
                live[key] = updated
        book.update(seq, changed, closed)
        assert book.orders == live
        assert book.depth(3) == depth(live.values(), 3)
        side = rng.choice(['sell', 'buy'])
        kind = rng.choice(['limit', 'market', 'ioc', 'fok', 'post_only'])
        stp = rng.choice(
            ['cancel_taker', 'cancel_maker'] + ([] if kind == 'fok' else ['cancel_both'])
        )
        taker = replace(
            order(900, rng.randint(97, 103), rng.randint(1, 50), side, rng.choice(['A', 'B'])),
            kind=kind,
            budget=300 * UNIT if kind == 'market' and side == 'buy' else 0,
            stp=stp,
        )
        assert book.opposite(taker).size == sum(
            o.remaining for o in live.values() if o.side != side
        )
        assert plan(taker, book, UNIT) == plan(taker, live.values(), UNIT)


def test_external_revisions_reopen_and_priority(tmp_path: Path):
    path = tmp_path / 'exchange.db'
    with Exchange(path) as ex:
        setup(ex)
        first = ex.place_order('A', PAIR, side='sell', size='3', price='100').order_id
        second = ex.place_order('A', PAIR, side='sell', size='3', price='100').order_id
        book = ex.order_book(PAIR)
        assert book['asks'] == [(fixed('100'), fixed('6'), 2)]
        book['asks'].clear()
        with Exchange(path) as other:
            other.amend_order('A', first, size='2')
            assert ex.order_book(PAIR)['asks'] == [(fixed('100'), fixed('5'), 2)]
            ex.place_order('B', PAIR, side='buy', size='1', price='100')
            assert other.get_order('A', first).remaining == fixed('1')
            other.amend_order('A', first, size='3')
            assert ex.order_book(PAIR)['asks'] == [(fixed('100'), fixed('5'), 2)]
        ex.store.rebuild()
    with Exchange(path) as ex:
        ex.place_order('B', PAIR, side='buy', size='2', price='100')
        assert ex.get_order('A', second).remaining == fixed('1')
        assert ex.get_order('A', first).remaining == fixed('2')
        audit(ex)


def test_read_own_writes_does_not_publish_a_failed_cancel():
    with Exchange() as ex:
        setup(ex)
        a = ex.place_order('A', PAIR, side='sell', size='1', price='101')
        b = ex.place_order('A', PAIR, side='sell', size='1', price='102')
        assert len(ex.order_book(PAIR)['asks']) == 2

        def fail() -> str:
            ex._cancel(ex.get_order('A', a.order_id), 'user')
            assert ex.order_book(PAIR)['asks'] == [(fixed('102'), UNIT, 1)]
            raise ExchangeError('51000', 'rollback')

        with pytest.raises(ExchangeError, match='rollback'):
            ex.store.execute('A', None, [], fail)
        ex.cancel_order('A', b.order_id)
        assert ex.order_book(PAIR)['asks'] == [(fixed('101'), UNIT, 1)]
        audit(ex)


def test_book_delta_and_catch_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / 'market.db'
    with Exchange(path) as ex:
        setup(ex)
        with pytest.raises(RuntimeError, match='transaction'):
            ex.store.book(PAIR)
        orders = [ex.place_order('A', PAIR, side='sell', size='1', price='100') for _ in range(4)]
        assert ex.order_book(PAIR)['asks'][0][2] == 4
        old = ex.store.book_sequence(PAIR)
        with patch.object(ex.store, 'records', wraps=ex.store.records) as records:
            assert ex.order_book(PAIR)['asks'][0][2] == 4
            records.assert_not_called()
            with Exchange(path) as writer:
                writer.amend_order('A', orders[-1].order_id, price='102')
            assert ex.order_book(PAIR)['asks'][0][2] == 3
            records.assert_called_once_with(Order, symbol=PAIR, active=True, since=old)
        monkeypatch.setattr(journal, '_MAX_CLOSED', 1)
        for receipt in orders[:3]:
            ex.cancel_order('A', receipt.order_id)
        assert ex.order_book(PAIR)['asks'] == [(fixed('102'), UNIT, 1)]
        audit(ex)
