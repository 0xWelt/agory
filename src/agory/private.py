"""OKX-style private HTTP routes. Authenticate the unmodified request bytes."""

import json
from typing import TYPE_CHECKING, Any

from fastapi import Request  # noqa: TC002 - FastAPI resolves request annotations at runtime
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from agory import demo, statement_links, statements, subaccounts, subkeys
from agory.models import ExchangeError
from agory.speed import Admission
from agory.trading import (
    ORDER_POST,
    PRIVATE_GET,
    PRIVATE_POST,
    SINGLE_ORDERS,
    STATEMENTS,
    TRADE,
    private_data,
    trade_request,
)


if TYPE_CHECKING:
    from fastapi import FastAPI

    from agory import Exchange
    from agory.identity import Identity, Principal


MAX_BODY = 131072
EXPIRING = {
    TRADE + action for action in ('order', 'batch-orders', 'amend-order', 'amend-batch-orders')
}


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


def parse_body(raw: bytes) -> Any:
    """Decode bounded input outside the lock, but defer errors until after authorization."""
    try:
        return decode(raw)
    except ExchangeError as error:
        return error


def caller(request: Request, auth: Identity, body: bytes) -> Principal:
    target = request.scope['raw_path']
    if query := request.scope['query_string']:
        target += b'?' + query
    return auth.signed_request(
        request.headers,
        request.method,
        target,
        body,
        peer=request.client.host if request.client else '',
    )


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
    if int(deadline) < now:
        raise ExchangeError('50037', 'Order expired')


def _query(request: Request, auth: Identity, body: bytes) -> dict[str, Any]:
    path = request.url.path
    reader: Exchange = request.app.state.account_reader
    # Always take the reader first. Pin its WAL snapshot before releasing
    # the lock used for key revocation, trading and rate admission.
    with reader.store.transaction():
        with auth.store.lock:
            actor = caller(request, auth, body)
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise ExchangeError('51000', 'Duplicate query parameter')
            request.app.state.limits.admit(
                auth.ex, 'GET ' + path, actor.owner, request.query_params
            )
            reader.store.pin()
        data = private_data(reader, actor.owner, path, request.query_params)
        if path == '/api/v5/account/config':
            data[0].update(
                label=actor.label,
                ip=actor.ip,
                perm='read_only,trade' if actor.trade else 'read_only',
            )
        return {'code': '0', 'msg': '', 'data': data}


def _write(
    request: Request, auth: Identity, body: bytes
) -> tuple[dict[str, Any], Admission | None]:
    path = request.url.path
    payload = parse_body(body)
    with auth.store.lock:
        now = auth.store.clock()
        actor = caller(request, auth, body)
        if not actor.trade:
            raise ExchangeError('50120', 'Trading permission required')
        if path in EXPIRING:
            expiry(request.headers.get('expTime'), now)
        if request.url.query:
            raise ExchangeError('51000', 'Use a JSON body for trading instructions')
        if isinstance(payload, ExchangeError):
            raise payload
        if path == demo.PATH:
            simulated = request.headers.getlist(demo.HEADER) == ['1']
            if not request.app.state.demo_adjustments or not simulated:
                raise ExchangeError('50101', 'APIKey does not match current environment.')
            # Count a successful increase inside the same transaction as all balance changes.
            row = demo.adjust(auth.ex, actor.owner, payload)
            return {'code': '0', 'msg': '', 'data': [row]}, None
        request.app.state.limits.admit(auth.ex, 'POST ' + path, actor.owner, payload)
        if path in subkeys.WRITE:
            item = subkeys.execute(auth, actor, path, payload)
            return {'code': '0', 'msg': '', 'data': [item]}, None
        if path in subaccounts.WRITE:
            rows = (
                [subaccounts.create(auth.ex, actor, payload)]
                if path == subaccounts.CREATE
                else subaccounts.permission(auth.ex, actor.owner, payload)
            )
            return {'code': '0', 'msg': '', 'data': rows}, None
        admission = None
        if path in ORDER_POST:
            deadline = request.headers.get('expTime') if path in EXPIRING else None
            admission = Admission.for_order(request.app.state.speed, actor, deadline, payload)
        result = trade_request(auth.ex, actor.owner, path, payload, admission=admission)
        if path in ORDER_POST:
            result['inTime'] = str(now * 1000)
        return result, admission


def query_http(request: Request, body: bytes) -> JSONResponse:
    result = _query(request, request.app.state.identity, body)
    return JSONResponse(result, headers={'Cache-Control': 'no-store'})


def _statement(request: Request, auth: Identity, raw: bytes) -> dict[str, str]:
    # Both operations request account information. The read permission suffices.
    with auth.store.lock:
        actor = caller(request, auth, raw)
        params = request.query_params
        if len(params.multi_items()) != len(params):
            raise ExchangeError('51000', 'Duplicate query parameter')
        if request.method == 'GET':
            request.app.state.limits.admit(auth.ex, 'GET ' + STATEMENTS, actor.owner, params)
            return statement_links.status(auth, actor, params, str(request.base_url).rstrip('/'))
        if params:
            raise ExchangeError('51000', 'Use a JSON body for trading instructions')
        body = parse_body(raw)
        if isinstance(body, ExchangeError):
            raise body
        if not isinstance(body, dict):
            raise ExchangeError('51000', 'Parameter year error')
        request.app.state.limits.admit(auth.ex, 'POST ' + STATEMENTS, actor.owner, body)
        return statements.apply(auth.ex, actor.owner, body)


async def private(request: Request) -> JSONResponse:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            raise ExchangeError('51000', 'Request is too large')
        raw.extend(chunk)
    if request.url.path == STATEMENTS:
        state = request.app.state
        row = await state.writer.submit(_statement, request, state.identity, bytes(raw))
        return JSONResponse(
            {'code': '0', 'data': [row], 'msg': ''}, headers={'Cache-Control': 'no-store'}
        )
    if request.method == 'POST':
        writer = request.app.state.writer
        send = writer.order if request.url.path in SINGLE_ORDERS else writer.submit
        auth: Identity = request.app.state.identity
        result, admission = await send(_write, request, auth, bytes(raw))
        if admission and admission.waiting:
            await admission.wait()
            admission.finish(result)
        if 'inTime' in result:
            result['outTime'] = str(auth.store.clock() * 1000)
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})
    return await run_in_threadpool(query_http, request, bytes(raw))


def install(service: FastAPI) -> None:
    for method, paths in [('GET', PRIVATE_GET), ('POST', PRIVATE_POST)]:
        for path in paths:
            service.add_api_route(
                path,
                private,
                methods=[method],
                tags=['Trading' if '/trade/' in path else 'Account'],
                name=path.rsplit('/', 1)[-1],
            )
