"""Authenticated order-book executions. Preserve taker groups across delivery pages."""

from itertools import groupby
from typing import TYPE_CHECKING

from agory.book import MAX_MATCHES, Order
from agory.codec import decoder
from agory.models import Fill, fmt
from agory.streams import PAGE


if TYPE_CHECKING:
    import sqlite3

    from agory import Exchange
    from agory.streams import Frame


def revisions(ex: Exchange, owner: str, since: int, limit: int) -> sqlite3.Cursor:
    """Join each order revision with only its adjacent execution, before paging."""
    return ex.store.db.execute(
        """SELECT o.seq,o.payload, f.payload AS execution
           FROM events o LEFT JOIN events f
           ON f.seq=o.seq+1 AND f.kind='Fill' AND f.owner=o.owner
           WHERE o.seq>? AND o.owner=? AND o.kind='Order' ORDER BY o.seq LIMIT ?""",
        (since, owner, limit),
    )


def _client_id(raw: str) -> str:
    if (
        0 < len(raw) <= 19
        and raw.isascii()
        and raw.isdecimal()
        and raw[0] != '0'
        and int(raw) < 2**63
    ):
        return raw
    return '0'


def _row(client: str, fills: list[Fill]) -> dict[str, str]:
    last = fills[-1]
    return {
        'instId': last.symbol,
        'ordId': last.order_id,
        'tradeId': last.trade_id,
        'clOrdId': _client_id(client),
        'side': last.side,
        'fillPx': fmt(last.price),
        'fillSz': fmt(sum(f.size for f in fills)),
        'ts': str(last.time),
        'execType': last.execution_type,
        'count': str(len(fills)),
    }


def fill_changes(
    ex: Exchange, owner: str, arg: dict[str, str], since: int
) -> tuple[list[Frame], int]:
    end = ex.store.sequence
    if since < 0:
        return [], end
    # Non-fill order revisions separate matching passes even on same-price
    # amendments at an identical clock time. A pass has at most MAX_MATCHES.
    rows = revisions(ex, owner, since, PAGE + MAX_MATCHES + 1)
    executions: list[tuple[int, str, Fill]] = []
    cursor = since
    previous = ''
    group = 0
    for index, event in enumerate(rows):
        payload = event['execution']
        fill = decoder(Fill).decode(payload) if payload else None
        taker = fill.order_id if fill and fill.maker is False else ''
        if index >= PAGE and (not taker or taker != previous):
            end = cursor
            break
        if not taker or taker != previous:
            group += 1
        cursor = event['seq']
        previous = taker
        if (
            not fill
            or fill.maker is None
            or fill.trade_id == '0'
            or arg.get('instId', fill.symbol) != fill.symbol
        ):
            continue
        order = decoder(Order).decode(event['payload'])
        if not order.liquidation and order.id == fill.order_id:
            executions.append((group, order.client_id, fill))
    frames: list[Frame] = []
    for (_, client, _), items in groupby(
        executions, key=lambda item: (item[0], item[1], item[2].price)
    ):
        rows_at_price = [fill for _, _, fill in items]
        frames.append({'arg': dict(arg, uid=owner), 'data': [_row(client, rows_at_price)]})
    return frames, end
