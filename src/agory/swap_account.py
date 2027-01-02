"""Owner-specific OKX account and linear contract projections."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory import bands, tiers, valuation
from agory.bars import number
from agory.conditions import Trigger
from agory.history import months_ago
from agory.market import public_data
from agory.models import UNIT, Balance, ExchangeError, fixed, fmt
from agory.stops import fields as stop_fields
from agory.swap import (
    CCY,
    Position,
    ceil_div,
    collateral_adjustment,
    free_collateral,
    initial_margin,
    key,
    leverage_units,
    leverage_value,
    projected_margin,
    retained,
    unrealized,
)
from agory.swap_prices import signed_div


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.book import Order
    from agory.exchange import Exchange
    from agory.models import Instrument
    from agory.swap import PositionClose

type Row = dict[str, Any]
ACCOUNT = '/api/v5/account/'
CLOSE = '/api/v5/trade/close-position'
READ = tuple(
    ACCOUNT + n
    for n in (
        'positions',
        'positions-history',
        'account-position-risk',
        'leverage-info',
        'adjust-leverage-info',
        'instruments',
    )
)
WRITE = (
    CLOSE,
    ACCOUNT + 'set-position-mode',
    ACCOUNT + 'set-leverage',
    ACCOUNT + 'position/margin-balance',
)


def _fields(p: Mapping[str, object], allowed: set[str]) -> None:
    if p.keys() - allowed:
        raise ExchangeError('51000', 'Unsupported parameter')


def _liquidation(p: Position, positions: list[Position], available: int) -> str:
    """Solve equity = maintenance + closing fees at otherwise unchanged marks."""
    group = [p] if p.mode == 'isolated' else [r for r in positions if r.mode == 'cross']
    if not all(r.mark_price for r in group):
        return ''
    collateral = 0 if p.mode == 'isolated' else available
    slope = 0
    for leg in group:
        collateral += leg.margin
        if leg.symbol == p.symbol:
            collateral += -leg.cost if leg.size > 0 else leg.cost
            rate = tiers.current(leg.symbol, leg.size).maintenance + leg.close_rate
            slope += leg.size * UNIT - abs(leg.size) * rate
        else:
            collateral += leg.upl - leg.requirement
    px = -collateral * UNIT**2 // slope if slope else 0
    return fmt(px) if px > 0 else ''


def close_orders(ex: Exchange, p: Position) -> list[Row]:
    """Only full-position stops belong in closeOrderAlgo."""
    if not p.size:
        return []
    items = ex.store.records(Trigger, owner=p.owner, symbol=p.symbol, active=True)
    result = []
    for item in items:
        if not item.full_close or (item.mode, item.pos_side) != (p.mode, p.pos_side):
            continue
        prices = stop_fields(item)
        result.append(
            {
                'algoId': item.id,
                'closeFraction': '1',
                **{k: v for k, v in prices.items() if 'TriggerPx' in k},
            }
        )
    return result


def _breakeven(p: Position, realized: int) -> str:
    """Solve realized + signed price PnL - estimated taker fee = 0."""
    if not p.size:
        return ''
    side = 1 if p.size > 0 else -1
    outstanding = p.cost - side * realized
    if outstanding <= 0:
        return ''
    return fmt(outstanding * UNIT**2 // (abs(p.size) * (UNIT - side * p.close_rate)))


def _notional_usd(p: Position) -> str:
    if not p.size:
        return '0'
    return fmt(abs(p.size) * p.mark_price // UNIT) if p.mark_price else ''


def _initial(p: Position) -> int:
    if p.mode == 'isolated':
        # Additional collateral affects risk, not the opening cost of this position.
        return initial_margin(p.cost, p.leverage)
    return ceil_div(abs(p.size) * p.mark_price, leverage_units(p.leverage))


def last_price(ex: Exchange, symbol: str) -> int:
    prints = ex.trades(symbol, limit=1)
    return prints[0].price if prints else 0


def position_row(ex: Exchange, p: Position, positions: list[Position]) -> Row:
    net = p.pos_side == 'net'
    status = ex.swap_status(p.symbol)
    last = last_price(ex, p.symbol)
    latest = unrealized(p, last) if last and p.size else 0
    initial = _initial(p) if p.size else 0
    realized = p.realized_pnl + p.funding - (p.fees if p.size else 0) - p.penalty
    valid = p.mark_price and (
        p.mode == 'isolated' or all(q.mark_price for q in positions if q.mode == 'cross')
    )
    return {
        'instType': 'SWAP',
        'instId': p.symbol,
        'posId': p.id,
        'closeOrderAlgo': close_orders(ex, p),
        'tradeId': ex.store.position_trade(p.owner, p.symbol, p.mode, p.pos_side),
        'mgnMode': p.mode,
        'posSide': p.pos_side,
        'pos': fmt(p.size if net else abs(p.size)),
        'availPos': '',
        'ccy': CCY,
        'lever': str(p.leverage),
        'avgPx': fmt(p.avg_price) if p.size else '',
        'bePx': _breakeven(p, realized),
        'markPx': fmt(p.mark_price) if p.mark_price else '',
        'idxPx': fmt(status.index_price) if status.valid else '',
        'last': fmt(last) if last else '',
        'notionalUsd': _notional_usd(p),
        'usdPx': '1',
        'upl': fmt(p.upl) if p.mark_price or not p.size else '',
        'uplLastPx': fmt(latest) if last or not p.size else '',
        'uplRatio': fmt(signed_div(p.upl * UNIT, initial)) if p.mark_price and initial else '',
        'uplRatioLastPx': fmt(signed_div(latest * UNIT, initial)) if last and initial else '',
        'imr': fmt(initial) if p.mode == 'cross' and initial else '',
        'margin': fmt(p.margin) if p.mode == 'isolated' else '',
        'mmr': fmt(p.mmr) if p.mark_price else '',
        'mgnRatio': fmt(p.margin_ratio) if valid else '',
        'liqPx': _liquidation(p, positions, ex.balance(p.owner, CCY).available) if valid else '',
        'pnl': fmt(p.realized_pnl),
        'fee': fmt(-p.fees) if p.size else '0',
        'liqPenalty': fmt(-p.penalty) if p.penalty else '',
        'fundingFee': fmt(p.funding),
        'realizedPnl': fmt(realized),
        'cTime': str(p.opened),
        'uTime': str(p.updated),
    }


def _equity(balance: Balance, pnl: int | None) -> str:
    if balance.currency != CCY:
        return fmt(balance.total)
    return fmt(balance.total + pnl) if pnl is not None else ''


def isolated_equity(positions: list[Position]) -> str:
    isolated = [p for p in positions if p.mode == 'isolated']
    return (
        fmt(sum(p.margin + p.upl for p in isolated)) if all(p.mark_price for p in isolated) else ''
    )


def balance_row(
    ex: Exchange, b: Balance, now: str, positions: list[Position], *, futures: bool, usd: str
) -> Row:
    cash = fmt(b.total)
    available = fmt(b.available)
    frozen = fmt(b.frozen)
    zero = '0' if futures else ''
    result = {
        'ccy': b.currency,
        'eq': cash,
        'cashBal': cash,
        'availBal': available,
        'availEq': available if futures else '',
        'frozenBal': frozen,
        'ordFrozen': frozen,
        'uTime': now,
        'eqUsd': usd,
        'upl': zero,
        'isoUpl': zero,
        'liab': '0',
        'isoEq': zero,
        'imr': '',
        'mmr': '',
        'mgnRatio': '',
    }
    if b.currency != CCY or not positions:
        return result
    cross = [p for p in positions if p.mode == 'cross']
    isolated = isolated_equity(positions)
    upl = valuation.pnl(positions)
    available = fmt(free_collateral(ex, b.owner))
    result.update(
        eq=_equity(b, upl),
        availBal=available,
        availEq=available,
        ordFrozen=fmt(b.frozen - sum(p.margin for p in positions)),
        upl=fmt(upl) if upl is not None else '',
        isoUpl=fmt(sum(p.upl for p in positions if p.mode == 'isolated')) if isolated else '',
        isoEq=isolated,
    )
    if cross and all(p.mark_price for p in cross):
        result['imr'] = fmt(sum(_initial(p) for p in cross))
        result['mmr'] = fmt(sum(p.mmr for p in cross))
        result['mgnRatio'] = fmt(cross[0].margin_ratio)
    return result


def _closed(rows: list[PositionClose]) -> Row:
    last = rows[0]
    size = sum(abs(item.size) for item in rows)
    price = sum(item.close_price * abs(item.size) for item in rows) // size
    pnl = sum(item.realized_pnl for item in rows)
    kind = (
        ('4' if last.remaining else '3') if last.liquidation else ('1' if last.remaining else '2')
    )
    return {
        'instType': 'SWAP',
        'instId': last.symbol,
        'posId': last.position_id,
        'mgnMode': last.mode,
        'posSide': last.pos_side,
        'direction': 'long' if last.size > 0 else 'short',
        'lever': str(last.leverage),
        'ccy': CCY,
        'openAvgPx': fmt(last.avg_price),
        'closeAvgPx': fmt(price),
        'openMaxPos': fmt(last.peak),
        'closeTotalPos': fmt(size),
        'pnl': fmt(pnl),
        'fee': fmt(-last.fees),
        'fundingFee': fmt(last.funding),
        'liqPenalty': fmt(-last.penalty) if last.penalty else '',
        'realizedPnl': fmt(pnl + last.funding - last.fees - last.penalty),
        'type': kind,
        'cTime': str(last.opened),
        'uTime': str(last.time),
    }


def _history(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[Row]:
    _fields(p, {'instType', 'instId', 'posId', 'mgnMode', 'type', 'before', 'after', 'limit'})
    # A posId can cover several open/close cycles, including multiple cycles
    # in one millisecond. Walking newest first, a full close starts a new group.
    groups: list[list[PositionClose]] = []
    current: dict[str, list[PositionClose]] = {}
    for item in ex.position_history(owner, p.get('instId'), limit=-1):
        if not item.remaining or item.position_id not in current:
            current[item.position_id] = []
            groups.append(current[item.position_id])
        current[item.position_id].append(item)
    before = number(p, 'before', -1)
    after = number(p, 'after', 10**21)
    limit = number(p, 'limit', 100, 100)
    result = []
    first = months_ago(ex.store.clock())
    for rows in sorted(groups, key=lambda rs: rs[0].time, reverse=True):
        if rows[0].time < first or not before < rows[0].time < after:
            continue
        row = _closed(rows)
        if not all(row[k] == p[k] for k in {'mgnMode', 'type', 'posId'} & p.keys()):
            continue
        # Keep all records sharing a millisecond on the same page.
        if len(result) >= limit and row['uTime'] != result[-1]['uTime']:
            break
        result.append(row)
    return result


def _leverage(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[Row]:
    _fields(p, {'instId', 'mgnMode'})
    mode = p.get('mgnMode', '')
    ids = p.get('instId', '').split(',')
    if not all(ids) or len(ids) > 20 or mode not in ('isolated', 'cross'):
        raise ExchangeError('51000', 'Expected up to 20 instruments and mgnMode')
    sides = ('long', 'short') if ex.position_mode(owner) == 'long_short_mode' else ('net',)
    return [
        {
            'instId': symbol,
            'ccy': '',
            'lever': str(ex.leverage(owner, symbol, mode, side)),
            'mgnMode': mode,
            'posSide': side,
        }
        for symbol in ids
        for side in sides
    ]


def account_data(ex: Exchange, owner: str, path: str, p: Mapping[str, str]) -> list[Row]:
    if path == ACCOUNT + 'instruments':
        _fields(p, {'instType', 'instFamily', 'instId'})
        if p.get('instType') == 'SWAP' and ex.account(owner).level == '1':
            return []
        result = []
        for row in public_data(ex, '/api/v5/public/instruments', p):
            if isinstance(row, dict):
                policy = ex.instrument(str(row['instId'])).rpi
                row.pop('rpiMinLevel', None)
                row.pop('rpiMinPxBand', None)
                row['rpi'] = '0' if not policy else '2' if owner in policy.makers else '1'
                row['tradeQuoteCcyList'] = [row['quoteCcy']] if row['instType'] == 'SPOT' else []
                result.append(row)
        return result
    if p.get('instType', 'SWAP') != 'SWAP':
        raise ExchangeError('51000', 'Expected SWAP')
    if path in (ACCOUNT + 'leverage-info', ACCOUNT + 'adjust-leverage-info'):
        ex.account(owner).require_futures()
        return (
            [_estimate(ex, owner, p)]
            if path.endswith('/adjust-leverage-info')
            else _leverage(ex, owner, p)
        )
    if path == ACCOUNT + 'positions-history':
        return _history(ex, owner, p)
    positions = ex.positions(owner)
    if path == ACCOUNT + 'account-position-risk':
        _fields(p, {'instType'})
        balances = ex.store.records(Balance, owner=owner)
        now = str(ex.store.clock())
        pnl = valuation.pnl(positions)
        return [
            {
                'ts': now,
                'adjEq': '',
                'balData': [
                    {'ccy': b.currency, 'eq': _equity(b, pnl), 'disEq': ''}
                    for b in balances
                    if b.total
                ],
                'posData': [
                    {
                        'instType': 'SWAP',
                        'instId': pos.symbol,
                        'posId': pos.id,
                        'mgnMode': pos.mode,
                        'posSide': pos.pos_side,
                        'pos': fmt(pos.size if pos.pos_side == 'net' else abs(pos.size)),
                        'ccy': CCY,
                        'posCcy': '',
                        'baseBal': '',
                        'quoteBal': '',
                        'notionalCcy': fmt(abs(pos.size)),
                        'notionalUsd': _notional_usd(pos),
                    }
                    for pos in positions
                ],
            }
        ]
    _fields(p, {'instType', 'instId', 'posId'})
    ids = p.get('instId', '').split(',')
    keys = p.get('posId', '').split(',')
    if len(ids) > 10 or len(keys) > 20:
        raise ExchangeError('51000', 'Too many instruments or positions')
    if 'instId' in p and 'instType' in p and any(not ex.instrument(i).swap for i in ids):
        raise ExchangeError('51000', 'Instrument does not match instType')
    selected = positions.copy()
    if 'instId' in p or 'posId' in p:
        now = ex.store.clock()
        selected.extend(
            pos
            for pos in ex.store.records(Position, owner=owner, active=False)
            if retained(pos, now)
        )
    return [
        position_row(ex, pos, positions)
        for pos in selected
        if ('instId' not in p or pos.symbol in ids) and ('posId' not in p or pos.id in keys)
    ]


def _margin(ex: Exchange, owner: str, p: dict[str, str], token: str | None) -> Row:
    _fields(p, {'instId', 'posSide', 'type', 'amt'})
    symbol = p.get('instId', '')
    side = p.get('posSide', '')
    if not symbol or side not in ('net', 'long', 'short'):
        raise ExchangeError('51000', 'Expected instId and posSide')
    change = p.get('type', '')
    if change not in ('add', 'reduce'):
        raise ExchangeError('51000', 'Expected add or reduce')
    ex.adjust_margin(
        owner, symbol, p.get('amt', ''), add=change == 'add', pos_side=side, command_id=token
    )
    position = ex.store.get(Position, key(owner, symbol, 'isolated', side))
    lever = fmt(position.cost * UNIT // position.margin) if position and position.margin else ''
    return dict(p, ccy=CCY, posSide=side, leverage=lever)


def _settings(ex: Exchange, owner: str, path: str, p: dict[str, str], token: str | None) -> Row:
    symbol = p.get('instId', '')
    mode = p.get('mgnMode', '')
    side = p.get('posSide', 'net')
    if p.get('ccy', CCY) != CCY:
        raise ExchangeError('51000', 'Expected USDT')
    if path == ACCOUNT + 'set-position-mode':
        _fields(p, {'posMode'})
        ex.set_position_mode(owner, p.get('posMode', ''), command_id=token)
        return dict(p)
    if path == ACCOUNT + 'set-leverage':
        _fields(p, {'instId', 'posSide', 'lever', 'mgnMode'})
        lever = leverage_value(p.get('lever', ''))
        ex.set_leverage(owner, symbol, lever, mode=mode, pos_side=side, command_id=token)
        return {'instId': symbol, 'posSide': side, 'mgnMode': mode, 'lever': str(lever)}
    if path == ACCOUNT + 'position/margin-balance':
        return _margin(ex, owner, p, token)
    _fields(p, {'instId', 'posSide', 'mgnMode', 'autoCxl', 'clOrdId', 'tag', 'ccy'})
    if not symbol or mode not in ('isolated', 'cross'):
        raise ExchangeError('51000', 'Expected instId and mgnMode')
    allowed = ('net',) if ex.position_mode(owner) == 'net_mode' else ('long', 'short')
    if side not in allowed:
        raise ExchangeError('51000', 'Invalid posSide')
    ex.close_position(
        owner,
        symbol,
        mode,
        pos_side=side,
        auto_cancel=p.get('autoCxl') == 'true',
        client_id=p.get('clOrdId', ''),
        tag=p.get('tag', ''),
        command_id=token,
    )
    return {
        'instId': symbol,
        'posSide': side,
        'clOrdId': p.get('clOrdId', ''),
        'tag': p.get('tag', ''),
    }


def change_account(ex: Exchange, owner: str, path: str, body: object, token: str | None) -> Row:
    if not isinstance(body, dict):
        raise ExchangeError('51000', 'Expected a JSON object')
    p: dict[str, str] = {}
    for field, raw in body.items():
        value = raw
        if field == 'autoCxl':
            if not isinstance(value, bool):
                raise ExchangeError('51000', 'Invalid autoCxl')
            value = 'true' if value else 'false'
        if not isinstance(value, str):
            raise ExchangeError('51000', 'Expected string parameter')
        p[field] = value
    return {'code': '0', 'msg': '', 'data': [_settings(ex, owner, path, p, token)]}


def _capacity(
    market: Instrument,
    px: int,
    available: int,
    leverage: int | str,
    used: int,
    *,
    per_order: bool = False,
) -> str:
    if not px:
        return '0'
    fee = max(market.maker, market.taker)
    units = leverage_units(leverage)
    qty = available * UNIT**2 * units // (px * (UNIT**2 + units * fee))
    qty = min(qty, tiers.ceiling(market.symbol, units) - max(0, used))
    if per_order:
        return fmt(market.limit_size(px, qty))
    return fmt(qty - qty % market.lot) if qty >= market.minimum else '0'


def _estimate(ex: Exchange, owner: str, p: Mapping[str, str]) -> Row:
    _fields(p, {'instType', 'instId', 'lever', 'mgnMode', 'posSide', 'ccy'})
    symbol = p.get('instId', '')
    mode = p.get('mgnMode', '')
    side = p.get('posSide', 'net')
    if not symbol or p.get('instType') != 'SWAP' or p.get('ccy', CCY) != CCY:
        raise ExchangeError('51000', 'Expected instType SWAP and instId')
    key(owner, symbol, mode, side)
    if side != 'net' and ex.position_mode(owner) == 'net_mode':
        raise ExchangeError('51000', 'Invalid posSide')
    leverage = leverage_value(p.get('lever', ''))
    status = ex.swap_status(symbol)
    positions = ex.positions(owner)

    # Cross leverage changes both legs. Isolated leverage changes just the selected leg.
    def affected(row: Position | Order) -> bool:
        return (
            row.mode == mode
            and row.symbol == symbol
            and (mode == 'cross' or side in ('net', row.pos_side))
        )

    changes = {v.key: projected_margin(v, leverage) for v in positions if affected(v)}
    cash = ex.balance(owner, CCY).available + sum(
        v.margin - changes[v.key] for v in positions if v.key in changes
    )
    after = [replace(v, margin=changes[v.key]) if v.key in changes else v for v in positions]
    cross = [v for v in after if v.mode == 'cross']
    available = (
        max(0, cash + collateral_adjustment(cross)) if all(v.mark_price for v in cross) else 0
    )
    selected = [v for v in after if v.key in changes and side in ('net', v.pos_side)]
    leg = selected[0] if len(selected) == 1 else None
    liquidation = _liquidation(leg, after, cash) if leg else ''
    transferable = fmt(available) if mode == 'cross' else ''
    if (
        leg
        and mode == 'isolated'
        and leverage_units(leverage) <= leverage_units(leg.leverage)
        and leg.mark_price
    ):
        transferable = fmt(
            max(0, leg.margin - initial_margin(leg.cost, leverage) + min(0, leg.upl))
        )
    orders = ex.orders(owner, symbol)
    legs = [v for v in positions if v.symbol == symbol and v.mode == mode]
    sides = (
        ('long', 'short')
        if side == 'net' and ex.position_mode(owner) == 'long_short_mode'
        else (side,)
    )
    used = max(
        tiers.exposure(legs, orders, mode, leg_side, buy)
        for leg_side in sides
        for buy in (True, False)
        if leg_side == 'net' or buy == (leg_side == 'long')
    )
    return {
        'estAvailQuoteTrans': '',
        'estAvailTrans': transferable,
        'estLiqPx': liquidation,
        'estMgn': fmt(sum(initial_margin(v.cost, leverage) for v in selected)),
        'estQuoteMgn': '',
        'estMaxAmt': _capacity(ex.instrument(symbol), status.mark_price, available, leverage, used),
        'estQuoteMaxAmt': '',
        'existOrd': any(affected(o) for o in orders),
        'maxLever': fmt(tiers.current(symbol, used).leverage),
        'minLever': '0.01',
    }


def swap_sizes(
    ex: Exchange, owner: str, market: Instrument, name: str, p: Mapping[str, str]
) -> Row:
    mode = p.get('tdMode', '')
    symbol = market.symbol
    if mode not in ('isolated', 'cross') or p.get('ccy', CCY) != CCY:
        raise ExchangeError('51000', 'Expected a USDT margin mode')
    if name == 'max-avail-size':
        available = fmt(free_collateral(ex, owner))
        return {'instId': symbol, 'availBuy': available, 'availSell': available}
    now = ex.store.clock()
    if 'px' in p:
        buy = sell = fixed(p['px'])
        market.validate(buy, market.minimum)
        valid = ex._status_at(symbol, now).valid
    else:
        # The band already checks index freshness. Do not price funding and
        # the mark again just to repeat the same check on the same snapshot.
        buy, sell = bands.limits(ex, market, now) or (0, 0)
        valid = bool(buy)
    available = free_collateral(ex, owner) if valid else 0
    hedge = ex.position_mode(owner) == 'long_short_mode'
    legs = ex.store.records(Position, owner=owner, symbol=symbol, active=True)
    orders = ex.orders(owner, symbol)

    def size(side: str) -> str:
        lev = (
            leverage_value(p['leverage'])
            if 'leverage' in p
            else ex.leverage(owner, symbol, mode, side if hedge else 'net')
        )
        used = tiers.exposure(legs, orders, mode, side if hedge else 'net', side == 'long')
        return _capacity(
            market, buy if side == 'long' else sell, available, lev, used, per_order=True
        )

    return {
        'instId': symbol,
        'ccy': CCY,
        'maxBuy': size('long'),
        'maxSell': size('short'),
    }
