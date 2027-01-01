"""Time buckets and numeric paging shared by local market views."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agory.history import DAY, months_ago
from agory.models import ExchangeError


if TYPE_CHECKING:
    from collections.abc import Mapping

OFFSET = DAY // 3
SHORT = {
    '1s': 1000,
    '1m': 60000,
    '3m': 180000,
    '5m': 300000,
    '15m': 900000,
    '30m': 1800000,
    '1H': 3600000,
    '2H': 7200000,
    '4H': 14400000,
}
LONG = {
    '6H': DAY // 4,
    '12H': DAY // 2,
    '1D': DAY,
    '2D': 2 * DAY,
    '3D': 3 * DAY,
    '5D': 5 * DAY,
    '1W': 7 * DAY,
}


def number(p: Mapping[str, str], key: str, default: int, maximum: int | None = None) -> int:
    if key not in p:
        return default
    raw = p[key]
    if not (len(raw) <= 20 and raw.isascii() and raw.isdecimal()):
        raise ExchangeError('51000', f'Invalid {key}')
    n = int(raw)
    if maximum is not None and not 1 <= n <= maximum:
        raise ExchangeError('51000', f'Invalid {key}')
    return n


def interval(ts: int, bar: str) -> tuple[int, int]:
    if bar in SHORT:
        return ts - ts % SHORT[bar], ts - ts % SHORT[bar] + SHORT[bar]
    unit = bar.removesuffix('utc')
    shift = OFFSET if unit == bar else 0
    if unit in LONG:
        # Epoch was Thursday. Week bars start on Monday.
        anchor = 4 * DAY if unit == '1W' else 0
        start = ts - (ts + shift - anchor) % LONG[unit]
        return start, start + LONG[unit]
    if unit not in ('1M', '3M'):
        raise ExchangeError('51000', 'Invalid bar')
    dt = datetime.fromtimestamp((ts + shift) // 1000, UTC)
    months = int(unit[0])
    month = dt.month - 1 - (dt.month - 1) % months

    def boundary(index: int) -> int:
        return (
            int(datetime(dt.year + index // 12, index % 12 + 1, 1, tzinfo=UTC).timestamp()) * 1000
            - shift
        )

    return boundary(month), boundary(month + months)


def recent_start(now: int, bar: str) -> int:
    """Start of the oldest bar in a 1,440-interval rolling window."""
    start, end = interval(now, bar)
    unit = bar.removesuffix('utc')
    if unit in ('1M', '3M'):
        shift = OFFSET if unit == bar else 0
        return months_ago(start + shift, 1439 * int(unit[0])) - shift
    return start - 1439 * (end - start)
