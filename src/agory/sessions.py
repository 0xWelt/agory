"""Browser-only account management. Signed trading keys cannot administer users."""

from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from agory.identity import SESSION_SECONDS, Identity, Principal
from agory.models import Account, Balance, ExchangeError, Instrument, fmt


if TYPE_CHECKING:
    from collections import deque

    from starlette.requests import HTTPConnection

router = APIRouter(prefix='/api', tags=['Local administration'])
COOKIE = 'agory-session'


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    user: str
    password: str


class Credit(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    user: str
    ccy: str
    amount: str
    command_id: str = Field(alias='commandId', min_length=1, max_length=112)


class Status(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    user: str
    enabled: bool


class Listing(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, alias_generator=to_camel)
    inst_type: Literal['SPOT', 'SWAP']
    inst_id: str
    tick_sz: str = '0.01'
    lot_sz: str = '0.000001'
    min_sz: str | None = None
    maker_fee: str = '0'
    taker_fee: str = '0'


class ListingStatus(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, alias_generator=to_camel)
    inst_id: str
    enabled: bool


class Key(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    label: str | None = Field(
        default=None, description='Omit for a temporary key bound to this browser session.'
    )
    trade: bool = False
    ip: str = ''


def same_origin(connection: HTTPConnection) -> None:
    origin = connection.headers.get('origin')
    if origin:
        try:
            source = urlsplit(origin)
        except ValueError as exc:
            raise ExchangeError('50120', 'Invalid origin') from exc
        if source.scheme not in ('http', 'https') or source.netloc != connection.headers.get(
            'host'
        ):
            raise ExchangeError('50120', 'Cross-origin access denied')


def identity(request: Request) -> Identity:
    same_origin(request)
    return request.app.state.identity


Auth = Annotated[Identity, Depends(identity)]


def current(request: Request, auth: Auth) -> Principal:
    actor = auth.session(request.cookies.get(COOKIE, ''))
    if not actor:
        raise ExchangeError('50111', 'Sign in first')
    return actor


User = Annotated[Principal, Depends(current)]


def administrator(user: User) -> None:
    if not user.admin:
        raise ExchangeError('50120', 'Administrator permission required')


admin = APIRouter(prefix='/admin', dependencies=[Depends(administrator)])


def session_status(auth: Identity, token: str = '') -> JSONResponse:
    actor = auth.session(token)
    return JSONResponse(
        {
            'user': actor.owner if actor else None,
            'admin': bool(actor and actor.admin),
            'setup': auth.setup_required(),
        },
        headers={'Cache-Control': 'no-store'},
    )


def success(*rows: object) -> JSONResponse:
    return JSONResponse(
        {'code': '0', 'msg': '', 'data': rows}, headers={'Cache-Control': 'no-store'}
    )


@router.get('/session')
def status(request: Request, auth: Auth) -> JSONResponse:
    return session_status(auth, request.cookies.get(COOKIE, ''))


@router.post('/session')
def login(request: Request, credentials: Credentials, auth: Auth) -> JSONResponse:
    with auth.store.lock:
        pending: deque[int] = request.app.state.login_times
        now = auth.store.clock()
        while pending and pending[0] <= now - 60000:
            pending.popleft()
        if len(pending) >= 30:
            raise ExchangeError('50011', 'Login rate limit exceeded')
        pending.append(now)
    if auth.setup_required():
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise ExchangeError('50120', 'Create the administrator locally')
        auth.create(credentials.user, credentials.password, admin=True)
    token = auth.login(credentials.user, credentials.password)
    auth.logout(request.cookies.get(COOKIE, ''))
    result = session_status(auth, token)
    result.set_cookie(
        COOKIE,
        token,
        httponly=True,
        max_age=SESSION_SECONDS,
        samesite='strict',
        secure=request.url.scheme == 'https',
    )
    return result


@router.delete('/session')
def logout(request: Request, auth: Auth) -> JSONResponse:
    auth.logout(request.cookies.get(COOKIE, ''))
    result = session_status(auth)
    result.delete_cookie(COOKIE)
    return result


@router.get('/keys')
def list_keys(auth: Auth, actor: User) -> JSONResponse:
    return success(*auth.keys(actor.owner))


@router.post('/keys')
def create_key(request: Request, auth: Auth, actor: User, body: Key) -> JSONResponse:
    if body.label is None:
        if body.ip:
            raise ExchangeError('51000', 'Only labeled keys can bind IP addresses')
        return success(auth.terminal_key(request.cookies.get(COOKIE, ''), trade=body.trade))
    return success(auth.new_key(actor.owner, body.label, trade=body.trade, ip=body.ip))


@router.delete('/keys')
def revoke_key(
    auth: Auth, actor: User, api_key: Annotated[str, Query(alias='apiKey')]
) -> JSONResponse:
    auth.revoke(actor.owner, api_key)
    return success()


@admin.get('/accounts')
def users(auth: Auth) -> JSONResponse:
    data: list[dict[str, Any]] = []
    with auth.store.transaction():
        for account in auth.store.records(Account):
            row = auth.db.execute(
                'SELECT admin FROM users WHERE name=?', (account.name,)
            ).fetchone()
            balances = [
                {'ccy': b.currency, 'availBal': fmt(b.available), 'frozenBal': fmt(b.frozen)}
                for b in auth.store.records(Balance, owner=account.name)
            ]
            data.append(
                {
                    'user': account.name,
                    'admin': bool(row and row[0]),
                    'enabled': account.enabled,
                    'balances': balances,
                }
            )
    return success(*data)


@admin.post('/accounts')
def create_account(auth: Auth, body: Credentials) -> JSONResponse:
    auth.create(body.user, body.password)
    return success({'user': body.user})


@admin.post('/credit')
async def fund(request: Request, auth: Auth, body: Credit) -> JSONResponse:
    receipt = await request.app.state.writer.submit(
        auth.ex.credit, body.user, body.ccy, body.amount, command_id='deposit:' + body.command_id
    )
    return success({'seqId': receipt.last_seq})


@admin.post('/status')
def set_status(auth: Auth, body: Status) -> JSONResponse:
    auth.enabled(body.user, value=body.enabled)
    return success()


def _listing(m: Instrument) -> dict[str, object]:
    return {
        'instId': m.symbol,
        'instType': 'SWAP' if m.swap else 'SPOT',
        'enabled': m.enabled,
        'tickSz': fmt(m.tick),
        'lotSz': fmt(m.lot),
        'minSz': fmt(m.minimum),
        'makerFee': fmt(m.maker),
        'takerFee': fmt(m.taker),
        'baseCcy': m.base,
        'quoteCcy': m.quote,
    }


@admin.get('/instruments')
def instruments(auth: Auth) -> JSONResponse:
    return success(*(_listing(m) for m in auth.store.records(Instrument)))


@admin.post('/instruments')
async def add_instrument(request: Request, auth: Auth, body: Listing) -> JSONResponse:
    create = auth.ex.add_swap if body.inst_type == 'SWAP' else auth.ex.add_spot
    market = await request.app.state.writer.submit(
        create,
        body.inst_id,
        tick_size=body.tick_sz,
        lot_size=body.lot_sz,
        min_size=body.min_sz,
        maker_fee=body.maker_fee,
        taker_fee=body.taker_fee,
    )
    return success(_listing(market))


@admin.post('/instruments/status')
async def instrument_status(request: Request, auth: Auth, body: ListingStatus) -> JSONResponse:
    market = await request.app.state.writer.submit(
        auth.ex.set_market_enabled, body.inst_id, enabled=body.enabled
    )
    return success(_listing(market))


router.include_router(admin)
