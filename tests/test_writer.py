"""Exercise writer saturation, disconnect, expiry, isolation and shutdown."""

import asyncio
import json
import threading
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory.market import inst_id_code
from agory.server import create_app
from agory.writer import CommandWriter

from tests.test_private_http import LIMIT, ORDER, signed
from tests.test_ws import PRIVATE, login


if TYPE_CHECKING:
    from collections.abc import Callable


def test_bounded_writer_cancellation_and_context() -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        unblock = threading.Event()
        label = ContextVar('label', default='')
        calls = []

        def record(name: str) -> str:
            calls.append((name, label.get(), threading.get_ident()))
            if name == 'first':
                loop.call_soon_threadsafe(started.set)
                assert unblock.wait(3)
            return name

        with CommandWriter(capacity=2) as writer:
            label.set('http')
            first = asyncio.create_task(writer.submit(record, 'first'))
            await started.wait()
            try:
                label.set('ws')
                second = asyncio.create_task(writer.submit(record, 'second'))
                await asyncio.sleep(0)
                second.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await second
                blocked = asyncio.create_task(writer.submit(record, 'drop'))
                await asyncio.sleep(0)
                blocked.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await blocked
                label.set('risk')
            finally:
                unblock.set()
            assert await first == 'first'
            assert await writer.submit(record, name='last') == 'last'
        assert [(n, source) for n, source, _ in calls] == [
            ('first', 'http'),
            ('second', 'ws'),
            ('last', 'risk'),
        ]
        assert len({t for _, _, t in calls}) == 1
        assert calls[0][2] != threading.get_ident()
        with pytest.raises(RuntimeError, match='closed'):
            await writer.submit(record, 'after shutdown')

    asyncio.run(exercise())


def test_error_releases_capacity_and_shutdown_drains() -> None:
    with pytest.raises(ValueError, match='positive'):
        CommandWriter(0)

    async def exercise() -> None:
        finished = threading.Event()
        with CommandWriter(1) as writer:
            with pytest.raises(ZeroDivisionError):
                await writer.submit(divmod, 1, 0)
            accepted = asyncio.create_task(writer.submit(finished.set))
            await asyncio.sleep(0)
        assert finished.is_set()
        await accepted

    asyncio.run(exercise())


def test_http_ws_and_risk_share_the_server_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    submitted = []
    original = CommandWriter.submit

    async def track(self: CommandWriter, fn: Callable[..., Any], *args, **kwargs) -> Any:
        submitted.append((self, getattr(fn, '__name__', '')))
        return await original(self, fn, *args, **kwargs)

    monkeypatch.setattr(CommandWriter, 'submit', track)
    with TestClient(app) as client:
        ex = app.state.exchange
        ex.create_account('owner')
        ex.credit('owner', 'BTC', '10')
        key = app.state.identity.new_key('owner', 'local', trade=True)
        with client.websocket_connect(PRIVATE) as ws:
            login(ws, key, ex.store.clock())
            raw = json.dumps(LIMIT).encode()
            resp = client.post(ORDER, content=raw, headers=signed(key, 'POST', ORDER, raw))
            oid = resp.json()['data'][0]['ordId']
            ws.send_json(
                {
                    'op': 'cancel-order',
                    'id': 'withdraw',
                    'args': [{'instIdCode': inst_id_code('BTC-USDT'), 'ordId': oid}],
                }
            )
            assert ws.receive_json()['code'] == '0'
        assert not ex.orders()
        assert {writer for writer, _ in submitted} == {app.state.writer}
        assert {'step', 'execute_http', '_process'} <= {name for _, name in submitted}


def test_queued_order_rechecks_deadline_and_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    with TestClient(app) as client:
        ex = app.state.exchange
        ex.create_account('owner')
        ex.credit('owner', 'BTC', '10')
        key = app.state.identity.new_key('owner', 'local', trade=True)
        raw = json.dumps(LIMIT).encode()
        writer = app.state.writer
        submit = writer.submit
        now = ex.store.clock()
        ex.store.clock = lambda: now

        async def delay(fn: Callable[..., Any], *args, **kwargs) -> Any:
            nonlocal now
            if getattr(fn, '__name__', '') == 'execute_http':
                now += 100
                if now > cutoff:
                    app.state.identity.revoke('owner', key['apiKey'])
            return await submit(fn, *args, **kwargs)

        cutoff = now + 100
        monkeypatch.setattr(writer, 'submit', delay)
        headers = signed(key, 'POST', ORDER, raw) | {'expTime': str(now + 50)}
        assert client.post(ORDER, content=raw, headers=headers).json()['code'] == '50037'
        headers = signed(key, 'POST', ORDER, raw)
        assert client.post(ORDER, content=raw, headers=headers).json()['code'] == '50119'
        assert not ex.orders()
