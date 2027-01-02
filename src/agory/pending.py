"""Per-account and per-instrument pending order admission inside the current command."""

from typing import TYPE_CHECKING

from agory.models import ExchangeError


if TYPE_CHECKING:
    from agory.exchange import Exchange

SYMBOL_LIMIT = 500
ACCOUNT_LIMIT = 4000

# Two covering range counts avoid fetching thousands of live order payloads.
_COUNTS = """
SELECT (SELECT count(*) FROM latest INDEXED BY live_order_counts
        WHERE owner=?1 AND kind IS 'Order' AND active IS 1),
       (SELECT count(*) FROM latest INDEXED BY live_order_counts
        WHERE owner=?1 AND symbol=?2 AND kind IS 'Order' AND active IS 1),
       (SELECT count(*) FROM latest
        WHERE owner=?1 AND owner<>'' AND kind='Trigger' AND active=1)
"""
_STOPS = """
SELECT count(*), coalesce(sum(l.symbol=?2),0) FROM latest l JOIN events e USING(seq)
WHERE l.owner=?1 AND l.owner<>'' AND l.kind='Trigger' AND l.active=1
AND json_extract(e.payload,'$.kind') IN ('conditional','oco')
"""


def admit(ex: Exchange, owner: str, symbol: str, *, completing: str = '') -> None:
    db = ex.store.db
    total, local, strategies = db.execute(_COUNTS, (owner, symbol)).fetchone()
    # A completing parent stays active while we arm its attachments.
    # The current transaction already includes any previously armed siblings.
    if (
        completing
        and db.execute(
            "SELECT 1 FROM latest WHERE kind='Order' AND key=? AND active=1",
            (completing,),
        ).fetchone()
    ):
        total -= 1
        local -= 1
    # An OCO consumes one slot, other trigger types only count at activation.
    # Check the exact strategy mix only if the upper bound could reach a cap.
    if strategies and (total + strategies >= ACCOUNT_LIMIT or local + strategies >= SYMBOL_LIMIT):
        stops, here = db.execute(_STOPS, (owner, symbol)).fetchone()
        total += stops
        local += here
    if local >= SYMBOL_LIMIT:
        raise ExchangeError(
            '51174',
            f'Order failed, number of pending orders for {symbol} exceed the limit of {SYMBOL_LIMIT}.',
        )
    if total >= ACCOUNT_LIMIT:
        raise ExchangeError(
            '51174',
            f'Order failed, number of pending orders for this account exceed the limit of {ACCOUNT_LIMIT}.',
        )
