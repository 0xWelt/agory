"""Daily security fund views over balanced simulated USDT ledger postings."""

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

from agory.bars import number
from agory.codec import decoder
from agory.history import DAY
from agory.ledger import INSURANCE, ISSUER
from agory.models import Bill, ExchangeError, Instrument, Movement, fixed, fmt
from agory.swap import CCY


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from agory.exchange import Exchange
    from agory.models import Receipt


PATH = '/api/v5/public/insurance-fund'
TYPES = ('liquidation_balance_deposit', 'bankruptcy_loss', 'rebalance')
CLOSE = DAY // 3


def movements(ex: Exchange, symbol: str) -> Iterator[tuple[int, str, int]]:
    """Trade and funding references also cover databases from before this view."""
    sql = """SELECT e.payload, source.symbol
             FROM latest l JOIN events e USING(seq)
             LEFT JOIN events source ON source.seq=CAST(json_extract(e.payload,'$.reference') AS INTEGER)
               AND source.kind IN ('Trade', 'FundingEntry','HedgeOffset')
             WHERE l.kind='Bill' AND l.owner=? AND l.owner<>''
             ORDER BY l.seq"""
    for raw, source in ex.store.db.execute(sql, (INSURANCE,)):
        bill = decoder(Bill).decode(raw)
        if bill.currency != CCY:
            continue
        if bill.reason == 'rebalance' and bill.reference == symbol:
            kind = 'rebalance'
        elif source == symbol and bill.reason in ('bankruptcy', 'funding'):
            kind = 'bankruptcy_loss'
        elif source == symbol and bill.reason == 'liquidation':
            kind = 'liquidation_balance_deposit' if bill.available_change > 0 else 'bankruptcy_loss'
        else:
            continue
        yield bill.time, kind, bill.available_change + bill.frozen_change


def rebalance(
    ex: Exchange, symbol: str, amount: str, *, add: bool = True, command_id: str | None = None
) -> Receipt:
    """Internal operator transfer to/from local capital, never a customer API."""
    units = fixed(amount)
    delta = units if add else -units

    def transfer() -> str:
        if not ex.instrument(symbol).swap:
            raise ValueError('Expected a perpetual market')
        if not add and sum(value for _, _, value in movements(ex, symbol)) < units:
            raise ValueError('Insufficient security fund balance for this family')
        ex._post(
            'rebalance', symbol, [Movement(ISSUER, CCY, -delta), Movement(INSURANCE, CCY, delta)]
        )
        return ''

    return ex.store.execute(INSURANCE, command_id, ['rebalance', symbol, delta], transfer)


def _history(ex: Exchange, symbol: str, now: int, p: Mapping[str, str]) -> list[dict[str, str]]:
    after = number(p, 'after', 2**63 - 1)
    before = number(p, 'before', -1)
    limit = number(p, 'limit', 100, 100)
    cutoff = now - 30 * DAY
    days: dict[int, Counter[str]] = defaultdict(Counter)
    balance = 0
    for stamp, kind, delta in movements(ex, symbol):
        # Attribute each movement to the following 08:00 UTC boundary.
        end = (stamp - CLOSE) // DAY * DAY + CLOSE + DAY
        if end <= cutoff:
            balance += delta
        elif end <= now:
            days[end][kind] += delta
    rows = []
    for end, changes in sorted(days.items()):
        # Type and cursor filters must not change the running balance.
        balance += sum(changes.values())
        if before < end < after:
            rows.extend(
                {
                    'ts': str(end),
                    'ccy': CCY,
                    'type': kind,
                    'amt': fmt(amount),
                    'balance': fmt(balance),
                }
                for kind in TYPES
                if (amount := changes[kind]) and (not p.get('type') or p['type'] == kind)
            )
    return sorted(rows, key=lambda r: int(r['ts']), reverse=True)[:limit]


def snapshot(ex: Exchange, p: Mapping[str, str]) -> dict[str, object]:
    if p['instType'] != 'SWAP' or p.get('type', 'rebalance') not in TYPES:
        raise ExchangeError('51000', 'Invalid security fund parameters')
    family = p['instFamily']
    symbol = family + '-SWAP'
    with ex.store.transaction():
        if not (m := ex.store.get(Instrument, symbol)) or not m.swap:
            raise ExchangeError('51014', "Index doesn't exist.")
        return {
            'instType': 'SWAP',
            'instFamily': family,
            'total': fmt(ex.balance(INSURANCE, CCY).total),
            'details': _history(ex, symbol, ex.store.clock(), p),
        }
