"""Single-price spot and perpetual trigger orders. The parent and child share one journal transaction."""

from collections import deque
from dataclasses import replace
from typing import TYPE_CHECKING

from agory import (
    attached,
    bands,
    chase,
    market_orders,
    pending,
    split,
    spot,
    swap,
    take_profit,
    trailing,
)
from agory.book import Order, plan
from agory.codec import decoder
from agory.conditions import Trigger, crossed, stream
from agory.models import UNIT, ExchangeError, Trade, fixed
from agory.swap import CCY, free_collateral
from agory.swap_prices import PricePoint


if TYPE_CHECKING:
    from agory.book import Plan
    from agory.exchange import Exchange
    from agory.models import Instrument


def save(ex: Exchange, item: Trigger) -> None:
    if (item.linked_take or item.limit_group) and item.state == 'canceled':
        take_profit.withdraw(ex, item, 'sl_canceled')
    if item.cover and item.state == 'canceled':
        attached.release(ex, item)
    ex.store.put(item.id, item, owner=item.owner, symbol=item.symbol, active=item.active)


def lookup(ex: Exchange, owner: str, oid: str, client: str) -> Trigger | None:
    if oid:
        order = ex.store.get(Trigger, oid)
        return order if order and order.owner == owner else None
    if not client:
        raise ExchangeError('51000', 'Missing algoId or algoClOrdId')
    row = ex.store.db.execute(
        """SELECT e.key FROM events e JOIN latest l ON l.seq=e.seq AND l.kind=e.kind AND l.key=e.key
        WHERE e.kind='Trigger' AND e.owner=? AND json_extract(e.payload,'$.client')<>''
        AND json_extract(e.payload,'$.client')=?
        ORDER BY e.seq DESC LIMIT 1""",
        (owner, client),
    ).fetchone()
    return ex.store.get(Trigger, row[0]) if row else None


def reference(ex: Exchange, market: Instrument, feed: str) -> tuple[int, int]:
    if feed not in ('last', 'mark', 'index'):
        raise ExchangeError('51000', 'Invalid triggerPxType')
    if feed != 'last' and not market.swap:
        raise ExchangeError('51415', 'Only last price is available for spot trading')
    trades = ex.trades(market.symbol, limit=1)
    last = trades[0].price if trades else 0
    if feed == 'last':
        price = last
    else:
        status = ex.swap_status(market.symbol)
        price = status.mark_price if feed == 'mark' else status.index_price
    if not price:
        raise ExchangeError('51000', 'No reference for triggerPx')
    return last, price


def prices(
    market: Instrument, side: str, qty: int, threshold: str, price: str | None, ref: int
) -> tuple[int, int]:
    trigger = fixed(threshold)
    limit = 0 if price is None or price == '-1' else fixed(price)
    quote = not market.swap and not limit and side == 'buy'
    market.validate(trigger, market.minimum if quote else qty)
    if limit:
        market.validate(limit, qty)
    if ref == trigger:
        raise ExchangeError('51000', 'Expected triggerPx distinct from reference')
    return trigger, limit


def _swap_size(ex: Exchange, market: Instrument, order: Order) -> Order:
    """Recheck the hedge leg and collateral when activating, not when arming."""
    position = swap.position(ex, order)
    if order.reduce_only or (
        order.pos_side != 'net' and (order.pos_side == 'short') == order.buying
    ):
        if not swap.closing(position, order):
            raise ExchangeError('51058', 'No available position for this algo order')
        locked = sum(
            o.remaining
            for o in ex.orders(owner=order.owner, symbol=market.symbol)
            if (o.mode, o.pos_side) == (order.mode, order.pos_side) and o.buying == order.buying
        )
        qty = min(order.size, abs(position.size) - locked)
        if qty < market.minimum:
            raise ExchangeError('51058', 'No available position for this algo order')
        return replace(order, size=qty)
    if order.pos_side == 'net':
        return order
    funds = min(free_collateral(ex, order.owner), ex.balance(order.owner, CCY).available)
    if funds <= 0:
        raise ExchangeError('51008', 'Insufficient available margin')
    book = ex.store.book(market.symbol)

    def enough(quantity: int) -> bool:
        candidate = replace(order, size=quantity)
        matched = plan(candidate, book, market.lot)
        return swap.margin_cost(market, candidate, matched, position.leverage, 0) <= funds

    if enough(order.size):
        return order
    lo, hi = 0, order.size // market.lot
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if enough(mid * market.lot):
            lo = mid
        else:
            hi = mid
    if lo * market.lot < market.minimum:
        raise ExchangeError('51008', 'Insufficient available margin')
    return replace(order, size=lo * market.lot)


def _child(ex: Exchange, market: Instrument, parent: Trigger, now: int) -> Order:
    buy = parent.side == 'buy'
    ccy = market.quote if buy else market.base
    quantity = parent.size
    account = ex.account(parent.owner)
    quote_fee = buy and not market.swap and account.fee_type == '1'
    if parent.price and not market.swap and not parent.stops:
        available = (
            free_collateral(ex, parent.owner)
            if ccy == CCY
            else ex.balance(parent.owner, ccy).available
        )
        if quote_fee:
            available = spot.spending_limit(available, max(market.maker, market.taker))
        affordable = available * UNIT // parent.price if buy else available
        quantity = min(quantity, affordable - affordable % market.lot)
        if quantity < market.minimum:
            raise ExchangeError('51008', 'Insufficient balance')
    seq = ex.store.sequence + 1
    order = Order(
        str(seq),
        parent.owner,
        parent.symbol,
        parent.side,
        parent.price,
        quantity,
        seq,
        now,
        now,
        stp=account.stp_mode,
        master=account.master,
        kind=parent.advanced or ('limit' if parent.price else 'market'),
        budget=quantity
        if buy and not parent.price and not market.swap and parent.target != 'base_ccy'
        else 0,
        reduce_only=parent.reduce_only,
        source='25' if parent.kind == trailing.KIND else '7' if parent.stops else '6',
        mode=parent.mode,
        pos_side=parent.pos_side or 'net',
        tag=parent.tag,
        algo_id=parent.id,
        quote_fee=quote_fee,
        algo_client=parent.client,
    )
    if parent.full_close:
        position = swap.position(ex, order)
        if not swap.closing(position, order):
            raise ExchangeError('51058', 'No available position for this algo order')
        order = replace(order, size=abs(position.size), reduce_only=True)
    if market.swap:
        return _swap_size(ex, market, market_orders.price(ex, market, order))
    return order


def _place_child(ex: Exchange, market: Instrument, parent: Trigger) -> Plan | None:
    now = ex.store.clock()
    final = replace(parent, updated=now, triggered=now, request='', amendment='')
    db = ex.store.db
    # A failed child must release the reserved name as well. For a live
    # child prepare() takes it over in this same transaction.
    if parent.cover:
        attached.release(ex, parent)
    if parent.linked_take or parent.limit_group:
        # Release the resting quote before reserving the SL quantity.
        take_profit.withdraw(ex, parent, 'sl_triggered')
    db.execute('SAVEPOINT trigger_child')
    try:
        if market.swap:
            market.require_trading()
            swap.fund(ex, ex.swap_status(market.symbol), now)
        if parent.advanced == chase.KIND:
            sub = chase.spawn(ex, market, parent)
            save(ex, replace(final, state='effective', spawned=sub.id))
            return None
        # A TP/SL child replaces its counted parent. Other triggers need a new slot.
        if not parent.stops:
            pending.admit(ex, parent.owner, parent.symbol)
        order = _child(ex, market, parent, now)
        if order.kind != 'market':
            bands.check(ex, market, order.side, order.price, False)
        if parent.cover:
            # The protective prices of a market entry use the book, not its
            # temporary exchange price band.
            entry = replace(order, price=0) if order.kind == 'market' else order
            prepared = attached.prepare(ex, market, entry, (parent.cover,))
            order = replace(order, attachments=prepared.attachments)
        matched = ex._match(market, order, ban_amend=False)
        actual = ex.get_order(parent.owner, order.id)
    except ExchangeError as err:
        db.execute('ROLLBACK TO trigger_child')
        save(ex, replace(final, state='order_failed', failure=err.code))
        return None
    else:
        save(
            ex,
            replace(
                final, state='effective', child=order.id, submitted=actual.budget or actual.size
            ),
        )
        return matched
    finally:
        if db.in_transaction:
            db.execute('RELEASE trigger_child')


def _points(ex: Exchange, first: int) -> list[tuple[str, str, int, int]]:
    """Consume actual prints and accepted price changes, not rejected index candidates."""
    events = ex.store.db.execute(
        """SELECT symbol,kind,payload,seq FROM events WHERE seq>? AND kind IN ('Trade','PricePoint')
           ORDER BY seq""",
        (first,),
    )
    points = []
    for symbol, kind, raw, seq in events:
        if kind == 'Trade':
            points.append((symbol, 'last', decoder(Trade).decode(raw).price, seq))
        elif symbol.endswith('-SWAP'):
            points.append((symbol, 'mark', decoder(PricePoint).decode(raw).price, seq))
        else:
            points.append((symbol + '-SWAP', 'index', decoder(PricePoint).decode(raw).price, seq))
    return points


def on_trades(ex: Exchange, first: int) -> None:
    """Visit accepted inputs and child executions once, in original journal order."""
    if not ex.store.db.execute('SELECT 1 FROM armed LIMIT 1').fetchone():
        return
    _drain(ex, deque(_points(ex, first)))


def reprice(ex: Exchange) -> None:
    """An expiring premium can move the mark while the underlying stays fresh."""
    symbols = ex.store.db.execute(
        "SELECT DISTINCT symbol FROM armed WHERE symbol GLOB '*/mark'"
    ).fetchall()
    for (key,) in symbols:
        symbol = key.removesuffix('/mark')
        status = ex.swap_status(symbol)
        if status.valid:
            _drain(ex, deque([(symbol, 'mark', status.mark_price, ex.store.sequence)]))


def _drain(ex: Exchange, points: deque[tuple[str, str, int, int]]) -> None:
    while points:
        symbol, feed, price, seq = points.popleft()
        for oid in crossed(ex.store.db, stream(symbol, feed), price):
            # The print filling a parent predates its attachments. Never replay it
            # or earlier prices from the same sweep into a newly armed strategy.
            if abs(oid) > seq:
                continue
            item = ex.store.get(Trigger, str(abs(oid)))
            if not item:
                raise RuntimeError('Invalid live strategy index')
            if item.state != 'live':
                # Another leg in this batch can have consumed the same OCO order.
                continue
            if item.ice:
                now = ex.store.clock()
                save(
                    ex,
                    replace(item, triggered=now, updated=now, ice=replace(item.ice, started=True)),
                )
                continue
            if item.kind == trailing.KIND and (not item.extreme or oid < 0):
                save(ex, trailing.update(item, price, ex.store.clock()))
                continue
            if item.stops:
                side = 'sl' if oid < 0 else 'tp'
                leg = next(part for part in item.stops if part.name == side)
                item = replace(item, price=leg.price, actual_side=side)
            start = ex.store.sequence
            child = _place_child(ex, ex.instrument(symbol), item)
            if child and item.group and item.actual_side == 'tp':
                split.move_stop(ex, item)
            if child and child.actions:
                points.extend(_points(ex, start))
