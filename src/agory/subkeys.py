"""Sub-account key lifecycle, separate from replayable exchange events."""

import re
import string
from typing import TYPE_CHECKING

from agory import ip_binding, subaccounts
from agory.models import ExchangeError


if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Mapping

    from agory import Exchange
    from agory.identity import Identity, Principal


APIKEY = subaccounts.USERS + 'apikey'
MODIFY = subaccounts.USERS + 'modify-apikey'
DELETE = subaccounts.USERS + 'delete-apikey'
BODIES = {
    APIKEY: ('subAcct label passphrase perm ip', 'subAcct label passphrase'),
    MODIFY: ('subAcct apiKey label perm ip', 'subAcct apiKey'),
    DELETE: ('subAcct apiKey', 'subAcct apiKey'),
}
WRITE = tuple(BODIES)
PERMISSIONS = ('read_only', 'trade', 'read_only,trade', 'trade,read_only')
LABEL = re.compile('[A-Za-z0-9]{1,50}')
_COLUMNS = 'SELECT key,label,trade,ip,created FROM api_keys WHERE owner=?'


def _metadata(key: sqlite3.Row) -> dict[str, str]:
    return {
        'apiKey': key['key'],
        'label': key['label'],
        'perm': 'read_only,trade' if key['trade'] else 'read_only',
        'ip': key['ip'],
        'ts': str(key['created']),
    }


def query(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[dict[str, str]]:
    subaccounts.master_only(ex, owner)
    if p.keys() - {'subAcct', 'apiKey'}:
        raise ExchangeError('51000', 'Invalid API key query')
    with ex.store.transaction():
        user = subaccounts.member(ex, owner, p.get('subAcct', ''))
        if 'apiKey' in p:
            return [_metadata(_find(ex, user, p['apiKey']))]
        rows = ex.store.db.execute(_COLUMNS + ' ORDER BY created DESC,rowid DESC', (user,))
        return [_metadata(row) for row in rows]


def _find(ex: Exchange, user: str, key: str) -> sqlite3.Row:
    row = ex.store.db.execute(_COLUMNS + ' AND key=?', (user, key)).fetchone()
    if not row:
        raise ExchangeError('59506', "API key doesn't exist.")
    return row


def _passphrase(value: str) -> None:
    if not (
        8 <= len(value) <= 32
        and value.isascii()
        and value.isprintable()
        and any(c.isdigit() for c in value)
        and any(c.islower() for c in value)
        and any(c.isupper() for c in value)
        and any(c in string.punctuation for c in value)
    ):
        raise ExchangeError('59505', 'The passphrase format is incorrect.')


def _params(path: str, body: object) -> dict[str, str]:
    allowed, required = BODIES[path]
    if (
        not isinstance(body, dict)
        or body.keys() - set(allowed.split())
        or not all(isinstance(v, str) for v in body.values())
    ):
        raise ExchangeError('51000', 'Invalid API key parameters')
    for name in required.split():
        if not body.get(name):
            raise ExchangeError('50014', f'Parameter {name} can not be empty.')
    if 'passphrase' in body:
        _passphrase(body['passphrase'])
    if 'label' in body and not LABEL.fullmatch(body['label']):
        raise ExchangeError('51000', 'Parameter label error')
    if 'perm' in body and body['perm'] not in PERMISSIONS:
        raise ExchangeError('51000', 'Parameter perm error')
    ip_binding.validate(body.get('ip', ''))
    return body


def _unique(auth: Identity, user: str, p: dict[str, str]) -> None:
    if (
        'label' in p
        and auth.db.execute(
            'SELECT 1 FROM api_keys WHERE owner=? AND label=? AND key<>?',
            (user, p['label'], p.get('apiKey', '')),
        ).fetchone()
    ):
        raise ExchangeError(
            '59502', 'This note name already exists. Enter a unique API key note name'
        )


def execute(auth: Identity, actor: Principal, path: str, body: object) -> dict[str, str]:
    subaccounts.require_bound(auth.ex, actor)
    p = _params(path, body)
    with auth.store.transaction(write=True):
        user = subaccounts.member(auth.ex, actor.owner, p['subAcct'])
        trade = 'trade' in p.get('perm', '').split(',')
        if path == APIKEY:
            _unique(auth, user, p)
            secret = auth._issue(
                user, p['label'], trade=trade, ip=p.get('ip', ''), phrase=p['passphrase']
            )
            created = _find(auth.ex, user, secret['apiKey'])
            return {'subAcct': user, **_metadata(created), **secret}
        key = p['apiKey']
        current = _find(auth.ex, user, key)
        if path == DELETE:
            auth.revoke(user, key)
            return {'subAcct': user}
        _unique(auth, user, p)
        auth.db.execute(
            'UPDATE api_keys SET label=?,trade=?,ip=?,revision=revision+1 WHERE owner=? AND key=?',
            (
                p.get('label', current['label']),
                trade if 'perm' in p else current['trade'],
                p.get('ip', current['ip']),
                user,
                key,
            ),
        )
        return {'subAcct': user, **_metadata(_find(auth.ex, user, key))}
