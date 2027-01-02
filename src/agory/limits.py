"""Local sliding windows for the supported OKX Global v5 SPOT and SWAP operations."""

import time
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agory import caa, funding
from agory.models import Balance, ExchangeError, Instrument
from agory.trading import ACCOUNT_ORDER_LIMIT, ws_symbol


if TYPE_CHECKING:
    from collections.abc import Callable

    from agory.exchange import Exchange


@dataclass(frozen=True, slots=True)
class Rule:
    limit: int
    field: str = ''
    ms: int = 2000
    denied: str = '50011'


# Each key includes its HTTP method. A query and a placement share a path,
# but must never share a window. The caller supplies the IP or authenticated UID.
RULES = {
    'GET /api/v5/market/call-auction-details': Rule(20),
    'POST /api/v5/account/bills-history-archive': Rule(1, ms=10000),
    'GET /api/v5/account/bills-history-archive': Rule(10),
    'GET /api/v5/public/market-data-history': Rule(5),
    'GET /api/v5/rubik/stat/contracts/long-short-account-ratio': Rule(5),
    'GET /api/v5/rubik/stat/contracts/long-short-account-ratio-contract': Rule(5, 'instId'),
    'GET /api/v5/rubik/stat/contracts/long-short-account-ratio-contract-top-trader': Rule(
        5, 'instId'
    ),
    'GET /api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader': Rule(
        5, 'instId'
    ),
    'GET /api/v5/rubik/stat/contracts/open-interest-history': Rule(10, 'instId'),
    'GET /api/v5/rubik/stat/contracts/open-interest-volume': Rule(5),
    'GET /api/v5/rubik/stat/trading-data/support-coin': Rule(5),
    'GET /api/v5/rubik/stat/taker-volume': Rule(5),
    'GET /api/v5/rubik/stat/taker-volume-contract': Rule(5, 'instId'),
    'GET /api/v5/market/platform-24-volume': Rule(2),
    'POST /api/v5/account/move-positions': Rule(1, ms=1000),
    'GET /api/v5/account/move-positions-history': Rule(2),
    'GET /api/v5/asset/asset-valuation': Rule(1, ms=1000),
    'POST /api/v5/users/subaccount/set-transfer-out': Rule(1, ms=1000),
    'POST /api/v5/asset/subaccount/transfer': Rule(1, ms=1000),
    'GET /api/v5/asset/subaccount/bills': Rule(6, ms=1000),
    'POST /api/v5/users/subaccount/apikey': Rule(1, ms=1000),
    'GET /api/v5/users/subaccount/apikey': Rule(20),
    'POST /api/v5/users/subaccount/modify-apikey': Rule(1, ms=1000),
    'POST /api/v5/users/subaccount/delete-apikey': Rule(1, ms=1000),
    'GET /api/v5/account/subaccount/balances': Rule(6),
    'GET /api/v5/asset/subaccount/balances': Rule(6),
    'GET /api/v5/account/subaccount/max-withdrawal': Rule(20),
    'POST /api/v5/users/subaccount/create-subaccount': Rule(1, ms=1000),
    'GET /api/v5/users/subaccount/list': Rule(20),
    'GET /api/v5/asset/bills': Rule(6, ms=1000),
    'GET /api/v5/asset/bills-history': Rule(1, ms=1000),
    'GET /api/v5/asset/balances': Rule(6, ms=1000),
    'POST /api/v5/asset/transfer': Rule(2, 'ccy', ms=1000, denied='58102'),
    'GET /api/v5/asset/transfer-state': Rule(10, ms=1000),
    'GET /api/v5/public/insurance-fund': Rule(10),
    'GET /api/v5/market/books-rpi': Rule(20),
    'GET /api/v5/public/price-limit': Rule(20),
    'GET /api/v5/account/subtypes': Rule(20),
    'GET /api/v5/public/position-tiers': Rule(10),
    'GET /api/v5/account/adjust-leverage-info': Rule(5),
    'GET /api/v5/market/books': Rule(40),
    'GET /api/v5/market/books-full': Rule(10),
    'GET /api/v5/market/candles': Rule(40),
    'GET /api/v5/market/history-candles': Rule(20),
    'GET /api/v5/market/history-index-candles': Rule(10),
    'GET /api/v5/market/history-mark-price-candles': Rule(20),
    'GET /api/v5/market/history-trades': Rule(20),
    'GET /api/v5/market/index-candles': Rule(20),
    'GET /api/v5/market/index-tickers': Rule(20),
    'GET /api/v5/market/index-components': Rule(20),
    'GET /api/v5/public/underlying': Rule(20),
    'GET /api/v5/public/convert-contract-coin': Rule(10),
    'GET /api/v5/market/mark-price-candles': Rule(20),
    'GET /api/v5/market/ticker': Rule(20),
    'GET /api/v5/market/tickers': Rule(20),
    'GET /api/v5/market/trades': Rule(100),
    'GET /api/v5/public/funding-rate': Rule(10, 'instId'),
    'GET /api/v5/public/funding-rate-history': Rule(10, 'instId'),
    'GET /api/v5/public/instruments': Rule(20, 'instType'),
    'GET /api/v5/public/mark-price': Rule(10, 'instId'),
    'GET /api/v5/public/open-interest': Rule(20, 'instId'),
    'GET /api/v5/public/premium-history': Rule(20),
    'GET /api/v5/public/time': Rule(10),
    'GET /api/v5/system/status': Rule(1, ms=5000),
    'GET /api/v5/account/account-position-risk': Rule(10),
    'GET /api/v5/account/balance': Rule(10),
    'GET /api/v5/account/bills': Rule(5, ms=1000),
    'GET /api/v5/account/bills-archive': Rule(5),
    'GET /api/v5/account/config': Rule(5),
    'GET /api/v5/account/set-account-switch-precheck': Rule(5),
    'POST /api/v5/account/set-account-level': Rule(5),
    'POST /api/v5/account/set-fee-type': Rule(5),
    'GET /api/v5/account/instruments': Rule(20, 'instType'),
    'GET /api/v5/account/leverage-info': Rule(20),
    'GET /api/v5/account/max-avail-size': Rule(20),
    'GET /api/v5/account/max-size': Rule(20),
    'GET /api/v5/account/max-withdrawal': Rule(20),
    'GET /api/v5/account/positions': Rule(10),
    'GET /api/v5/account/positions-history': Rule(10),
    'GET /api/v5/account/trade-fee': Rule(5),
    'GET /api/v5/trade/account-rate-limit': Rule(1, ms=1000),
    'GET /api/v5/trade/order-algo': Rule(20),
    'GET /api/v5/trade/orders-algo-pending': Rule(20),
    'GET /api/v5/trade/orders-algo-history': Rule(20),
    'POST /api/v5/trade/order-algo': Rule(20, 'instId'),
    'POST /api/v5/trade/amend-algos': Rule(20, 'instId'),
    'POST /api/v5/trade/cancel-algos': Rule(20, 'instId'),
    'GET /api/v5/trade/fills': Rule(60),
    'GET /api/v5/trade/fills-history': Rule(10),
    'GET /api/v5/trade/order': Rule(60, 'instId'),
    'GET /api/v5/trade/orders-history': Rule(40),
    'GET /api/v5/trade/orders-history-archive': Rule(20),
    'GET /api/v5/trade/orders-pending': Rule(60),
    'POST /api/v5/account/position/margin-balance': Rule(20),
    'POST /api/v5/account/set-leverage': Rule(20),
    'POST /api/v5/account/set-position-mode': Rule(5),
    'POST /api/v5/trade/close-position': Rule(20, 'instId'),
    'POST ' + caa.PATH: Rule(1, 'tag', ms=1000),
    'POST /api/v5/trade/amend-batch-orders': Rule(300, 'instId'),
    'POST /api/v5/trade/amend-order': Rule(60, 'instId'),
    'POST /api/v5/trade/batch-orders': Rule(300, 'instId'),
    'POST /api/v5/trade/cancel-batch-orders': Rule(300, 'instId'),
    'POST /api/v5/trade/cancel-order': Rule(60, 'instId'),
    'POST /api/v5/trade/order': Rule(60, 'instId'),
}

_SINGLE = {
    'POST /api/v5/trade/batch-orders': 'POST /api/v5/trade/order',
    'POST /api/v5/trade/amend-batch-orders': 'POST /api/v5/trade/amend-order',
    'POST /api/v5/trade/cancel-batch-orders': 'POST /api/v5/trade/cancel-order',
}
_COMBINED = {'POST /api/v5/trade/order', 'POST /api/v5/trade/amend-order'}
_ACCOUNT = Rule(ACCOUNT_ORDER_LIMIT)
type Key = tuple[str, str, str]


def elapsed() -> int:
    return time.monotonic_ns() // 1000000


@dataclass(slots=True)
class Window:
    rule: Rule
    entries: deque[tuple[int, int]] = field(default_factory=deque)
    total: int = 0

    def check(self, now: int, amount: int, code: str = '50011') -> None:
        while self.entries and self.entries[0][0] <= now - self.rule.ms:
            self.total -= self.entries.popleft()[1]
        if self.total + amount > self.rule.limit:
            raise ExchangeError(
                code,
                'Order rate limit reached for this account'
                if code == '50061'
                else 'Rate limit reached',
            )

    def add(self, now: int, amount: int) -> None:
        self.entries.append((now, amount))
        self.total += amount


def _scope(ex: Exchange, rule: Rule, params: object, websocket: bool, principal: str) -> str:
    if not rule.field or not isinstance(params, Mapping):
        return ''
    if websocket:
        try:
            return ws_symbol(ex, params.get('instIdCode'))
        except ExchangeError:
            # Preserve per-item validation and never use the legacy instId.
            return ''
    value = params.get(rule.field)
    if not isinstance(value, str):
        value = ''
    if rule.field == 'ccy':
        return _currency(ex, principal, value)
    return _instrument_scope(ex, rule.field, value)


def _currency(ex: Exchange, principal: str, value: str) -> str:
    if not value or len(value) > 16:
        return ''
    # Only known wallets can create a new currency bucket.
    if any(
        ex.store.get(Balance, owner + ':' + value)
        for owner in (principal, funding.wallet(principal))
    ):
        return value
    return value if any(value in (m.base, m.quote) for m in ex.store.records(Instrument)) else ''


def _instrument_scope(ex: Exchange, field: str, value: str) -> str:
    if field == 'tag':
        return value if caa.TAG.fullmatch(value) else ''
    if field == 'instType':
        return value if value in ('SPOT', 'SWAP') else ''
    # Unknown symbols cannot create arbitrary persistent keys.
    return value if value and ex.store.get(Instrument, value) else ''


class Limits:
    """Per-service state. Admission runs under the same lock as the exchange."""

    def __init__(self, clock: Callable[[], int] = elapsed):
        self.clock = clock
        self.windows: dict[Key, Window] = {}
        self.cleanup = 0
        self.channels: dict[tuple[str, str], set[str]] = {}

    def connect(self, ip: str) -> None:
        self.consume([(self._window(('ws', ip, ''), Rule(3, ms=1000)), 1, '60014')])

    def subscription(self, owner: str, connection: str, channel: str) -> tuple[int, bool]:
        current = self.channels.get((owner, channel), set())
        count = len(current) + int(connection not in current)
        return min(count, 30), count <= 30

    def replace_channels(
        self, owner: str, connection: str, before: set[str], after: set[str]
    ) -> None:
        # One connection may have several filters for a single channel.
        for name in before - after:
            key = owner, name
            self.channels[key].discard(connection)
            if not self.channels[key]:
                del self.channels[key]
        for name in after - before:
            self.channels.setdefault((owner, name), set()).add(connection)

    def _window(self, key: Key, rule: Rule) -> Window:
        if key not in self.windows:
            self.windows[key] = Window(rule)
        return self.windows[key]

    def admit(
        self,
        ex: Exchange,
        operation: str,
        principal: str,
        params: object,
        *,
        websocket: bool = False,
    ) -> None:
        items = [params]
        if operation == 'POST /api/v5/trade/cancel-algos':
            if not isinstance(params, list) or not 1 <= len(params) <= 10:
                return
            items = params
        if operation in _SINGLE:
            if not isinstance(params, list) or not 1 <= len(params) <= 20:
                return  # The order validator reports malformed or oversized batches.
            items = params
            if len(items) == 1:
                operation = _SINGLE[operation]
        rule = RULES[operation]
        counts = Counter(_scope(ex, rule, item, websocket, principal) for item in items)
        charges = [
            (self._window((operation, principal, scope), rule), count, rule.denied)
            for scope, count in counts.items()
        ]
        if _SINGLE.get(operation, operation) in _COMBINED:
            charges.append((self._window(('orders', principal, ''), _ACCOUNT), len(items), '50061'))
        self.consume(charges)

    def consume(self, charges: list[tuple[Window, int, str]]) -> None:
        # Preflight all instruments and the combined cap before any side effect.
        now = self.clock()
        for window, count, code in charges:
            window.check(now, count, code)
        for window, count, _ in charges:
            window.add(now, count)
        if now >= self.cleanup:
            self.windows = {
                k: w
                for k, w in self.windows.items()
                if w.entries and w.entries[-1][0] > now - w.rule.ms
            }
            self.cleanup = now + 5000
