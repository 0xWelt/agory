"""Exchange-clock TWAP slicing. Only duly submitted IOC orders affect balances."""

import secrets
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory import bands
from agory.book import Order
from agory.conditions import Slices, Trigger
from agory.models import UNIT, ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.models import Instrument

KIND = 'twap'
FIELDS = 'pxVar pxSpread szLimit pxLimit timeInterval'
_ALLOWED = set(
    ('instId tdMode side posSide ordType sz tag algoClOrdId tradeQuoteCcy ' + FIELDS).split()
)


def _ratio() -> int:
    """Sample 50% through 100%, inclusive, in basis points."""
    return 5000 + secrets.randbelow(5001)


def _parameters(market: Instrument, p: dict[str, Any], qty: int, now: int) -> Slices:
    if p.keys() - _ALLOWED or ('pxVar' in p) == ('pxSpread' in p):
        raise ExchangeError('51000', 'Expected either pxVar or pxSpread')
    variable = fixed(p.get('pxVar', '0'), zero=True)
    if 'pxVar' in p and not UNIT // 10000 <= variable <= UNIT // 100:
        raise ExchangeError('51270', 'Time-weighted price variance out of range')
    spread = fixed(p.get('pxSpread', '0'), zero=True)
    limit = fixed(p.get('pxLimit', ''), zero=True)
    average = fixed(p.get('szLimit', ''))
    market.validate(limit or market.tick, qty)
    market.validate(market.tick, average)
    if qty <= average:
        raise ExchangeError('51274', 'Total quantity must exceed the single order limit')
    raw = p.get('timeInterval', '')
    if (
        not raw.isascii()
        or not raw.isdecimal()
        or len(raw) > 16
        or not 0 < int(raw) < (2**63 - 1 - now) // 1000
    ):
        raise ExchangeError('51269', 'Invalid time-weighted order interval')
    if qty < 2 * market.minimum:
        raise ExchangeError('51264', 'Cannot split the total into valid order sizes')
    return Slices(variable, spread, average, limit, int(raw), now)


def place(
    ex: Exchange,
    owner: str,
    market: Instrument,
    p: dict[str, Any],
    position: str,
    leverage: int | str,
) -> Trigger:
    now = ex.store.clock()
    qty = fixed(p.get('sz', ''))
    settings = _parameters(market, p, qty, now)
    trades = ex.trades(market.symbol, limit=1)
    return Trigger(
        str(ex.store.sequence + 1),
        owner,
        market.symbol,
        p['side'],
        qty,
        0,
        0,
        trades[0].price if trades else 0,
        False,
        now,
        now,
        client=p.get('algoClOrdId', ''),
        tag=p.get('tag', ''),
        kind=KIND,
        mode=p['tdMode'],
        pos_side=position,
        leverage=leverage,
        slices=settings,
    )


def fields(slices: Slices) -> dict[str, str]:
    return {
        'pxVar': fmt(slices.variable) if slices.variable else '',
        'pxSpread': '' if slices.variable else fmt(slices.spread),
        'pxLimit': fmt(slices.limit),
        'timeInterval': str(slices.interval),
        'szLimit': fmt(slices.average),
        'triggerPx': '',
        'triggerPxType': '',
        'ordPx': '',
        'tgtCcy': '',
        'actualSz': fmt(slices.filled) if slices.filled else '',
        'actualPx': fmt(slices.value * UNIT // slices.filled) if slices.filled else '',
    }


def _limit(s: Slices, bid: bool, price: int, tick: int) -> int:
    # Round the unbounded instruction to the nearest tick once, then
    # respect the user's limit on the unfavorable side.
    change = s.variable * price if s.variable else s.spread * UNIT
    raw = price * UNIT + (change if bid else -change)
    px = (raw + tick * UNIT // 2) // (tick * UNIT) * tick
    if not s.limit:
        return px
    return min(px, s.limit) if bid else max(px, s.limit)


def _size(s: Slices, depth: int, remaining: int, m: Instrument) -> int:
    if depth < m.minimum:
        return 0
    raw = depth * _ratio() // 10000
    if raw > s.average:
        raw = s.average * _ratio() // 10000
    size = min(remaining, max(m.minimum, raw - raw % m.lot))
    if 0 < remaining - size < m.minimum:
        if remaining <= min(depth, s.average):
            return remaining
        size = remaining - m.minimum
    return size if size >= m.minimum else 0


def _offer(
    ex: Exchange, market: Instrument, parent: Trigger, s: Slices, now: int
) -> tuple[int, int]:
    book = ex.store.book(market.symbol)
    buying = parent.side == 'buy'
    same, other = (book.bids, book.asks) if buying else (book.asks, book.bids)
    if not same.prices or not other.prices:
        return 0, 0
    px = _limit(s, buying, abs(same.prices[0]), market.tick)
    boundary = bands.aggressive(ex, market, parent.side, now)
    if boundary:
        px = min(px, boundary) if buying else max(px, boundary)
    total = 0
    for level in other.prices:
        if level > px if buying else -level < px:
            break
        total += other.levels[level].size
    return px, _size(s, total, parent.size - s.filled, market)


def _slice(ex: Exchange, market: Instrument, parent: Trigger, px: int, qty: int, now: int) -> Order:
    account = ex.account(parent.owner)
    if market.swap:
        account.require_futures()
    seq = ex.store.sequence + 1
    child = Order(
        str(seq),
        parent.owner,
        market.symbol,
        parent.side,
        px,
        qty,
        seq,
        now,
        now,
        kind='ioc',
        tag=parent.tag,
        mode=parent.mode,
        pos_side=parent.pos_side or 'net',
        source='13',
        algo_id=parent.id,
        algo_client=parent.client,
        stp=account.stp_mode,
        master=account.master,
        quote_fee=parent.side == 'buy' and account.fee_type == '1',
    )
    ex._submit(market, child)
    return ex.get_order(parent.owner, child.id)


def _advance(ex: Exchange, order: Trigger, now: int) -> Trigger:
    s = order.slices
    assert s
    market = ex.instrument(order.symbol)
    latest = ex.trades(order.symbol, limit=1)
    if (
        latest
        and s.limit
        and (latest[0].price > s.limit if order.side == 'buy' else latest[0].price < s.limit)
    ):
        return replace(order, state='pause')
    px, size = _offer(ex, market, order, s, now)
    if not px or not size:
        return replace(order, state='live')
    child = _slice(ex, market, order, px, size, now)
    s = replace(s, filled=s.filled + child.filled, value=s.value + child.value, count=s.count + 1)
    state = 'effective' if s.filled == order.size else 'live'
    return replace(order, slices=s, state=state, child=child.id)


def _run_one(ex: Exchange, order: Trigger, now: int) -> None:
    db = ex.store.db
    db.execute('SAVEPOINT twap_slice')
    try:
        updated = _advance(ex, order, now)
    except ExchangeError as error:
        db.execute('ROLLBACK TO twap_slice')
        updated = replace(order, state='order_failed', failure=error.code)
    finally:
        if db.in_transaction:
            db.execute('RELEASE twap_slice')
    settings = updated.slices
    assert settings
    due = min(2**63 - 1, now + settings.interval * 1000 * _ratio() // 10000)
    if order == updated:
        # Idle intervals only advance the scheduler. Avoid an unbounded
        # stream of unchanged private events while there is no liquidity.
        db.execute('UPDATE timed SET due=? WHERE id=?', (due, order.id))
        return
    current = replace(updated, updated=now, slices=replace(settings, due=due))
    ex.store.put(order.id, current, owner=order.owner, symbol=order.symbol, active=current.active)


def run(ex: Exchange, now: int) -> int | None:
    db = ex.store.db
    ready = db.execute(
        'SELECT id FROM timed WHERE due<=? ORDER BY due,id LIMIT 128', (now,)
    ).fetchall()
    for (oid,) in ready:
        current = ex.store.get(Trigger, str(oid))
        if current and current.active:
            _run_one(ex, current, now)
    return db.execute('SELECT min(due) FROM timed').fetchone()[0]
