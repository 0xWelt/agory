"""OKX v5 WebSocket transport with per-connection cursors and bounded delivery."""

import asyncio
import json
import re
import secrets
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket, WebSocketDisconnect, WebSocketException
from fastapi.concurrency import run_in_threadpool

from agory import algo, attached, iceberg, trailing, twap
from agory.book import Order
from agory.cash_stream import cash_updates
from agory.codec import decoder
from agory.conditions import Trigger
from agory.fill_stream import fill_changes, revisions
from agory.limits import Limits, Rule, Window
from agory.market import inst_type
from agory.models import ExchangeError, Fill
from agory.portfolio import Portfolio
from agory.private import EXPIRING, MAX_BODY, expiry, parse_body
from agory.risk_warning import Warnings
from agory.sessions import same_origin
from agory.speed import Admission
from agory.streams import (
    DEPTH,
    DEPTH_PRIORITY,
    FAST_DEPTH,
    PAGE,
    Frame,
    MarketCursor,
    business_channel,
    market_update,
)
from agory.trading import SINGLE_ORDERS, TRADE, order_event, trade_request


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


TICK_CHANNELS = frozenset(('bbo-tbt', 'bbo-rpi-tbt', *FAST_DEPTH))
JOURNAL_DRIVEN = frozenset(
    {
        'orders',
        'fills',
        'balance_and_position',
        *DEPTH,
        'tickers',
        'trades',
        'trades-all',
        'liquidation-orders',
        'instruments',
        'open-interest',
    }
)


def invalid() -> ExchangeError:
    return ExchangeError('60012', 'Invalid WebSocket request')


def validate_fills(ex: Exchange, owner: str, arg: dict[str, str]) -> None:
    if ex.vip_tier(owner) < 4:
        raise ExchangeError('64003', 'Trading fee tier does not meet the channel requirement')
    if 'instId' in arg:
        try:
            ex.instrument(arg['instId'])
        except ExchangeError as exc:
            raise ExchangeError('60018', 'Invalid instrument') from exc


def _validate(arg: dict[str, str]) -> None:
    channel = arg.get('channel')
    if channel == 'fills':
        if set(arg) - {'channel', 'instId'}:
            raise ExchangeError('60018', 'Invalid channel or parameters')
    elif channel == 'account':
        if set(arg) - {'channel', 'ccy', 'extraParams'}:
            raise invalid()
    elif channel == 'balance_and_position':
        if set(arg) != {'channel'}:
            raise invalid()
    elif channel in ('orders', 'positions', 'orders-algo', 'algo-advance', 'liquidation-warning'):
        if not arg.get('instType'):
            raise ExchangeError('60027', 'Parameter instType cannot be empty')
        types = (
            ('ANY', 'SWAP')
            if channel in ('positions', 'liquidation-warning')
            else ('ANY', 'SPOT', 'SWAP')
        )
        allowed = {'channel', 'instType', 'instId', 'instFamily'}
        if channel == 'algo-advance':
            allowed = {'channel', 'instType', 'instId', 'algoId'}
        if channel == 'positions':
            allowed.add('extraParams')
        if set(arg) - allowed or arg['instType'] not in types:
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
    rows = revisions(ex, owner, since, PAGE).fetchall()
    frames: list[Frame] = []
    for event in rows:
        order = decoder(Order).decode(event['payload'])
        # Only REST reports attachment activation errors. A metadata-only
        # revision must not re-emit the terminal parent as a second update.
        if (
            order.attachments
            and attached.resting(order)
            and any(item.code for item in order.attachments)
        ):
            continue
        if arg['instType'] not in ('ANY', inst_type(order.symbol)):
            continue
        if 'instFamily' in arg and order.symbol != arg['instFamily'] + '-SWAP':
            continue
        if arg.get('instId', order.symbol) != order.symbol:
            continue
        fill = decoder(Fill).decode(event['execution']) if event['execution'] else None
        row = order_event(order, fill if fill and fill.order_id == order.id else None)
        if order.rpi_rounded and order.active and not fill:
            if order.amend_result:
                row['amendSource'] = '6'
            else:
                # The exchange emits its automatic amendment before the
                # ordinary live notification. Both refer to the same order.
                adjusted = dict(row, amendSource='6', amendResult='0')
                frames.append({'arg': dict(arg, uid=owner), 'data': [adjusted]})
        frames.append({'arg': dict(arg, uid=owner), 'data': [row]})
    return frames, rows[-1]['seq'] if len(rows) == PAGE else end


def _strategy_frame(owner: str, arg: dict[str, str], order: Trigger, now: int) -> Frame | None:
    advanced = arg['channel'] == 'algo-advance'
    if advanced != (order.kind in (trailing.KIND, twap.KIND, iceberg.KIND)):
        return None
    if arg.get('algoId', order.id) != order.id or arg.get('instId', order.symbol) != order.symbol:
        return None
    if order.kind == 'trigger' and order.failure == '51008':
        return None
    if arg['instType'] not in ('ANY', inst_type(order.symbol)):
        return None
    if 'instFamily' in arg and order.symbol != arg['instFamily'] + '-SWAP':
        return None
    row = algo.advanced_row(order, now) if advanced else algo.row(order, event=True)
    return {'arg': dict(arg, uid=owner), 'data': [row]}


def algo_changes(
    ex: Exchange, owner: str, arg: dict[str, str], since: int
) -> tuple[list[Frame], int]:
    end = ex.store.sequence
    if since == end:
        return [], end
    now = ex.store.clock()
    if since < 0:
        if arg['channel'] == 'orders-algo':
            return [], end
        initial = ex.store.records(Trigger, owner=owner, active=True)
        return [frame for item in initial if (frame := _strategy_frame(owner, arg, item, now))], end
    rows = ex.store.db.execute(
        """SELECT seq,payload FROM events WHERE kind='Trigger' AND owner=? AND seq>?
           ORDER BY seq LIMIT ?""",
        (owner, since, PAGE),
    ).fetchall()
    frames: list[Frame] = []
    for change in rows:
        order = decoder(Trigger).decode(change['payload'])
        if frame := _strategy_frame(owner, arg, order, now):
            frames.append(frame)
    return frames, rows[-1]['seq'] if len(rows) == PAGE else end


@dataclass(slots=True)
class Subscription:
    arg: dict[str, str]
    cursor: MarketCursor = field(default_factory=MarketCursor)
    portfolio: Portfolio = field(default_factory=Portfolio)
    seen: int = -1
    time_slot: int = -1
    warnings: Warnings | None = None

    def read(self, ex: Exchange, owner: str) -> list[Frame]:
        seq = ex.store.sequence
        ms = ex.store.clock()
        channel = self.arg['channel']
        now = ms // (200 if channel == 'price-limit' else 1000)
        if channel in ('orders-algo', 'algo-advance'):
            if not owner:
                raise ExchangeError('60011', 'Login required')
            frames, self.seen = algo_changes(ex, owner, self.arg, self.seen)
            return frames
        if business_channel(channel):
            owner = ''
        if owner and channel == 'liquidation-warning':
            if self.warnings is None:
                self.warnings = Warnings()
            return self.warnings.read(ex, owner, self.arg)
        if owner and channel in ('account', 'positions'):
            return self.portfolio.read(ex, owner, self.arg)
        if not owner and not self.cursor.ready(channel, ms):
            return []
        if (
            self.seen == seq
            and not self.cursor.repeat(channel, ms)
            and (self.time_slot == now or channel in JOURNAL_DRIVEN)
        ):
            return []
        if not owner:
            frames = market_update(ex, self.arg, self.cursor)
        elif channel == 'fills':
            frames, seq = fill_changes(ex, owner, self.arg, self.seen)
        elif channel == 'balance_and_position':
            frames, seq = cash_updates(ex, owner, self.seen)
        else:
            frames, seq = order_changes(ex, owner, self.arg, self.seen)
        self.seen = (
            self.cursor.sequence
            if channel in ('trades', 'trades-all', 'liquidation-orders')
            else seq
        )
        self.time_slot = now
        return frames


class Wakeup:
    """One coalesced edge on the socket loop, with no extra waiter task."""

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.signal: asyncio.Future[None] = self.loop.create_future()

    def set(self) -> None:
        if not self.signal.done():
            self.signal.set_result(None)


class Socket:
    def __init__(self, ws: WebSocket, stream: str, changed: Wakeup):
        self.changed = changed
        self.queued = False
        self.service: FastAPI = ws.app
        self.auth: Identity = ws.app.state.identity
        self.stream = stream
        self.actor: Principal | None = None
        self.id = secrets.token_hex(8)
        self.subs: dict[str, Subscription] = {}
        public = stream != 'private'
        self.exchange: Exchange = self.service.state.market_reader if public else self.auth.ex
        self.limits: Limits = (
            self.service.state.market_limits if public else self.service.state.limits
        )
        self.control = Window(Rule(480, ms=3600000))
        self.peer = ws.client.host if ws.client else ''
        with self.auth.store.lock:
            self.service.state.limits.connect(self.peer)
        self.last_sent = self.limits.clock()
        self.admission: Admission | None = None
        self.pending: list[tuple[Admission, Frame]] = []

    def refresh(self) -> None:
        if not self.actor:
            return
        try:
            if self.auth.active_key(self.actor.key) != self.actor:
                raise ExchangeError('50119', 'Updated API key')
        except ExchangeError as exc:
            # A key withdrawn after login terminates the authenticated connection.
            raise WebSocketException(
                code=4007, reason='API key has been updated or deleted. Please reconnect.'
            ) from exc

    def login(self, args: list[dict[str, str]]) -> Frame:
        if self.actor:
            raise ExchangeError('60031', 'Already logged in')
        if len(args) != 1:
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
                peer=self.peer,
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
        # After authentication use the writer view for atomic key revocation and delivery.
        self.exchange = self.auth.ex
        self.limits = self.service.state.limits
        return {'event': 'login', 'code': '0', 'msg': '', 'connId': self.id}

    def _projection_owner(self) -> str:
        # Public login verifies depth entitlement. Never project a private feed here.
        return self.actor.owner if self.actor and self.stream != 'public' else ''

    def _public(self, channel: str) -> None:
        if channel in FAST_DEPTH and (
            not self.actor or self.exchange.vip_tier(self.actor.owner) < 4
        ):
            raise ExchangeError(
                '64003', "Your trading fee tier doesn't meet the requirement to access this channel"
            )
        if business_channel(channel):
            if channel == 'trades-all':
                raise ExchangeError('60018', 'Wrong URL or channel')
            raise ExchangeError('64001', 'Candles use the business URL')

    def prepare(self, arg: dict[str, str]) -> tuple[Subscription, list[Frame]]:
        channel = arg.get('channel', '')
        if 'uly' in arg:
            raise ExchangeError('64000', 'Use instFamily instead of uly')
        if channel in ('orders-algo', 'algo-advance'):
            if self.stream != 'business':
                raise ExchangeError('60018', 'Wrong URL or channel')
            if not self.actor:
                raise ExchangeError('60011', 'Login required')
            _validate(arg)
        elif self.actor and self.stream == 'private':
            if channel == 'fills':
                validate_fills(self.exchange, self.actor.owner, arg)
            _validate(arg)
        elif self.stream == 'business' and not business_channel(channel):
            raise ExchangeError('64002', 'Channel not available on the business URL')
        elif self.stream == 'public':
            self._public(channel)
        sub = Subscription(arg)
        try:
            return sub, sub.read(self.exchange, self._projection_owner())
        except ExchangeError as exc:
            if not self.actor or self.stream == 'public':
                raise ExchangeError('60018', 'Wrong URL, channel or parameters') from exc
            raise

    def replace(self, pending: dict[str, Subscription]) -> None:
        if self.actor and self.stream == 'private':
            before = {sub.arg['channel'] for sub in self.subs.values()}
            after = {sub.arg['channel'] for sub in pending.values()}
            self.limits.replace_channels(
                self.actor.owner, self.id, before - {'fills'}, after - {'fills'}
            )
            self.auth.store.listen(
                self.actor.owner,
                self.wake,
                enabled=bool(
                    after & {'orders', 'fills', 'balance_and_position', 'liquidation-warning'}
                ),
            )
        if self.stream == 'public' and len(pending) > 1:
            keys = sorted(
                pending, key=lambda key: DEPTH_PRIORITY.get(pending[key].arg['channel'], len(DEPTH))
            )
            pending = {key: pending[key] for key in keys}
        self.subs = pending

    def wake(self) -> None:
        # Journal lock serializes this flag with updates(). The event is only
        # a hint. Per-subscription cursors remain the source of delivery order.
        if not self.queued:
            self.changed.loop.call_soon_threadsafe(self.changed.set)
            self.queued = True

    def disconnect(self) -> None:
        with self.exchange.store.lock:
            self.replace({})

    def _select_depth(
        self, pending: dict[str, Subscription], arg: dict[str, str], frames: list[Frame]
    ) -> bool:
        """After acknowledging a subscription, prefer the full 10 ms stream per symbol."""
        channel = arg['channel']
        if channel not in ('books-l2-tbt', 'books50-l2-tbt', 'books'):
            return True
        symbol = arg['instId']

        def depth_key(name: str) -> str:
            return json.dumps({'channel': name, 'instId': symbol}, sort_keys=True)

        if channel != 'books-l2-tbt':
            if depth_key('books-l2-tbt') in pending:
                frames.append(
                    {
                        'event': 'error',
                        'code': '64004',
                        'msg': f'Subscribe to both {channel} and books-l2-tbt for {symbol} is not allowed. Unsubscribe books-l2-tbt first.',
                        'connId': self.id,
                    }
                )
                return False
        else:
            for name in ('books50-l2-tbt', 'books'):
                key = depth_key(name)
                if key in pending:
                    old = pending.pop(key)
                    frames.append({'event': 'unsubscribe', 'arg': old.arg, 'connId': self.id})
        return True

    def subscribe(self, op: str, args: list[dict[str, str]]) -> list[Frame]:
        if self.stream == 'private' and not self.actor:
            raise ExchangeError('60011', 'Login required')
        if len(json.dumps(args, ensure_ascii=True, separators=(',', ':')).encode()) > 65536:
            raise invalid()
        frames: list[Frame] = []
        with self.exchange.store.transaction():
            pending = self.subs.copy()
            for arg in args:
                if not isinstance(arg, dict) or not all(
                    isinstance(v, str) and v for v in arg.values()
                ):
                    raise invalid()
            if self.stream == 'public' and op == 'subscribe':
                args = sorted(
                    args, key=lambda arg: DEPTH_PRIORITY.get(arg.get('channel', ''), len(DEPTH))
                )
            for arg in args:
                topic = {k: v for k, v in arg.items() if k != 'extraParams'}
                key = json.dumps(topic, sort_keys=True)
                frames.append({'event': op, 'arg': topic, 'connId': self.id})
                if op == 'unsubscribe':
                    pending.pop(key, None)
                    continue
                if key in pending and pending[key].arg == arg:
                    continue
                sub, initial = self.prepare(arg)
                if self.stream == 'public' and not self._select_depth(pending, arg, frames):
                    continue
                if self.actor and self.stream == 'private' and arg['channel'] != 'fills':
                    channel = arg['channel']
                    count, accepted = self.limits.subscription(self.actor.owner, self.id, channel)
                    frames.append(
                        {
                            'event': 'channel-conn-count'
                            if accepted
                            else 'channel-conn-count-error',
                            'channel': channel,
                            'connCount': str(count),
                            'connId': self.id,
                        }
                    )
                    if not accepted:
                        continue
                pending[key] = sub
                frames.extend(initial)
            self.replace(pending)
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
        self.limits.consume([(self.control, 1, '60014')])
        if not isinstance(args, list) or not args:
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
            self.service.state.limits.admit(
                self.auth.ex,
                'POST ' + path,
                self.actor.owner,
                args if batch else args[0],
                websocket=True,
            )
            admission = Admission.for_order(
                self.service.state.speed,
                self.actor,
                deadline if path in EXPIRING else None,
                args if batch else args[0],
            )
            reply = trade_request(
                self.auth.ex,
                self.actor.owner,
                path,
                args if batch else args[0],
                websocket=True,
                admission=admission,
            )
            if admission and admission.waiting:
                self.admission = admission
        except ExchangeError as exc:
            reply = {'code': exc.code, 'msg': str(exc), 'data': []}
        return dict(reply, op=op, inTime=str(now * 1000))

    async def handle(self, raw: bytes) -> list[Frame]:
        message = parse_body(raw) if len(raw) <= 4096 else await run_in_threadpool(parse_body, raw)
        op = message.get('op') if isinstance(message, dict) else None
        if self.stream == 'private' and isinstance(op, str) and op in OPS:
            writer = self.service.state.writer
            send = writer.order if OPS[op] in SINGLE_ORDERS else writer.submit
            frames = await send(self._process, message)
            if self.admission:
                # Keep receiving messages, including an amend or cancellation
                # for the very order waiting on this connection.
                admission, self.admission = self.admission, None
                self.pending.append((admission, frames[0]))
                for _, job in admission.waiting:
                    job.add_done_callback(
                        lambda _: self.changed.loop.call_soon_threadsafe(self.changed.set)
                    )
                return []
            for frame in frames:
                if 'inTime' in frame:
                    frame['outTime'] = str(self.auth.store.clock() * 1000)
            return frames
        return await run_in_threadpool(self._process, message)

    def completed(self) -> list[Frame]:
        ready = []
        waiting = []
        for admission, frame in self.pending:
            if admission.ready():
                admission.finish(frame)
                frame['outTime'] = str(self.auth.store.clock() * 1000)
                ready.append(frame)
            else:
                waiting.append((admission, frame))
        self.pending = waiting
        return ready

    def _process(self, message: object) -> list[Frame]:
        request_id = ''
        with self.exchange.store.lock:
            self.refresh()
            try:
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
                if (
                    frame.get('event') in ('subscribe', 'unsubscribe', 'error', 'login')
                    or 'op' in frame
                ):
                    frame['id'] = request_id
        return frames

    def poll_interval(self) -> float:
        if not self.subs:
            return 1.0
        if any(sub.arg['channel'] in TICK_CHANNELS for sub in self.subs.values()):
            return 0.01
        if self.stream != 'private':
            return 0.1
        if any(sub.arg['channel'] in ('account', 'positions') for sub in self.subs.values()):
            return 0.05
        # Revocation, independent database writers and lost hints.
        return 0.25

    def updates(self) -> list[Frame]:
        with self.exchange.store.transaction():
            self.queued = False
            self.refresh()
            frames = []
            owner = self._projection_owner()
            for sub in self.subs.values():
                frames.extend(sub.read(self.exchange, owner))
                if (
                    sub.arg['channel'] in ('orders', 'fills', 'balance_and_position')
                    and sub.seen < self.auth.store.sequence
                ):
                    self.wake()
            return frames


async def incoming_frames(
    websocket: WebSocket, period: Callable[[], float], changed: Wakeup | None = None
) -> AsyncGenerator[Message | None]:
    # Leave one pending ASGI receive alive across snapshots. Cancelling the
    # receive on each timeout could discard a frame delivered on that boundary.
    pending = asyncio.create_task(websocket.receive())
    try:
        while True:
            waiters: set[asyncio.Future[Any]] = {pending}
            if changed:
                waiters.add(changed.signal)
            done, _ = await asyncio.wait(
                waiters, timeout=period(), return_when=asyncio.FIRST_COMPLETED
            )
            if changed and changed.signal in done:
                changed.signal = changed.loop.create_future()
            if pending not in done:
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


async def _dispatch(websocket: WebSocket, socket: Socket) -> None:
    changed = socket.changed if socket.stream == 'private' else None
    async with aclosing(
        incoming_frames(websocket, socket.poll_interval, changed)
    ) as incoming_stream:
        async for incoming in incoming_stream:
            if socket.limits.clock() - socket.last_sent >= 30000:
                await websocket.close(code=4004, reason='No data received in 30s')
                return
            frames = []
            ping = False
            if incoming is not None:
                raw = incoming.get('bytes') or (incoming.get('text') or '').encode()
                if len(raw) > MAX_BODY:
                    await websocket.close(
                        code=1009, reason='Request message exceeds the maximum frame length'
                    )
                    return
                ping = raw == b'ping'
                if not ping:
                    frames = await socket.handle(raw)
            if socket.pending:
                frames.extend(socket.completed())
            if socket.subs:
                frames.extend(await run_in_threadpool(socket.updates))
            elif socket.actor and (incoming is None or ping):
                await run_in_threadpool(socket.refresh)
            async with asyncio.timeout(5):
                if ping:
                    await websocket.send_text('pong')
                    socket.last_sent = socket.limits.clock()
                for frame in frames:
                    await websocket.send_json(frame)
                    socket.last_sent = socket.limits.clock()


async def endpoint(websocket: WebSocket) -> None:
    stream = websocket.url.path.rsplit('/', 1)[-1]
    try:
        same_origin(websocket)
        socket = await run_in_threadpool(Socket, websocket, stream, Wakeup())
    except ExchangeError:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await _dispatch(websocket, socket)
    except WebSocketDisconnect:
        return
    except ExchangeError as exc:
        await websocket.send_json({'event': 'error', 'code': exc.code, 'msg': str(exc)})
        await websocket.close(code=1008)
    except TimeoutError:
        await websocket.close(code=1013)
    finally:
        socket.disconnect()


def install(service: FastAPI) -> None:
    for name in ('public', 'private', 'business'):
        service.add_api_websocket_route('/ws/v5/' + name, endpoint)
