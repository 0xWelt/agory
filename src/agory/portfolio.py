"""Account and positions snapshots are separate from event-driven changes."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agory.ledger import asset_code
from agory.models import ExchangeError, fmt
from agory.private import decode
from agory.streams import PAGE, Frame
from agory.swap_account import ACCOUNT, account_data, last_price, position_row
from agory.trading import account_row


if TYPE_CHECKING:
    from agory.exchange import Exchange


def _period(arg: dict[str, str]) -> int:
    try:
        if 'ccy' in arg:
            asset_code(arg['ccy'])
        extra = decode(arg.get('extraParams', '{}').encode())
    except (ExchangeError, UnicodeError) as exc:
        raise ExchangeError('60013', 'Invalid args') from exc
    if not isinstance(extra, dict) or extra.keys() - {'updateInterval'}:
        raise ExchangeError('60013', 'Invalid args')
    value = extra.get('updateInterval', 5000)
    if type(value) not in (int, str):
        raise ExchangeError('60013', 'Invalid args')
    if str(value) == '0':
        return 0
    if arg['channel'] == 'positions' and str(value) in ('2000', '3000', '4000'):
        return int(value)
    return 5000


def _pages(
    arg: Frame, rows: list[Frame], *, snapshot: bool, account: Frame | None = None
) -> list[Frame]:
    frames = []
    for start in range(0, max(len(rows), 1), PAGE):
        part = rows[start : start + PAGE]
        frame: Frame = {
            'arg': arg,
            'eventType': 'snapshot' if snapshot else 'event_update',
            'data': [dict(account, details=part)] if account is not None else part,
        }
        if snapshot:
            frame.update(curPage=start // PAGE + 1, lastPage=start + PAGE >= len(rows))
        frames.append(frame)
    return frames


def _closed(ex: Exchange, owner: str, old: Frame, now: int) -> Frame:
    last = last_price(ex, old['instId'])
    status = ex.swap_status(old['instId'])
    row = dict(
        old,
        last=fmt(last) if last else '',
        idxPx=fmt(status.index_price) if status.valid else '',
        markPx=fmt(status.mark_price) if status.valid else '',
        notionalUsd='0',
        uplLastPx='0',
        uplRatioLastPx='',
        pos='0',
        closeOrderAlgo=[],
        availPos='',
        avgPx='',
        bePx='',
        margin='',
        imr='',
        mmr='',
        mgnRatio='',
        liqPx='',
        upl='0',
        uplRatio='',
        uTime=str(now),
        tradeId=ex.store.position_trade(owner, old['instId'], old['mgnMode'], old['posSide']),
    )
    history = account_data(ex, owner, ACCOUNT + 'positions-history', {'posId': old['posId']})
    if history:
        row.update(
            {
                k: history[0][k]
                for k in ('pnl', 'fee', 'fundingFee', 'liqPenalty', 'realizedPnl', 'uTime')
            }
        )
    return row


@dataclass(slots=True)
class Portfolio:
    """Coalesce owner events separately from the regular valuation clock."""

    previous: dict[str, Frame] = field(default_factory=dict)
    seen: int = -1
    checked: int = 0
    snapshot_at: int = 0
    period: int = 0

    def read(self, ex: Exchange, owner: str, arg: dict[str, str]) -> list[Frame]:
        now = ex.store.clock()
        seq = ex.store.sequence
        initial = self.seen < 0
        if initial:
            self.period = _period(arg)
        snapshot = initial or (self.period > 0 and now >= self.snapshot_at)
        if not snapshot and (self.seen == seq or now - self.checked < 50):
            return []
        changed = (
            not initial
            and self.seen != seq
            and ex.store.db.execute(
                """SELECT 1 FROM latest WHERE kind IN ('Balance','Position','Trigger')
            AND owner<>'' AND owner=? AND seq>? LIMIT 1""",
                (owner, self.seen),
            ).fetchone()
            is not None
        )
        self.seen = seq
        self.checked = now
        if snapshot:
            self.snapshot_at = now + self.period
        if not snapshot and not changed:
            return []
        if arg['channel'] == 'account':
            return self.account(ex, owner, arg, changed=changed, snapshot=snapshot)
        return self.positions(ex, owner, arg, changed=changed, snapshot=snapshot)

    def account(
        self, ex: Exchange, owner: str, arg: Frame, *, changed: bool, snapshot: bool
    ) -> list[Frame]:
        account = account_row(ex, owner, arg.get('ccy', ''))
        topic = {'channel': 'account', 'uid': owner}
        # A missing local mark can leave equity unknown. It does not mean the
        # wallet has gone to zero or released its frozen collateral.
        current = {
            r['ccy']: r
            for r in account['details']
            if any(r[k] not in ('', '0') for k in ('eq', 'availEq', 'availBal'))
            or (not r['eq'] and r['cashBal'] != '0')
        }
        comparable = {
            ccy: {k: v for k, v in row.items() if k != 'uTime'} for ccy, row in current.items()
        }
        frames = []
        if changed:
            delta = [current[k] for k, row in comparable.items() if self.previous.get(k) != row]
            for ccy in self.previous.keys() - current.keys():
                delta.extend(account_row(ex, owner, ccy)['details'])
            if delta:
                frames.extend(_pages(topic, delta, snapshot=False, account=account))
        self.previous = comparable
        if snapshot:
            frames.extend(_pages(topic, list(current.values()), snapshot=True, account=account))
        return frames

    def positions(
        self, ex: Exchange, owner: str, arg: Frame, *, changed: bool, snapshot: bool
    ) -> list[Frame]:
        topic = {k: v for k, v in arg.items() if k != 'extraParams'}
        topic['uid'] = owner
        positions = ex.positions(owner)
        inst = arg.get('instId')
        family = arg.get('instFamily') if not inst else None
        current = {
            p.id: position_row(ex, p, positions)
            for p in positions
            if (not inst or p.symbol == inst) and (not family or p.symbol == family + '-SWAP')
        }
        frames = []
        if changed:
            delta = [
                _closed(ex, owner, row, ex.store.clock())
                for k, row in self.previous.items()
                if k not in current
            ]
            delta.extend(row for k, row in current.items() if self.previous.get(k) != row)
            if delta:
                frames.extend(_pages(topic, delta, snapshot=False))
        self.previous = current
        if snapshot:
            frames.extend(_pages(topic, list(current.values()), snapshot=True))
        return frames
