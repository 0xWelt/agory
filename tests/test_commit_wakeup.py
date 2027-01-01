"""A wakeup is a hint. The committed stream remains the source of truth."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from agory import Exchange
from agory.models import Account
from agory.server import create_app
from agory.ws import Socket, Wakeup, incoming_frames

from tests.test_ws import ORDERS, PRIVATE, login, subscribed


def test_only_committed_owners_are_notified_once() -> None:
    with Exchange() as ex:
        journal = ex.store
        seen = []

        def changed() -> None:
            seen.append((journal.db.in_transaction, journal.sequence))

        other = Mock()
        journal.listen('a', changed, enabled=True)
        journal.listen('b', other, enabled=True)
        with journal.transaction(write=True):
            journal.db.execute('SAVEPOINT trial')
            journal.put('x', Account('x'), owner='x')
            journal.put('y', Account('y'), owner='y')
            journal.put('b', Account('b'), owner='b')
            journal.db.execute('ROLLBACK TO trial')
            journal.db.execute('RELEASE trial')
            journal.put('a', Account('a'), owner='a')
            journal.put('a', Account('a'), owner='a')
            assert seen == []
        assert seen == [(False, 2)]
        other.assert_not_called()
        with pytest.raises(ValueError, match='abort'), journal.transaction(write=True):
            journal.put('a', Account('a'), owner='a')
            raise ValueError('abort')
        journal.listen('a', changed, enabled=False)
        ex.credit('a', 'BTC', '1')
        assert seen == [(False, 2)]


def test_listener_failure_cannot_reject_a_commit() -> None:
    with Exchange() as ex:
        ex.create_account('a')
        alive = Mock()
        ex.store.listen('a', Mock(side_effect=RuntimeError('closed')), enabled=True)
        ex.store.listen('a', alive, enabled=True)
        ex.credit('a', 'BTC', '1')
        alive.assert_called_once_with()
        assert ex.balance('a', 'BTC').available == 100_000_000


def test_notification_and_receive_can_complete_together() -> None:
    async def check() -> None:
        socket = AsyncMock()
        changed = Wakeup()
        received = asyncio.Event()

        async def read() -> dict[str, str]:
            await received.wait()
            return {'type': 'websocket.receive', 'text': 'ping'}

        socket.receive.side_effect = read
        frames = incoming_frames(socket, lambda: 60, changed)
        changed.set()
        assert await asyncio.wait_for(anext(frames), 1) is None
        changed.set()
        received.set()
        async with asyncio.timeout(1):
            while (message := await anext(frames)) is None:
                pass
        assert message['text'] == 'ping'
        await frames.aclose()
        socket.receive.assert_awaited_once()

    asyncio.run(check())


def test_order_wake_and_page_drain_without_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Socket, 'poll_interval', lambda _: 60)
    monkeypatch.setattr('agory.ws.PAGE', 1)
    app = create_app()
    with TestClient(app) as client:
        ex = app.state.exchange
        for owner in ('a', 'b'):
            ex.create_account(owner)
        ex.credit('a', 'BTC', '10')
        ex.credit('b', 'USDT', '1000')
        ex.place_order('a', 'BTC-USDT', side='sell', price='100', size='2')
        key = app.state.identity.new_key('b', 'demo', trade=True)
        with client.websocket_connect(PRIVATE) as ws:
            login(ws, key, ex.store.clock())
            ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
            subscribed(ws)
            ex.place_order('b', 'BTC-USDT', side='buy', price='100', size='1')
            assert [ws.receive_json()['data'][0]['state'] for _ in range(2)] == ['live', 'filled']
            ws.send_json({'op': 'unsubscribe', 'args': [ORDERS]})
            assert ws.receive_json()['event'] == 'unsubscribe'
            assert not ex.store._listeners
            ws.send_json({'op': 'subscribe', 'args': [ORDERS]})
            subscribed(ws)
        assert not ex.store._listeners
