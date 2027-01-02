"""Signed funding ledger pages, independent from the trading account bill feed."""

from typing import TYPE_CHECKING

from agory.bars import number
from agory.codec import decoder
from agory.funding import ASSET, CLIENT, wallet
from agory.history import months_ago, nearest_newer
from agory.ledger import asset_code
from agory.models import Bill, ExchangeError, fmt


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange


RECENT = ASSET + 'bills'
HISTORY = RECENT + '-history'
_FIELDS = 'ccy type thirdPartyType clientId after before limit'
PARAMS = {RECENT: _FIELDS, HISTORY: _FIELDS + ' pagingType'}
_START = 1_612_137_600_000  # 2021-02-01 00:00 UTC
_REFRESH = 30_000
_MAX = 2**63 - 1


def _item(bill: Bill, client: str) -> dict[str, str]:
    change = bill.available_change + bill.frozen_change
    return {
        'billId': bill.id,
        'ccy': bill.currency,
        'clientId': client,
        'balChg': fmt(change),
        'bal': fmt(bill.available + bill.frozen),
        'type': '130' if change > 0 else '131',
        'notes': '',
        'ts': str(bill.time),
    }


def _validate(path: str, p: Mapping[str, str]) -> None:
    if p.keys() - set(PARAMS[path].split()):
        raise ExchangeError('51000', 'Invalid bill parameters')
    if p.get('pagingType', '1') not in ('1', '2'):
        raise ExchangeError('51000', 'Parameter pagingType error')
    if p.get('thirdPartyType', '1') not in ('1', '2', '5'):
        raise ExchangeError('51000', 'Parameter thirdPartyType error')
    if 'clientId' in p and not CLIENT.fullmatch(p['clientId']):
        raise ExchangeError('51000', 'Parameter clientId error')
    if 'ccy' in p:
        asset_code(p['ccy'])


def query(ex: Exchange, owner: str, path: str, p: Mapping[str, str]) -> list[dict[str, str]]:
    _validate(path, p)
    limit = number(p, 'limit', 100, 100)
    after = min(_MAX, number(p, 'after', _MAX))
    before = min(_MAX, number(p, 'before', 0))
    kind = number(p, 'type', 0)
    if 'type' in p and kind not in (130, 131):
        return []
    now = ex.store.clock()
    start, end = (
        (_START, now - now % _REFRESH) if path == HISTORY else (months_ago(now, 1), now + 1)
    )
    # Only after switches to IDs. Both the zh and en parameter tables specify ts for before.
    by_id = p.get('pagingType') == '2'
    args: list[str | int] = [
        wallet(owner),
        after if by_id else _MAX,
        min(_MAX, max(before + 1, start)),
        end if by_id else min(after, end),
    ]
    # account_seq seeks the funding wallet. Each reference is the immutable Transfer event sequence.
    sql = """SELECT e.payload, json_extract(t.payload,'$.client') AS client
        FROM latest l JOIN events e ON e.seq=l.seq
        JOIN events t ON t.seq=CAST(json_extract(e.payload,'$.reference') AS INTEGER)
        WHERE l.kind='Bill' AND l.owner<>'' AND l.owner=? AND l.seq<?
        AND t.kind='Transfer' AND json_extract(e.payload,'$.reason')='transfer'
        AND json_extract(e.payload,'$.time')>=? AND json_extract(e.payload,'$.time')<?"""
    if 'ccy' in p:
        sql += " AND json_extract(e.payload,'$.currency')=?"
        args.append(p['ccy'])
    if 'clientId' in p:
        sql += " AND json_extract(t.payload,'$.client')=?"
        args.append(p['clientId'])
    if kind:
        sql += " AND (json_extract(e.payload,'$.available_change')>0)=?"
        args.append(int(kind == 130))
    newer = nearest_newer(path, p)
    sql += ' ORDER BY l.seq ' + ('ASC' if newer else 'DESC') + ' LIMIT ?'
    with ex.store.transaction():
        rows = ex.store.db.execute(sql, (*args, limit)).fetchall()
    if newer:
        rows.reverse()
    decode = decoder(Bill).decode
    return [_item(decode(row['payload']), row['client']) for row in rows]
