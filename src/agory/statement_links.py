"""Signed v5 statement requests and local, time-limited file grants."""

import hashlib
import re
import secrets
from contextlib import ExitStack
from tempfile import TemporaryFile
from typing import TYPE_CHECKING

from agory import ip_binding, statements
from agory.codec import decoder
from agory.models import ExchangeError


if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import BinaryIO

    from agory import Exchange
    from agory.identity import Identity, Principal


LIFETIME = 5 * 3600000 + 1800000
PREFIX = '/download/'
_TOKEN = re.compile('[a-zA-Z0-9_-]{43}')


def _digest(ticket: str) -> bytes:
    return hashlib.sha256(ticket.encode('ascii')).digest()


def status(
    auth: Identity, actor: Principal, params: Mapping[str, str], origin: str
) -> dict[str, str]:
    with auth.store.transaction(write=True):
        statement = statements.lookup(auth.ex, actor.owner, params)
        now = auth.store.clock()
        ts = str(statement.time)
        if not statement.ready(now):
            return {'ts': ts, 'state': 'ongoing', 'fileHref': ''}
        token = secrets.token_urlsafe(32)
        auth.db.execute('DELETE FROM statement_links WHERE expires<=?', (now,))
        auth.db.execute(
            'INSERT INTO statement_links VALUES(?,?,?,?,?,?)',
            (_digest(token), statement.seq, actor.key, actor.revision, now, now + LIFETIME),
        )
        return {'ts': ts, 'state': 'finished', 'fileHref': origin + PREFIX + token + '.zip'}


def _resolve(
    auth: Identity, ticket: str, peer: str, session: str, key: str
) -> statements.Statement | None:
    if not _TOKEN.fullmatch(ticket):
        return None
    with auth.store.lock:
        now = auth.store.clock()
        row = auth.db.execute(
            """SELECT api_key, revision, payload FROM statement_links s
            JOIN events e ON e.seq=s.application AND e.kind='Statement'
            WHERE s.digest=? AND s.issued<=? AND s.expires>?""",
            (_digest(ticket), now, now),
        ).fetchone()
        if not row:
            return None
        try:
            actor = auth.active_key(row['api_key'])
            ip_binding.authorize(actor.ip, peer)
            browser = auth.session(session)
        except ExchangeError:
            return None
        stmt = decoder(statements.Statement).decode(row['payload'])
        if (
            actor.revision != row['revision']
            or actor.owner != stmt.selection.owner
            or (browser and browser.owner != actor.owner)
            or (key and key != actor.key)
        ):
            return None
        return stmt


def build(
    auth: Identity, reader: Exchange, ticket: str, peer: str, session: str, key: str
) -> BinaryIO | None:
    statement = _resolve(auth, ticket, peer, session, key)
    if not statement:
        return None
    with ExitStack() as resources:
        stream = resources.enter_context(TemporaryFile('w+b'))
        try:
            statements.write(reader, statement, stream)
        except ExchangeError:
            return None
        # A large export must not outlive its grant or a key revocation.
        if _resolve(auth, ticket, peer, session, key) != statement:
            return None
        stream.seek(0)
        resources.pop_all()
        return stream
