"""Validate attached protection before matching and arm it on a terminal fill."""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from agory import protection, split, stops, trailing
from agory.book import Attachment, Order
from agory.models import UNIT, ExchangeError, fixed, fmt
from agory.trigger import lookup, save


if TYPE_CHECKING:
    from agory.conditions import Trigger
    from agory.exchange import Exchange
    from agory.models import Instrument


type Row = dict[str, str]
LEG = 'tpTriggerPx tpTriggerRatio tpTriggerPxType tpOrdPx tpOrdKind slTriggerPx slTriggerRatio slTriggerPxType slOrdPx'
FIELDS = 'attachAlgoClOrdId sz amendPxOnTriggerType ' + LEG + ' ' + trailing.FIELDS
CHANGES = (
    'attachAlgoClOrdId attachAlgoId sz amendPxOnTriggerType '
    + stops.CHANGES
    + ' newTpOrdKind newTpTriggerRatio newSlTriggerRatio newActivePx newCallbackRatio newCallbackSpread'
)


@dataclass(frozen=True, slots=True)
class ReservedClient:
    parent: str


def reserved(ex: Exchange, owner: str, client: str) -> bool:
    row = ex.store.get(ReservedClient, owner + ':' + client)
    return bool(row and row.parent)


def _claim(ex: Exchange, order: Order | Trigger, item: Attachment, *, active: bool) -> None:
    client = dict(item.fields).get('attachAlgoClOrdId', '')
    if not client:
        return
    key = order.owner + ':' + client
    if active:
        live = lookup(ex, order.owner, '', client)
        if (live and live.active) or reserved(ex, order.owner, client):
            raise ExchangeError('51068', 'Duplicate attached strategy ID')
    ex.store.put(
        key,
        ReservedClient(order.id if active else ''),
        owner=order.owner,
        symbol=order.symbol,
        active=active,
    )


def parse(raw: object, *, amend: bool = False) -> tuple[Attachment, ...]:
    if not isinstance(raw, list) or not raw:
        raise ExchangeError('51000', 'Expected a non-empty attachment array')
    if len(raw) > 11:
        raise ExchangeError('51086', 'Too many attachments')
    fields = set((CHANGES if amend else FIELDS).split())
    result = []
    for data in raw:
        if (
            not isinstance(data, dict)
            or not data
            or data.keys() - fields
            or any(not isinstance(v, str) for v in data.values())
        ):
            raise ExchangeError('51000', 'Invalid attached order')
        if not re.fullmatch('[a-zA-Z0-9]{0,32}', data.get('attachAlgoClOrdId', '')):
            raise ExchangeError('51000', 'Invalid attachAlgoClOrdId')
        result.append(Attachment('', tuple(sorted(data.items()))))
    return tuple(result)


def _validate_price(market: Instrument, order: Order, side: str, p: Row, anchor: int) -> None:
    name = side + 'TriggerPx'
    px = side + 'OrdPx'
    feed = p.get(name + 'Type', 'last')
    if feed not in ('mark', 'index', 'last') or (not market.swap and feed != 'last'):
        raise ExchangeError('51415' if not market.swap else '51000', 'Invalid price source')
    threshold = fixed(p.get(name, ''))
    market.validate(threshold, market.minimum)
    if p.get(px) != '-1':
        market.validate(fixed(p.get(px, '')), market.minimum)
    rising = order.buying == (side == 'tp')
    if anchor and (threshold <= anchor if rising else threshold >= anchor):
        base = 51046 if order.price else 51050
        code = base + (0 if order.buying else 2) + int(side == 'sl')
        raise ExchangeError(str(code), 'Invalid trigger relative to the entry price')


def _validate(ex: Exchange, market: Instrument, order: Order, item: Attachment) -> None:
    p = dict(item.fields)
    protection.validate(market, order, p)
    if p.get('tpOrdKind', 'condition') != 'condition':
        raise ExchangeError('51000', 'Invalid tpOrdKind')
    if set(trailing.FIELDS.split()) & p.keys():
        if p.keys() & set(LEG.split()) or ('callbackRatio' in p) == ('callbackSpread' in p):
            raise ExchangeError('51000', 'Invalid trailing attachment')
        if 'callbackRatio' in p and fixed(p['callbackRatio']) >= UNIT:
            raise ExchangeError('51257', 'Invalid callback ratio')
        for key in ('activePx', 'callbackSpread'):
            if key in p:
                market.validate(fixed(p[key]), market.minimum)
        return
    anchor = order.price
    if not anchor:
        side = 'asks' if order.buying else 'bids'
        levels = ex.order_book(market.symbol, 1)[side]
        anchor = levels[0][0] if levels else 0
    if not p.keys() & set(LEG.split()):
        raise ExchangeError('51178', 'Missing TP or SL')
    for name in ('tp', 'sl'):
        if name + 'TriggerRatio' not in p and any(key.startswith(name) for key in p):
            _validate_price(market, order, name, p, anchor)


def prepare(ex: Exchange, market: Instrument, order: Order, items: tuple[Attachment, ...]) -> Order:
    if order.reduce_only or (
        order.pos_side != 'net' and (order.pos_side == 'short') == order.buying
    ):
        raise ExchangeError('51333', 'Closing orders cannot attach TP/SL')
    if order.kind == 'market' and not market.swap and order.buying != bool(order.budget):
        raise ExchangeError('51044', 'Unsupported market quantity unit for TP/SL')
    split.check(market, order, items)
    linked = []
    for item in items:
        _validate(ex, market, order, item)
        _claim(ex, order, item, active=True)
        # Issue the attachment ID in journal order, before a separate algo ID can exist.
        linked_item = replace(item, id=str(ex.store.sequence + 1))
        ex.store.put(
            linked_item.id, linked_item, owner=order.owner, symbol=market.symbol, active=False
        )
        linked.append(linked_item)
    return replace(order, attachments=tuple(linked))


def _updated(item: Attachment, changes: Row) -> Attachment | None:
    fields = dict(item.fields)
    for key, value in changes.items():
        if key in ('sz', 'amendPxOnTriggerType'):
            fields[key] = value
        elif key.startswith('new'):
            name = key[3].lower() + key[4:]
            fields[name] = value
    for leg in ('tp', 'sl'):
        protection.replace_mode(fields, changes, leg)
        if '0' in (
            fields.get(leg + 'OrdPx'),
            fields.get(leg + 'TriggerPx'),
            fields.get(leg + 'TriggerRatio'),
        ):
            fields = {k: v for k, v in fields.items() if not k.startswith(leg)}
    if not fields.keys() - {'attachAlgoClOrdId', 'sz', 'amendPxOnTriggerType'}:
        return None
    return replace(item, fields=tuple(sorted(fields.items())))


def amend(ex: Exchange, market: Instrument, order: Order, changes: tuple[Attachment, ...]) -> Order:
    if changes and not order.attachments:
        raise ExchangeError('51538', 'Order was placed without attached protection')
    items = list(order.attachments)
    changed = set()
    for change in changes:
        p = dict(change.fields)
        if not any(k.startswith('new') or k in ('sz', 'amendPxOnTriggerType') for k in p):
            raise ExchangeError('51500', 'Missing amendment')
        for i, current in enumerate(items):
            if p.get('attachAlgoId'):
                match = p['attachAlgoId'] == current.id
            else:
                match = bool(p.get('attachAlgoClOrdId')) and p.get('attachAlgoClOrdId') == dict(
                    current.fields
                ).get('attachAlgoClOrdId')
            if match:
                if current.id in changed:
                    raise ExchangeError('51539', 'Duplicate amendment target')
                changed.add(current.id)
                updated = _updated(current, p)
                if updated:
                    items[i] = updated
                else:
                    _claim(ex, order, current, active=False)
                    items.pop(i)
                break
        else:
            raise ExchangeError('51527', 'Attached order does not exist')
    split.check(market, order, tuple(items))
    for item in items:
        _validate(ex, market, order, item)
    return replace(order, attachments=tuple(items))


TRIGGER_FIELDS = (
    'attachAlgoClOrdId tpTriggerPx tpTriggerRatio tpTriggerPxType tpOrdPx slTriggerPx slTriggerRatio slTriggerPxType slOrdPx '
    + trailing.FIELDS
)
TRIGGER_CHANGES = (
    stops.CHANGES
    + ' newTpTriggerRatio newSlTriggerRatio newCallbackRatio newCallbackSpread newActivePx'
)


def _single(body: object, *, amend: bool) -> Attachment:
    allowed = TRIGGER_CHANGES if amend else TRIGGER_FIELDS
    result = parse(body, amend=amend)
    if len(result) != 1 or dict(result[0].fields).keys() - set(allowed.split()):
        raise ExchangeError('51000', 'Expected one attached order for the trigger')
    return result[0]


def release(ex: Exchange, parent: Trigger) -> None:
    if parent.cover:
        _claim(ex, parent, parent.cover, active=False)


def link(
    ex: Exchange, market: Instrument, parent: Trigger, body: dict[str, Any], *, amend: bool = False
) -> Trigger:
    """Reserve protection before the ordinary order exists. No collateral is held here."""
    item = parent.cover
    if 'attachAlgoOrds' in body:
        if parent.chase:
            raise ExchangeError('51000', 'Chase and attachments cannot be combined')
        change = _single(body['attachAlgoOrds'], amend=amend)
        if amend:
            if not item:
                raise ExchangeError('51538', 'Trigger had no attachment')
            item = _updated(item, dict(change.fields))
            if item is None:
                release(ex, parent)
                return replace(parent, cover=None)
        else:
            item = change
    if not item:
        return parent
    ex.account(parent.owner).require_futures()
    if market.swap and (parent.side == 'buy') == (parent.pos_side == 'short'):
        raise ExchangeError('51333', 'Closing orders cannot attach TP/SL')
    if parent.client and parent.client == dict(item.fields).get('attachAlgoClOrdId'):
        raise ExchangeError('51068', 'Duplicate attached strategy ID')
    # Before activation the trigger is the known reference for a market entry.
    template = Order(
        parent.id,
        parent.owner,
        parent.symbol,
        parent.side,
        parent.price or parent.threshold,
        parent.size,
        0,
        parent.created,
        parent.updated,
        mode=parent.mode,
        pos_side=parent.pos_side or 'net',
    )
    _validate(ex, market, template, item)
    if not amend:
        _claim(ex, parent, item, active=True)
    return replace(parent, cover=item)


def _activate(ex: Exchange, order: Order, item: Attachment, market: Instrument) -> None:
    fields: dict[str, Any] = dict(item.fields)
    protection.resolve(order, market.tick, fields)
    client = fields.pop('attachAlgoClOrdId', '')
    fields.update(
        instId=market.symbol,
        tdMode=order.mode,
        sz=fields.get('sz', fmt(order.filled)),
        side='sell' if order.buying else 'buy',
        algoClOrdId=client,
        tag=order.tag,
    )
    if market.swap:
        fields.update(posSide=order.pos_side, reduceOnly=True)
    if 'callbackRatio' in fields or 'callbackSpread' in fields:
        fields.update(ordType=trailing.KIND)
        pos, lev = stops.mode_for(ex, order.owner, market, fields)
        strategy = trailing.place(ex, order.owner, market, fields, pos, lev)
    else:
        fields.update(
            ordType='oco' if 'tpTriggerPx' in fields and 'slTriggerPx' in fields else 'conditional'
        )
        strategy = stops.place(ex, order.owner, market, fields, completing=order.id)
    if not market.swap and not order.buying:
        strategy = replace(strategy, target='base_ccy')
    if len(order.attachments) > 1:
        strategy = split.protect(strategy, order, dict(item.fields))
    save(ex, strategy)


def finish(ex: Exchange, order: Order) -> Order:
    """Honor the July 2026 rule for partially filled orders with the rest canceled."""
    market = ex.instrument(order.symbol)
    result = []
    for item in order.attachments:
        completed = item
        _claim(ex, order, item, active=False)
        if order.filled and (len(order.attachments) == 1 or order.state == 'filled'):
            try:
                _activate(ex, order, item, market)
            except ExchangeError as exc:
                # An execution is final even if protection cannot be armed.
                completed = replace(item, code=exc.code, reason=str(exc))
        result.append(completed)
    return replace(order, attachments=tuple(result))


def projection(order: Order, *, event: bool) -> list[Row]:
    rows = []
    for item in order.attachments:
        values = dict(item.fields)
        values['attachAlgoId'] = item.id
        if not event:
            values.update(failCode=item.code, failReason=item.reason)
        rows.append(values)
    return rows
