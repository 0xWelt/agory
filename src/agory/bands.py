"""Local index-based price limits shared by market data and order admission."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.models import UNIT, ExchangeError, fmt
from agory.swap_prices import MAX_AGE, IndexTrade


if TYPE_CHECKING:
    from agory.ledger import Ledger
    from agory.models import Instrument

# The simulator uses the BTC-USDT and BTC-USDT-SWAP listing parameters as local
# templates. Quotes are sampled on risk passes. Store changes, never idle heartbeats.
STEP = 200
WINDOW = MAX_AGE // STEP
INITIAL = 600_000
Y = UNIT // 200
Z = UNIT // 100
PATH = '/api/v5/public/price-limit'


@dataclass(frozen=True, slots=True)
class BandQuote:
    slot: int
    twice_basis: int | None
    expiry: int


def _index(ex: Ledger, m: Instrument, now: int) -> IndexTrade | None:
    if not m.enabled or m.quote != 'USDT':
        return None
    value = ex.store.get(IndexTrade, m.symbol.removesuffix('-SWAP') if m.swap else m.symbol)
    return value if value and 0 <= now - value.time <= MAX_AGE else None


def sample(ex: Ledger, m: Instrument, now: int) -> None:
    start = m.continuous_start
    if start is not None and now - start < INITIAL - MAX_AGE:
        return
    index = _index(ex, m, now)
    if not index:
        return
    book = ex.store.book(m.symbol)
    mid = (
        book.asks.prices[0] - book.bids.prices[0] if book.asks.prices and book.bids.prices else None
    )
    last = ex.store.records(BandQuote, symbol=m.symbol, active=True, limit=1)
    expiry = (index.time + MAX_AGE) // STEP
    value = mid - 2 * index.price if mid is not None else None
    slot = now // STEP
    if last:
        previous = last[0]
        if previous.slot > slot or (
            previous.twice_basis == value and (value is None or previous.expiry == expiry)
        ):
            return
    elif value is None:
        return
    ex.store.put(f'{m.symbol}:{slot}', BandQuote(slot, value, expiry), symbol=m.symbol)


def _premium(ex: Ledger, symbol: str, slot: int) -> tuple[int, int]:
    revision = ex.store.sample_sequence(BandQuote, symbol)
    if not revision:
        return 0, 1
    cached = ex.premiums.get(symbol)
    if cached and cached[:2] == (slot, revision):
        return cached[2]
    start = slot - WINDOW + 1
    end = slot + 1
    total = count = 0
    for row in ex.store.records(BandQuote, symbol=symbol, active=True, limit=WINDOW + 1):
        if row.slot > slot:
            continue
        if row.twice_basis is not None:
            duration = max(0, min(end, row.expiry + 1) - max(start, row.slot))
            total += duration * row.twice_basis
            count += duration
        if row.slot <= start:
            break
        end = row.slot
    result = (total, 2 * count or 1)
    # A rolled-back sample may reuse its revision. Ordinary writer commands can
    # still share the committed premium in this slot without decoding the window.
    if symbol not in ex.store.pending_quotes:
        ex.premiums[symbol] = (slot, revision, result)
    return result


def limits(ex: Ledger, m: Instrument, now: int) -> tuple[int, int] | None:
    if m.opening and m.collecting and m.enabled:
        return m.opening.buy, m.opening.sell
    start = m.continuous_start
    initial = start is not None and now - start < INITIAL
    if initial and not m.swap:
        # The local spot template has no initial band. This allows the initial
        # price to form from participant orders without a reference market.
        return None
    index = _index(ex, m, now)
    if not index:
        return None
    px = index.price
    divisor = 1
    if initial:
        upper = px * (UNIT + m.initial_limit)
        lower = px * (UNIT - m.initial_limit)
    else:
        numerator, divisor = _premium(ex, m.symbol, now // STEP)
        px *= divisor
        upper = min(px * (UNIT + Z), max(px * UNIT, px * (UNIT + Y) + numerator * UNIT))
        lower = max(px * (UNIT - Z), min(px * UNIT, px * (UNIT - Y) + numerator * UNIT))
    grid = UNIT * m.tick * divisor
    buy = upper // grid * m.tick
    sell = -(-lower // grid) * m.tick
    return (buy, sell) if buy >= sell > 0 else None


def quote(ex: Ledger, m: Instrument, now: int) -> dict[str, object]:
    band = limits(ex, m, now)
    return {
        'instId': m.symbol,
        'instType': 'SWAP' if m.swap else 'SPOT',
        'ts': str(now),
        'buyLmt': fmt(band[0]) if band else '',
        'sellLmt': fmt(band[1]) if band else '',
        'enabled': band is not None,
    }


def aggressive(ex: Ledger, m: Instrument, side: str, now: int) -> int:
    band = limits(ex, m, now)
    return (band[0] if side == 'buy' else band[1]) if band else 0


def check(ex: Ledger, m: Instrument, side: str, px: int, amend: bool) -> int:
    if not px:
        return px
    band = limits(ex, m, ex.store.clock())
    if not band:
        return px
    buy, sell = band
    accepted = min(px, buy) if side == 'buy' else max(px, sell)
    if px != accepted and not amend:
        raise ExchangeError(
            '51006',
            f'Order price outside price limit (max buy price: {fmt(buy)}, min sell price: {fmt(sell)})',
        )
    return accepted
