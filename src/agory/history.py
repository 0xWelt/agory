"""UTC visibility windows and paging rules shared by the v5 projections."""

from calendar import monthrange
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agory.bars import DAY


if TYPE_CHECKING:
    from collections.abc import Mapping


_ORDERS = '!instType instFamily instId ordType state category after before begin end limit'
_FILLS = 'instType instFamily instId ordId subType after before begin end limit'
_BILLS = 'instType instId ccy mgnMode ctType type subType after before begin end limit'
HISTORY_PARAMS = {
    'orders-pending': 'instType instFamily instId ordType state after before limit',
    'orders-history': _ORDERS,
    'orders-history-archive': _ORDERS,
    'fills': _FILLS,
    'fills-history': '!' + _FILLS,
    'bills': _BILLS,
    'bills-archive': _BILLS,
}


def months_ago(now: int, months: int = 3) -> int:
    """Subtract calendar months, clamping the day at a short month end."""
    dt = datetime.fromtimestamp(now // 1000, UTC)
    year, month = divmod(dt.year * 12 + dt.month - 1 - months, 12)
    day = min(dt.day, monthrange(year, month + 1)[1])
    return int(dt.replace(year=year, month=month + 1, day=day).timestamp()) * 1000 + now % 1000


def cutoff(name: str, now: int) -> int:
    if name == 'orders-pending':
        return 0
    if name in ('orders-history', 'bills'):
        return now - 7 * DAY
    if name == 'fills':
        return now - 3 * DAY
    return months_ago(now)


def nearest_newer(name: str, p: Mapping[str, str]) -> bool:
    """OKX pagination examples give cursors precedence over timestamp filters."""
    if 'after' in p:
        return False
    if 'before' in p:
        return True
    return 'begin' in p and 'end' not in p and not name.startswith('fills')
