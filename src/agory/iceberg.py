"""Smart iceberg quotes are children of one target, never independent targets."""

from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory import bands, rsi
from agory.book import Order
from agory.conditions import Ice, Signal, Trigger
from agory.models import UNIT, ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from agory.book import OrderBook
    from agory.exchange import Exchange
    from agory.models import Instrument

KIND = 'smart_iceberg'
FIELDS = 'szLimit pxLimit lmtOrderNumber aggressiveness triggerParams'
START = 'triggerAction triggerStrategy triggerPx ' + rsi.PARAMS
PREFERENCES = ('conservative', 'mid', 'radical')
_ALLOWED = set(
    ('instId tdMode side posSide ordType sz tag algoClOrdId tradeQuoteCcy ' + FIELDS).split()
)


def _start(raw: object) -> tuple[str, int, Signal | None]:
    if raw == []:
        return '', 0, None
    if not isinstance(raw, list) or len(raw) != 1 or not isinstance(raw[0], dict):
        raise ExchangeError('51000', 'Expected one start condition')
    entry = raw[0]
    if (
        entry.get('triggerAction') != 'start'
        or entry.keys() - set(START.split())
        or not all(isinstance(value, str) for value in entry.values())
    ):
        raise ExchangeError('51000', 'Invalid triggerParams')
    strategy = entry.get('triggerStrategy')
    if strategy == 'rsi':
        return strategy, 0, rsi.parse(entry)
    if entry.keys() & set(rsi.PARAMS.split()):
        raise ExchangeError('51000', 'Unexpected RSI arguments')
    if strategy == 'price':
        return strategy, fixed(entry.get('triggerPx', '')), None
    if strategy != 'instant' or 'triggerPx' in entry:
        raise ExchangeError('51000', 'Invalid start condition')
    return strategy, 0, None


def place(
    ex: Exchange,
    owner: str,
    market: Instrument,
    p: dict[str, Any],
    position: str,
    leverage: int | str,
) -> Trigger:
    if p.keys() - _ALLOWED or p.get('aggressiveness') not in PREFERENCES:
        raise ExchangeError('51000', 'Invalid smart iceberg parameters')
    if p.get('lmtOrderNumber') not in ('1', '2', '3', '4', '5'):
        raise ExchangeError('51000', 'Expected one to five visible orders')
    total = fixed(p.get('sz', ''))
    amount = fixed(p.get('szLimit', ''))
    limit = fixed(p['pxLimit']) if 'pxLimit' in p else 0
    start, threshold, signal = _start(p.get('triggerParams', []))
    market.validate(limit or market.tick, total)
    market.validate(threshold or market.tick, amount)
    if total >= 1000 * amount or amount > total:
        raise ExchangeError('51255', 'Invalid iceberg amount per execution')
    latest = ex.trades(market.symbol, limit=1)
    last = latest[0].price if latest else 0
    if threshold and not last:
        raise ExchangeError('51000', 'No reference for triggerPx')
    now = ex.store.clock()
    ice = Ice(
        amount,
        limit,
        int(p['lmtOrderNumber']),
        p['aggressiveness'],
        start,
        signal is None and (not threshold or last == threshold),
        signal=signal,
    )
    return Trigger(
        str(ex.store.sequence + 1),
        owner,
        market.symbol,
        p['side'],
        total,
        threshold,
        0,
        last,
        threshold > last,
        now,
        now,
        client=p.get('algoClOrdId', ''),
        tag=p.get('tag', ''),
        mode=p['tdMode'],
        pos_side=position,
        leverage=leverage,
        kind=KIND,
        ice=ice,
        triggered=now if threshold and ice.started else 0,
    )


def fields(order: Trigger, *, listing: bool = False) -> dict[str, Any]:
    ice = order.ice
    assert ice
    data: dict[str, Any] = {
        'szLimit': fmt(ice.amount),
        'pxLimit': fmt(ice.limit) if ice.limit else '',
        'actualSz': fmt(ice.filled) if ice.filled else '',
        'actualPx': fmt(ice.value * UNIT // ice.filled) if ice.filled else '',
        'triggerPx': fmt(order.threshold) if order.threshold else '',
        'triggerPxType': '',
        'ordPx': '',
        'tgtCcy': '',
    }
    if listing:
        start = {'triggerAction': 'start', 'triggerStrategy': ice.start}
        if ice.signal:
            start.update(
                triggerCond=ice.signal.condition,
                timeframe=ice.signal.frame,
                thold=str(ice.signal.threshold),
                timePeriod='14',
            )
        if order.threshold:
            start['triggerPx'] = fmt(order.threshold)
        data.update(
            lmtOrderNumber=str(ice.visible),
            aggressiveness=ice.preference,
            triggerParams=[start] if ice.start else [],
        )
    return data


def _save(ex: Exchange, parent: Trigger) -> None:
    ex.store.put(parent.id, parent, owner=parent.owner, symbol=parent.symbol, active=parent.active)


def on_child(ex: Exchange, order: Order) -> None:
    parent = ex.store.get(Trigger, order.algo_id)
    if not parent or not parent.ice or parent.state != 'live':
        return
    ice = parent.ice
    previous = ex.store.get(Order, order.id)
    active = ice.children
    if not previous:
        active = (*active, order.id)
    if not order.active:
        active = tuple(k for k in active if k != order.id)
    filled = ice.filled + order.filled - (previous.filled if previous else 0)
    value = ice.value + order.value - (previous.value if previous else 0)
    # A cancellation while executing a preplanned sweep cannot recursively
    # cancel other makers. Stop on the next writer pass before replenishment.
    stopping = ice.stopping or (order.state == 'canceled' and order.reason != 'system')
    updated = replace(
        ice,
        children=active,
        stopping=stopping,
        filled=filled,
        value=value,
        count=ice.count + int(not previous),
    )
    state = 'effective' if filled == parent.size else parent.state
    _save(
        ex,
        replace(
            parent,
            ice=updated,
            state=state,
            child=parent.child if previous else order.id,
            updated=order.updated,
        ),
    )


def stop(ex: Exchange, parent: Trigger, reason: str = 'user') -> None:
    ice = parent.ice
    assert ice
    # Retire the parent first so releasing multiple reservations cannot re-arm it.
    _save(ex, replace(parent, ice=replace(ice, children=())))
    for key in ice.children:
        ex._cancel(ex.get_order(parent.owner, key), reason)


def _levels(book: OrderBook, buy: bool, ice: Ice, tick: int) -> list[int]:
    bids, asks = book.bids, book.asks
    same, other = (bids, asks) if buy else (asks, bids)
    resting = []
    for level in same.prices:
        # Never chase a quote that only this strategy is supplying.
        if any(key not in ice.children for key in same.levels[level].orders):
            resting.append(abs(level))
        if len(resting) == ice.visible:
            break
    if ice.preference == 'conservative' or not other.prices:
        return resting
    opposite = abs(other.prices[0])
    if not resting:
        return [opposite] if ice.preference == 'radical' else []
    middle = (resting[0] + opposite + (0 if buy else tick)) // (2 * tick) * tick
    prices = [middle, *resting]
    if ice.preference == 'radical':
        prices.insert(0, opposite)
    return prices[: ice.visible]


def _prices(ex: Exchange, m: Instrument, p: Trigger, ice: Ice, now: int) -> list[int]:
    buy = p.side == 'buy'
    boundary = bands.aggressive(ex, m, p.side, now)
    limit = ice.limit or boundary
    if boundary and ice.limit:
        limit = min(boundary, ice.limit) if buy else max(boundary, ice.limit)
    prices = _levels(ex.store.book(p.symbol), buy, ice, m.tick)
    if limit:
        prices = [min(v, limit) if buy else max(v, limit) for v in prices]
    return prices


def _submit(ex: Exchange, market: Instrument, p: Trigger, qty: int, px: int, now: int) -> None:
    account = ex.account(p.owner)
    if market.swap:
        account.require_futures()
    seq = ex.store.sequence + 1
    child = Order(
        str(seq),
        p.owner,
        p.symbol,
        p.side,
        px,
        qty,
        seq,
        now,
        now,
        mode=p.mode,
        pos_side=p.pos_side or 'net',
        tag=p.tag,
        algo_id=p.id,
        algo_client=p.client,
        source='13',
        stp=account.stp_mode,
        master=account.master,
        quote_fee=p.side == 'buy' and account.fee_type == '1',
    )
    ex._submit(market, child)


def _refresh(ex: Exchange, p: Trigger, now: int) -> None:
    ice = p.ice
    assert ice
    market = ex.instrument(p.symbol)
    latest = ex.trades(p.symbol, limit=1)
    if (
        latest
        and ice.limit
        and (latest[0].price > ice.limit if p.side == 'buy' else latest[0].price < ice.limit)
    ):
        if p.state != 'pause':
            stop(ex, replace(p, state='pause', updated=now), 'price_limit')
        return
    if p.state == 'pause':
        p = replace(p, state='live', updated=now)
        _save(ex, p)
    _balance(ex, p, market, ice, now)


def _balance(ex: Exchange, p: Trigger, market: Instrument, ice: Ice, now: int) -> None:
    targets = _prices(ex, market, p, ice, now)
    missing = Counter(targets)
    left = p.size - ice.filled
    # A partially filled quote can still execute below minSz, but replacing
    # it with a new order for the same remainder would fail validation.
    replaceable = []
    for key in ice.children:
        order = ex.get_order(p.owner, key)
        if missing[order.price]:
            missing[order.price] -= 1
            left -= order.remaining
        else:
            replaceable.append(order)
    if 0 < left < market.minimum:
        if not ice.children:
            market.validate(market.tick, left)
        return
    for order in replaceable:
        ex._cancel(order, 'system')
    for px in missing.elements():
        if left < market.minimum:
            break
        amount = min(ice.amount, left)
        if 0 < left - amount < ice.amount:
            amount = left
        _submit(ex, market, p, amount, px, now)
        latest = ex.store.get(Trigger, p.id)
        if not latest or not latest.active or (latest.ice and latest.ice.stopping):
            break
        left -= amount


def run(ex: Exchange, now: int) -> None:
    rsi.activate(ex, now)
    db = ex.store.db
    for (oid,) in db.execute('SELECT id FROM iceberg_quotes ORDER BY id').fetchall():
        parent = ex.store.get(Trigger, str(oid))
        if not parent or not parent.active:
            continue
        if parent.ice and parent.ice.stopping:
            stop(ex, replace(parent, state='canceled', updated=now), 'system')
            continue
        db.execute('SAVEPOINT iceberg')
        try:
            _refresh(ex, parent, now)
        except ExchangeError as error:
            db.execute('ROLLBACK TO iceberg')
            stop(
                ex, replace(parent, state='order_failed', failure=error.code, updated=now), 'system'
            )
        finally:
            if db.in_transaction:
                db.execute('RELEASE iceberg')
