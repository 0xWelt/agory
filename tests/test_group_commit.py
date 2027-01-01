"""Queued single orders retain their own outcomes and a shared commit barrier."""

import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.market import inst_id_code
from agory.models import Account, ExchangeError, fixed
from agory.risk import RiskDriver
from agory.server import create_app
from agory.writer import CommandWriter

from tests.test_private_http import LIMIT, ORDER, signed
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

PAIR = 'BTC-USDT'


@asynccontextmanager
async def stalled(writer: CommandWriter) -> AsyncGenerator[None]:
    """Accumulate submissions deterministically while a prior job occupies the worker."""
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def wait() -> None:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    task = asyncio.create_task(writer.submit(wait))
    try:
        await asyncio.wait_for(started.wait(), 3)
        yield
        await asyncio.sleep(0)
    finally:
        release.set()
        await task


def seed(ex: Exchange) -> None:
    ex.add_spot(PAIR)
    for owner in ('alice', 'bob'):
        ex.create_account(owner)
        ex.credit(owner, 'BTC', '10')
    ex.create_account('buyer')
    ex.credit('buyer', 'USDT', '500')


def sell(ex: Exchange, owner: str, price: str = '100') -> str:
    return ex.place_order(owner, PAIR, side='sell', price=price, size='1').order_id


def test_no_early_reply_wakeup_or_dirty_read(tmp_path: Path) -> None:
    path = tmp_path / 'book.db'

    async def exercise(ex: Exchange, writer: CommandWriter) -> None:
        start = ex.store.sequence
        reached = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        wake = threading.Event()
        ex.store.listen('alice', wake.set, enabled=True)

        def buy() -> str:
            receipt = ex.place_order('buyer', PAIR, side='buy', price='100', size='1')
            loop.call_soon_threadsafe(reached.set)
            assert release.wait(5)
            return receipt.order_id

        async with stalled(writer):
            tasks = [
                asyncio.create_task(writer.order(sell, ex, 'alice')),
                asyncio.create_task(writer.order(sell, ex, 'bob')),
                asyncio.create_task(writer.order(buy)),
            ]
        try:
            await asyncio.wait_for(reached.wait(), 3)
            assert not any(task.done() for task in tasks)
            assert not wake.is_set()
            with Exchange(path, _read_only=True) as reader:
                assert reader.store.sequence == start
                assert reader.orders() == []
        finally:
            release.set()
        a, b, c = await asyncio.gather(*tasks)
        assert wake.is_set()
        assert ex.get_order('alice', a).state == ex.get_order('buyer', c).state == 'filled'
        assert ex.orders() == [ex.get_order('bob', b)]

    with Exchange(path) as ex, CommandWriter(journal=ex.store) as writer:
        seed(ex)
        asyncio.run(exercise(ex, writer))
    with Exchange(path) as restored:
        assert [o.owner for o in restored.orders()] == ['bob']
        assert len(restored.trades(PAIR)) == 1


def test_late_error_is_isolated_and_cancel_on_fail_survives() -> None:
    with Exchange() as ex:
        seed(ex)
        wakes = []
        ex.store.listen('alice', lambda: wakes.append('alice'), enabled=True)
        ex.store.listen('bob', lambda: wakes.append('bob'), enabled=True)
        with ex.store.order_group():
            a = sell(ex, 'alice')
            with pytest.raises(ExchangeError):
                ex.amend_order('alice', a, size='10000', cancel_on_fail=True)
            with pytest.raises(RuntimeError, match='abandon'), ex.store.transaction(write=True):
                ex.store.put('tmp', Account('tmp'), owner='bob')
                raise RuntimeError('abandon')
            assert not ex.store.get(Account, 'tmp')
            sell(ex, 'alice', '102')
            assert not wakes
        assert wakes == ['alice']
        assert ex.get_order('alice', a).reason == 'amend_failed'
        assert [o.price for o in ex.orders()] == [fixed('102')]
        assert ex.balance('alice', 'BTC').frozen == fixed('1')


def test_denied_commit_fails_every_reply_and_invalidates_cached_prices() -> None:
    async def exercise(ex: Exchange, writer: CommandWriter) -> None:
        db = ex.store.db
        start = ex.store.sequence
        wakes = []
        ex.store.listen('alice', lambda: wakes.append('alice'), enabled=True)

        def deny_commit(code: int, op: str | None, *_: object) -> int:
            if code == sqlite3.SQLITE_TRANSACTION and op == 'COMMIT':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_commit)
        try:
            async with stalled(writer):
                tasks = [asyncio.create_task(writer.order(sell, ex, u)) for u in ('alice', 'bob')]
            replies = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(item, sqlite3.DatabaseError) for item in replies)
        finally:
            db.set_authorizer(None)
        assert not wakes
        assert ex.store.sequence == start
        assert not ex.orders()
        replacement = await writer.order(sell, ex, 'bob', '150')
        with ex.store.transaction():
            book = ex.store.book(PAIR)
            assert book.orders[replacement].owner == 'bob'
            assert book.orders[replacement].price == fixed('150')

    with Exchange() as ex, CommandWriter(journal=ex.store) as writer:
        seed(ex)
        asyncio.run(exercise(ex, writer))


def test_barriers_limits_per_request_errors_and_disconnect() -> None:
    async def exercise(ex: Exchange, writer: CommandWriter) -> None:
        label = ContextVar('label', default=-1)
        seen = []
        commits = []
        ex.store.db.set_trace_callback(
            lambda sql: commits.append(len(seen)) if sql == 'COMMIT' else None
        )

        def post() -> str:
            seen.append(label.get())
            return sell(ex, 'missing' if label.get() == 1 else 'alice')

        async with stalled(writer):
            tasks = []
            for i in range(11):
                label.set(i)
                if i == 9:
                    barrier = asyncio.create_task(writer.submit(lambda: len(seen)))
                tasks.append(asyncio.create_task(writer.order(post)))
            await asyncio.sleep(0)
            tasks[4].cancel()
        result = await asyncio.gather(*tasks, return_exceptions=True)
        assert isinstance(result[1], ExchangeError)
        assert isinstance(result[4], asyncio.CancelledError)
        assert sum(isinstance(item, str) for item in result) == 9
        assert seen == list(range(11))
        assert commits == [8, 9, 11]
        assert await barrier == 9
        assert len(ex.orders()) == 10

    with Exchange() as ex, CommandWriter(journal=ex.store) as writer:
        seed(ex)
        asyncio.run(exercise(ex, writer))


def test_rest_and_ws_reply_after_one_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Remove periodic barriers so both requests are guaranteed to queue together.
    async def idle(_driver: RiskDriver, stop: asyncio.Event, _writer: CommandWriter) -> None:
        await stop.wait()

    monkeypatch.setattr(RiskDriver, 'run', idle)
    app = create_app(tmp_path / 'mixed.db')
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        ex = app.state.exchange
        ex.create_account('maker')
        ex.credit('maker', 'BTC', '100')
        key = app.state.identity.new_key('maker', 'local', trade=True)
        now = ex.store.clock()
        ex.store.clock = lambda: now
        committed = []

        def wake() -> None:
            nonlocal now
            committed.append(ex.store.sequence)
            now += 10

        ex.store.listen('maker', wake, enabled=True)
        writer = app.state.writer
        schedule = writer._schedule
        queued = threading.Event()
        release = threading.Event()
        started = threading.Event()
        count = 0

        def enqueue(*args) -> Any:
            nonlocal count
            job = schedule(*args)
            count += 1
            if count == 2:
                queued.set()
            return job

        def block() -> None:
            started.set()
            assert release.wait(5)

        with client.websocket_connect(PRIVATE) as ws:
            login(ws, key, now)
            assert client.portal is not None
            busy = client.portal.start_task_soon(writer.submit, block)
            try:
                assert started.wait(3)
                monkeypatch.setattr(writer, '_schedule', enqueue)
                raw = json.dumps(LIMIT).encode()
                pending = pool.submit(
                    client.post, ORDER, content=raw, headers=signed(key, 'POST', ORDER, raw)
                )
                arg = dict(LIMIT, instIdCode=inst_id_code(PAIR))
                del arg['instId']
                ws.send_json({'op': 'order', 'id': 'one', 'args': [arg]})
                assert queued.wait(3)
            finally:
                release.set()
            busy.result(3)
            for reply in (pending.result(3).json(), ws.receive_json()):
                assert reply['code'] == '0'
                assert int(reply['outTime']) == now * 1000
                assert int(reply['inTime']) == (now - 10) * 1000
            assert len(committed) == 1
            assert len(ex.orders()) == 2


def test_database_abort_cannot_commit_the_rest_of_a_group() -> None:
    async def exercise(ex: Exchange, writer: CommandWriter) -> None:
        db = ex.store.db
        start = ex.store.sequence
        db.execute(
            """CREATE TEMP TRIGGER fail BEFORE INSERT ON events WHEN NEW.owner='bob'
            BEGIN SELECT RAISE(ROLLBACK, 'aborted'); END"""
        )
        async with stalled(writer):
            tasks = [
                asyncio.create_task(writer.order(sell, ex, owner))
                for owner in ('alice', 'bob', 'alice')
            ]
        replies = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(item, sqlite3.IntegrityError) for item in replies)
        assert ex.store.sequence == start
        assert not ex.orders()
        assert not db.in_transaction
        await writer.order(sell, ex, 'alice')
        assert len(ex.orders()) == 1

    with Exchange() as ex, CommandWriter(journal=ex.store) as writer:
        seed(ex)
        with (
            ex.store.transaction(),
            pytest.raises(RuntimeError, match='Nested'),
            ex.store.order_group(),
        ):
            pytest.fail('Unexpected nested group')
        asyncio.run(exercise(ex, writer))
