"""Position alerts for local accounts using the default OKX liquidation gear."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agory.models import UNIT, fmt
from agory.streams import PAGE, Frame
from agory.swap import CCY


if TYPE_CHECKING:
    from agory.exchange import Exchange
    from agory.swap import Position


GEAR = '-1'
HOUR = 3_600_000
THRESHOLD = 3 * UNIT


def _warning(p: Position, now: int) -> dict[str, str]:
    return {
        'instType': 'SWAP',
        'mgnMode': p.mode,
        'instId': p.symbol,
        'posId': p.id,
        'posSide': p.pos_side,
        'pos': fmt(p.size if p.pos_side == 'net' else abs(p.size)),
        'posCcy': '',
        'ccy': CCY,
        'lever': str(p.leverage),
        'markPx': fmt(p.mark_price),
        'mgnRatio': fmt(p.margin_ratio),
        'cTime': str(p.opened),
        'uTime': str(p.updated),
        'pTime': str(now),
    }


@dataclass(slots=True)
class Warnings:
    """Keep the hourly throttle per open position on a single subscription."""

    sent: dict[tuple[str, int], int] = field(default_factory=dict)
    sequence: int = -1
    due: int = 0

    def read(self, ex: Exchange, owner: str, arg: dict[str, str]) -> list[Frame]:
        now = ex.store.clock()
        if ex.store.sequence == self.sequence and (not self.due or now < self.due):
            return []
        positions = ex.positions(owner)
        # A missing leg price invalidates the whole shared cross ratio, even when
        # the caller filters by a different symbol.
        stale = any(p.mode == 'cross' and not p.mark_price for p in positions)
        symbol = arg.get('instId')
        if not symbol and arg.get('instFamily'):
            symbol = arg['instFamily'] + '-SWAP'
        keep = {}
        updates = []
        for p in positions:
            if symbol and p.symbol != symbol:
                continue
            key = (p.id, p.opened)
            last = self.sent.get(key)
            if last is not None and now < last + HOUR:
                keep[key] = last
                continue
            if not p.mark_price or (p.mode == 'cross' and stale):
                continue
            if p.margin_ratio <= THRESHOLD:
                keep[key] = now
                updates.append(_warning(p, now))
        self.sequence = ex.store.sequence
        self.sent = keep
        self.due = min(keep.values()) + HOUR if keep else 0
        return [
            {'arg': dict(arg, uid=owner), 'data': updates[i : i + PAGE]}
            for i in range(0, len(updates), PAGE)
        ]
