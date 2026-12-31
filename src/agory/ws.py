"""OKX v5 WebSocket transport with per-connection cursors and bounded delivery."""

import asyncio
import json
import re
import secrets
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool

from agory.book import Order
from agory.market import inst_type
from agory.models import Balance, ExchangeError, Fill
from agory.private import MAX_BODY, decode, expiry, throttle
from agory.sessions import COOKIE, same_origin
from agory.streams import Frame, MarketCursor, market_update
from agory.trading import PRIVATE_POST, TRADE, _order_details, account_row, fill_row, trade_request


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from fastapi import FastAPI
    from starlette.types import Message

    from agory import Exchange
    from agory.identity import Identity, Principal

OPS = {path.removeprefix(TRADE): path for path in PRIVATE_POST}


def invalid() -> ExchangeError:
    return ExchangeError('60012', 'Invalid WebSocket request')


def _validate(arg: dict[str, str]) -> None:
    channel = arg.get('channel')
    if channel == 'account':
        if set(arg) - {'channel', 'ccy'}:
            raise invalid()
    elif channel in ('orders', 'fills'):
        if set(arg) - {'channel', 'instType', 'instId'} or arg.get('instType', 'ANY') not in (
            'ANY',
            'SPOT',
            'SWAP',
        ):
            raise invalid()
    else:
        raise invalid()


def changes(ex: Exchange, owner: str, arg: dict[str, str], since: int) -> list[Frame]:
    """Never expose another user's events, including intermediate fills of a sweep."""
    channel = arg['channel']
    if channel == 'account':
        if since >= 0 and not ex.store.records(Balance, owner=owner, since=since, limit=1):
            return []
        return [{'arg': arg, 'data': [account_row(ex, owner, arg.get('ccy', ''))]}]
    if since < 0:
        return []
    rows = ex.store.db.execute(
        "SELECT seq,kind,payload FROM events WHERE seq>? AND owner=? AND kind IN ('Order','Fill') ORDER BY seq LIMIT 2001",
        (since, owner),
    ).fetchall()
    if len(rows) > 2000:
        raise ExchangeError('60014', 'Resubscribe and reconcile order history')
    fills = {r['seq']: Fill(**json.loads(r['payload'])) for r in rows if r['kind'] == 'Fill'}
    frames: list[Frame] = []
    for item in rows:
        if (item['kind'] == 'Order') != (channel == 'orders'):
            continue
        seq = item['seq']
        if channel == 'orders':
            order = Order(**json.loads(item['payload']))
            # _record_fill writes an order followed immediately by the associated fill.
            fill = fills.get(seq + 1)
            row = _order_details(order, fill if fill and fill.order_id == order.id else None)
        else:
            row = fill_row(ex, fills[seq])
        if arg.get('instType', 'ANY') not in ('ANY', inst_type(row['instId'])):
            continue
        if arg.get('instId', row['instId']) == row['instId']:
            frames.append({'arg': arg, 'data': [row]})
    return frames


@dataclass(slots=True)
class Subscription:
    arg: dict[str, str]
    cursor: MarketCursor = field(default_factory=MarketCursor)
    seen: int = -1
    second: int = -1

    def read(self, ex: Exchange, owner: str) -> list[Frame]:
        seq = ex.store.sequence
        now = ex.store.clock() // 1000
        if self.seen == seq and (owner or self.second == now):
            return []
        frames = (
            changes(ex, owner, self.arg, self.seen)
            if owner
            else market_update(ex, self.arg, self.cursor)
        )
        self.seen = seq
        self.second = now
        return frames


class Socket:
    def __init__(self, ws: WebSocket, stream: str):
        self.service: FastAPI = ws.app
        self.auth: Identity = ws.app.state.identity
        self.stream = stream
        self.token = ws.cookies.get(COOKIE, '') if stream == 'private' else ''
        self.actor: Principal | None = self.auth.session(self.token)
        self.id = secrets.token_hex(8)
        self.subs: dict[str, Subscription] = {}

    def refresh(self) -> None:
        if not self.actor:
            return
        current = (
            self.auth.active_key(self.actor.key)
            if self.actor.key
            else self.auth.session(self.token)
        )
        if current != self.actor:
            raise ExchangeError('60011', 'Session expired')

    def login(self, args: list[dict[str, str]]) -> Frame:
        if self.stream != 'private' or len(args) != 1 or self.subs:
            raise invalid()
        entry = args[0]
        if not isinstance(entry, dict) or not all(isinstance(v, str) for v in entry.values()):
            raise invalid()
        self.actor = self.auth.verify(
            entry.get('apiKey', ''),
            entry.get('passphrase', ''),
            entry.get('sign', ''),
            entry.get('timestamp', ''),
            b'GET/users/self/verify',
            ws=True,
        )
        return {'event': 'login', 'code': '0', 'msg': '', 'connId': self.id}

    def subscribe(self, op: str, args: list[dict[str, str]]) -> list[Frame]:
        if self.stream == 'private' and not self.actor:
            raise ExchangeError('60011', 'Login required')
        frames: list[Frame] = []
        ex = self.auth.ex
        with ex.store.transaction():
            pending = self.subs.copy()
            for arg in args:
                if not isinstance(arg, dict) or not all(
                    isinstance(v, str) and v for v in arg.values()
                ):
                    raise invalid()
                key = json.dumps(arg, sort_keys=True)
                frames.append({'event': op, 'arg': arg, 'connId': self.id})
                if op == 'unsubscribe':
                    pending.pop(key, None)
                    continue
                if self.actor:
                    _validate(arg)
                elif arg.get('channel', '').startswith('candle') != (self.stream == 'business'):
                    raise invalid()
                sub = Subscription(arg)
                pending[key] = sub
                if len(pending) > 32:
                    raise invalid()
                frames.extend(sub.read(ex, self.actor.owner if self.actor else ''))
            self.subs = pending
        return frames

    def request(self, message: dict[str, Any]) -> list[Frame]:
        op = message.get('op')
        args = message.get('args')
        if not isinstance(op, str) or not isinstance(args, list) or not 1 <= len(args) <= 32:
            raise invalid()
        if op == 'login':
            return [self.login(args)]
        if op in ('subscribe', 'unsubscribe'):
            return self.subscribe(op, args)
        if op not in OPS or not message.get('id'):
            raise invalid()
        if not self.actor or not self.actor.trade:
            raise ExchangeError('60011', 'Trading permission required')
        path = OPS[op]
        now = self.auth.store.clock()
        expiry(message.get('expTime'), now)
        throttle(self.service, self.actor.owner, True, now)
        batch = 'batch-' in op
        if not batch and len(args) != 1:
            raise invalid()
        reply = trade_request(self.auth.ex, self.actor.owner, path, args if batch else args[0])
        return [
            dict(reply, op=op, inTime=str(now * 1000), outTime=str(self.auth.store.clock() * 1000))
        ]

    def handle(self, raw: bytes) -> list[Frame]:
        request_id = ''
        with self.auth.store.lock:
            self.refresh()
            try:
                message = decode(raw)
                if not isinstance(message, dict):
                    raise invalid()
                value = message.get('id', '')
                if not isinstance(value, str) or not re.fullmatch('[A-Za-z0-9]{0,32}', value):
                    raise invalid()
                request_id = value
                frames = self.request(message)
            except ExchangeError as exc:
                frames = [{'event': 'error', 'code': exc.code, 'msg': str(exc), 'connId': self.id}]
            if request_id:
                for frame in frames:
                    if 'event' in frame or 'op' in frame:
                        frame['id'] = request_id
            return frames

    def updates(self) -> list[Frame]:
        with self.auth.store.transaction():
            self.refresh()
            frames = []
            for sub in self.subs.values():
                frames.extend(sub.read(self.auth.ex, self.actor.owner if self.actor else ''))
            return frames


async def incoming_frames(websocket: WebSocket) -> AsyncGenerator[Message | None]:
    # Leave one pending ASGI receive alive across snapshots. Cancelling the
    # receive on each timeout could discard a frame delivered on that boundary.
    pending = asyncio.create_task(websocket.receive())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=0.15)
            if not done:
                yield None
                continue
            message = pending.result()
            if message['type'] == 'websocket.disconnect':
                return
            yield message
            pending = asyncio.create_task(websocket.receive())
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def endpoint(websocket: WebSocket) -> None:
    stream = websocket.url.path.rsplit('/', 1)[-1]
    try:
        same_origin(websocket)
        socket = await run_in_threadpool(Socket, websocket, stream)
    except ExchangeError:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        async with aclosing(incoming_frames(websocket)) as incoming_stream:
            async for incoming in incoming_stream:
                frames = []
                if incoming is not None:
                    raw = incoming.get('bytes') or (incoming.get('text') or '').encode()
                    if len(raw) > MAX_BODY:
                        await websocket.close(code=1009)
                        return
                    if raw == b'ping':
                        await websocket.send_text('pong')
                    else:
                        frames = await run_in_threadpool(socket.handle, raw)
                if socket.subs:
                    frames.extend(await run_in_threadpool(socket.updates))
                async with asyncio.timeout(5):
                    for frame in frames:
                        await websocket.send_json(frame)
    except WebSocketDisconnect:
        return
    except ExchangeError as exc:
        await websocket.send_json({'event': 'error', 'code': exc.code, 'msg': str(exc)})
        await websocket.close(code=1008)
    except TimeoutError:
        await websocket.close(code=1013)


def install(service: FastAPI) -> None:
    for name in ('public', 'private', 'business'):
        service.add_api_websocket_route('/ws/v5/' + name, endpoint)
