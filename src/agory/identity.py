"""Local users, expiring web sessions and independent simulator API credentials."""

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from agory import ip_binding
from agory.conditions import Trigger
from agory.models import Account, ExchangeError, SubAccount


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
CREATE TABLE IF NOT EXISTS statement_links (
    digest BLOB PRIMARY KEY, application INTEGER NOT NULL,
    api_key TEXT NOT NULL, revision INTEGER NOT NULL, issued INTEGER NOT NULL, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS statement_expiry ON statement_links(expires);
CREATE TABLE IF NOT EXISTS api_keys (
    key TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT NOT NULL, trade INTEGER NOT NULL,
    secret TEXT NOT NULL, passphrase BLOB NOT NULL, created INTEGER NOT NULL,
    ip TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0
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
    label: str = ''
    ip: str = ''
    revision: int = 0


@dataclass(frozen=True, slots=True)
class _TerminalKey:
    session: bytes
    owner: str
    trade: bool
    expires: int
    secret: str
    phrase: str


class Identity:
    def __init__(self, ex: Exchange):
        self.ex = ex
        self.store = ex.store
        self.db = self.store.db
        self._temporary: dict[str, _TerminalKey] = {}
        with self.store.lock:
            self.db.executescript(_SCHEMA)
        with self.store.transaction(write=True):
            columns = {r['name'] for r in self.db.execute('PRAGMA table_info(api_keys)')}
            if 'ip' not in columns:
                self.db.execute("ALTER TABLE api_keys ADD COLUMN ip TEXT NOT NULL DEFAULT ''")
            if 'revision' not in columns:
                self.db.execute(
                    'ALTER TABLE api_keys ADD COLUMN revision INTEGER NOT NULL DEFAULT 0'
                )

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
            digest = _digest(token)
            self.db.execute('DELETE FROM sessions WHERE digest=?', (digest,))
            self._temporary = {key: k for key, k in self._temporary.items() if k.session != digest}

    def enabled(self, user: str, *, value: bool) -> None:
        with self.store.transaction(write=True):
            row = self.db.execute('SELECT admin FROM users WHERE name=?', (user,)).fetchone()
            current = self.store.get(Account, user)
            if not current or (not current.master and (not row or row['admin'])):
                raise ExchangeError('50120', 'Only managed accounts can be suspended')
            if current.master:
                if value:
                    self.ex.account(current.master)
                link = self.store.get(SubAccount, user)
                if not link:
                    raise ExchangeError('50120', 'Account unavailable')
                self.store.put(user, link, owner=current.master, active=value)
            elif not value and self.store.records(SubAccount, owner=user, active=True, limit=1):
                raise ExchangeError('51000', 'Suspend the sub-accounts first')
            if not value:
                if self.ex.orders(user) or self.store.records(
                    Trigger, owner=user, active=True, limit=1
                ):
                    raise ExchangeError('51000', 'Cancel active orders first')
                if self.ex.positions(user):
                    raise ExchangeError('51000', 'Close positions first')
                self.db.execute('DELETE FROM sessions WHERE owner=?', (user,))
                self.db.execute('DELETE FROM api_keys WHERE owner=?', (user,))
                self._temporary = {key: k for key, k in self._temporary.items() if k.owner != user}
            self.store.put(user, replace(current, enabled=value), owner=user)

    def terminal_key(self, token: str, *, trade: bool) -> dict[str, str]:
        """Keep at most one in-memory credential per session and permission."""
        digest = _digest(token)
        with self.store.lock:
            now = self.store.clock()
            session = self.db.execute(
                'SELECT owner,expires FROM sessions WHERE digest=? AND expires>?', (digest, now)
            ).fetchone()
            if not session:
                raise ExchangeError('50111', 'Sign in first')
            self._temporary = {key: k for key, k in self._temporary.items() if k.expires > now}
            for key, item in self._temporary.items():
                if item.session == digest and item.trade == trade:
                    return {'apiKey': key, 'secretKey': item.secret, 'passphrase': item.phrase}
            key = secrets.token_hex(16)
            item = _TerminalKey(
                digest,
                session['owner'],
                trade,
                session['expires'],
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(18),
            )
            self._temporary[key] = item
            return {'apiKey': key, 'secretKey': item.secret, 'passphrase': item.phrase}

    def new_key(self, user: str, label: str, *, trade: bool, ip: str = '') -> dict[str, str]:
        ip_binding.validate(ip)
        if not 1 <= len(label.strip()) <= 64:
            raise ExchangeError('51000', 'Invalid key label')
        with self.store.transaction(write=True):
            return self._issue(user, label, trade=trade, ip=ip, phrase=secrets.token_urlsafe(18))

    def _issue(self, user: str, label: str, *, trade: bool, ip: str, phrase: str) -> dict[str, str]:
        """Insert an already validated key in the caller's write transaction."""
        if not self.store.writing:
            raise RuntimeError('Expected a write transaction')
        self.ex.account(user)
        if (
            self.db.execute('SELECT count(*) FROM api_keys WHERE owner=?', (user,)).fetchone()[0]
            >= 50
        ):
            raise ExchangeError('59501', 'Each account can create up to 50 API keys')
        key = secrets.token_hex(16)
        secret = secrets.token_urlsafe(32)
        self.db.execute(
            'INSERT INTO api_keys(key,owner,label,trade,secret,passphrase,created,ip) VALUES(?,?,?,?,?,?,?,?)',
            (key, user, label, trade, secret, _digest(phrase), self.store.clock(), ip),
        )
        return {'apiKey': key, 'secretKey': secret, 'passphrase': phrase}

    def keys(self, user: str) -> list[dict[str, object]]:
        with self.store.lock:
            rows = self.db.execute(
                'SELECT key,label,trade,created,ip FROM api_keys WHERE owner=? ORDER BY created DESC',
                (user,),
            )
            return [
                {
                    'apiKey': r['key'],
                    'label': r['label'],
                    'trade': bool(r['trade']),
                    'created': str(r['created']),
                    'ip': r['ip'],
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
            if item := self._temporary.get(key):
                if (
                    item.expires <= self.store.clock()
                    or not self.db.execute(
                        'SELECT 1 FROM sessions WHERE digest=? AND owner=?',
                        (item.session, item.owner),
                    ).fetchone()
                ):
                    del self._temporary[key]
                    raise ExchangeError('50119', 'Invalid API key')
                self.ex.account(item.owner)
                return Principal(item.owner, trade=item.trade, key=key)
            row = self.db.execute(
                'SELECT owner,trade,label,ip,revision FROM api_keys WHERE key=?', (key,)
            ).fetchone()
            if not row:
                raise ExchangeError('50119', 'Invalid API key')
            self.ex.account(row['owner'])
            return Principal(
                row['owner'],
                trade=bool(row['trade']),
                key=key,
                label=row['label'],
                ip=row['ip'],
                revision=row['revision'],
            )

    def verify(
        self,
        key: str,
        phrase: str,
        signature: str,
        timestamp: str,
        suffix: bytes,
        *,
        ws: bool = False,
        peer: str = '',
    ) -> Principal:
        try:
            if ws:
                if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,6})?', timestamp):
                    raise ValueError
                seconds, _, fraction = timestamp.partition('.')
                ts = int(seconds) * 1000 + int(fraction[:3].ljust(3, '0'))
            else:
                if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z', timestamp):
                    raise ValueError
                ts = int(datetime.fromisoformat(timestamp).timestamp() * 1000)
        except (ValueError, OverflowError) as exc:
            raise ExchangeError('50112', 'Invalid timestamp') from exc
        if abs(ts - self.store.clock()) > 30000:
            raise ExchangeError('50102', 'Timestamp expired')
        with self.store.lock:
            principal = self.active_key(key)
            if item := self._temporary.get(key):
                secret, phrase_hash = item.secret, _digest(item.phrase)
            else:
                row = self.db.execute(
                    'SELECT passphrase,secret FROM api_keys WHERE key=?', (key,)
                ).fetchone()
                secret, phrase_hash = row['secret'], row['passphrase']
            if not hmac.compare_digest(_digest(phrase), phrase_hash):
                raise ExchangeError('50105', 'Invalid passphrase')
            expected = base64.b64encode(
                hmac.digest(secret.encode(), timestamp.encode() + suffix, 'sha256')
            )
            if not hmac.compare_digest(expected, signature.encode()):
                raise ExchangeError('50113', 'Invalid signature')
            ip_binding.authorize(principal.ip, peer)
            return principal

    def signed_request(
        self, headers: Mapping[str, str], method: str, target: bytes, body: bytes, *, peer: str = ''
    ) -> Principal:
        for name, code in (
            ('key', '50103'),
            ('passphrase', '50104'),
            ('sign', '50106'),
            ('timestamp', '50107'),
        ):
            if not headers.get('ok-access-' + name):
                raise ExchangeError(code, f'OK-ACCESS-{name.upper()} cannot be empty')
        return self.verify(
            headers.get('ok-access-key', ''),
            headers.get('ok-access-passphrase', ''),
            headers.get('ok-access-sign', ''),
            headers.get('ok-access-timestamp', ''),
            method.encode() + target + body,
            peer=peer,
        )
