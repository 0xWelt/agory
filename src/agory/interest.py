"""Contract and currency open interest from settled sizes and public trades."""

from typing import TYPE_CHECKING, NamedTuple

from agory import exposure
from agory.bars import interval
from agory.codec import decoder
from agory.flows import Flow
from agory.models import UNIT, Trade, fmt
from agory.swap import Position


if TYPE_CHECKING:
    from collections.abc import Iterator

    from agory import Exchange
    from agory.stats import Window


class Reading(NamedTuple):
    time: int
    size: int
    price: int
    turnover: int


def usd(size: int, price: int) -> str:
    if not size:
        return '0'
    return fmt(size * price // UNIT) if price else ''


def intervals(ex: Exchange, window: Window) -> Iterator[tuple[int, int]]:
    """Newest first. Never report history before the instrument was listed."""
    if window.first > window.last:
        return
    (symbol,) = window.symbols
    listed = ex.instrument(symbol).listed
    first = (
        max(window.first, interval(listed, window.period)[0])
        if listed is not None
        else window.first
    )
    start, end = interval(window.last, window.period)
    for _ in range(window.limit):
        if start < first:
            return
        yield start, end
        start, end = interval(start - 1, window.period)


def _quotes(ex: Exchange, symbol: str, end: int) -> Iterator[tuple[int, int, int]]:
    sql = """SELECT t.bucket,t.data,e.payload FROM taker_flow t JOIN events e ON e.seq=t.seq
        WHERE t.symbol=? AND t.bucket<? ORDER BY t.bucket DESC"""
    for bucket, data, payload in ex.store.db.execute(sql, (symbol, end)):
        flow = decoder(Flow).decode(data)
        yield bucket, decoder(Trade).decode(payload).price, flow.sell_quote + flow.buy_quote


def _measure(ex: Exchange, window: Window) -> Iterator[Reading]:
    if not window.limit or window.first > window.last:
        return
    (symbol,) = window.symbols
    legs = {p.key: p.size for p in ex.store.records(Position, symbol=symbol, active=True)}
    oi = sum(max(0, size) for size in legs.values())
    changes = exposure.changes(ex.store.db, symbol, window.first)
    change = next(changes, None)
    quotes = _quotes(ex, symbol, interval(window.last, window.period)[1])
    quote = next(quotes, None)
    for start, end in intervals(ex, window):
        while change and change[0] >= end:
            _, key, _, prior = change
            oi += max(prior, 0) - max(0, legs.get(key, 0))
            if prior:
                legs[key] = prior
            else:
                legs.pop(key, None)
            change = next(changes, None)
        price = quote[1] if quote else 0
        volume = 0
        while quote and quote[0] >= start:
            volume += quote[2]
            quote = next(quotes, None)
        yield Reading(start, oi, price, volume)


def rows(ex: Exchange, window: Window, *, contract: bool) -> list[list[str]]:
    result = []
    for ts, quantity, price, turnover in _measure(ex, window):
        value = usd(quantity, price)
        if contract:
            size = fmt(quantity)
            result.append([str(ts), size, size, value])
        else:
            result.append([str(ts), value, fmt(turnover)])
    return result
