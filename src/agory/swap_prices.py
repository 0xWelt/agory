"""Journaled internal spot reference and bounded perpetual premium."""

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agory.models import UNIT, Instrument


if TYPE_CHECKING:
    from agory.book import Order
    from agory.ledger import Ledger
    from agory.models import Trade

MAX_AGE = 60_000
MAX_BASIS = UNIT // 50
MAX_RATE = UNIT // 1000
RATE = UNIT // 10000


@dataclass(frozen=True, slots=True)
class PricePoint:
    time: int
    price: int
    basis: int = 0


@dataclass(frozen=True, slots=True)
class IndexTrade:
    price: int
    time: int
    buyer: str
    seller: str
    order_id: str = ''


@dataclass(frozen=True, slots=True)
class Candidate:
    price: int
    time: int
    order_id: str


@dataclass(frozen=True, slots=True)
class Premium:
    basis: int
    time: int
    order_id: str


def bounded(value: int, cap: int) -> int:
    return min(cap, max(-cap, value))


def signed_div(value: int, denominator: int) -> int:
    return (1 if value >= 0 else -1) * (abs(value) // denominator)


def observe(ex: Ledger, market: Instrument, maker: Order, taker: Order, trade: Trade) -> None:
    if trade.rpi or market.quote != 'USDT' or maker.main_uid == taker.main_uid or taker.liquidation:
        return
    buyer, seller = (taker, maker) if taker.buying else (maker, taker)
    pair = ':'.join((market.symbol, *sorted((buyer.main_uid, seller.main_uid))))
    previous = ex.store.get(IndexTrade, pair)
    if (
        previous
        and trade.time - previous.time <= MAX_AGE
        and (buyer.main_uid, seller.main_uid) == (previous.seller, previous.buyer)
    ):
        return
    record = IndexTrade(trade.price, trade.time, buyer.main_uid, seller.main_uid, taker.id)
    ex.store.put(pair, record, symbol=market.symbol)
    if market.swap:
        update_premium(ex, market.symbol, record)
        return
    anchor = ex.store.get(IndexTrade, market.symbol)
    if anchor and (record.time < anchor.time or record.order_id == anchor.order_id):
        return
    # Smooth ordinary moves with equal weight on the prior index and new print.
    # A jump over 10% needs a second
    # independent taker order within 3% of the candidate in the next minute.
    if anchor and abs(anchor.price - record.price) * 10 > anchor.price:
        candidate = ex.store.get(Candidate, market.symbol)
        if (
            not candidate
            or not candidate.price
            or not 0 <= record.time - candidate.time <= MAX_AGE
            or abs(candidate.price - record.price) * 100 > 3 * candidate.price
        ):
            ex.store.put(
                market.symbol,
                Candidate(record.price, record.time, record.order_id),
                symbol=market.symbol,
            )
            return
        if candidate.order_id == record.order_id:
            return
        record = replace(record, price=(candidate.price + record.price) // 2)
    elif anchor:
        record = replace(record, price=(anchor.price + record.price) // 2)
    if ex.store.get(Candidate, market.symbol):
        ex.store.put(market.symbol, Candidate(0, 0, ''), symbol=market.symbol)
    ex.store.put(market.symbol, record, symbol=market.symbol)
    symbol = market.symbol + '-SWAP'
    if ex.store.get(Instrument, symbol):
        record_price(ex, market.symbol, record.time, record.price)
        mark, _, basis = prices(ex, symbol, record.price, record.time, 0)
        record_price(ex, symbol, record.time, mark, basis)


def record_price(ex: Ledger, symbol: str, time: int, price: int, basis: int = 0) -> None:
    ex.store.put(str(ex.store.sequence + 1), PricePoint(time, price, basis), symbol=symbol)


def update_premium(ex: Ledger, symbol: str, trade: IndexTrade) -> None:
    spot = ex.store.get(IndexTrade, symbol.removesuffix('-SWAP'))
    if not spot or not 0 <= trade.time - spot.time <= MAX_AGE:
        return
    previous = ex.store.get(Premium, symbol)
    if previous and previous.order_id == trade.order_id:
        return
    prior = previous.basis if previous and 0 <= trade.time - previous.time <= MAX_AGE else 0
    sample = bounded(signed_div((trade.price - spot.price) * UNIT, spot.price), MAX_BASIS)
    # One EMA update per aggressive order, regardless of the number of fills.
    ex.store.put(
        symbol,
        Premium(signed_div(3 * prior + sample, 4), trade.time, trade.order_id),
        symbol=symbol,
    )
    mark, _, basis = prices(ex, symbol, spot.price, trade.time, 0)
    record_price(ex, symbol, trade.time, mark, basis)


def prices(ex: Ledger, symbol: str, price: int, now: int, interest: int) -> tuple[int, int, int]:
    premium = ex.store.get(Premium, symbol)
    basis = premium.basis if price and premium and 0 <= now - premium.time <= MAX_AGE else 0
    mark = price + signed_div(price * basis, UNIT)
    return mark, bounded(interest + signed_div(basis, 8), MAX_RATE), basis
