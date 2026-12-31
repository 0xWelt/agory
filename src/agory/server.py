"""ASGI application factory. Each service owns one serialized exchange."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from agory import Exchange, ExchangeError, __version__
from agory.market import PUBLIC_PATHS, public_data
from agory.models import Instrument


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


def response(data: object, *, code: str = '0', msg: str = '') -> JSONResponse:
    return JSONResponse(
        {'code': code, 'msg': msg, 'data': data}, headers={'Cache-Control': 'no-store'}
    )


async def reject(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ExchangeError):
        raise exc
    return response([], code=exc.code, msg=str(exc))


def health() -> dict[str, str]:
    return {'status': 'ok'}


def public(request: Request) -> JSONResponse:
    ex: Exchange = request.app.state.exchange
    with ex.store.transaction():
        return response(public_data(ex, request.url.path, request.query_params))


def create_app(path: str | Path = ':memory:') -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
        with Exchange.open(path) as ex:
            if not ex.store.records(Instrument):
                ex.add_spot('BTC-USDT')
            application.state.exchange = ex
            yield

    service = FastAPI(title='Agory', version=__version__, lifespan=lifespan)
    service.add_exception_handler(ExchangeError, reject)
    service.add_api_route('/health', health, include_in_schema=False)
    for url in PUBLIC_PATHS:
        service.add_api_route(
            url, public, methods=['GET'], tags=['Market data'], name=url.rsplit('/', 1)[-1]
        )
    assets = Path(__file__).with_name('static')
    if (assets / 'index.html').is_file():
        service.mount('/', StaticFiles(directory=assets, html=True), name='web')
    return service


app = create_app()
