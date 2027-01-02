"""ASGI application factory. Each service owns one serialized exchange."""

import asyncio
import time
from asyncio import sleep
from collections import deque
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from agory import (
    Exchange,
    ExchangeError,
    __version__,
    archive_index,
    private,
    statement_links,
    stats,
    ws,
)
from agory.contract import describe
from agory.contract_data import COMPONENTS
from agory.identity import Identity
from agory.limits import Limits
from agory.market import PUBLIC_PATHS, public_data, rpi_query
from agory.models import Instrument
from agory.risk import RiskDriver
from agory.sessions import COOKIE, router
from agory.speed import SpeedBump
from agory.trading import PRIVATE_GET, PRIVATE_POST
from agory.writer import CommandWriter


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterator
    from typing import BinaryIO

    from starlette.types import ASGIApp, Receive, Scope, Send


def response(data: object, *, code: str = '0', msg: str = '') -> JSONResponse:
    return JSONResponse(
        {'code': code, 'msg': msg, 'data': data}, headers={'Cache-Control': 'no-store'}
    )


async def reject(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ExchangeError):
        raise exc
    if not _request.url.path.startswith('/api/v5/'):
        return JSONResponse(
            {'msg': str(exc), 'code': exc.code, 'data': []},
            status_code=403 if exc.code.startswith('501') else 400,
        )
    result = response([], code=exc.code, msg=str(exc))
    if exc.code in (
        '50101',
        '50102',
        '50103',
        '50104',
        '50105',
        '50106',
        '50107',
        '50110',
        '50111',
        '50112',
        '50113',
    ):
        result.status_code = 401
    elif exc.code in ('51115', '58102'):
        result.status_code = 429
    elif isinstance(exc, stats.SelectionError):
        return result
    elif isinstance(exc, archive_index.QueryError) or exc.code in (
        '50014',
        '50029',
        '51000',
        '51406',
        '51501',
        '58114',
        '59105',
    ):
        result.status_code = 400
    return result


def check_methods(app: ASGIApp) -> ASGIApp:
    # Check before routing. A root static mount can turn a wrong method into a file
    # lookup, and the framework can otherwise route HEAD to a signed GET handler.
    methods: dict[str, list[str]] = {path: ['GET'] for path in (*PUBLIC_PATHS, *PRIVATE_GET)}
    for path in PRIVATE_POST:
        methods.setdefault(path, []).append('POST')

    async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'http':
            allowed = methods.get(scope['path'])
            if allowed and scope['method'] not in allowed:
                result = response([], code='50115', msg='Invalid request method.')
                result.status_code = 405
                result.headers['Allow'] = ', '.join(allowed)
                await result(scope, receive, send)
                return
        await app(scope, receive, send)

    return dispatch


async def invalid(_request: Request, _exc: Exception) -> JSONResponse:
    # Do not echo submitted credentials in validation errors.
    return JSONResponse({'msg': 'Invalid request', 'code': '51000', 'data': []}, status_code=400)


def health() -> dict[str, str]:
    return {'status': 'ok'}


def _admit(request: Request, ex: Exchange) -> None:
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise ExchangeError('51000', 'Duplicate query parameter')
    ip = request.client.host if request.client else ''
    request.app.state.market_limits.admit(ex, 'GET ' + request.url.path, ip, request.query_params)


def _rpi_admit(request: Request) -> tuple[str, int]:
    ex: Exchange = request.app.state.market_reader
    with ex.store.transaction():
        _admit(request, ex)
        return rpi_query(ex, request.query_params)


RPI_REFRESH_NS = 200_000_000


def _rpi_read(request: Request, symbol: str, size: int) -> JSONResponse:
    ex: Exchange = request.app.state.market_reader
    with ex.store.transaction():
        # Readers arriving on the same tick share the same 400-level image.
        cache = request.app.state.rpi_books
        tick = time.monotonic_ns() // RPI_REFRESH_NS
        if symbol not in cache or cache[symbol][0] != tick:
            (row,) = public_data(ex, request.url.path, {'instId': symbol, 'sz': '400'})
            assert isinstance(row, dict)
            cache[symbol] = (tick, row)
        snapshot = cache[symbol][1]
    return response([dict(snapshot, bids=snapshot['bids'][:size], asks=snapshot['asks'][:size])])


async def rpi_book(request: Request) -> JSONResponse:
    symbol, size = await run_in_threadpool(_rpi_admit, request)
    # Do not hold a transaction, the writer or a worker thread until refresh.
    await sleep((RPI_REFRESH_NS - time.monotonic_ns() % RPI_REFRESH_NS) / 1_000_000_000)
    return await run_in_threadpool(_rpi_read, request, symbol, size)


def _history_admit(request: Request) -> None:
    ex: Exchange = request.app.state.market_reader
    with ex.store.lock:
        _admit(request, ex)


async def history(request: Request) -> JSONResponse:
    await run_in_threadpool(_history_admit, request)
    state = request.app.state
    origin = str(request.base_url).rstrip('/')
    # Bulk generation cannot exhaust the request thread pool waiting on the reader.
    async with state.archive_gate:
        row = await run_in_threadpool(state.archive_catalog.listing, request.query_params, origin)
    return response([row])


def _chunks(stream: BinaryIO) -> Iterator[bytes]:
    with stream:
        while chunk := stream.read(65536):
            yield chunk


async def statement_file(request: Request) -> Response:
    state = request.app.state
    token = request.path_params['ticket']
    # Keep the bearer link out of Uvicorn's HTTP access log.
    request.scope.update(
        path='/download/[redacted]', raw_path=b'/download/[redacted]', query_string=b''
    )
    peer = request.client.host if request.client else ''
    headers = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer'}
    async with state.archive_gate:
        stream = await run_in_threadpool(
            statement_links.build,
            state.identity,
            state.archive_catalog.ex,
            token,
            peer,
            request.cookies.get(COOKIE, ''),
            request.headers.get('OK-ACCESS-KEY', ''),
        )
    if stream is None:
        return Response(status_code=404, headers=headers)
    headers['Content-Disposition'] = 'attachment; filename="bills.zip"'
    return StreamingResponse(_chunks(stream), media_type='application/zip', headers=headers)


async def historical_file(request: Request) -> Response:
    state = request.app.state
    path = '/cdn/okex/traderecords/' + request.path_params['location']
    async with state.archive_gate:
        payload = await run_in_threadpool(state.archive_catalog.download, path)
    if payload is None:
        return Response(status_code=404)
    if isinstance(payload, bytes):
        return Response(payload, media_type='application/zip')
    return StreamingResponse(_chunks(payload), media_type='application/zip')


def public(request: Request) -> JSONResponse:
    ex: Exchange = request.app.state.market_reader
    with ex.store.transaction():
        _admit(request, ex)
        data = public_data(ex, request.url.path, request.query_params)
    return response(data[0] if request.url.path in (COMPONENTS, stats.COINS) else data)


class AgoryAPI(FastAPI):
    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema
        doc = super().openapi()
        describe(doc)
        return doc


def _reader(ex: Exchange, readers: ExitStack) -> Exchange:
    """Each file-backed reader owns its connection, lock and market caches."""
    db = ex.store.db
    path = db.execute('PRAGMA database_list').fetchone()[2]
    if not path or db.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
        return ex

    # Follow replacements of the simulation clock after startup.
    def clock() -> int:
        return ex.store.clock()

    return readers.enter_context(Exchange(path, clock=clock, _read_only=True))


def create_app(path: str | Path = ':memory:', *, demo_adjustments: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
        with Exchange.open(path) as ex, ExitStack() as resources:
            if not ex.store.records(Instrument):
                ex.add_spot('BTC-USDT')
            spot = ex.store.get(Instrument, 'BTC-USDT')
            if spot and spot.enabled and not ex.store.get(Instrument, 'BTC-USDT-SWAP'):
                ex.add_swap('BTC-USDT-SWAP')
            application.state.exchange = ex
            application.state.demo_adjustments = demo_adjustments
            application.state.identity = Identity(ex)
            application.state.login_times = deque()
            application.state.rpi_books = {}
            application.state.limits = Limits()
            application.state.market_reader = _reader(ex, resources)
            application.state.account_reader = _reader(ex, resources)
            application.state.archive_catalog = archive_index.Catalog(_reader(ex, resources))
            application.state.archive_gate = asyncio.Lock()

            # Public HTTP quotas are by IP. REST and WS trading continue
            # to share the original admission windows on the writer.
            def admission_clock() -> int:
                return application.state.limits.clock()

            application.state.market_limits = Limits(clock=admission_clock)
            store = ex.store if application.state.market_reader is not ex else None
            writer = resources.enter_context(CommandWriter(journal=store))
            driver = RiskDriver(ex)
            application.state.writer = writer
            await writer.submit(driver.step)
            stop = asyncio.Event()
            async with asyncio.TaskGroup() as tasks:
                application.state.speed = SpeedBump(application.state.identity, writer, tasks)
                tasks.create_task(driver.run(stop, writer))
                try:
                    yield
                finally:
                    stop.set()

    service = AgoryAPI(title='Agory', version=__version__, lifespan=lifespan)
    service.add_exception_handler(ExchangeError, reject)
    service.add_middleware(check_methods)
    service.add_exception_handler(RequestValidationError, invalid)
    service.include_router(router)
    private.install(service)
    ws.install(service)
    service.add_api_route('/health', health, include_in_schema=False)
    service.add_api_route(
        statement_links.PREFIX + '{ticket}.zip',
        statement_file,
        methods=['GET'],
        include_in_schema=False,
    )
    service.add_api_route(
        '/cdn/okex/traderecords/{location:path}',
        historical_file,
        methods=['GET'],
        include_in_schema=False,
    )
    routes = {'/api/v5/market/books-rpi': rpi_book, archive_index.PATH: history}
    for url in PUBLIC_PATHS:
        service.add_api_route(
            url,
            routes.get(url, public),
            methods=['GET'],
            tags=['Market data'],
            name=url.rsplit('/', 1)[-1],
        )
    assets = Path(__file__).with_name('static')
    if (assets / 'index.html').is_file():
        if demo_adjustments:
            home = (
                (assets / 'index.html')
                .read_text(encoding='utf-8')
                .replace('<body>', '<body data-demo-adjustments>', 1)
            )

            @service.get('/', include_in_schema=False)
            @service.get('/index.html', include_in_schema=False)
            def demo_page() -> HTMLResponse:
                return HTMLResponse(home, headers={'Cache-Control': 'no-store'})

        @service.get('/admin', include_in_schema=False)
        @service.get('/keys', include_in_schema=False)
        def account_page() -> FileResponse:
            return FileResponse(assets / 'index.html', headers={'Cache-Control': 'no-store'})

        service.mount('/', StaticFiles(directory=assets, html=True), name='web')
    return service


app = create_app()
