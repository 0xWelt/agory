"""OKX-style private HTTP routes. Authenticate the unmodified request bytes."""

import json
from collections import deque
from typing import TYPE_CHECKING, Any

from fastapi import Request  # noqa: TC002 - FastAPI resolves request annotations at runtime
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from agory.models import ExchangeError
from agory.sessions import COOKIE, same_origin
from agory.trading import PRIVATE_GET, PRIVATE_POST, private_data, trade_request


if TYPE_CHECKING:
    from fastapi import FastAPI

    from agory.identity import Identity, Principal


MAX_BODY = 131072


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ExchangeError('51000', 'Duplicate field')
    return result


def decode(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode(), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise ExchangeError('51000', 'Invalid JSON') from exc


def caller(request: Request, auth: Identity, body: bytes) -> Principal:
    same_origin(request)
    if any(key.startswith('ok-access-') for key in request.headers):
        target = request.scope['raw_path']
        query = request.scope['query_string']
        if query:
            target += b'?' + query
        return auth.signed_request(request.headers, request.method, target, body)
    actor = auth.session(request.cookies.get(COOKIE, ''))
    if not actor:
        raise ExchangeError('50111', 'Missing API key or session')
    return actor


def throttle(service: FastAPI, owner: str, write: bool, now: int) -> None:
    # Called under the journal lock. REST and WS trading consume the same quota.
    times: deque[int] = service.state.windows.setdefault((owner, write), deque())
    while times and times[0] <= now - 2000:
        times.popleft()
    if len(times) >= (60 if write else 120):
        raise ExchangeError('50011', 'Rate limit exceeded')
    times.append(now)


def expiry(deadline: object, now: int) -> None:
    if deadline is None:
        return
    if (
        not isinstance(deadline, str)
        or not deadline.isascii()
        or not deadline.isdigit()
        or len(deadline) > 16
    ):
        raise ExchangeError('51000', 'Invalid expTime')
    if int(deadline) <= now:
        raise ExchangeError('50037', 'Order expired')


def execute_http(request: Request, body: bytes) -> JSONResponse:
    auth: Identity = request.app.state.identity
    ex = auth.ex
    path = request.url.path
    write = request.method == 'POST'
    with auth.store.lock:
        now = auth.store.clock()
        actor = caller(request, auth, body)
        throttle(request.app, actor.owner, write, now)
        if write:
            if not actor.trade:
                raise ExchangeError('50120', 'Trading permission required')
            expiry(request.headers.get('expTime'), now)
            if request.url.query:
                raise ExchangeError('51000', 'Use a JSON body for trading instructions')
            result = trade_request(
                ex,
                actor.owner,
                path,
                decode(body),
                command_id=request.headers.get('Idempotency-Key'),
            )
            result['inTime'] = str(now * 1000)
            result['outTime'] = str(auth.store.clock() * 1000)
        else:
            with auth.store.transaction():
                if len(request.query_params.multi_items()) != len(request.query_params):
                    raise ExchangeError('51000', 'Duplicate query parameter')
                result = {
                    'code': '0',
                    'msg': '',
                    'data': private_data(ex, actor.owner, path, request.query_params),
                }
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})


async def private(request: Request) -> JSONResponse:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            raise ExchangeError('51000', 'Request is too large')
        raw.extend(chunk)
    return await run_in_threadpool(execute_http, request, bytes(raw))


def install(service: FastAPI) -> None:
    service.state.windows = {}
    for method, paths in [('GET', PRIVATE_GET), ('POST', PRIVATE_POST)]:
        for path in paths:
            service.add_api_route(
                path,
                private,
                methods=[method],
                tags=['Trading' if '/trade/' in path else 'Account'],
                name=path.rsplit('/', 1)[-1],
            )
