"""Local users, expiring web sessions and independent simulator API credentials."""

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from agory.models import Account, ExchangeError


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory import Exchange

SESSION_SECONDS = 8 * 60 * 60

# Keep authentication material out of replayable market events.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY, admin INTEGER NOT NULL, salt BLOB NOT NULL, password BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    digest BLOB PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    key TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT NOT NULL, trade INTEGER NOT NULL,
    secret TEXT NOT NULL, passphrase BLOB NOT NULL, created INTEGER NOT NULL
);
"""


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def _hash(value: str, salt: bytes) -> bytes:
    if not 8 <= len(value) <= 128:
        raise ExchangeError('51000', 'Password must contain 8 to 128 characters')
    return hashlib.scrypt(value.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024 * 1024)


@dataclass(frozen=True, slots=True)
class Principal:
    owner: str
    admin: bool = False
    trade: bool = True
    key: str = ''


class Identity:
    def __init__(self, ex: Exchange):
        self.ex = ex
        self.store = ex.store
        self.db = self.store.db
        with self.store.lock:
            self.db.executescript(_SCHEMA)

    def setup_required(self) -> bool:
        with self.store.lock:
            return self.db.execute('SELECT 1 FROM users WHERE admin=1').fetchone() is None

    def create(self, user: str, password: str, *, admin: bool = False) -> None:
        salt = secrets.token_bytes(16)
        hashed = _hash(password, salt)
        with self.store.transaction(write=True):
            if admin != self.setup_required():
                raise ExchangeError('50120', 'Invalid setup state')
            if not re.fullmatch('[a-zA-Z0-9_-]{1,48}', user) or self.store.get(Account, user):
                raise ExchangeError('51000', 'Invalid or existing username')
            self.store.put(user, Account(user), owner=user)
            self.db.execute('INSERT INTO users VALUES(?,?,?,?)', (user, admin, salt, hashed))

    def login(self, user: str, password: str) -> str:
        with self.store.lock:
            row = self.db.execute('SELECT * FROM users WHERE name=?', (user,)).fetchone()
        candidate = _hash(password, row['salt'] if row else bytes(16))
        if not row or not hmac.compare_digest(row['password'], candidate):
            raise ExchangeError('50113', 'Invalid credentials')
        token = secrets.token_urlsafe(32)
        with self.store.transaction(write=True):
            self.ex.account(user)
            now = self.store.clock()
            self.db.execute('DELETE FROM sessions WHERE expires<=?', (now,))
            self.db.execute(
                'INSERT INTO sessions VALUES(?,?,?)',
                (_digest(token), user, now + 1000 * SESSION_SECONDS),
            )
        return token

    def session(self, token: str) -> Principal | None:
        if not token:
            return None
        with self.store.lock:
            row = self.db.execute(
                'SELECT owner,admin FROM sessions JOIN users ON owner=name WHERE digest=? AND expires>?',
                (_digest(token), self.store.clock()),
            ).fetchone()
            if not row:
                return None
            self.ex.account(row['owner'])
            return Principal(row['owner'], admin=bool(row['admin']))

    def logout(self, token: str) -> None:
        with self.store.lock:
            self.db.execute('DELETE FROM sessions WHERE digest=?', (_digest(token),))

    def enabled(self, user: str, *, value: bool) -> None:
        with self.store.transaction(write=True):
            row = self.db.execute('SELECT admin FROM users WHERE name=?', (user,)).fetchone()
            if not row or row['admin']:
                raise ExchangeError('50120', 'Only managed accounts can be suspended')
            if not value:
                if self.ex.orders(user):
                    raise ExchangeError('51000', 'Cancel active orders first')
                if self.ex.positions(user):
                    raise ExchangeError('51000', 'Close positions first')
                self.db.execute('DELETE FROM sessions WHERE owner=?', (user,))
                self.db.execute('DELETE FROM api_keys WHERE owner=?', (user,))
            self.store.put(user, Account(user, enabled=value), owner=user)

    def new_key(self, user: str, label: str, *, trade: bool) -> dict[str, str]:
        if not 1 <= len(label.strip()) <= 64:
            raise ExchangeError('51000', 'Invalid key label')
        key = secrets.token_hex(16)
        secret = secrets.token_urlsafe(32)
        phrase = secrets.token_urlsafe(18)
        with self.store.transaction(write=True):
            self.ex.account(user)
            if len(self.keys(user)) >= 20:
                raise ExchangeError('51000', 'Too many active keys')
            self.db.execute(
                'INSERT INTO api_keys VALUES(?,?,?,?,?,?,?)',
                (key, user, label, trade, secret, _digest(phrase), self.store.clock()),
            )
        return {'apiKey': key, 'secretKey': secret, 'passphrase': phrase}

    def keys(self, user: str) -> list[dict[str, object]]:
        with self.store.lock:
            rows = self.db.execute(
                'SELECT key,label,trade,created FROM api_keys WHERE owner=? ORDER BY created DESC',
                (user,),
            )
            return [
                {
                    'apiKey': r['key'],
                    'label': r['label'],
                    'trade': bool(r['trade']),
                    'created': str(r['created']),
                }
                for r in rows
            ]

    def revoke(self, user: str, key: str) -> None:
        with self.store.lock:
            if not self.db.execute(
                'DELETE FROM api_keys WHERE owner=? AND key=?', (user, key)
            ).rowcount:
                raise ExchangeError('50119', 'Key not found')

    def active_key(self, key: str) -> Principal:
        with self.store.lock:
            row = self.db.execute('SELECT owner,trade FROM api_keys WHERE key=?', (key,)).fetchone()
            if not row:
                raise ExchangeError('50119', 'Invalid API key')
            self.ex.account(row['owner'])
            return Principal(row['owner'], trade=bool(row['trade']), key=key)

    def verify(
        self,
        key: str,
        phrase: str,
        signature: str,
        timestamp: str,
        suffix: bytes,
        *,
        ws: bool = False,
    ) -> Principal:
        try:
            if ws:
                if not re.fullmatch('[0-9]{1,12}', timestamp):
                    raise ValueError
                ts = int(timestamp) * 1000
            else:
                if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z', timestamp):
                    raise ValueError
                ts = int(datetime.fromisoformat(timestamp).timestamp() * 1000)
        except (ValueError, OverflowError) as exc:
            raise ExchangeError('50112', 'Invalid timestamp') from exc
        if abs(ts - self.store.clock()) > 30000:
            raise ExchangeError('50102', 'Timestamp expired')
        with self.store.lock:
            principal = self.active_key(key)
            row = self.db.execute(
                'SELECT passphrase,secret FROM api_keys WHERE key=?', (key,)
            ).fetchone()
            if not row or not hmac.compare_digest(_digest(phrase), row['passphrase']):
                raise ExchangeError('50105', 'Invalid passphrase')
            expected = base64.b64encode(
                hmac.digest(row['secret'].encode(), timestamp.encode() + suffix, 'sha256')
            )
            if not hmac.compare_digest(expected, signature.encode()):
                raise ExchangeError('50113', 'Invalid signature')
            return principal

    def signed_request(
        self, headers: Mapping[str, str], method: str, target: bytes, body: bytes
    ) -> Principal:
        return self.verify(
            headers.get('ok-access-key', ''),
            headers.get('ok-access-passphrase', ''),
            headers.get('ok-access-sign', ''),
            headers.get('ok-access-timestamp', ''),
            method.encode() + target + body,
        )
