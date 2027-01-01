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
from agory.models import ExchangeError, Fill
from agory.private import EXPIRING, MAX_BODY, decode, expiry, throttle
from agory.sessions import same_origin
from agory.streams import PAGE, Frame, MarketCursor, business_channel, market_update
from agory.swap_account import ACCOUNT, account_data, position_row
from agory.trading import TRADE, account_row, order_event, trade_request


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from fastapi import FastAPI
    from starlette.types import Message

    from agory import Exchange
    from agory.identity import Identity, Principal

# The batch operation names are not the corresponding REST path suffixes.
OPS = {
    'order': TRADE + 'order',
    'amend-order': TRADE + 'amend-order',
    'cancel-order': TRADE + 'cancel-order',
    'batch-orders': TRADE + 'batch-orders',
    'batch-amend-orders': TRADE + 'amend-batch-orders',
    'batch-cancel-orders': TRADE + 'cancel-batch-orders',
}


def invalid() -> ExchangeError:
    return ExchangeError('60012', 'Invalid WebSocket request')


def _validate(arg: dict[str, str]) -> None:
    channel = arg.get('channel')
    if channel == 'fills':
        # The simulator exposes Lv1 accounts only. No credential can opt into VIP4.
        raise ExchangeError('64003', 'Trading fee tier does not meet the channel requirement')
    if channel == 'account':
        if set(arg) - {'channel', 'ccy'}:
            raise invalid()
    elif channel == 'balance_and_position':
        if set(arg) != {'channel'}:
            raise invalid()
    elif channel in ('orders', 'positions'):
        if not arg.get('instType'):
            raise ExchangeError('60027', 'Parameter instType cannot be empty')
        types = ('ANY', 'SWAP') if channel == 'positions' else ('ANY', 'SPOT', 'SWAP')
        if (
            set(arg) - {'channel', 'instType', 'instId', 'instFamily'}
            or arg['instType'] not in types
        ):
            raise ExchangeError('60018', 'Invalid channel or parameters')
    else:
        raise ExchangeError('60018', 'Invalid channel or parameters')


def order_changes(
    ex: Exchange, owner: str, arg: dict[str, str], since: int
) -> tuple[list[Frame], int]:
    """Deliver only this owner's updates, including intermediate fills of a sweep."""
    end = ex.store.sequence
    if since < 0:
        return [], end
    # _record_fill writes Order followed by Fill. Join before limiting the page
    # so a fill on the boundary stays attached to the right order revision.
    rows = ex.store.db.execute(
        """SELECT o.seq,o.payload, f.payload AS execution
           FROM events o LEFT JOIN events f
           ON f.seq=o.seq+1 AND f.kind='Fill' AND f.owner=o.owner
           WHERE o.seq>? AND o.owner=? AND o.kind='Order' ORDER BY o.seq LIMIT ?""",
        (since, owner, PAGE),
    ).fetchall()
    frames: list[Frame] = []
    for event in rows:
        order = Order(**json.loads(event['payload']))
        if arg['instType'] not in ('ANY', inst_type(order.symbol)):
            continue
        if 'instFamily' in arg and order.symbol != arg['instFamily'] + '-SWAP':
            continue
        if arg.get('instId', order.symbol) != order.symbol:
            continue
        fill = Fill(**json.loads(event['execution'])) if event['execution'] else None
        row = order_event(order, fill if fill and fill.order_id == order.id else None)
        frames.append({'arg': dict(arg, uid=owner), 'data': [row]})
    return frames, rows[-1]['seq'] if len(rows) == PAGE else end


@dataclass(slots=True)
class Portfolio:
    """Keep the last projected values so a time-driven mark expiry also publishes."""

    balances: list[Frame] = field(default_factory=list)
    positions: dict[str, Frame] = field(default_factory=dict)

    def read(self, ex: Exchange, owner: str, arg: dict[str, str], *, since: int) -> list[Frame]:
        initial = since < 0
        channel = arg['channel']
        account: Frame = {}
        balances = []
        if channel != 'positions':
            account = account_row(ex, owner, arg.get('ccy', ''))
            balances = [{k: v for k, v in b.items() if k != 'uTime'} for b in account['details']]
        touched = initial or balances != self.balances
        self.balances = balances
        if channel == 'account':
            return [{'arg': arg, 'data': [account]}] if touched else []

        positions = ex.positions(owner)
        now = str(ex.store.clock())
        current = {
            p.id: position_row(ex, p, positions)
            for p in positions
            if arg.get('instId', p.symbol) == p.symbol
            and arg.get('instFamily', p.symbol.removesuffix('-SWAP'))
            == p.symbol.removesuffix('-SWAP')
        }
        changes = [row for k, row in current.items() if self.positions.get(k) != row]
        # Emit an explicit zero even if a leg closed and reopened before this read.
        closed = [
            dict(
                old,
                pos='0',
                availPos='',
                tradeId=ex.store.position_trade(
                    owner, old['instId'], old['mgnMode'], old['posSide']
                ),
                avgPx='',
                margin='',
                imr='',
                mmr='',
                mgnRatio='',
                liqPx='',
                upl='0',
                uplRatio='',
                uTime=now,
            )
            for k, old in self.positions.items()
            if k not in current
        ]
        for row in closed:
            history = account_data(
                ex, owner, ACCOUNT + 'positions-history', {'posId': row['posId']}
            )
            if history:
                row.update(
                    {k: history[0][k] for k in ('pnl', 'fee', 'fundingFee', 'realizedPnl', 'uTime')}
                )
        self.positions = current
        updates = closed + changes
        event = 'snapshot' if initial else 'update'
        if channel == 'positions':
            if not initial and not updates:
                return []
            return [
                {'arg': arg, 'eventType': event, 'curPage': 1, 'lastPage': True, 'data': updates}
            ]
        fills = ex.store.records(Fill, owner=owner, since=since, limit=2001) if not initial else []
        if len(fills) > 2000:
            raise ExchangeError('60014', 'Resubscribe and reconcile fills')
        if not touched and not updates and not fills:
            return []
        row = {
            'pTime': now,
            'eventType': event,
            'balData': account['details'] if touched else [],
            'posData': updates,
            'trades': [{'instId': f.symbol, 'tradeId': f.trade_id} for f in reversed(fills)],
        }
        return [{'arg': arg, 'data': [row]}]


@dataclass(slots=True)
class Subscription:
    arg: dict[str, str]
    cursor: MarketCursor = field(default_factory=MarketCursor)
    portfolio: Portfolio = field(default_factory=Portfolio)
    seen: int = -1
    second: int = -1

    def read(self, ex: Exchange, owner: str) -> list[Frame]:
        seq = ex.store.sequence
        ms = ex.store.clock()
        now = ms // 1000
        channel = self.arg['channel']
        if not owner and not self.cursor.ready(channel, ms):
            return []
        if (
            self.seen == seq
            and not self.cursor.repeat(channel, ms)
            and (
                self.second == now
                or channel
                in (
                    'orders',
                    'books',
                    'books5',
                    'bbo-tbt',
                    'tickers',
                    'trades',
                    'trades-all',
                    'liquidation-orders',
                    'instruments',
                    'open-interest',
                )
            )
        ):
            return []
        if not owner:
            frames = market_update(ex, self.arg, self.cursor)
        elif channel == 'orders':
            frames, seq = order_changes(ex, owner, self.arg, self.seen)
        else:
            frames = self.portfolio.read(ex, owner, self.arg, since=self.seen)
        self.seen = (
            self.cursor.sequence
            if channel in ('trades', 'trades-all', 'liquidation-orders')
            else seq
        )
        self.second = now
        return frames


class Socket:
    def __init__(self, ws: WebSocket, stream: str):
        self.service: FastAPI = ws.app
        self.auth: Identity = ws.app.state.identity
        self.stream = stream
        self.actor: Principal | None = None
        self.id = secrets.token_hex(8)
        self.subs: dict[str, Subscription] = {}

    def refresh(self) -> None:
        if not self.actor:
            return
        try:
            self.auth.active_key(self.actor.key)
        except ExchangeError as exc:
            raise ExchangeError('60032', 'API key does not exist') from exc

    def login(self, args: list[dict[str, str]]) -> Frame:
        if self.actor:
            raise ExchangeError('60031', 'Already logged in')
        if self.stream != 'private' or len(args) != 1:
            raise invalid()
        entry = args[0]
        if not isinstance(entry, dict) or not all(isinstance(v, str) for v in entry.values()):
            raise invalid()
        for name in ('apiKey', 'passphrase', 'timestamp', 'sign'):
            if not entry.get(name):
                raise ExchangeError('60027', f'Parameter {name} cannot be empty')
        try:
            self.actor = self.auth.verify(
                entry['apiKey'],
                entry['passphrase'],
                entry['sign'],
                entry['timestamp'],
                b'GET/users/self/verify',
                ws=True,
            )
        except ExchangeError as exc:
            codes = {
                '50112': '60004',
                '50102': '60006',
                '50113': '60007',
                '50105': '60024',
                '50119': '60032',
            }
            raise ExchangeError(codes.get(exc.code, '60009'), str(exc)) from exc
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
                channel = arg.get('channel', '')
                if 'uly' in arg:
                    raise ExchangeError('64000', 'Use instFamily instead of uly')
                if self.actor:
                    _validate(arg)
                elif self.stream == 'business' and not business_channel(channel):
                    raise ExchangeError('64002', 'Channel not available on the business URL')
                elif self.stream == 'public' and business_channel(channel):
                    if channel == 'trades-all':
                        raise ExchangeError('60018', 'Wrong URL or channel')
                    raise ExchangeError('64001', 'Candles use the business URL')
                sub = Subscription(arg)
                pending[key] = sub
                if len(pending) > 32:
                    raise invalid()
                try:
                    frames.extend(sub.read(ex, self.actor.owner if self.actor else ''))
                except ExchangeError as exc:
                    if not self.actor:
                        raise ExchangeError('60018', 'Wrong URL, channel or parameters') from exc
                    raise
            self.subs = pending
        return frames

    def request(self, message: dict[str, Any]) -> list[Frame]:
        op = message.get('op')
        args = message.get('args')
        if not isinstance(op, str) or not op:
            raise invalid()
        if op in OPS:
            if self.stream != 'private':
                raise ExchangeError('60028', 'Order operations require the private URL')
            if not message.get('id'):
                raise invalid()
            return [self.trade(op, args, message.get('expTime'))]
        if op not in ('login', 'subscribe', 'unsubscribe'):
            raise ExchangeError('60019', 'Invalid op')
        if not isinstance(args, list) or not 1 <= len(args) <= 32:
            raise invalid()
        if op == 'login':
            return [self.login(args)]
        return self.subscribe(op, args)

    def trade(self, op: str, args: object, deadline: object) -> Frame:
        if not self.actor:
            raise ExchangeError('60011', 'Login required')
        path = OPS[op]
        now = self.auth.store.clock()
        batch = op.startswith('batch-')
        try:
            if not self.actor.trade:
                raise ExchangeError('50120', 'Trading permission required')
            if (
                not isinstance(args, list)
                or not args
                or (not batch and len(args) != 1)
                or not all(isinstance(item, dict) for item in args)
            ):
                raise ExchangeError('60013', 'Invalid args')
            if path in EXPIRING:
                expiry(deadline, now)
            throttle(self.service, self.actor.owner, True, now)
            reply = trade_request(
                self.auth.ex, self.actor.owner, path, args if batch else args[0], websocket=True
            )
        except ExchangeError as exc:
            reply = {'code': exc.code, 'msg': str(exc), 'data': []}
        return dict(
            reply, op=op, inTime=str(now * 1000), outTime=str(self.auth.store.clock() * 1000)
        )

    def handle(self, raw: bytes) -> list[Frame]:
        request_id = ''
        with self.auth.store.lock:
            self.refresh()
            try:
                try:
                    message = decode(raw)
                except ExchangeError as exc:
                    raise invalid() from exc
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

    def poll_interval(self) -> float:
        if any(sub.arg['channel'] == 'bbo-tbt' for sub in self.subs.values()):
            return 0.01
        return 0.05 if self.stream == 'private' else 0.1

    def updates(self) -> list[Frame]:
        with self.auth.store.transaction():
            self.refresh()
            frames = []
            for sub in self.subs.values():
                frames.extend(sub.read(self.auth.ex, self.actor.owner if self.actor else ''))
            return frames


async def incoming_frames(
    websocket: WebSocket, period: Callable[[], float]
) -> AsyncGenerator[Message | None]:
    # Leave one pending ASGI receive alive across snapshots. Cancelling the
    # receive on each timeout could discard a frame delivered on that boundary.
    pending = asyncio.create_task(websocket.receive())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=period())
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
        async with aclosing(incoming_frames(websocket, socket.poll_interval)) as incoming_stream:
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
