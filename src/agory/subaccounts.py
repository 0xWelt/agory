"""First-level standard sub-accounts on a shared, self-trade-protected master."""

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory.bars import number
from agory.codec import decoder
from agory.history import nearest_newer
from agory.models import Account, ExchangeError, SubAccount


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory import Exchange
    from agory.identity import Principal


USERS = '/api/v5/users/subaccount/'
CREATE = USERS + 'create-subaccount'
LIST = USERS + 'list'
PERMISSION = USERS + 'set-transfer-out'
WRITE = (CREATE, PERMISSION)
TRADING = '/api/v5/account/subaccount/balances'
FUNDING = '/api/v5/asset/subaccount/balances'
WITHDRAWAL = '/api/v5/account/subaccount/max-withdrawal'
BALANCES = {TRADING: '!subAcct', FUNDING: '!subAcct ccy', WITHDRAWAL: '!subAcct ccy'}
NAME = re.compile('(?=.*[a-zA-Z])[a-zA-Z0-9]{6,20}')
FILTERS = 'enable subAcct after before limit'


def master_only(ex: Exchange, owner: str) -> None:
    if ex.account(owner).master:
        raise ExchangeError('59500', 'Only the API key of the main account has permission.')


def member(ex: Exchange, master: str, name: str) -> str:
    if not name:
        raise ExchangeError('50014', 'Parameter subAcct can not be empty.')
    account = ex.store.get(Account, name)
    if not account or account.master != master:
        raise ExchangeError('59510', 'Sub-account does not exist')
    if not account.enabled:
        raise ExchangeError('59508', f'The sub account of {name} is suspended.')
    return name


def require_bound(ex: Exchange, actor: Principal) -> None:
    master_only(ex, actor.owner)
    if not actor.trade or not actor.ip:
        raise ExchangeError('50120', "This API key doesn't have permission to use this function")


def _basic(link: SubAccount) -> dict[str, str]:
    return {'subAcct': link.name, 'label': link.label, 'uid': link.name, 'ts': str(link.created)}


def create(ex: Exchange, actor: Principal, body: object) -> dict[str, str]:
    require_bound(ex, actor)
    if (
        not isinstance(body, dict)
        or body.keys() - {'subAcct', 'type', 'label'}
        or not all(isinstance(v, str) for v in body.values())
    ):
        raise ExchangeError('51000', 'Invalid sub-account parameters')
    for field in ('type', 'subAcct'):
        if not body.get(field):
            raise ExchangeError('50014', f'Parameter {field} can not be empty.')
    label = body.get('label', '')
    if 'label' in body and (not 6 <= len(label) <= 32 or not label.isprintable()):
        raise ExchangeError('51000', 'Parameter label error')
    if body['type'] != '1' or not NAME.fullmatch(body['subAcct']):
        raise ExchangeError('51000', 'Invalid standard sub-account')
    ex.create_account(body['subAcct'], master=actor.owner, label=label)
    link = ex.store.get(SubAccount, body['subAcct'])
    assert link
    return _basic(link)


def _row(link: SubAccount, *, enabled: bool) -> dict[str, Any]:
    return {
        **_basic(link),
        'type': '1',
        'enable': enabled,
        'mobile': '',
        'gAuth': False,
        'frozenFunc': [],
        'canTransOut': link.transfer_out,
        'subAcctLv': '1',
        'firstLvSubAcct': link.name,
        'ifDma': False,
    }


def listing(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[dict[str, Any]]:
    master_only(ex, owner)
    if p.keys() - set(FILTERS.split()) or p.get('enable', 'true') not in ('true', 'false'):
        raise ExchangeError('51000', 'Invalid sub-account filters')
    if 'subAcct' in p and not NAME.fullmatch(p['subAcct']):
        raise ExchangeError('51000', 'Parameter subAcct error')
    low = min(number(p, 'before', -1), 2**63 - 1)
    high = min(number(p, 'after', 2**63 - 1), 2**63 - 1)
    limit = number(p, 'limit', 100, 100)
    newer = nearest_newer(LIST, p)
    # Status and permission changes replace the latest event. Always page by creation time.
    sql = """SELECT e.payload,l.active,json_extract(e.payload,'$.created') AS created
        FROM latest l JOIN events e USING(seq)
        WHERE l.kind='SubAccount' AND l.owner<>'' AND l.owner=?
        AND json_extract(e.payload,'$.created')>? AND json_extract(e.payload,'$.created')<?"""
    args: list[str | int] = [owner, low, high]
    if 'enable' in p:
        sql += ' AND l.active=?'
        args.append(int(p['enable'] == 'true'))
    if 'subAcct' in p:
        sql += ' AND l.key=?'
        args.append(p['subAcct'])
    sql += ' ORDER BY created,l.key' if newer else ' ORDER BY created DESC,l.key DESC'
    with ex.store.transaction():
        page = ex.store.db.execute(sql + ' LIMIT ?', (*args, limit)).fetchall()
    if newer:
        page.reverse()
    decode = decoder(SubAccount).decode
    return [_row(decode(row['payload']), enabled=bool(row['active'])) for row in page]


def permission(ex: Exchange, owner: str, body: object) -> list[dict[str, Any]]:
    master_only(ex, owner)
    if not isinstance(body, dict) or body.keys() - {'subAcct', 'canTransOut'}:
        raise ExchangeError('51000', 'Invalid transfer permission')
    raw = body.get('subAcct')
    allowed = body.get('canTransOut', True)
    if not raw:
        raise ExchangeError('50014', 'Parameter subAcct can not be empty.')
    if not isinstance(raw, str) or not isinstance(allowed, bool) or raw.count(',') >= 20:
        raise ExchangeError('51000', 'Invalid transfer permission')
    result = []
    with ex.store.transaction(write=True):
        for name in raw.split(','):
            member(ex, owner, name)
            current = ex.store.get(SubAccount, name)
            assert current
            if current.transfer_out != allowed:
                ex.store.put(name, replace(current, transfer_out=allowed), owner=owner)
            result.append({'subAcct': name, 'canTransOut': allowed})
    return result
