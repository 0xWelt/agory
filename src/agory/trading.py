"""Owner-scoped OKX spot and swap trading translations shared by HTTP and WebSocket."""

from hashlib import sha256
from itertools import islice
from typing import TYPE_CHECKING, Any

from agory import (
    account_mode,
    algo,
    asset_bills,
    attached,
    caa,
    demo,
    funding,
    move_api,
    spot,
    subaccounts,
    subkeys,
    swap_account,
    valuation,
)
from agory.bars import number
from agory.bill_types import subtypes
from agory.book import Order
from agory.history import HISTORY_PARAMS, cutoff, nearest_newer
from agory.ledger import asset_code
from agory.market import fee_groups, inst_id_code, inst_type
from agory.models import UNIT, Balance, Bill, ExchangeError, Fill, Instrument, fixed, fmt, multiply
from agory.risk_warning import GEAR
from agory.swap import CCY, FundingEntry, PositionClose, free_collateral


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from agory.exchange import Exchange
    from agory.speed import Admission

type Row = dict[str, Any]
TRADE = '/api/v5/trade/'
ACCOUNT = '/api/v5/account/'
STATEMENTS = ACCOUNT + 'bills-history-archive'
ACCOUNT_ORDER_LIMIT = 1000
PRIVATE_GET = (
    (account_mode.PRECHECK, subaccounts.LIST, subkeys.APIKEY, STATEMENTS)
    + algo.READ
    + funding.READ
    + (asset_bills.MEMBERS, valuation.PATH, move_api.HISTORY)
    + tuple(asset_bills.PARAMS)
    + tuple(subaccounts.BALANCES)
    + swap_account.READ
    + (ACCOUNT + 'bills-archive', TRADE + 'account-rate-limit', ACCOUNT + 'max-withdrawal')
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
        for n in (
            'balance',
            'bills',
            'subtypes',
            'trade-fee',
            'max-size',
            'max-avail-size',
            'config',
        )
    )
)
SINGLE_ORDERS = tuple(TRADE + n for n in ('order', 'cancel-order', 'amend-order'))
ORDER_POST = SINGLE_ORDERS + tuple(
    TRADE + n for n in ('batch-orders', 'cancel-batch-orders', 'amend-batch-orders')
)
PRIVATE_POST = (
    (STATEMENTS, demo.PATH)
    + ORDER_POST
    + swap_account.WRITE
    + algo.WRITE
    + subaccounts.WRITE
    + subkeys.WRITE
    + (
        caa.PATH,
        account_mode.SWITCH,
        account_mode.FEE_TYPE,
        funding.TRANSFER,
        funding.SIBLINGS,
        move_api.PATH,
    )
)
RPI_FLAGS = {'rpiTakerAccess', 'rpiPxRound'}
SYMBOL = {'instId'}
IDENTITY = SYMBOL | {'ordId', 'clOrdId'}
PLACE = (
    SYMBOL
    | RPI_FLAGS
    | {
        'tdMode',
        'attachAlgoOrds',
        'side',
        'ordType',
        'sz',
        'px',
        'tgtCcy',
        'banAmend',
        'pxAmendType',
        'tradeQuoteCcy',
        'clOrdId',
        'tag',
        'stpMode',
        'posSide',
        'reduceOnly',
        'ccy',
    }
)
AMEND = (
    IDENTITY | RPI_FLAGS | {'pxAmendType', 'newSz', 'newPx', 'reqId', 'cxlOnFail', 'attachAlgoOrds'}
)


def _invalid(message: str) -> ExchangeError:
    return ExchangeError('51000', message)


def _fields(p: Mapping[str, object], allowed: set[str]) -> None:
    if p.keys() - allowed:
        raise _invalid('Unsupported parameter')


def _symbol(ex: Exchange, p: Mapping[str, str]) -> str:
    symbol = p.get('instId', '')
    if not symbol:
        raise _invalid('Expected instId')
    ex.instrument(symbol)
    return symbol


def ws_symbol(ex: Exchange, code: object) -> str:
    """Resolve the integer on a WS order. Never route by the deprecated instId."""
    if type(code) is not int:
        raise _invalid('Expected integer instIdCode')
    matches = [m.symbol for m in ex.store.records(Instrument) if inst_id_code(m.symbol) == code]
    if len(matches) != 1:
        raise ExchangeError('51001', 'Unknown or ambiguous instrument code')
    return matches[0]


def _lookup(ex: Exchange, owner: str, symbol: str, p: Mapping[str, str], action: str = '') -> Order:
    oid, client = p.get('ordId', ''), p.get('clOrdId', '')
    if not (oid or client):
        raise ExchangeError(
            '51407' if action == 'cancel-order' else '51003', 'Missing order identifier'
        )
    try:
        return ex.get_order(owner, oid, client_id=client, symbol=symbol)
    except ExchangeError as exc:
        if action == 'cancel-order' and exc.code == '51603':
            raise ExchangeError('51400', 'Order cannot be canceled') from exc
        raise


def _params(ex: Exchange, item: object, action: str, *, websocket: bool) -> dict[str, str]:
    if not isinstance(item, dict):
        raise _invalid('Expected order object')
    if websocket:
        item = dict(item)
        item['instId'] = ws_symbol(ex, item.pop('instIdCode', None))
    _fields(item, {'order': PLACE, 'amend-order': AMEND, 'cancel-order': IDENTITY}[action])
    p = {}
    if item.get('pxAmendType', '0') not in ('0', '1'):
        raise _invalid('Invalid pxAmendType')
    for key, value in item.items():
        if key == 'attachAlgoOrds' and not websocket:
            continue
        if key == 'attachAlgoOrds':
            raise _invalid('Unsupported WebSocket order parameter')
        if key in ('cxlOnFail', 'reduceOnly', 'banAmend') or key in RPI_FLAGS:
            if not isinstance(value, bool):
                raise _invalid(f'Expected boolean {key}')
            p[key] = 'true' if value else 'false'
        elif isinstance(value, str):
            p[key] = value
        else:
            raise _invalid('Expected string parameter')
    return p


def _duplicate_amend(ex: Exchange, owner: str, items: list[object], *, websocket: bool) -> bool:
    """An order may be referenced by either ID, including across batch rows."""
    seen = set()
    for item in items:
        try:
            p = _params(ex, item, 'amend-order', websocket=websocket)
            order = _lookup(ex, owner, _symbol(ex, p), p)
        except ExchangeError:
            # Non-duplicate failures are reported per item.
            continue
        if order.id in seen:
            return True
        seen.add(order.id)
    return False


def _check_mode(symbol: str, p: Mapping[str, str]) -> None:
    if p.get('ordType') == 'rpi' and p.get('reduceOnly') == 'true':
        raise ExchangeError('54039', 'RPI orders cannot be reduce-only')
    if inst_type(symbol) == 'SWAP':
        if (
            p.get('tdMode') not in ('cross', 'isolated')
            or p.get('ccy', CCY) != CCY
            or {'tgtCcy', 'tradeQuoteCcy', 'banAmend'} & p.keys()
        ):
            raise _invalid('Expected a USDT swap in cross or isolated mode')
        if p.get('posSide', 'net') != 'net' and p.get('reduceOnly') == 'true':
            raise _invalid('Use side and posSide for hedge orders')
    elif p.get('tdMode') != 'cash' or {'ccy', 'posSide', 'reduceOnly'} & p.keys():
        raise _invalid('Expected cash trading mode')
    elif 'banAmend' in p and p.get('ordType') != 'market':
        raise _invalid('banAmend is only applicable to SPOT market orders')
    elif 'tradeQuoteCcy' in p and p['tradeQuoteCcy'] != symbol.partition('-')[2]:
        raise _invalid('Expected the listed quote currency')


def _receipt(ex: Exchange, action: str, item: object) -> Row:
    row: Row = {'ordId': '', 'clOrdId': '', 'sCode': '0', 'sMsg': '', 'ts': str(ex.store.clock())}
    if action == 'order':
        row.update(tag='', subCode='')
    elif action == 'amend-order':
        row.update(reqId='', subCode='')
    if isinstance(item, dict):
        for key in ('ordId', 'clOrdId', 'tag', 'reqId'):
            if (
                key in row
                and isinstance(item.get(key), str)
                and not (key == 'ordId' and action == 'order')
            ):
                row[key] = item[key]
    return row


def _execute(
    ex: Exchange,
    owner: str,
    action: str,
    item: object,
    token: str | None,
    *,
    websocket: bool,
    admission: Admission | None = None,
) -> Row:
    row = _receipt(ex, action, item)
    try:
        p = _params(ex, item, action, websocket=websocket)
        symbol = _symbol(ex, p)
        if admission is not None:

            def execute(oid: str) -> Row:
                request = dict(item, ordId=oid) if oid and isinstance(item, dict) else item
                return _execute(ex, owner, action, request, token, websocket=websocket)

            if admission.hold(action, p, row, execute):
                return row
        attachments = (
            attached.parse(item['attachAlgoOrds'], amend=action == 'amend-order')
            if isinstance(item, dict) and 'attachAlgoOrds' in item
            else ()
        )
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
                stp=p.get('stpMode'),
                mode=p['tdMode'],
                pos_side=p.get('posSide', 'net'),
                reduce_only=p.get('reduceOnly') == 'true',
                ban_amend=p.get('banAmend') == 'true',
                rpi_taker_access=p.get('rpiTakerAccess') == 'true',
                rpi_px_round=p.get('rpiPxRound') == 'true',
                amend_price=p.get('pxAmendType') == '1',
                attachments=attachments,
                command_id=token,
            )
            row.update(ordId=receipt.order_id, tag=p.get('tag', ''))
        else:
            order = _lookup(ex, owner, symbol, p, action)
            row.update(ordId=order.id, clOrdId=order.client_id)
            if action == 'cancel-order':
                ex.cancel_order(owner, order.id, command_id=token)
            else:
                if not ('newPx' in p or 'newSz' in p or attachments):
                    raise ExchangeError('51500', 'Missing amendment')
                row['reqId'] = p.get('reqId', '')
                ex.amend_order(
                    owner,
                    order.id,
                    price=p.get('newPx'),
                    size=p.get('newSz'),
                    request_id=row['reqId'],
                    attachments=attachments,
                    cancel_on_fail=p.get('cxlOnFail') == 'true',
                    rpi_taker_access=p.get('rpiTakerAccess') == 'true',
                    rpi_px_round=p.get('rpiPxRound') == 'true',
                    amend_price=p.get('pxAmendType') == '1',
                    command_id=token,
                )
    except ExchangeError as exc:
        row.update(sCode=exc.code, sMsg=str(exc))
        if exc.code == '51008' and exc.sub_code and action == 'amend-order':
            row.update(sCode='51502', subCode='1031' if exc.sub_code == '1001' else '1030')
        elif 'subCode' in row:
            row.update(subCode=exc.sub_code)
    return row


def trade_request(
    ex: Exchange,
    owner: str,
    path: str,
    body: object,
    *,
    command_id: str | None = None,
    websocket: bool = False,
    admission: Admission | None = None,
) -> Row:
    """Execute each batch item independently, preserving input order and per-item errors."""
    if (
        path not in PRIVATE_POST
        or path in (STATEMENTS, demo.PATH)
        or path in subaccounts.WRITE
        or path in subkeys.WRITE
    ):
        raise ExchangeError('50115', 'Unknown trading endpoint')
    if path in (
        caa.PATH,
        account_mode.SWITCH,
        account_mode.FEE_TYPE,
        funding.TRANSFER,
        funding.SIBLINGS,
        move_api.PATH,
    ):
        operation = {
            caa.PATH: caa.configure,
            funding.TRANSFER: funding.move,
            funding.SIBLINGS: funding.between,
            move_api.PATH: move_api.move,
            account_mode.SWITCH: account_mode.switch,
            account_mode.FEE_TYPE: account_mode.set_fee_type,
        }[path]
        return {'code': '0', 'msg': '', 'data': [operation(ex, owner, body)]}
    if path in algo.WRITE:
        return order_result(algo.execute(ex, owner, path, body))
    batch = 'batch-' in path
    items = body if batch else [body]
    if not isinstance(items, list) or not items:
        raise _invalid('Expected a non-empty order list')
    if len(items) > 20:
        code = {
            'batch-orders': '51111',
            'amend-batch-orders': '51501',
            'cancel-batch-orders': '51406',
        }[path.removeprefix(TRADE)]
        raise ExchangeError(code, 'A batch accepts at most 20 orders')
    if path == TRADE + 'amend-batch-orders' and _duplicate_amend(
        ex, owner, items, websocket=websocket
    ):
        raise ExchangeError('51512', 'Duplicate order in batch amendment')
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
        rows.append(
            _execute(ex, owner, action, item, token, websocket=websocket, admission=admission)
        )
    return order_result(rows)


def order_result(rows: list[Row]) -> Row:
    failures = sum(row['sCode'] != '0' for row in rows)
    code = '1' if failures == len(rows) else '2' if failures else '0'
    return {
        'code': code,
        'msg': {'0': '', '1': 'All operations failed', '2': 'Partial success'}[code],
        'data': rows,
    }


def _execution(fill: Fill | None) -> Row:
    return {
        'tradeId': fill.trade_id if fill else '',
        'fillPx': fmt(fill.price) if fill else '',
        'fillSz': fmt(fill.size) if fill else '0',
        'fillTime': str(fill.time) if fill else '',
    }


def _cancel_source(order: Order) -> str:
    if order.state != 'canceled':
        return ''
    return {
        'user': '1',
        'self_trade': '32',
        'fok': '13',
        'post_only': '31',
        'rpi_price': '45',
        'sl_triggered': '36',
        'sl_canceled': '37',
        'price_limit': '15',
        'price_protection': '27',
        'liquidation': '3',
        'insufficient_margin': '3',
        'close_position': '17',
        'cancel_all_after': '20',
        'match_limit': '33',
        'chase_limit': '42',
        'unfilled': '14' if order.kind in ('ioc', 'optimal_limit_ioc') else '0',
    }.get(order.reason, '0')


def _order_fields(order: Order, fill: Fill | None, *, event: bool = False) -> Row:
    # A single hedge transfer takes the mark exactly, even when its settled
    # notional was truncated to the smallest currency unit.
    avg = fmt(order.value * UNIT // order.filled) if order.filled else ''
    if fill and fill.maker is None:
        avg = fmt(fill.price)
    return {
        'instId': order.symbol,
        'instType': inst_type(order.symbol),
        'ordId': order.id,
        'clOrdId': order.client_id,
        'tag': order.tag,
        'tdMode': order.mode,
        'side': order.side,
        'ordType': order.kind,
        'px': fmt(order.price) if order.price else '',
        'sz': fmt(order.budget or order.size),
        'accFillSz': fmt(order.filled),
        'avgPx': avg,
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
        'posSide': order.pos_side if order.mode != 'cash' else '',
        'ccy': CCY if order.mode != 'cash' else '',
        **({'tradeQuoteCcy': order.symbol.partition('-')[2]} if order.mode == 'cash' else {}),
        'lever': str(order.leverage) if order.leverage else '',
        'category': (
            'partial_liquidation'
            if order.liquidation == 'partial'
            else 'full_liquidation'
            if order.liquidation
            else 'normal'
        ),
        'reduceOnly': 'true' if order.reduce_only else 'false',
        **(
            {
                'algoId': order.algo_id,
                'algoClOrdId': order.algo_client,
                'source': order.source or '6',
            }
            if order.algo_id
            else {}
        ),
        'isTpLimit': 'true' if order.tp_limit else 'false',
        **(
            {'linkedAlgoOrd': {'algoId': order.linked_stop}}
            if order.linked_stop and not event
            else {}
        ),
        'attachAlgoOrds': attached.projection(order, event=event) if order.attachments else [],
        'cancelSource': _cancel_source(order),
    }


def order_row(ex: Exchange, order: Order) -> Row:
    """REST reports the last fill even when the order has since been amended."""
    latest = ex.store.linked(Fill, order.owner, order_id=order.id) if order.filled else None
    reason = order.reason.replace('_', ' ') if order.state == 'canceled' else ''
    if order.reason == 'cancel_all_after':
        reason = 'Cancel all after triggered'
    elif order.reason in ('liquidation', 'insufficient_margin'):
        reason = 'Order canceled: Risk cancellation was triggered. Pending order was canceled due to insufficient maintenance margin ratio and forced-liquidation risk.'
    elif order.reason == 'match_limit':
        reason = 'The order exceeds the maximum number of order matches per taker order'
    elif order.reason == 'chase_limit':
        reason = 'The maximum chase distance was reached'
    elif order.reason == 'self_trade':
        reason = 'Self trade prevention'
    elif order.reason == 'sl_triggered':
        reason = 'TP limit canceled when its linked stop loss triggered'
    elif order.reason == 'sl_canceled':
        reason = 'TP limit canceled with its linked stop loss'
    elif order.reason == 'rpi_price':
        reason = 'Order cancelled because RPI order price verification failed'
    elif order.reason == 'price_limit':
        reason = 'Order canceled: The order price is beyond the limit'
    elif order.reason == 'price_protection':
        reason = 'Order canceled: Price limit verification failed because the price difference between counterparties exceeds 5%'
    return dict(_order_fields(order, latest), **_execution(latest), cancelSourceReason=reason)


def order_event(order: Order, fill: Fill | None) -> Row:
    """The WS fill fields describe this update only."""
    amended = not fill and order.reason in ('', 'amend_failed', 'amend_to_filled')
    return dict(
        _order_fields(order, fill, event=True),
        **_execution(fill),
        reqId=order.request_id if amended else '',
        amendResult=order.amend_result if amended and order.reason != 'amend_failed' else '',
        execType=fill.execution_type if fill else '',
        fillFee=fmt(-fill.fee) if fill else '0',
        fillFeeCcy=fill.fee_ccy if fill else '',
        fillPnl=fmt(fill.pnl) if fill else '0',
        code='0',
        msg='',
    )


def _subtype(ex: Exchange, order: Order, fill: Fill) -> str:
    if order.mode == 'cash':
        return '1' if order.buying else '2'
    closed = ex.store.linked(PositionClose, fill.owner, trade_id=fill.trade_id)
    if order.liquidation:
        if closed and closed.remaining:
            return '101' if order.buying else '100'
        return '105' if order.buying else '104'
    if closed:
        return '6' if order.buying else '5'
    return '3' if order.buying else '4'


def fill_row(ex: Exchange, fill: Fill) -> Row:
    row = dict(
        _execution(fill),
        instType=inst_type(fill.symbol),
        instId=fill.symbol,
        ordId=fill.order_id,
        side=fill.side,
        billId=fill.id,
        fillPnl=fmt(fill.pnl),
        fee=fmt(-fill.fee),
        feeCcy=fill.fee_ccy,
        ts=str(fill.time),
    )
    if fill.move:
        row.update(
            subType=fill.move.subtype, clOrdId='', tag='', execType='', posSide=fill.move.pos_side
        )
        return row
    order = ex.get_order(fill.owner, fill.order_id, symbol=fill.symbol)
    row.update(
        subType=_subtype(ex, order, fill),
        clOrdId=order.client_id,
        tag=order.tag,
        execType='' if order.liquidation else fill.execution_type,
        posSide=order.pos_side,
    )
    if order.mode == 'cash':
        m = ex.instrument(fill.symbol)
        row.update(feeRate=fmt(-(m.maker if fill.maker else m.taker)), tradeQuoteCcy=m.quote)
    return row


def _currencies(ccy: str) -> list[str]:
    codes = ccy.split(',')
    if len(codes) > 20:
        raise _invalid('Too many currencies')
    return [asset_code(code) for code in dict.fromkeys(codes)]


def _balances(ex: Exchange, owner: str, ccy: str) -> list[Balance]:
    if ccy:
        return [
            b
            for code in _currencies(ccy)
            if (b := ex.store.get(Balance, f'{owner}:{code}')) is not None
        ]
    return [b for b in ex.store.records(Balance, owner=owner) if b.total]


def account_row(ex: Exchange, owner: str, ccy: str = '') -> Row:
    with ex.store.transaction():
        futures = ex.account(owner).level == '2'
        now = ex.store.clock()
        positions = ex.positions(owner)
        rows = ex.store.records(Balance, owner=owner)
        all_balances = [b for b in rows if b.total]
        if ccy:
            index = {b.currency: b for b in rows}
            balances = [index[code] for code in _currencies(ccy) if code in index]
        else:
            balances = all_balances
        total, by_currency = valuation.dollars(ex, all_balances, positions, now)
        details = [
            swap_account.balance_row(
                ex,
                b,
                str(now),
                positions,
                futures=futures,
                usd=valuation.display_usd(by_currency.get(b.currency, 0)),
            )
            for b in balances
        ]
        isolated = swap_account.isolated_equity(positions) if futures else ''
        return {
            'uTime': str(now),
            'totalEq': total,
            'isoEq': isolated,
            'adjEq': '',
            'ordFroz': '',
            'details': details,
        }


def _withdrawals(ex: Exchange, owner: str, ccy: str) -> list[Row]:
    result = []
    for b in _balances(ex, owner, ccy):
        # No borrowing or portfolio offset in the local futures account mode.
        funds = free_collateral(ex, owner) if b.currency == CCY else b.available
        amount = fmt(funds)
        result.append(
            {
                'ccy': b.currency,
                'maxWd': amount,
                'maxWdEx': amount,
                'spotOffsetMaxWd': '',
                'spotOffsetMaxWdEx': '',
            }
        )
    return result


def bill_details(ex: Exchange, b: Bill) -> Row | None:
    # Holds, releases and loss coverage are ledger movements, not user trades.
    change = b.available_change + b.frozen_change
    row: Row = {
        'billId': b.id,
        'ccy': b.currency,
        'ts': str(b.time),
        'bal': fmt(b.available + b.frozen),
        'balChg': fmt(change),
        'instId': '',
        'instType': '',
        'ordId': '',
        'clOrdId': '',
        'tag': '',
        'mgnMode': '',
        'px': '',
        'sz': '',
        'pnl': '',
        'fee': '0',
        'notes': '',
        'execType': '',
        'tradeId': '',
        'fillTime': '',
        'posBalChg': '',
    }
    if b.reason in ('deposit', 'transfer'):
        row.update(type='1', subType='11' if change > 0 else '12', sz=fmt(abs(change)))
    elif b.reason == 'adjust_margin':
        _, symbol, mode, _side = b.reference.split(':')
        row.update(
            type='6',
            subType='160' if b.frozen_change > 0 else '161',
            instType='SWAP',
            instId=symbol,
            mgnMode=mode,
            posBalChg=fmt(b.frozen_change),
        )
    elif b.reason == 'funding':
        entry = ex.store.get(FundingEntry, b.reference)
        if not entry or entry.owner != b.owner:
            return None
        row.update(
            type='8',
            subType='173' if entry.amount < 0 else '174',
            instType='SWAP',
            instId=entry.symbol,
            mgnMode=entry.mode,
            pnl=fmt(entry.amount),
            px=fmt(entry.mark_price),
            sz=fmt(abs(entry.size)),
        )
    elif b.reason in ('trade', 'swap_trade', 'liquidation'):
        fill = ex.store.linked(Fill, b.owner, trade_id=b.reference)
        if not fill:
            return None
        if fill.move:
            row.update(
                type='32',
                subType=fill.move.subtype,
                instType='SWAP',
                instId=fill.symbol,
                mgnMode=fill.move.mode,
                tradeId=fill.trade_id,
                px=fmt(fill.price),
                sz=fmt(fill.size),
                pnl=fmt(fill.pnl),
                fillTime=str(fill.time),
            )
            return row
        order = ex.get_order(b.owner, fill.order_id, symbol=fill.symbol)
        size = fill.size
        if order.mode == 'cash' and b.currency == ex.instrument(order.symbol).quote:
            size = multiply(fill.size, fill.price)
        row.update(
            type='5' if order.liquidation else '2',
            subType=_subtype(ex, order, fill),
            instType=inst_type(order.symbol),
            instId=order.symbol,
            ordId=order.id,
            clOrdId=order.client_id,
            tag=order.tag,
            mgnMode=order.mode,
            tradeId=fill.trade_id,
            px=fmt(fill.price),
            sz=fmt(size),
            pnl=fmt(fill.pnl),
            fee=fmt(-fill.fee) if b.currency == fill.fee_ccy else '0',
            fillTime=str(fill.time),
            execType=fill.execution_type,
        )
    else:
        return None
    return row


def _history(ex: Exchange, owner: str, name: str, p: Mapping[str, str]) -> list[Row]:
    spec = HISTORY_PARAMS[name]
    _fields(p, set(spec.removeprefix('!').split()))
    if spec.startswith('!') and not p.get('instType'):
        raise _invalid('Expected instType')
    if 'instId' in p:
        _symbol(ex, p)
    limit = number(p, 'limit', 100, 100)
    after, before = number(p, 'after', 10**19), number(p, 'before', 0)
    begin, end = number(p, 'begin', 0), number(p, 'end', 10**19)
    now = ex.store.clock()
    first = cutoff(name, now)
    newer = nearest_newer(name, p)
    filters = {
        k: set(p[k].split(','))
        for k in {
            'instType',
            'instId',
            'type',
            'subType',
            'ccy',
            'mgnMode',
            'category',
            'ordType',
            'state',
            'ordId',
        }
        & p.keys()
    }

    def matches(row: Row) -> bool:
        if 'instFamily' in p and row['instId'] != p['instFamily'] + '-SWAP':
            return False
        if 'ctType' in p and (p['ctType'] != 'linear' or row['instType'] != 'SWAP'):
            return False
        return all(row[k] in choices for k, choices in filters.items())

    def eligible() -> Iterator[Row]:
        if name.startswith('orders-'):
            for order in ex.store.by_id(
                Order,
                owner,
                active=name == 'orders-pending',
                symbol=p.get('instId'),
                after=after,
                before=before,
                ascending=newer,
            ):
                # Window eligibility is completion time. Explicit filters use creation time.
                if order.updated < first or not begin <= order.created <= end:
                    continue
                if (
                    name == 'orders-history'
                    and order.state == 'canceled'
                    and not order.filled
                    and order.updated < now - 7200000
                ):
                    continue
                yield order_row(ex, order)
        elif name.startswith('fills'):
            for fill in ex.store.by_id(
                Fill, owner, symbol=p.get('instId'), after=after, before=before, ascending=newer
            ):
                if max(first, begin) <= fill.time <= end:
                    yield fill_row(ex, fill)
        else:
            for bill in ex.store.by_id(Bill, owner, after=after, before=before, ascending=newer):
                if max(first, begin) <= bill.time <= end and (item := bill_details(ex, bill)):
                    yield item

    page = list(islice(filter(matches, eligible()), limit))
    if newer:
        page.reverse()
    return page


def _sizes(ex: Exchange, owner: str, name: str, p: Mapping[str, str]) -> list[Row]:
    ids = p.get('instId', '').split(',')
    if not all(ids) or len(ids) > 5:
        raise _invalid('Expected one to five instrument IDs')
    markets = [ex.instrument(symbol) for symbol in ids]
    if len({m.swap for m in markets}) > 1:
        raise _invalid('Expected a single instrument type')
    params = dict(p)
    if len(ids) > 1:
        params.pop('px', None)
    return [_market_size(ex, owner, m, name, params) for m in markets]


def _market_size(ex: Exchange, owner: str, m: Instrument, name: str, p: Mapping[str, str]) -> Row:
    common = {'instId', 'tdMode'}
    if m.swap:
        ex.account(owner).require_futures()
        _fields(p, common | ({'px', 'leverage'} if name == 'max-size' else set()))
        return swap_account.swap_sizes(ex, owner, m, name, p)
    _fields(p, common | {'tradeQuoteCcy'} | ({'px'} if name == 'max-size' else set()))
    if p.get('tdMode') != 'cash' or p.get('tradeQuoteCcy', m.quote) != m.quote:
        raise _invalid('Expected cash trading in the listed quote currency')
    buy = free_collateral(ex, owner) if m.quote == CCY else ex.balance(owner, m.quote).available
    sell = free_collateral(ex, owner) if m.base == CCY else ex.balance(owner, m.base).available
    if name == 'max-avail-size':
        return {'instId': m.symbol, 'availBuy': fmt(buy), 'availSell': fmt(sell)}
    if 'px' in p:
        price = fixed(p['px'])
        m.validate(price, m.minimum)
    else:
        trades = ex.trades(m.symbol, limit=1)
        if not trades:
            raise _invalid('Price required without a local quote')
        price = trades[0].price

    if ex.account(owner).fee_type == '1':
        buy = spot.spending_limit(buy, max(m.maker, m.taker))

    def lots(size: int) -> int:
        return size - size % m.lot if size >= m.minimum else 0

    return {
        'instId': m.symbol,
        'ccy': m.base,
        'maxBuy': fmt(lots(buy * UNIT // price)),
        'maxSell': fmt(multiply(lots(sell), price)),
    }


def _fees(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[Row]:
    kind = p.get('instType')
    if kind not in ('SPOT', 'SWAP'):
        raise _invalid('Expected SPOT or SWAP')
    selector = 'instFamily' if kind == 'SWAP' else 'instId'
    _fields(p, {'instType', 'groupId', selector})
    if 'groupId' in p and (not p['groupId'] or selector in p):
        raise _invalid('Choose groupId or an instrument selector')
    groups = fee_groups(ex)
    symbols = list(groups)
    if selector in p:
        symbols = [p[selector] + ('-SWAP' if kind == 'SWAP' else '')]
    schedules = {}
    for symbol in symbols:
        if inst_type(symbol) != kind:
            continue
        m = ex.instrument(symbol)
        group = groups[symbol]
        if 'groupId' in p and group != p['groupId']:
            continue
        schedules[group] = {
            'groupId': group,
            'maker': fmt(-m.maker),
            'taker': fmt(-m.taker),
            'rpiMaker': fmt(-m.maker) if m.rpi else '',
        }
    if not schedules:
        return []
    # The deprecated flat rates cannot describe multiple distinct schedules.
    single = next(iter(schedules.values())) if len(schedules) == 1 else {}
    return [
        {
            'instType': kind,
            'level': ex.fee_level(owner),
            'ts': str(ex.store.clock()),
            'feeGroup': [r for k, r in schedules.items() if k],
            'maker': single.get('maker', '') if kind == 'SPOT' else '',
            'taker': single.get('taker', '') if kind == 'SPOT' else '',
            'makerU': single.get('maker', '') if kind == 'SWAP' else '',
            'takerU': single.get('taker', '') if kind == 'SWAP' else '',
        }
    ]


def _sub_balances(ex: Exchange, owner: str, path: str, p: Mapping[str, str]) -> list[Row]:
    with ex.store.transaction():
        subaccounts.master_only(ex, owner)
        _fields(p, {'subAcct'} if path == subaccounts.TRADING else {'subAcct', 'ccy'})
        member = subaccounts.member(ex, owner, p.get('subAcct', ''))
        if path == subaccounts.TRADING:
            return [account_row(ex, member)]
        ccy = p.get('ccy', '')
        if path == subaccounts.FUNDING:
            return funding.balances(ex, member, ccy)
        return _withdrawals(ex, member, ccy)


_MASTER_READERS = {
    subaccounts.LIST: subaccounts.listing,
    subkeys.APIKEY: subkeys.query,
    asset_bills.MEMBERS: asset_bills.members,
    move_api.HISTORY: move_api.history,
}


_READERS = {
    **dict.fromkeys(subaccounts.BALANCES, _sub_balances),
    **dict.fromkeys(funding.READ, funding.query),
    valuation.PATH: valuation.query,
    **dict.fromkeys(asset_bills.PARAMS, asset_bills.query),
    **dict.fromkeys(algo.READ, algo.query),
    **dict.fromkeys(swap_account.READ, swap_account.account_data),
}


def private_data(ex: Exchange, owner: str, path: str, params: Mapping[str, str]) -> list[Row]:
    """Translate an authenticated query into the data array for an OKX response."""
    ex.account(owner)
    # Statement downloads require a verified key and an origin on the HTTP transport.
    if path not in PRIVATE_GET or path == STATEMENTS:
        raise ExchangeError('50115', 'Unknown private endpoint')
    if params.get('instType', 'SPOT') not in ('SPOT', 'SWAP') or not all(
        isinstance(v, str) for v in params.values()
    ):
        raise _invalid('Expected SPOT or SWAP query')
    if path == ACCOUNT + 'subtypes':
        _fields(params, {'type'})
        return subtypes(params.get('type'))
    if path == account_mode.PRECHECK:
        return [account_mode.check(ex, owner, dict(params))]
    if path == TRADE + 'account-rate-limit':
        _fields(params, set())
        return [
            {
                'fillRatio': '',
                'mainFillRatio': '',
                'accRateLimit': str(ACCOUNT_ORDER_LIMIT),
                'nextAccRateLimit': '',
                'ts': str(ex.store.clock()),
            }
        ]
    if path in _MASTER_READERS:
        return _MASTER_READERS[path](ex, owner, params)
    return _READERS.get(path, _query)(ex, owner, path, params)


def _query(ex: Exchange, owner: str, path: str, params: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[1]
    if name == 'order':
        _fields(params, IDENTITY)
        return [order_row(ex, _lookup(ex, owner, _symbol(ex, params), params))]
    if name in ('balance', 'max-withdrawal'):
        _fields(params, {'ccy'})
        ccy = params.get('ccy', '')
        return (
            _withdrawals(ex, owner, ccy)
            if name == 'max-withdrawal'
            else [account_row(ex, owner, ccy)]
        )
    if name == 'config':
        _fields(params, set())
        account = ex.account(owner)
        return [
            {
                'uid': owner,
                'mainUid': account.main_uid,
                'acctLv': account.level,
                'feeType': account.fee_type,
                'liquidationGear': GEAR,
                'posMode': ex.position_mode(owner),
                'acctStpMode': account.stp_mode,
                'level': ex.fee_level(owner),
                'autoLoan': False,
            }
        ]
    if name == 'trade-fee':
        return _fees(ex, owner, params)
    if name.startswith('max-'):
        return _sizes(ex, owner, name, params)
    return _history(ex, owner, name, params)
