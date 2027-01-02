"""OKX v5 strategy instructions and owner-scoped views of the trigger journal."""

import re
from dataclasses import replace
from itertools import islice
from typing import TYPE_CHECKING, Any

from agory import attached, chase, iceberg, stops, take_profit, trailing, twap
from agory.bars import number
from agory.conditions import Trigger
from agory.history import months_ago, nearest_newer
from agory.market import inst_type
from agory.models import ExchangeError, fixed, fmt
from agory.trigger import lookup, prices, reference, save


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange
    from agory.models import Instrument


type Row = dict[str, Any]
BASE = '/api/v5/trade/'
PLACE = BASE + 'order-algo'
CANCEL = BASE + 'cancel-algos'
AMEND = BASE + 'amend-algos'
PENDING = BASE + 'orders-algo-pending'
HISTORY = BASE + 'orders-algo-history'
_EXECUTION = {chase.KIND: chase.place, twap.KIND: twap.place, iceberg.KIND: iceberg.place}
KINDS = ('trigger', *stops.KINDS, trailing.KIND, *_EXECUTION)
QUERY_KINDS = (*KINDS, 'conditional,oco', 'oco,conditional')
_EXECUTION_FIELDS = set((twap.FIELDS + ' ' + iceberg.FIELDS + ' ' + chase.FIELDS).split())
READ = (PLACE, PENDING, HISTORY)
WRITE = (PLACE, CANCEL, AMEND)
_IDS = 'algoId algoClOrdId'
_LIST = '!ordType algoId instType instId after before limit'
QUERIES = {
    'order-algo': _IDS,
    'orders-algo-pending': _LIST,
    'orders-algo-history': _LIST + ' state',
}
BODIES = {
    PLACE: (
        'instId tdMode side posSide ordType sz tag algoClOrdId tradeQuoteCcy triggerPx orderPx triggerPxType advanceOrdType advChaseParams attachAlgoOrds reduceOnly tgtCcy '
        + stops.FIELDS
        + ' '
        + trailing.FIELDS
        + ' '
        + chase.FIELDS
        + ' '
        + twap.FIELDS
        + ' '
        + iceberg.FIELDS,
        'instId tdMode side ordType',
    ),
    AMEND: (
        'instId algoId algoClOrdId cxlOnFail reqId newSz newTriggerPx newOrdPx newTriggerPxType advChaseParams attachAlgoOrds '
        + stops.CHANGES,
        'instId',
    ),
    CANCEL: ('instId algoId algoClOrdId', 'instId'),
}


def _text(p: Row, name: str) -> str:
    value = p.get(name, '')
    return value if isinstance(value, str) else ''


def _validate(p: Row, path: str) -> None:
    if path == PLACE and p.get('ordType') == 'trigger' and 'tgtCcy' in p:
        raise ExchangeError('51281', 'Trigger orders do not support tgtCcy')
    allowed, _ = BODIES[path]
    if p.keys() - set(allowed.split()) or any(
        not isinstance(value, bool if key in ('cxlOnFail', 'reduceOnly', 'cxlOnClosePos') else str)
        for key, value in p.items()
        if key not in ('advChaseParams', 'triggerParams', 'attachAlgoOrds')
    ):
        raise ExchangeError('51000', 'Invalid strategy order parameter')
    for name, length in (('algoClOrdId', 32), ('reqId', 32), ('tag', 16)):
        if name in p and not re.fullmatch(rf'[A-Za-z0-9]{{1,{length}}}', p[name]):
            raise ExchangeError('51000', f'Invalid {name}')
    if not p.get('instId'):
        raise ExchangeError('51000', 'Missing instId')


def _mode(ex: Exchange, owner: str, p: Row, market: Instrument) -> int | str:
    if market.swap:
        if ex.position_mode(owner) == 'net_mode':
            raise ExchangeError('51298', 'Trigger orders are not available in net mode')
        if (
            p.get('tdMode') not in ('cross', 'isolated')
            or p.get('posSide') not in ('long', 'short')
            or 'tradeQuoteCcy' in p
        ):
            raise ExchangeError('51000', 'Expected a margin mode and long or short posSide')
        return ex.leverage(owner, market.symbol, p['tdMode'], p['posSide'])
    if (
        p.get('tdMode') != 'cash'
        or 'posSide' in p
        or p.get('tradeQuoteCcy', market.quote) != market.quote
    ):
        raise ExchangeError('51000', 'Invalid instrument or trade mode')
    return 0


def _place(ex: Exchange, owner: str, p: Row) -> Trigger:
    market = ex.instrument(p['instId'])
    market.require_trading()
    if p.get('ordType') not in KINDS or p.get('side') not in ('buy', 'sell'):
        raise ExchangeError('51000', 'Invalid ordType or side')
    client = p.get('algoClOrdId', '')
    if client and attached.reserved(ex, owner, client):
        raise ExchangeError('51068', 'Duplicate attached strategy ID')
    if client and (existing := lookup(ex, owner, '', client)) and existing.active:
        raise ExchangeError('51065', 'algoClOrdId already exists')
    if p['ordType'] != 'trigger' and ('advChaseParams' in p or 'attachAlgoOrds' in p):
        raise ExchangeError('51000', 'Unexpected trigger parameters')
    if handler := _EXECUTION.get(p['ordType']):
        pos, lever = stops.mode_for(ex, owner, market, p)
        return handler(ex, owner, market, p, pos, lever)
    if p.keys() & _EXECUTION_FIELDS:
        raise ExchangeError('51000', 'Unexpected execution parameters')
    if p['ordType'] == trailing.KIND:
        if p.keys() & set(
            stops.FIELDS.split()
            + ['triggerPx', 'orderPx', 'advanceOrdType', 'triggerPxType', 'tgtCcy']
        ):
            raise ExchangeError('51000', 'Invalid trailing order parameters')
        pos, lever = stops.mode_for(ex, owner, market, p)
        return trailing.place(ex, owner, market, p, pos, lever)
    if p.keys() & set(trailing.FIELDS.split()):
        raise ExchangeError('51000', 'Unexpected trailing order parameters')
    if p['ordType'] in stops.KINDS:
        return stops.place(ex, owner, market, p)
    parent = _place_trigger(ex, owner, market, p, client)
    return attached.link(ex, market, parent, p)


def _place_trigger(ex: Exchange, owner: str, market: Instrument, p: Row, client: str) -> Trigger:
    settings = chase.nested(p, market)
    if p.keys() & set(stops.FIELDS.split() + ['reduceOnly']):
        raise ExchangeError('51000', 'Invalid trigger parameters')
    leverage = _mode(ex, owner, p, market)
    feed = p.get('triggerPxType', 'last')
    last, ref = reference(ex, market, feed)
    advanced = p.get('advanceOrdType', '')
    if advanced not in ('', 'ioc', 'fok', chase.KIND) or (advanced and p.get('orderPx') == '-1'):
        raise ExchangeError('51000', 'Invalid advanceOrdType')
    count = ex.store.db.execute(
        """SELECT count(*) FROM latest l JOIN events e USING(seq)
        WHERE l.kind='Trigger' AND l.owner=? AND l.owner<>'' AND l.active=1
        AND COALESCE(json_extract(e.payload,'$.kind'),'trigger')='trigger'""",
        (owner,),
    ).fetchone()[0]
    if count >= 500:
        raise ExchangeError('51261', 'Too many pending stop orders')
    qty = fixed(p.get('sz', ''))
    threshold, limit = prices(
        market,
        p['side'],
        qty,
        p.get('triggerPx', ''),
        None if settings else p.get('orderPx', ''),
        ref,
    )
    now = ex.store.clock()
    return Trigger(
        str(ex.store.sequence + 1),
        owner,
        market.symbol,
        p['side'],
        qty,
        threshold,
        limit,
        last,
        threshold > ref,
        now,
        now,
        client,
        p.get('tag', ''),
        advanced=advanced,
        chase=settings,
        mode=p['tdMode'],
        pos_side=p.get('posSide', ''),
        feed=feed,
        leverage=leverage,
    )


def _amend(ex: Exchange, old: Trigger, p: Row) -> Trigger:
    settings = chase.amend(old, p)
    if old.stops:
        if 'attachAlgoOrds' in p:
            raise ExchangeError('51000', 'Unexpected trigger attachment')
        return stops.amend(ex, old, p)
    if p.keys() & set(stops.CHANGES.split()):
        raise ExchangeError('51000', 'Invalid trigger amendment')
    market = ex.instrument(old.symbol)
    feed = p.get('newTriggerPxType', 'last')
    _, ref = reference(ex, market, feed)
    if old.advanced and p.get('newOrdPx') == '-1':
        raise ExchangeError('51000', 'Invalid newOrdPx')
    qty = fixed(p['newSz']) if 'newSz' in p else old.size
    threshold, limit = prices(
        market,
        old.side,
        qty,
        p.get('newTriggerPx', ''),
        None if settings else p.get('newOrdPx', ''),
        ref,
    )
    parent = replace(
        old,
        size=qty,
        threshold=threshold,
        price=limit,
        rising=threshold > ref,
        feed=feed,
        updated=ex.store.clock(),
        request=p.get('reqId', ''),
        amendment='0',
        chase=settings,
    )
    return attached.link(ex, market, parent, p, amend=True)


def _current(ex: Exchange, owner: str, p: Row, path: str) -> Trigger:
    if not p.get('algoId') and not p.get('algoClOrdId'):
        raise ExchangeError(
            '51407' if path == CANCEL else '51000', 'Expected algoId or algoClOrdId'
        )
    old = lookup(ex, owner, p.get('algoId', ''), p.get('algoClOrdId', ''))
    if not old or old.symbol != p['instId'] or not old.active:
        if path == AMEND:
            raise ExchangeError('51503', 'Order has already been filled or canceled')
        if old and old.symbol == p['instId'] and old.triggered:
            raise ExchangeError('51416', 'Order has been triggered')
        raise ExchangeError('51400', 'Order has been filled, canceled or does not exist')
    if path == AMEND and old.kind in (trailing.KIND, chase.KIND, twap.KIND, iceberg.KIND):
        raise ExchangeError('51506', 'This order type cannot be amended')
    return old


def _one(ex: Exchange, owner: str, path: str, item: object) -> Row:
    p = item if isinstance(item, dict) else {}
    receipt = {
        'algoId': _text(p, 'algoId'),
        'algoClOrdId': _text(p, 'algoClOrdId'),
        'sCode': '0',
        'sMsg': '',
    }
    if path == AMEND:
        receipt.update(reqId=_text(p, 'reqId'))
    else:
        receipt.update(clOrdId='', tag=_text(p, 'tag'))
    previous: Trigger | None = None

    def apply() -> str:
        nonlocal previous
        account = ex.account(owner)
        _validate(p, path)
        if path == PLACE:
            if p['instId'].endswith('-SWAP'):
                account.require_futures()
            order = _place(ex, owner, p)
        else:
            previous = _current(ex, owner, p, path)
            if path == AMEND:
                ex.instrument(previous.symbol).require_trading()
            order = (
                _amend(ex, previous, p)
                if path == AMEND
                else replace(
                    previous, state='canceled', updated=ex.store.clock(), request='', amendment=''
                )
            )
        if path == PLACE and order.stops and p.get('tpOrdKind') == 'limit':
            take_profit.submit(ex, order, p['tpOrdPx'])
        elif path == CANCEL and order.ice:
            iceberg.stop(ex, order)
        elif order.kind == chase.KIND:
            if path == CANCEL:
                ex._cancel(ex.get_order(owner, order.child), 'user')
        else:
            save(ex, order)
        receipt.update(algoId=order.id, algoClOrdId=order.client)
        if path != AMEND:
            receipt.update(tag=order.tag)
        return order.id

    def failed() -> None:
        if previous and path == AMEND:
            save(
                ex,
                replace(
                    previous,
                    updated=ex.store.clock(),
                    request=p.get('reqId', ''),
                    amendment='-1',
                    state='canceled' if p.get('cxlOnFail') else 'live',
                ),
            )

    try:
        ex.store.execute(owner, None, (), apply, on_failure=failed, on_opening=ex._open_due)
    except ExchangeError as exc:
        receipt.update(sCode=exc.code, sMsg=str(exc))
    return receipt


def execute(ex: Exchange, owner: str, path: str, body: object) -> list[Row]:
    if path == CANCEL:
        if not isinstance(body, list) or not body:
            raise ExchangeError('51000', 'Expected a non-empty array')
        if len(body) > 10:
            raise ExchangeError('51406', 'A maximum of 10 orders can be canceled')
        return [_one(ex, owner, path, item) for item in body]
    if not isinstance(body, dict):
        raise ExchangeError('51000', 'Expected an object')
    return [_one(ex, owner, path, body)]


def row(order: Trigger, *, event: bool = False, listing: bool = False) -> Row:
    px = fmt(order.price) if order.price else '-1'
    value: Row = {
        'instType': inst_type(order.symbol),
        'instId': order.symbol,
        'algoId': order.id,
        'algoClOrdId': order.client,
        'clOrdId': '',
        'ordId': order.child,
        'ordIdList': [order.child] if order.child else [],
        'subAlgoIdList': [order.spawned] if order.spawned else [],
        'tdMode': order.mode,
        'ccy': '',
        'posSide': order.pos_side,
        'lever': str(order.leverage) if order.leverage else '',
        'side': order.side,
        'sz': '' if order.full_close else fmt(order.size),
        'ordType': order.kind,
        'state': order.state,
        'triggerPx': fmt(order.threshold),
        'triggerPxType': order.feed,
        'ordPx': px,
        'advanceOrdType': order.advanced,
        'actualSz': fmt(order.submitted) if order.child else '',
        'actualPx': px if order.child else '',
        'actualSide': order.actual_side,
        'triggerTime': str(order.triggered) if order.triggered else '',
        'tag': order.tag,
        'last': fmt(order.last) if order.last else '',
        'failCode': order.failure,
        'tradeQuoteCcy': order.symbol.partition('-')[2] if order.mode == 'cash' else '',
        'cTime': str(order.created),
        'uTime': str(order.updated),
        'attachAlgoOrds': [dict(order.cover.fields)] if order.cover else [],
    }
    if order.linked_take:
        value['linkedOrd'] = {'ordId': order.linked_take}
    if order.kind == chase.KIND:
        value.update(chase.fields(order))
    elif order.chase:
        value.update(ordPx='', advChaseParams=[chase.parameters(order.chase)])
    if order.ice:
        value.update(iceberg.fields(order, listing=listing))
    if order.slices:
        value.update(twap.fields(order.slices))
    if order.kind == trailing.KIND:
        value.update(trailing.fields(order))
        value['triggerPxType'] = ''
    if order.stops:
        value.update(stops.fields(order))
        value.update(
            triggerPx='',
            triggerPxType='',
            ordPx='',
            reduceOnly='true' if order.reduce_only else 'false',
            tgtCcy=stops.target_currency(order),
        )
    if order.group and order.stops[0].name == 'sl':
        value['amendPxOnTriggerType'] = '1' if order.cost_stop else '0'
    if not event:
        value['closeFraction'] = '1' if order.full_close else ''
    if event:
        value.update(reqId=order.request, amendResult=order.amendment)
    return value


def advanced_row(order: Trigger, now: int) -> Row:
    """The advanced channel has a different wire table from orders-algo."""
    data = row(order, event=True)
    keys = 'instType instId ccy ordId algoId clOrdId sz side posSide tdMode tgtCcy lever state triggerPx ordPx actualSz actualPx tag actualSide triggerTime cTime callbackRatio callbackSpread activePx moveTriggerPx failCode algoClOrdId reduceOnly tradeQuoteCcy'
    if order.ice:
        keys += ' szLimit pxLimit count'
        data['count'] = str(order.ice.count)
    if order.slices:
        keys += ' ' + twap.FIELDS + ' count'
        data['count'] = str(order.slices.count)
    return {**{key: data.get(key, '') for key in keys.split()}, 'pTime': str(now)}


def query(ex: Exchange, owner: str, path: str, p: Mapping[str, str]) -> list[Row]:
    name = path.rsplit('/', 1)[1]
    if p.keys() - set(QUERIES[name].replace('!', '').split()):
        raise ExchangeError('51000', 'Invalid strategy query')
    oid = p.get('algoId', '')
    if path == PLACE:
        found = lookup(ex, owner, oid, p.get('algoClOrdId', ''))
        if not found:
            raise ExchangeError('51603', 'Order does not exist')
        return [row(found)]
    if p.get('ordType') not in QUERY_KINDS:
        raise ExchangeError('51000', 'Invalid ordType')
    kinds = p['ordType'].split(',')
    state = p.get('state', '')
    if path == HISTORY:
        if oid and state:
            raise ExchangeError('51601', 'Cannot specify both state and algoId')
        if not oid and not state:
            raise ExchangeError('51602', 'Expected state or algoId')
        if state and state not in ('effective', 'canceled', 'order_failed'):
            raise ExchangeError('51600', 'Status not found')
    symbol = p.get('instId') or None
    after = number(p, 'after', 2**63 - 1)
    before = number(p, 'before', 0)
    limit = number(p, 'limit', 100, 100)
    newer = nearest_newer(name, p)
    since = months_ago(ex.store.clock()) if path == HISTORY else 0
    orders = ex.store.by_id(
        Trigger,
        owner,
        active=path == PENDING,
        symbol=symbol,
        after=after,
        before=before,
        ascending=newer,
    )
    matches = (
        order
        for order in orders
        if order.kind in kinds
        and order.updated >= since
        and (not oid or oid == order.id)
        and (not state or state == order.state)
        and p.get('instType', inst_type(order.symbol)) == inst_type(order.symbol)
    )
    page = [row(order, listing=True) for order in islice(matches, limit)]
    return page[::-1] if newer else page
