"""Value the signing account, keeping unavailable marks distinct from zero."""

from typing import TYPE_CHECKING, Any

from agory import funding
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


def price(ex: Exchange, ccy: str, now: int) -> int:
    if ccy in (CCY, 'USD'):
        return UNIT
    point = ex.store.get(IndexTrade, ccy + '-' + CCY)
    return point.price if point and 0 <= now - point.time <= MAX_AGE else 0


def pnl(rows: list[Position]) -> int | None:
    return sum(p.upl for p in rows) if all(p.mark_price for p in rows) else None


def _value(ex: Exchange, owner: str, ccy: str, now: int, unrealized: int | None = 0) -> int | None:
    if unrealized is None:
        return None
    amounts = {b.currency: b.total for b in ex.store.records(Balance, owner=owner)}
    amounts[CCY] = amounts.get(CCY, 0) + unrealized
    # No conversion is necessary for the valuation currency itself.
    native = amounts.pop(ccy, 0)
    numerator = 0
    for code, amount in amounts.items():
        if amount:
            rate = price(ex, code, now)
            if not rate:
                return None
            numerator += amount * rate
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
