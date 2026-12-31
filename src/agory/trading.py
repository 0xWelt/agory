"""Owner-scoped OKX spot and swap trading translations shared by HTTP and WebSocket."""

from hashlib import sha256
from typing import TYPE_CHECKING, Any

from agory import swap_account
from agory.ledger import asset_code
from agory.market import inst_id_code, inst_type
from agory.models import UNIT, Balance, ExchangeError, Instrument, fixed, fmt
from agory.swap import CCY, free_collateral


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.book import Order
    from agory.exchange import Exchange
    from agory.models import Bill, Fill

type Row = dict[str, Any]
TRADE = '/api/v5/trade/'
ACCOUNT = '/api/v5/account/'
PRIVATE_GET = (
    swap_account.READ
    + (ACCOUNT + 'bills-archive',)
    + tuple(
        TRADE + n
        for n in (
            'order',
            'orders-pending',
            'orders-history',
            'orders-history-archive',
            'fills',
            'fills-history',
        )
    )
    + tuple(
        ACCOUNT + n
        for n in ('balance', 'bills', 'trade-fee', 'max-size', 'max-avail-size', 'config')
    )
)
ORDER_POST = tuple(
    TRADE + n
    for n in (
        'order',
        'cancel-order',
        'amend-order',
        'batch-orders',
        'cancel-batch-orders',
        'amend-batch-orders',
    )
)
PRIVATE_POST = ORDER_POST + swap_account.WRITE
SYMBOL = {'instId', 'instIdCode'}
IDENTITY = SYMBOL | {'ordId', 'clOrdId'}
PLACE = SYMBOL | {
    'tdMode',
    'side',
    'ordType',
    'sz',
    'px',
    'tgtCcy',
    'clOrdId',
    'tag',
    'stpMode',
    'posSide',
    'reduceOnly',
    'ccy',
}
AMEND = IDENTITY | {'newSz', 'newPx', 'reqId', 'cxlOnFail'}


def _invalid(message: str) -> ExchangeError:
    return ExchangeError('51000', message)


def _fields(p: Mapping[str, object], allowed: set[str]) -> None:
    if p.keys() - allowed:
        raise _invalid('Unsupported parameter')


def _symbol(ex: Exchange, p: Mapping[str, str]) -> str:
    symbol = p.get('instId', '')
    if 'instIdCode' in p:
        matches = [
            m.symbol
            for m in ex.store.records(Instrument)
            if str(inst_id_code(m.symbol)) == p['instIdCode']
        ]
        if len(matches) != 1 or ('instId' in p and matches[0] != symbol):
            raise _invalid('Unknown, ambiguous or conflicting instrument code')
        symbol = matches[0]
    if not symbol:
        raise _invalid('Expected instrument')
    ex.instrument(symbol)
    return symbol


def _lookup(ex: Exchange, owner: str, symbol: str, p: Mapping[str, str]) -> Order:
    oid, client = p.get('ordId', ''), p.get('clOrdId', '')
    if not (oid or client):
        raise _invalid('Missing order identifier')
    order = ex.get_order(owner, oid, client_id=client, symbol=symbol)
    if not client or order.client_id == client:
        return order
    raise ExchangeError('51603', 'Order does not exist')


def _params(item: object, action: str) -> dict[str, str]:
    if not isinstance(item, dict):
        raise _invalid('Expected order object')
    _fields(item, {'order': PLACE, 'amend-order': AMEND, 'cancel-order': IDENTITY}[action])
    p = {}
    for key, raw in item.items():
        value = raw
        if key == 'instIdCode' and isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if key in ('cxlOnFail', 'reduceOnly') and isinstance(value, bool):
            value = 'true' if value else 'false'
        if not isinstance(value, str):
            raise _invalid('Expected string parameter')
        p[key] = value
    if p.get('cxlOnFail', 'false') not in ('true', 'false'):
        raise _invalid('Invalid cxlOnFail')
    if p.get('reduceOnly', 'false') not in ('true', 'false'):
        raise _invalid('Invalid reduceOnly')
    return p


def _check_mode(symbol: str, p: Mapping[str, str]) -> None:
    if inst_type(symbol) == 'SWAP':
        if (
            p.get('tdMode') not in ('cross', 'isolated')
            or p.get('ccy', CCY) != CCY
            or 'tgtCcy' in p
        ):
            raise _invalid('Expected a USDT swap in cross or isolated mode')
        if p.get('posSide', 'net') != 'net' and p.get('reduceOnly') == 'true':
            raise _invalid('Use side and posSide for hedge orders')
    elif p.get('tdMode') != 'cash' or {'ccy', 'posSide', 'reduceOnly'} & p.keys():
        raise _invalid('Expected cash trading mode')


def _execute(ex: Exchange, owner: str, action: str, item: object, token: str | None) -> Row:
    row: Row = {'ordId': '', 'clOrdId': '', 'sCode': '0', 'sMsg': '', 'ts': str(ex.store.clock())}
    if isinstance(item, dict):
        for key in ('ordId', 'clOrdId', 'tag', 'reqId'):
            if isinstance(item.get(key), str):
                row[key] = item[key]
    try:
        p = _params(item, action)
        symbol = _symbol(ex, p)
        if action == 'order':
            _check_mode(symbol, p)
            receipt = ex.place_order(
                owner,
                symbol,
                side=p.get('side', ''),
                size=p.get('sz', ''),
                price=p.get('px'),
                kind=p.get('ordType', ''),
                target=p.get('tgtCcy', ''),
                client_id=p.get('clOrdId', ''),
                tag=p.get('tag', ''),
                stp=p.get('stpMode', 'cancel_maker'),
                mode=p['tdMode'],
                pos_side=p.get('posSide', 'net'),
                reduce_only=p.get('reduceOnly') == 'true',
                command_id=token,
            )
            row.update(ordId=receipt.order_id, tag=p.get('tag', ''))
        else:
            order = _lookup(ex, owner, symbol, p)
            row.update(ordId=order.id, clOrdId=order.client_id)
            if action == 'cancel-order':
                ex.cancel_order(owner, order.id, command_id=token)
            else:
                if not ('newPx' in p or 'newSz' in p):
                    raise _invalid('Missing amendment')
                row['reqId'] = p.get('reqId', '')
                ex.amend_order(
                    owner,
                    order.id,
                    price=p.get('newPx'),
                    size=p.get('newSz'),
                    request_id=row['reqId'],
                    cancel_on_fail=p.get('cxlOnFail') == 'true',
                    command_id=token,
                )
    except ExchangeError as exc:
        row.update(sCode=exc.code, sMsg=str(exc))
    return row


def trade_request(
    ex: Exchange, owner: str, path: str, body: object, *, command_id: str | None = None
) -> Row:
    """Execute each batch item independently, preserving input order and per-item errors."""
    if path not in PRIVATE_POST:
        raise ExchangeError('50115', 'Unknown trading endpoint')
    batch = 'batch-' in path
    items = body if batch else [body]
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        return {'code': '51000', 'msg': 'Expected 1 to 20 orders', 'data': []}
    if command_id is not None and not 1 <= len(command_id) <= 128:
        return {'code': '51000', 'msg': 'Invalid command identifier', 'data': []}
    if path in swap_account.WRITE:
        token = (
            sha256(f'single:{command_id}'.encode()).hexdigest() if command_id is not None else None
        )
        return swap_account.change_account(ex, owner, path, body, token)
    action = path.removeprefix(TRADE).replace('batch-orders', 'order')
    rows = []
    for i, item in enumerate(items):
        token = command_id
        if command_id is not None:
            # Separate single and batch keys, keeping 128-character IDs within journal limits.
            scope = f'batch:{i}' if batch else 'single'
            token = sha256(f'{scope}:{command_id}'.encode()).hexdigest()
        rows.append(_execute(ex, owner, action, item, token))
    failures = sum(row['sCode'] != '0' for row in rows)
    code = '1' if failures == len(rows) else '2' if failures else '0'
    return {
        'code': code,
        'msg': {'0': '', '1': 'All operations failed', '2': 'Partial success'}[code],
        'data': rows,
    }


def _execution(fill: Fill) -> Row:
    return {
        'tradeId': fill.trade_id,
        'fillPx': fmt(fill.price),
        'fillSz': fmt(fill.size),
        'fillTime': str(fill.time),
        'execType': 'M' if fill.maker else 'T',
        'fillPnl': fmt(fill.pnl),
        'fillFee': fmt(-fill.fee),
        'fillFeeCcy': fill.fee_ccy,
    }


def order_row(ex: Exchange, order: Order) -> Row:
    fills = ex.fills(order.owner, order.symbol, limit=-1) if order.filled else ()
    latest = next((f for f in fills if f.order_id == order.id), None)
    return _order_details(order, latest)


def _order_details(order: Order, latest: Fill | None) -> Row:
    row: Row = {
        'instId': order.symbol,
        'instType': inst_type(order.symbol),
        'instIdCode': inst_id_code(order.symbol),
        'ordId': order.id,
        'clOrdId': order.client_id,
        'tag': order.tag,
        'tdMode': order.mode,
        'side': order.side,
        'ordType': order.kind,
        'px': fmt(order.price) if order.price else '',
        'sz': fmt(order.budget or order.size),
        'accFillSz': fmt(order.filled),
        'avgPx': fmt(order.value * UNIT // order.filled) if order.filled else '',
        'state': order.state,
        'cTime': str(order.created),
        'uTime': str(order.updated),
        'stpMode': order.stp,
        'tgtCcy': ('quote_ccy' if order.budget else 'base_ccy')
        if order.kind == 'market' and order.mode == 'cash'
        else '',
        'fee': fmt(-order.fee),
        'feeCcy': order.fee_ccy,
        'rebate': '0',
        'rebateCcy': '',
        'pnl': fmt(order.pnl),
        'reqId': order.request_id,
        'amendResult': order.amend_result,
        'tradeId': '',
        'fillPx': '',
        'fillSz': '0',
        'fillTime': '',
        'execType': '',
        'fillFee': '0',
        'fillFeeCcy': '',
        'fillPnl': '0',
        'posSide': order.pos_side if order.mode != 'cash' else '',
        'ccy': CCY if order.mode != 'cash' else '',
        'lever': str(order.leverage) if order.leverage else '',
        'category': 'full_liquidation' if order.liquidation else 'normal',
        'reduceOnly': 'true' if order.reduce_only else 'false',
        'attachAlgoOrds': [],
        'cancelSourceReason': order.reason,
    }
    if latest is not None:
        row.update(_execution(latest))
    return row


def fill_row(ex: Exchange, fill: Fill) -> Row:
    order = ex.get_order(fill.owner, fill.order_id, symbol=fill.symbol)
    return dict(
        _execution(fill),
        instType=inst_type(fill.symbol),
        instId=fill.symbol,
        ordId=order.id,
        clOrdId=order.client_id,
        tag=order.tag,
        side=fill.side,
        billId=fill.id,
        fee=fmt(-fill.fee),
        feeCcy=fill.fee_ccy,
        ts=str(fill.time),
        posSide=order.pos_side if order.mode != 'cash' else '',
        tdMode=order.mode,
    )


def account_row(ex: Exchange, owner: str, ccy: str = '') -> Row:
    ex.account(owner)
    now = str(ex.store.clock())
    if ccy:
        codes = ccy.split(',')
        if len(codes) > 20:
            raise _invalid('Too many currencies')
        balances = [ex.balance(owner, asset_code(code)) for code in dict.fromkeys(codes)]
    else:
        balances = ex.store.records(Balance, owner=owner)
    positions = ex.positions(owner)
    details = [swap_account.balance_row(ex, b, now, positions) for b in balances]
    return {'uTime': now, 'totalEq': '', 'adjEq': '', 'ordFroz': '', 'details': details}


def _bill(b: Bill, fill: Fill | None, order: Order | None) -> Row:
    return {
        'billId': b.id,
        'ccy': b.currency,
        'ts': str(b.time),
        'bal': fmt(b.available + b.frozen),
        'balChg': fmt(b.available_change + b.frozen_change),
        'type': '2' if fill else '1' if not order else '0',
        'subType': ('1' if fill.side == 'buy' else '2') if fill else '',
        'instId': order.symbol if order else '',
        'instType': inst_type(order.symbol) if order else '',
        'ordId': order.id if order else '',
        'tradeId': fill.trade_id if fill else '',
        'px': fmt(fill.price) if fill else '',
        'sz': fmt(fill.size) if fill else '',
        'pnl': fmt(fill.pnl) if fill else '',
        'fee': fmt(-fill.fee) if fill and fill.fee_ccy == b.currency else '0',
        'notes': b.reason,
    }


def _bills(ex: Exchange, owner: str) -> list[Row]:
    fills = {f.trade_id: f for f in ex.fills(owner, limit=-1)}
    orders = {o.id: o for o in ex.orders(owner, active=None)}
    rows = []
    closes = {c.trade_id for c in ex.position_history(owner, limit=-1)}
    funding = {entry.id: entry for entry in ex.funding_entries(owner, limit=-1)}
    for bill in ex.bills(owner, limit=-1):
        fill = (
            fills.get(bill.reference)
            if bill.reason in ('trade', 'swap_trade', 'liquidation')
            else None
        )
        order = orders.get(fill.order_id if fill else bill.reference)
        row = _bill(bill, fill, order)
        if bill.reason == 'funding' and (entry := funding.get(bill.reference)):
            row.update(
                instId=entry.symbol,
                instType='SWAP',
                type='8',
                subType='173' if entry.amount < 0 else '174',
                pnl=fmt(entry.amount),
                posSide=entry.pos_side,
                mgnMode=entry.mode,
                ordId='',
                sz=fmt(abs(entry.size)),
            )
        if order and order.mode != 'cash':
            row.update(posSide=order.pos_side, mgnMode=order.mode)
            if fill:
                if fill.trade_id in closes:
                    row['subType'] = '6' if order.buying else '5'
                else:
                    row['subType'] = '3' if order.buying else '4'
        if bill.reason in ('adjust_margin', 'leverage', 'margin_loss') and ':' in bill.reference:
            _, symbol, mode, side = bill.reference.split(':')
            row.update(instId=symbol, instType='SWAP', mgnMode=mode, posSide=side)
        if bill.reason == 'liquidation':
            row.update(type='5')
        rows.append(row)
    return rows


def _number(p: Mapping[str, str], key: str, default: int) -> int:
    raw = p.get(key, str(default))
    if not (len(raw) <= 20 and raw.isascii() and raw.isdecimal()):
        raise _invalid(f'Invalid {key}')
    return int(raw)


def _history(ex: Exchange, owner: str, name: str, p: Mapping[str, str]) -> list[Row]:
    if name == 'bills-archive':
        name = 'bills'
    filters = {'instType', 'instId'}
    if name == 'bills':
        filters.update(('ccy', 'type', 'subType'))
    elif name.startswith('fills'):
        filters.add('ordId')
    else:
        filters.update(('state', 'ordType'))
    family = p.get('instFamily', p.get('uly', ''))
    _fields(
        p, filters | {'instFamily', 'uly', 'after', 'before', 'limit', 'begin', 'end', 'instIdCode'}
    )
    limit = _number(p, 'limit', 100)
    if not 1 <= limit <= 100:
        raise _invalid('Invalid limit')
    after, before = _number(p, 'after', 10**19), _number(p, 'before', 0)
    begin, end = _number(p, 'begin', 0), _number(p, 'end', 10**19)
    symbol = _symbol(ex, p) if SYMBOL & p.keys() else None
    key, stamp = 'billId', 'ts'
    if name == 'bills':
        rows = _bills(ex, owner)
    elif name.startswith('fills'):
        rows = [fill_row(ex, f) for f in ex.fills(owner, symbol, limit=-1)]
    else:
        key, stamp = 'ordId', 'cTime'
        latest = {}
        for fill in ex.fills(owner, symbol, limit=-1):
            latest.setdefault(fill.order_id, fill)
        rows = [
            _order_details(o, latest.get(o.id))
            for o in ex.orders(owner, symbol, active=name == 'orders-pending')
        ]
    return sorted(
        (
            row
            for row in rows
            if before < int(row[key]) < after
            and begin <= int(row[stamp]) <= end
            and (not symbol or row['instId'] == symbol)
            and (not family or row['instId'] == family + '-SWAP')
            and all(row[k] in p[k].split(',') for k in filters & p.keys())
        ),
        key=lambda r: int(r[key]),
        reverse=True,
    )[:limit]


def _sizes(ex: Exchange, owner: str, name: str, p: Mapping[str, str]) -> Row:
    m = ex.instrument(_symbol(ex, p))
    if m.swap:
        _fields(p, SYMBOL | {'tdMode', 'ccy', 'px', 'leverage'})
        return swap_account.swap_sizes(ex, owner, m, name, p)
    _fields(p, SYMBOL | {'tdMode'} | ({'px'} if name == 'max-size' else set()))
    if p.get('tdMode') != 'cash':
        raise _invalid('Expected cash trading mode')
    buy = free_collateral(ex, owner) if m.quote == CCY else ex.balance(owner, m.quote).available
    sell = free_collateral(ex, owner) if m.base == CCY else ex.balance(owner, m.base).available
    if name == 'max-avail-size':
        return {'instId': m.symbol, 'availBuy': fmt(buy), 'availSell': fmt(sell)}
    if 'px' in p:
        price = fixed(p['px'])
        m.validate(price, m.minimum)
    else:
        asks = ex.order_book(m.symbol, 1)['asks']
        trades = ex.trades(m.symbol, limit=1)
        if not asks and not trades:
            raise _invalid('Price required without a local quote')
        price = asks[0][0] if asks else trades[0].price

    def lots(size: int) -> str:
        return fmt(size - size % m.lot) if size >= m.minimum else '0'

    return {'instId': m.symbol, 'maxBuy': lots(buy * UNIT // price), 'maxSell': lots(sell)}


def _fees(ex: Exchange, p: Mapping[str, str]) -> list[Row]:
    _fields(p, SYMBOL | {'instType', 'instFamily', 'uly'})
    if p.get('instType') not in ('SPOT', 'SWAP'):
        raise _invalid('Expected SPOT or SWAP')
    family = p.get('instFamily', p.get('uly', ''))
    markets = [ex.instrument(_symbol(ex, p))] if SYMBOL & p.keys() else ex.store.records(Instrument)
    return [
        {
            'instType': inst_type(m.symbol),
            'instFamily': m.symbol.removesuffix('-SWAP') if m.swap else '',
            'makerU': fmt(-m.maker) if m.swap else '',
            'takerU': fmt(-m.taker) if m.swap else '',
            'instId': m.symbol,
            'maker': fmt(-m.maker),
            'taker': fmt(-m.taker),
            'ts': str(ex.store.clock()),
            'level': '',
        }
        for m in markets
        if inst_type(m.symbol) == p['instType'] and (not family or m.symbol == family + '-SWAP')
    ]


def private_data(ex: Exchange, owner: str, path: str, params: Mapping[str, str]) -> list[Row]:
    """Translate an authenticated query into the data array for an OKX response."""
    ex.account(owner)
    if path not in PRIVATE_GET:
        raise ExchangeError('50115', 'Unknown private endpoint')
    if params.get('instType', 'SPOT') not in ('SPOT', 'SWAP') or not all(
        isinstance(v, str) for v in params.values()
    ):
        raise _invalid('Expected SPOT or SWAP query')
    if path in swap_account.READ:
        return swap_account.account_data(ex, owner, path, params)
    return _query(ex, owner, path, params)


def _query(ex: Exchange, owner: str, path: str, params: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[1]
    if name == 'order':
        _fields(params, IDENTITY)
        return [order_row(ex, _lookup(ex, owner, _symbol(ex, params), params))]
    if name == 'balance':
        _fields(params, {'ccy'})
        return [account_row(ex, owner, params.get('ccy', ''))]
    if name == 'config':
        _fields(params, set())
        return [
            {
                'uid': owner,
                'mainUid': owner,
                'acctLv': '2',
                'posMode': ex.position_mode(owner),
                'stpMode': 'cancel_maker',
                'autoLoan': False,
            }
        ]
    if name == 'trade-fee':
        return _fees(ex, params)
    if name.startswith('max-'):
        return [_sizes(ex, owner, name, params)]
    return _history(ex, owner, name, params)
