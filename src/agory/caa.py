"""Durable account and order-tag countdowns for the order-book trading API."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.models import ExchangeError


if TYPE_CHECKING:
    from agory.exchange import Exchange

PATH = '/api/v5/trade/cancel-all-after'
TAG = re.compile('[A-Za-z0-9]{1,16}')
TIMEOUT = re.compile('0|[1-9][0-9]|1[01][0-9]|120')


@dataclass(frozen=True, slots=True)
class CancelTimer:
    owner: str
    tag: str
    deadline: int


def _save(ex: Exchange, timer: CancelTimer) -> None:
    ex.store.put(
        f'{timer.owner}:{timer.tag}', timer, owner=timer.owner, active=bool(timer.deadline)
    )


def active(ex: Exchange, owner: str | None = None) -> list[CancelTimer]:
    return ex.store.records(CancelTimer, symbol='', owner=owner, active=True)


def expire(ex: Exchange, now: int, *, owner: str | None = None) -> None:
    """Called in the writer transaction. Overlapping scopes cancel each order once."""
    deadlines: dict[str, dict[str, int]] = {}
    for timer in active(ex, owner):
        if timer.deadline <= now:
            deadlines.setdefault(timer.owner, {})[timer.tag] = timer.deadline
            _save(ex, CancelTimer(timer.owner, timer.tag, 0))
    for account, scopes in deadlines.items():
        for order in ex.orders(account):
            # A delayed risk pass must not sweep orders placed after the deadline.
            deadline = max(scopes.get('', 0), scopes.get(order.tag, 0))
            if deadline and order.created <= deadline:
                ex._cancel(order, 'cancel_all_after')


def configure(ex: Exchange, owner: str, body: object) -> dict[str, str]:
    if not isinstance(body, dict) or body.keys() - {'timeOut', 'tag'}:
        raise ExchangeError('51000', 'Invalid cancellation parameters')
    seconds = body.get('timeOut')
    tag = body.get('tag', '')
    if not isinstance(seconds, str) or not TIMEOUT.fullmatch(seconds):
        raise ExchangeError('51000', 'Invalid timeOut')
    if not isinstance(tag, str) or ('tag' in body and not TAG.fullmatch(tag)):
        raise ExchangeError('51000', 'Invalid tag')
    with ex.store.transaction(write=True):
        ex.account(owner)
        now = ex.store.clock()
        if ex.store.next_opening is not None and ex.store.next_opening <= now:
            ex._open_due(now)
        # Late heartbeats cannot postpone a timer that has already fired.
        expire(ex, now, owner=owner)
        deadline = now + int(seconds) * 1000 if seconds != '0' else 0
        if deadline and tag:
            tags = {t.tag for t in active(ex, owner) if t.tag}
            if tag not in tags and len(tags) >= 20:
                raise ExchangeError(
                    '51071',
                    "You've reached the maximum limit for tag level cancel all after timers.",
                )
        if deadline or (
            (current := ex.store.get(CancelTimer, f'{owner}:{tag}')) and current.deadline
        ):
            _save(ex, CancelTimer(owner, tag, deadline))
        # The CAA response example uses Unix seconds, unlike order timestamps.
        return {'triggerTime': str(deadline // 1000), 'tag': tag, 'ts': str(now // 1000)}
