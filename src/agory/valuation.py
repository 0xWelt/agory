"""Value the signing account, keeping unavailable marks distinct from zero."""

import json
from typing import TYPE_CHECKING, Any

from agory import funding
from agory.codec import decoder
from agory.models import UNIT, Balance, ExchangeError, fmt
from agory.swap import CCY
from agory.swap_prices import MAX_AGE, IndexTrade, signed_div


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange
    from agory.swap import Position


PATH = funding.ASSET + 'asset-valuation'
CURRENCIES = [
    'BTC',
    'USDT',
    'USD',
    'CNY',
    'JP',
    'KRW',
    'RUB',
    'EUR',
    'VND',
    'IDR',
    'INR',
    'PHP',
    'THB',
    'TRY',
    'AUD',
    'SGD',
    'ARS',
    'SAR',
    'AED',
    'IQD',
]


def _rate(point: IndexTrade | None, now: int) -> int:
    return point.price if point and 0 <= now - point.time <= MAX_AGE else 0


def price(ex: Exchange, ccy: str, now: int) -> int:
    if ccy in (CCY, 'USD'):
        return UNIT
    return _rate(ex.store.get(IndexTrade, ccy + '-' + CCY), now)


def pnl(rows: list[Position]) -> int | None:
    return sum(p.upl for p in rows) if all(p.mark_price for p in rows) else None


def _notionals(ex: Exchange, amounts: dict[str, int], now: int) -> dict[str, int | None]:
    """Keep unrounded quote numerators until the final division."""
    values: dict[str, int | None] = {}
    if len(amounts) <= 3:
        for code, amount in amounts.items():
            rate = price(ex, code, now) if amount else UNIT
            values[code] = amount * rate if rate else None
        return values
    # Restrict the lookup to spot anchors. IndexTrade also stores counterparty pairs.
    symbols = []
    for code, amount in amounts.items():
        if code in (CCY, 'USD') or not amount:
            values[code] = amount * UNIT
        else:
            values[code] = None
            symbols.append(code + '-' + CCY)
    if symbols:
        rows = ex.store.db.execute(
            """SELECT l.key,e.payload FROM latest l JOIN events e USING(seq)
            WHERE l.kind='IndexTrade' AND l.key IN (SELECT value FROM json_each(?))""",
            (json.dumps(symbols),),
        )
        decode = decoder(IndexTrade).decode
        for symbol, payload in rows:
            currency = symbol.partition('-')[0]
            rate = _rate(decode(payload), now)
            if rate:
                values[currency] = amounts[currency] * rate
    return values


def _total(values: dict[str, int | None]) -> int | None:
    total = 0
    for value in values.values():
        if value is None:
            return None
        total += value
    return total


def display_usd(value: int | None) -> str:
    return '' if value is None else fmt(signed_div(value, UNIT))


def dollars(
    ex: Exchange, balances: list[Balance], positions: list[Position], now: int
) -> tuple[str, dict[str, int | None]]:
    """Value all trading currencies even when the caller filters the details."""
    amounts = {b.currency: b.total for b in balances}
    unrealized = pnl(positions)
    if unrealized:
        amounts[CCY] = amounts.get(CCY, 0) + unrealized
    values = _notionals(ex, amounts, now)
    if unrealized is None:
        values[CCY] = None
    return display_usd(_total(values)), values


def _value(ex: Exchange, owner: str, ccy: str, now: int, unrealized: int | None = 0) -> int | None:
    if unrealized is None:
        return None
    amounts = {b.currency: b.total for b in ex.store.records(Balance, owner=owner)}
    amounts[CCY] = amounts.get(CCY, 0) + unrealized
    return convert(ex, amounts, ccy, now)


def convert(ex: Exchange, amounts: dict[str, int], ccy: str, now: int) -> int | None:
    """Value a basket without requiring a local quote for the target itself."""
    native = amounts.get(ccy, 0)
    numerator = _total(_notionals(ex, {k: v for k, v in amounts.items() if k != ccy}, now))
    if numerator is None:
        return None
    if not numerator:
        return native
    divisor = price(ex, ccy, now)
    return signed_div(native * divisor + numerator, divisor) if divisor else None


def query(ex: Exchange, owner: str, path: str, params: Mapping[str, str]) -> list[dict[str, Any]]:
    ccy = params.get('ccy', 'BTC')
    if path != PATH or params.keys() - {'ccy'} or ccy not in CURRENCIES:
        raise ExchangeError('51000', 'Parameter ccy error')
    with ex.store.transaction():
        now = ex.store.clock()
        trading = _value(ex, owner, ccy, now, pnl(ex.positions(owner)))
        funds = _value(ex, funding.wallet(owner), ccy, now)
    return [
        {
            'totalBal': fmt(trading + funds) if trading is not None and funds is not None else '',
            'ts': str(now),
            'details': {
                'funding': fmt(funds) if funds is not None else '',
                'trading': fmt(trading) if trading is not None else '',
                'classic': '0',
                'earn': '0',
            },
        }
    ]
