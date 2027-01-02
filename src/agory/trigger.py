"""Single-price spot trigger orders. The parent and child share one journal transaction."""

from collections import deque
from dataclasses import replace
from typing import TYPE_CHECKING

from agory.book import Order
from agory.conditions import Trigger, crossed
from agory.models import UNIT, ExchangeError, fixed
from agory.swap import CCY, free_collateral


if TYPE_CHECKING:
    from agory.book import Plan
    from agory.exchange import Exchange
    from agory.models import Instrument


def save(ex: Exchange, item: Trigger) -> None:
    ex.store.put(item.id, item, owner=item.owner, symbol=item.symbol, active=item.state == 'live')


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


def prices(
    ex: Exchange, market: Instrument, side: str, qty: int, threshold: str, price: str
) -> tuple[int, int, int]:
    trigger = fixed(threshold)
    limit = 0 if price == '-1' else fixed(price)
    quote = not limit and side == 'buy'
    market.validate(trigger, market.minimum if quote else qty)
    if limit:
        market.validate(limit, qty)
    trades = ex.trades(market.symbol, limit=1)
    if not trades:
        raise ExchangeError('51000', 'No last price for triggerPx')
    if trades[0].price == trigger:
        raise ExchangeError('51000', 'Expected triggerPx above or below last')
    return trigger, limit, trades[0].price


def _child(ex: Exchange, market: Instrument, parent: Trigger, now: int) -> Order:
    buy = parent.side == 'buy'
    ccy = market.quote if buy else market.base
    quantity = parent.size
    if parent.price:
        available = (
            free_collateral(ex, parent.owner)
            if ccy == CCY
            else ex.balance(parent.owner, ccy).available
        )
        affordable = available * UNIT // parent.price if buy else available
        quantity = min(quantity, affordable - affordable % market.lot)
        if quantity < market.minimum:
            raise ExchangeError('51008', 'Insufficient balance')
    seq = ex.store.sequence + 1
    return Order(
        str(seq),
        parent.owner,
        parent.symbol,
        parent.side,
        parent.price,
        quantity,
        seq,
        now,
        now,
        kind=parent.advanced or ('limit' if parent.price else 'market'),
        budget=quantity if buy and not parent.price else 0,
        tag=parent.tag,
        algo_id=parent.id,
        algo_client=parent.client,
    )


def _place_child(ex: Exchange, market: Instrument, parent: Trigger) -> Plan | None:
    now = ex.store.clock()
    final = replace(parent, updated=now, triggered=now, request='', amendment='')
    db = ex.store.db
    db.execute('SAVEPOINT trigger_child')
    try:
        ex.account(parent.owner)
        order = _child(ex, market, parent, now)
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


def on_trades(ex: Exchange, market: Instrument, trades: Plan) -> None:
    """Inspect each fill in order, including child fills, without recursive matching."""
    if market.swap or not trades.actions:
        return
    fills = deque(action.maker.price for action in trades.actions if action.size)
    while fills:
        price = fills.popleft()
        for oid in crossed(ex.store.db, market.symbol, price):
            item = ex.store.get(Trigger, str(oid))
            if not item or item.state != 'live':
                raise RuntimeError('Invalid live strategy index')
            child = _place_child(ex, market, item)
            if child:
                fills.extend(a.maker.price for a in child.actions if a.size)
