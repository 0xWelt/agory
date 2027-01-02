"""Append-only state changes and atomic, rebuildable SQLite projections."""

import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agory import conditions, exposure, flows, rollups
from agory.bands import BandQuote
from agory.book import Order, OrderBook
from agory.codec import decoder, encode_record
from agory.models import ExchangeError, Instrument, Receipt, Trade
from agory.swap_prices import PricePoint


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

_MAX_CLOSED = 1024
_SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL,
    owner TEXT NOT NULL, symbol TEXT NOT NULL, active INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS latest(
    kind TEXT NOT NULL, key TEXT NOT NULL, owner TEXT NOT NULL, symbol TEXT NOT NULL,
    active INTEGER NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(kind,key)
);
-- Keep the predicate distinct from the parameterized single-column lookups.
CREATE INDEX IF NOT EXISTS live_order_counts ON latest(owner,symbol) WHERE kind IS 'Order' AND active IS 1;
CREATE INDEX IF NOT EXISTS market_time ON events(symbol,json_extract(payload,'$.time')) WHERE kind='Trade';
CREATE INDEX IF NOT EXISTS listings ON events(key,seq) WHERE kind='Instrument';
CREATE INDEX IF NOT EXISTS account_seq ON latest(kind,owner,seq) WHERE owner<>'';
DROP INDEX IF EXISTS by_owner;
CREATE INDEX IF NOT EXISTS by_market ON latest(kind,symbol,active,seq);
CREATE INDEX IF NOT EXISTS account_page ON latest(kind,owner,active,CAST(key AS INTEGER))
    WHERE owner<>'';
DROP INDEX IF EXISTS owner_page;
CREATE INDEX IF NOT EXISTS client_order ON events(owner,json_extract(payload,'$.client_id'),seq DESC)
    WHERE kind='Order' AND json_extract(payload,'$.client_id')<>'';
CREATE INDEX IF NOT EXISTS trigger_client ON events(owner,json_extract(payload,'$.client'),seq DESC)
    WHERE kind='Trigger' AND json_extract(payload,'$.client')<>'';
CREATE INDEX IF NOT EXISTS trigger_updates ON events(owner,seq) WHERE kind='Trigger';
CREATE INDEX IF NOT EXISTS fill_order ON events(owner,json_extract(payload,'$.order_id'),seq) WHERE kind='Fill';
CREATE INDEX IF NOT EXISTS trade_link ON events(kind,owner,json_extract(payload,'$.trade_id'),seq) WHERE kind IN ('Fill','PositionClose');
CREATE TABLE IF NOT EXISTS receipts(
    actor TEXT NOT NULL, token TEXT NOT NULL, request TEXT NOT NULL,
    first_seq INTEGER, last_seq INTEGER, order_id TEXT, error TEXT, message TEXT,
    PRIMARY KEY(actor,token)
);
"""


def milliseconds() -> int:
    return time.time_ns() // 1_000_000


class Journal:
    def __init__(
        self, path: str | Path, clock: Callable[[], int] = milliseconds, *, read_only: bool = False
    ):
        self.lock = threading.RLock()
        self._books: dict[str, OrderBook] = {}
        self._changed_books: set[str] = set()
        self.pending_quotes: set[str] = set()
        self._listings_changed = False
        self.next_opening: int | None = None
        self._listeners: dict[str, set[Callable[[], None]]] = {}
        self._first_signal: int | None = None
        self.writing = False
        self._grouped = False
        self.clock = clock
        if read_only:
            uri = Path(path).resolve().as_uri() + '?mode=ro'
            self.db = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA query_only=ON')
            return
        if path != ':memory:':
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript(
            _SCHEMA + rollups.SCHEMA + conditions.SCHEMA + flows.SCHEMA + exposure.SCHEMA
        )
        self.db.row_factory = sqlite3.Row
        if rollups.missing(self.db) or flows.missing(self.db) or exposure.missing(self.db):
            with self.transaction(write=True):
                rollups.replay(self.db)
                flows.replay(self.db)
                exposure.replay(self.db)

        self.next_opening = self._opening_time()

    def _opening_time(self) -> int | None:
        return min(
            (
                due
                for m in self.records(Instrument)
                if m.opening and (due := m.opening.due) is not None
            ),
            default=None,
        )

    def pin(self) -> None:
        """A deferred BEGIN does not acquire its read snapshot until the first read."""
        if not self.db.in_transaction:
            raise RuntimeError('Expected a read transaction')
        self.db.execute('SELECT seq FROM events LIMIT 1').fetchone()

    def listen(self, owner: str, wake: Callable[[], None], *, enabled: bool) -> None:
        """Register a nonblocking wakeup while the subscriber owns the journal lock."""
        with self.lock:
            if enabled:
                self._listeners.setdefault(owner, set()).add(wake)
            elif owner in self._listeners:
                self._listeners[owner].discard(wake)
                if not self._listeners[owner]:
                    del self._listeners[owner]

    def _signals(self) -> list[Callable[[], None]]:
        if self._first_signal is None:
            return []
        # Use surviving rows only. A command may have rolled back a matching
        # savepoint, then committed an unrelated cancellation in its place.
        rows = self.db.execute(
            "SELECT DISTINCT owner FROM events WHERE seq>=? AND owner<>''",
            (self._first_signal,),
        )
        return [wake for row in rows for wake in self._listeners.get(row[0], ())]

    @contextmanager
    def order_group(self) -> Generator[None]:
        """Share one durable commit among consecutive single-order commands."""
        with self.lock:
            if self.db.in_transaction:
                raise RuntimeError('Nested command')
            try:
                with self.transaction(write=True):
                    self._grouped = True
                    try:
                        yield
                    finally:
                        self._grouped = False
                    if not self.db.in_transaction:
                        raise RuntimeError('Order group rolled back')
            except BaseException:
                # Earlier orders in the group may have advanced the cache to
                # revisions that will be reused after a failed outer commit.
                self._books.clear()
                raise

    @contextmanager
    def _group_command(self) -> Generator[None]:
        if not self.db.in_transaction:
            raise RuntimeError('Order group rolled back')
        self.db.execute('SAVEPOINT command')
        self._grouped = False
        try:
            yield
        except BaseException:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK TO command')
            raise
        finally:
            self._grouped = True
            # The next command can apply order deltas from preceding commands.
            self._changed_books.clear()
            if self.db.in_transaction:
                self.db.execute('RELEASE command')

    @contextmanager
    def transaction(self, *, write: bool = False) -> Generator[None]:
        with self.lock:
            if write and self._grouped:
                with self._group_command():
                    yield
                return
            if self.db.in_transaction:
                if write:
                    raise RuntimeError('Nested command')
                yield
                return
            self.db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            self.writing = write
            try:
                yield
                signals = self._signals() if write else ()
                # Cache only committed deadlines. Rollbacks and grouped commands must
                # not let a later cancellation overtake an uncommitted market opening.
                due = self._opening_time() if self._listings_changed else self.next_opening
                self.db.commit()
                self.next_opening = due
                for wake in signals:
                    try:
                        wake()
                    except Exception:
                        # A listener cannot turn a committed order into a failed command.
                        logging.getLogger(__name__).exception('Subscriber wakeup failed')
            finally:
                self._first_signal = None
                self.pending_quotes.clear()
                self._listings_changed = False
                self.writing = False
                self._changed_books.clear()
                if self.db.in_transaction:
                    self.db.rollback()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    @property
    def sequence(self) -> int:
        with self.lock:
            return self.db.execute('SELECT coalesce(max(seq), 0) FROM events').fetchone()[0]

    def sample_sequence(self, model: type[object], symbol: str) -> int:
        """Last immutable sample in this read snapshot, using the by_market index."""
        with self.lock:
            return self.db.execute(
                'SELECT coalesce(max(seq), 0) FROM latest WHERE kind=? AND symbol=? AND active=1',
                (model.__name__, symbol),
            ).fetchone()[0]

    def book_sequence(self, symbol: str) -> int:
        """Same order revision across REST and all subscribers for a market."""
        sql = """SELECT coalesce(max(seq), 0) FROM latest
                 WHERE kind='Order' AND symbol=? AND active=?"""
        with self.lock:
            return max(self.db.execute(sql, (symbol, active)).fetchone()[0] for active in (0, 1))

    def book(self, symbol: str) -> OrderBook:
        """The caller holds a transaction and consumes the view before releasing it."""
        if not self.db.in_transaction:
            raise RuntimeError('Expected a book read inside a transaction')
        seq = self.book_sequence(symbol)
        # Commands can replan after rolling back a sweep and canceling a maker.
        # Never put these transient revisions into the committed cache.
        if symbol in self._changed_books:
            transient = OrderBook()
            transient.update(seq, self.records(Order, symbol=symbol, active=True), ())
            return transient

        book = self._books.get(symbol)
        if book and book.sequence == seq:
            return book
        closed: list[str] = []
        if book and book.orders and seq > book.sequence:
            closed = [
                row[0]
                for row in self.db.execute(
                    """SELECT key FROM latest WHERE kind='Order' AND symbol=? AND active=0
                   AND seq>? LIMIT ?""",
                    (symbol, book.sequence, _MAX_CLOSED + 1),
                )
            ]
            # Avoid walking an unbounded cancellation history after a long idle period.
            if len(closed) > _MAX_CLOSED:
                book = None
        else:
            book = None
        if book is None:
            book = OrderBook()
            closed = []
        changed = self.records(Order, symbol=symbol, active=True, since=book.sequence)
        book.update(seq, changed, closed)
        self._books[symbol] = book
        return book

    def follow[T](self, model: type[T], since: int, *, symbol: str | None = None) -> Iterator[T]:
        """Stream committed events in order. Callers own the read transaction."""
        sql = 'SELECT payload FROM events WHERE seq>? AND kind=?'
        params: list[object] = [since, model.__name__]
        if symbol is not None:
            sql += ' AND symbol=?'
            params.append(symbol)
        for row in self.db.execute(sql + ' ORDER BY seq', params):
            yield decoder(model).decode(row[0])

    def execute(
        self,
        actor: str,
        token: str | None,
        request: object,
        apply: Callable[[], str],
        *,
        on_failure: Callable[[], None] | None = None,
        legacy_request: object | None = None,
        on_opening: Callable[[int], None] | None = None,
    ) -> Receipt:
        """Persist the outcome of a retryable command alongside all its effects."""
        if token is not None and (not isinstance(token, str) or not 1 <= len(token) <= 128):
            raise ExchangeError('51000', 'Invalid command identifier')
        identity = json.dumps(request, sort_keys=True, separators=(',', ':')) if token else ''
        error = message = order_id = ''
        sub_code = ''
        with self.transaction(write=True):
            if token:
                row = self.db.execute(
                    'SELECT * FROM receipts WHERE actor=? AND token=?', (actor, token)
                ).fetchone()
                if row:
                    if row['request'] != identity and (
                        legacy_request is None
                        or row['request']
                        != json.dumps(legacy_request, sort_keys=True, separators=(',', ':'))
                    ):
                        raise ExchangeError('51011', 'Command identifier already used')
                    if row['error']:
                        raise ExchangeError(row['error'], row['message'])
                    return Receipt(row['first_seq'], row['last_seq'], row['order_id'])
            # A due listing transition precedes this command even if the command fails.
            if (
                on_opening
                and self.next_opening is not None
                and (now := self.clock()) >= self.next_opening
            ):
                on_opening(now)
            first = self.sequence + 1
            self.db.execute('SAVEPOINT changes')
            try:
                order_id = apply()
            except ExchangeError as exc:
                self.db.execute('ROLLBACK TO changes')
                error, message = exc.code, str(exc)
                # Transport requests do not use durable command tokens. Preserve
                # their detailed rejection without changing stored receipts.
                if token is None:
                    sub_code = exc.sub_code
                if on_failure is not None:
                    on_failure()
            self.db.execute('RELEASE changes')
            last = self.sequence
            if token:
                self.db.execute(
                    'INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?)',
                    (actor, token, identity, first, last, order_id, error, message),
                )
        if error:
            raise ExchangeError(error, message, sub_code=sub_code)
        return Receipt(first, last, order_id)

    def put(
        self, key: str, record: object, *, owner: str = '', symbol: str = '', active: bool = True
    ) -> None:
        if not self.db.in_transaction:
            raise RuntimeError('Expected a record within a transaction')
        fields = (type(record).__name__, key, owner, symbol, int(active))
        payload = encode_record(record)
        seq = self.db.execute(
            'INSERT INTO events(kind,key,owner,symbol,active,payload) VALUES(?,?,?,?,?,?)',
            (*fields, payload),
        ).lastrowid
        self.db.execute('INSERT OR REPLACE INTO latest VALUES(?,?,?,?,?,?)', (*fields, seq))
        # A savepoint rollback can reuse an earlier sequence number.
        if owner in self._listeners and seq is not None:
            self._first_signal = min(self._first_signal or seq, seq)
        if isinstance(record, conditions.Trigger):
            conditions.update(self.db, record)
        if isinstance(record, Order):
            self._changed_books.add(symbol)
        elif isinstance(record, Instrument) and record.opening:
            self._listings_changed = True
        elif isinstance(record, BandQuote):
            self.pending_quotes.add(symbol)
        if fields[0] == 'Position':
            assert seq is not None
            exposure.append(self.db, seq, symbol, key, owner, payload)
        if isinstance(record, (Trade, PricePoint)):
            assert seq is not None
            rollups.append(self.db, seq, symbol, record)
            if isinstance(record, Trade):
                flows.append(self.db, seq, record)

    def get[T](self, model: type[T], key: str) -> T | None:
        with self.lock:
            row = self.db.execute(
                'SELECT payload FROM latest JOIN events USING(seq) WHERE latest.kind=? AND latest.key=?',
                (model.__name__, key),
            ).fetchone()
            return decoder(model).decode(row[0]) if row else None

    def client_order(self, owner: str, client_id: str, symbol: str = '') -> Order | None:
        """Find the newest current revision, including completed orders after ID reuse."""
        sql = """SELECT e.payload FROM events e
            JOIN latest l ON l.kind=e.kind AND l.key=e.key AND l.seq=e.seq
            WHERE e.kind='Order' AND e.owner=?
              AND json_extract(e.payload,'$.client_id')<>''
              AND json_extract(e.payload,'$.client_id')=?
              AND (?='' OR e.symbol=?)
            ORDER BY e.seq DESC LIMIT 1"""
        with self.lock:
            row = self.db.execute(sql, (owner, client_id, symbol, symbol)).fetchone()
            return decoder(Order).decode(row[0]) if row else None

    def records[T](
        self,
        model: type[T],
        *,
        owner: str | None = None,
        symbol: str | None = None,
        active: bool | None = None,
        limit: int = -1,
        before: int | None = None,
        since: int = 0,
    ) -> list[T]:
        sql = 'SELECT payload FROM latest l JOIN events e USING(seq) WHERE l.kind=? AND l.seq>?'
        args: list[Any] = [model.__name__, since]
        if owner is not None:
            sql += ' AND l.owner=?'
            if owner:
                sql += " AND l.owner<>''"
            args.append(owner)
        if symbol is not None:
            sql += ' AND l.symbol=?'
            args.append(symbol)
        if active is not None:
            sql += ' AND l.active=?'
            args.append(int(active))
        if before is not None:
            sql += ' AND l.seq<?'
            args.append(before)
        decode = decoder(model).decode
        with self.lock:
            return [
                decode(row[0])
                for row in self.db.execute(sql + ' ORDER BY l.seq DESC LIMIT ?', (*args, limit))
            ]

    def by_id[T](
        self,
        model: type[T],
        owner: str,
        *,
        active: bool = True,
        symbol: str | None = None,
        after: int = 2**63 - 1,
        before: int = 0,
        ascending: bool = False,
    ) -> Iterator[T]:
        """Page latest rows in immutable numeric ID order, even after an amendment."""
        top = min(after, 2**63 - 1)
        sql = """SELECT l.key,e.payload FROM latest l JOIN events e USING(seq)
            WHERE l.kind=? AND l.owner=? AND l.active=?
            AND CAST(l.key AS INTEGER)<? AND CAST(l.key AS INTEGER)>?"""
        # Public samples have no owner and never need the account paging index.
        if owner:
            sql += " AND l.owner<>''"
        args: list[Any] = [model.__name__, owner, int(active)]
        if symbol is not None:
            sql += ' AND l.symbol=?'
        sql += ' ORDER BY CAST(l.key AS INTEGER) ' + ('ASC' if ascending else 'DESC') + ' LIMIT 100'
        while top > before:
            params = [*args, top, before]
            if symbol is not None:
                params.append(symbol)
            with self.lock:
                page = self.db.execute(sql, params).fetchall()
            for row in page:
                yield decoder(model).decode(row['payload'])
            if len(page) < 100:
                break
            if ascending:
                before = int(page[-1]['key'])
            else:
                top = int(page[-1]['key'])

    def position_trade(
        self, owner: str, symbol: str, mode: str, side: str, *, through: int = 2**63 - 1
    ) -> str:
        """Find the last fill for one position, including pre-upgrade journals."""
        sql = """SELECT json_extract(f.payload, '$.trade_id')
            FROM latest l JOIN events f ON f.seq=l.seq
            LEFT JOIN latest o ON o.kind='Order' AND o.key=json_extract(f.payload, '$.order_id')
            LEFT JOIN events e ON e.seq=o.seq
            WHERE l.kind='Fill' AND l.owner<>'' AND l.owner=? AND l.symbol=? AND l.seq<=?
            AND coalesce(json_extract(e.payload,'$.mode'),json_extract(f.payload,'$.move.mode'))=?
            AND coalesce(json_extract(e.payload,'$.pos_side'),json_extract(f.payload,'$.move.pos_side'))=?
            ORDER BY l.seq DESC LIMIT 1"""
        with self.lock:
            row = self.db.execute(sql, (owner, symbol, through, mode, side)).fetchone()
        return row[0] if row else ''

    def linked[T](
        self, model: type[T], owner: str, *, trade_id: str = '', order_id: str = ''
    ) -> T | None:
        """Fetch the latest immutable fill or close linked to an owner's trade or order."""
        if order_id:
            sql = """SELECT payload FROM events WHERE kind='Fill' AND owner=?
                 AND json_extract(payload,'$.order_id')=? ORDER BY seq DESC LIMIT 1"""
            params = (owner, order_id)
        else:
            sql = """SELECT payload FROM events WHERE kind IN ('Fill','PositionClose')
                 AND kind=? AND owner=? AND json_extract(payload,'$.trade_id')=?
                 ORDER BY seq DESC LIMIT 1"""
            params = (model.__name__, owner, trade_id)
        with self.lock:
            row = self.db.execute(sql, params).fetchone()
        return decoder(model).decode(row[0]) if row else None

    def samples[T](
        self, model: type[T], symbol: str, *, after: int = 2**63 - 1, before: int = 0
    ) -> Iterator[T]:
        """Walk immutable market samples lazily. Their ID equals the journal sequence."""
        top = min(after, 2**63 - 1)
        sql = """SELECT e.seq,e.payload FROM latest l JOIN events e USING(seq)
             WHERE l.kind=? AND l.symbol=? AND l.active=1
             AND l.seq<? AND l.seq>? ORDER BY l.seq DESC LIMIT 128"""
        while top > before:
            with self.lock:
                page = self.db.execute(sql, (model.__name__, symbol, top, before)).fetchall()
            for row in page:
                yield decoder(model).decode(row['payload'])
            if len(page) < 128:
                break
            top = page[-1]['seq']

    def rebuild(self) -> None:
        """Recreate the query index without running business logic again."""
        with self.transaction(write=True):
            self._books.clear()
            self.db.execute('DELETE FROM minutes')
            self.db.execute('DELETE FROM taker_flow')
            rollups.replay(self.db)
            flows.replay(self.db)
            self.db.execute('DELETE FROM position_steps')
            exposure.replay(self.db)
            self.db.execute('DELETE FROM latest')
            self.db.execute(
                'INSERT OR REPLACE INTO latest SELECT kind,key,owner,symbol,active,seq FROM events ORDER BY seq'
            )
            conditions.rebuild(self.db)
