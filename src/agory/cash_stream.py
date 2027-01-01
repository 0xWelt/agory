"""Event-driven cash and position updates for the balance_and_position channel."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agory.codec import decoder
from agory.models import Balance, Bill, Fill, fmt
from agory.streams import PAGE, Frame
from agory.swap import CCY, Position


if TYPE_CHECKING:
    from agory.exchange import Exchange

_EVENTS = {
    'transfer': 'transferred',
    'deposit': 'transferred',
    'trade': 'filled',
    'swap_trade': 'filled',
    'liquidation': 'liquidation',
    'funding': 'funding_fee',
    'leverage': 'set_leverage',
    'adjust_margin': 'adjust_margin',
}


def _cash(currency: str, total: int, at: int) -> Frame:
    return {'ccy': currency, 'cashBal': fmt(total), 'uTime': str(at)}


def _leg(p: Position, trade_id: str) -> Frame:
    return {
        'instType': 'SWAP',
        'instId': p.symbol,
        'posId': p.id,
        'tradeId': trade_id,
        'mgnMode': p.mode,
        'posSide': p.pos_side,
        'pos': fmt(p.size if p.pos_side == 'net' else abs(p.size)),
        'avgPx': fmt(p.avg_price) if p.size else '',
        'ccy': CCY,
        'posCcy': '',
        'nonSettleAvgPx': '',
        'settledPnl': '',
        'uTime': str(p.updated),
    }


def _message(
    owner: str, now: int, event: str, cash: list[Frame], legs: list[Frame], fill: Fill | None = None
) -> Frame:
    data: Frame = {'pTime': str(now), 'eventType': event}
    if cash:
        data['balData'] = cash
    if legs:
        data['posData'] = legs
    if fill:
        data['trades'] = [{'instId': fill.symbol, 'tradeId': fill.trade_id}]
    return {'arg': {'channel': 'balance_and_position', 'uid': owner}, 'data': [data]}


def _snapshot(ex: Exchange, owner: str, now: int) -> list[Frame]:
    # Find the last actual cash movement for each remaining currency. An order
    # reservation can be newer but does not change cash or its update time.
    pending = {b.currency: b.total for b in ex.store.records(Balance, owner=owner) if b.total}
    cash = []
    if pending:
        rows = ex.store.db.execute(
            """SELECT e.payload FROM latest l JOIN events e USING(seq)
            WHERE l.kind='Bill' AND l.owner<>'' AND l.owner=? ORDER BY l.seq DESC""",
            (owner,),
        )
        for row in rows:
            bill = decoder(Bill).decode(row[0])
            if bill.currency in pending and bill.available_change + bill.frozen_change:
                cash.append(_cash(bill.currency, pending.pop(bill.currency), bill.time))
                if not pending:
                    break
    legs = [
        _leg(p, ex.store.position_trade(owner, p.symbol, p.mode, p.pos_side))
        for p in ex.positions(owner)
    ]
    return [
        _message(owner, now, 'snapshot', cash[i : i + PAGE], legs[i : i + PAGE])
        for i in range(0, max(1, len(cash), len(legs)), PAGE)
    ]


@dataclass(slots=True)
class _Change:
    """One owner-side posting. Do not attach future balances to an older fill."""

    event: str = ''
    cash: dict[str, Frame] = field(default_factory=dict)
    position: Position | None = None

    def post(self, bill: Bill) -> bool:
        if bill.reason not in _EVENTS:
            return False
        self.event = _EVENTS[bill.reason]
        if bill.available_change + bill.frozen_change:
            self.cash[bill.currency] = _cash(bill.currency, bill.available + bill.frozen, bill.time)
        # Transfers finish here. Margin and funding post the updated position
        # next. An execution ends with the corresponding owner's Fill event.
        return self.event == 'transferred'

    def finish(self, ex: Exchange, owner: str, now: int, seq: int, fill: Fill | None) -> Frame:
        legs = []
        if p := self.position:
            trade_id = (
                fill.trade_id
                if fill
                else ex.store.position_trade(owner, p.symbol, p.mode, p.pos_side, through=seq)
            )
            legs.append(_leg(p, trade_id))
        return _message(owner, now, self.event, list(self.cash.values()), legs, fill)


def cash_updates(ex: Exchange, owner: str, since: int) -> tuple[list[Frame], int]:
    now = ex.store.clock()
    end = ex.store.sequence
    if since < 0:
        return _snapshot(ex, owner, now), end
    rows = ex.store.db.execute(
        """SELECT seq,kind,payload FROM events
        WHERE seq>? AND owner=? AND kind IN ('Bill','Position','Fill') ORDER BY seq""",
        (since, owner),
    )
    frames = []
    change = _Change()
    for seq, kind, payload in rows:
        fill = None
        if kind == 'Bill':
            if not change.post(decoder(Bill).decode(payload)):
                continue
        elif kind == 'Position':
            if not change.event:
                continue
            change.position = decoder(Position).decode(payload)
            if change.event in ('filled', 'liquidation'):
                continue
        else:
            fill = decoder(Fill).decode(payload)
        frames.append(change.finish(ex, owner, now, seq, fill))
        if len(frames) == PAGE:
            return frames, seq
        change = _Change()
    return frames, end
