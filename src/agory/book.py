"""Price-time priority planning. No account, storage or clock side effects."""

from bisect import bisect_left, insort
from dataclasses import dataclass, field
from heapq import merge
from itertools import takewhile
from typing import TYPE_CHECKING, Literal

from agory.models import UNIT, ExchangeError, multiply


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


MAX_MATCHES = 1000
STP_MODES = ('cancel_maker', 'cancel_taker', 'cancel_both')


@dataclass(frozen=True, slots=True)
class Attachment:
    id: str
    fields: tuple[tuple[str, str], ...]
    code: str = ''
    reason: str = ''


@dataclass(frozen=True, slots=True)
class Order:
    id: str
    owner: str
    symbol: str
    side: str
    price: int
    size: int
    priority: int
    created: int
    updated: int
    kind: str = 'limit'
    client_id: str = ''
    stp: str = 'cancel_maker'
    state: str = 'live'
    filled: int = 0
    value: int = 0
    held: int = 0
    reason: str = ''
    budget: int = 0
    tag: str = ''
    fee: int = 0
    fee_ccy: str = ''
    request_id: str = ''
    amend_result: str = ''
    mode: str = 'cash'
    pos_side: str = 'net'
    reduce_only: bool = False
    pnl: int = 0
    # Keep the original on-disk booleans (True means full liquidation).
    liquidation: bool | Literal['partial'] = False
    leverage: int | str = 0
    algo_id: str = ''
    algo_client: str = ''
    source: str = ''
    attachments: tuple[Attachment, ...] = ()
    quote_fee: bool = False
    rpi_access: bool = False
    rpi_rounded: bool = False
    tp_limit: bool = False
    linked_stop: str = ''
    tp_group: str = ''
    master: str = ''

    @property
    def main_uid(self) -> str:
        """Match by master without an account lookup at every book level."""
        return self.master or self.owner

    @property
    def active(self) -> bool:
        return self.state in ('live', 'partially_filled')

    @property
    def remaining(self) -> int:
        return self.size - self.filled

    @property
    def buying(self) -> bool:
        return self.side == 'buy'


@dataclass(frozen=True, slots=True)
class Match:
    maker: Order
    size: int

    @property
    def cancel_maker(self) -> bool:
        return self.size == 0


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Match, ...]
    cancel_reason: str = ''

    @property
    def filled(self) -> int:
        return sum(action.size for action in self.actions)


def validate_kind(taker: Order) -> None:
    if taker.side not in ('buy', 'sell') or taker.kind not in (
        'limit',
        'ioc',
        'optimal_limit_ioc',
        'fok',
        'post_only',
        'rpi',
        'market',
    ):
        raise ExchangeError('51000', 'Invalid side or order type')
    if taker.stp not in STP_MODES:
        raise ExchangeError('51000', 'Invalid self-trade prevention mode')
    if taker.kind == 'fok' and taker.stp == 'cancel_both':
        raise ExchangeError('50016', 'Parameter stpMode does not match parameter ordType')


def crosses(taker: Order, maker: Order) -> bool:
    if maker.symbol != taker.symbol or not maker.active or maker.side == taker.side:
        return False
    if not taker.price:
        # Spot sweeps and forced liquidation can be unpriced. An optimal
        # limit IOC without a limit cannot execute.
        return taker.kind == 'market'
    return maker.price <= taker.price if taker.buying else maker.price >= taker.price


@dataclass(slots=True)
class _Level:
    size: int = 0
    orders: dict[str, Order] = field(default_factory=dict)


@dataclass(slots=True)
class _Side:
    """Negative bid keys keep the best price at the front on either side."""

    prices: list[int] = field(default_factory=list)
    levels: dict[int, _Level] = field(default_factory=dict)
    size: int = 0

    def add(self, order: Order) -> None:
        price = -order.price if order.buying else order.price
        if price not in self.levels:
            insort(self.prices, price)
            self.levels[price] = _Level()
        level = self.levels[price]
        previous = level.orders.get(order.id)
        delta = order.remaining - (previous.remaining if previous else 0)
        level.size += delta
        self.size += delta
        # Overwriting without deleting preserves priority on a partial fill or size cut.
        level.orders[order.id] = order

    def remove(self, order: Order) -> None:
        price = -order.price if order.buying else order.price
        level = self.levels[price]
        del level.orders[order.id]
        level.size -= order.remaining
        self.size -= order.remaining
        if not level.orders:
            del self.levels[price]
            self.prices.pop(bisect_left(self.prices, price))

    def __iter__(self) -> Iterator[Order]:
        for price in self.prices:
            yield from self.levels[price].orders.values()

    def depth(self, limit: int) -> list[tuple[int, int, int]]:
        rows = []
        for key in self.prices[:limit]:
            level = self.levels[key]
            rows.append((abs(key), level.size, len(level.orders)))
        return rows


@dataclass(slots=True)
class OrderBook:
    """One market, with only its active orders and aggregate price levels."""

    sequence: int = -1
    bids: _Side = field(default_factory=_Side)
    asks: _Side = field(default_factory=_Side)
    orders: dict[str, Order] = field(default_factory=dict)
    markets: dict[str, Order] = field(default_factory=dict)
    chases: dict[str, Order] = field(default_factory=dict)
    rpi_bids: _Side = field(default_factory=_Side)
    rpi_asks: _Side = field(default_factory=_Side)

    def _side(self, order: Order) -> _Side:
        if order.kind == 'rpi':
            return self.rpi_bids if order.buying else self.rpi_asks
        return self.bids if order.buying else self.asks

    def improvement(self, taker: Order) -> _Side | None:
        if not taker.rpi_access:
            return None
        return self.rpi_asks if taker.buying else self.rpi_bids

    def available(self, taker: Order) -> int:
        extra = self.improvement(taker)
        return self.opposite(taker).size + (extra.size if extra else 0)

    def worst(self, taker: Order) -> int:
        prices = self.opposite(taker).prices
        extra = self.improvement(taker)
        if not extra or not extra.prices:
            return abs(prices[-1]) if prices else 0
        return abs(max(prices[-1], extra.prices[-1]) if prices else extra.prices[-1])

    def opposite(self, taker: Order) -> _Side:
        return self.asks if taker.buying else self.bids

    def update(self, sequence: int, active: Iterable[Order], closed: Iterable[str]) -> None:
        for key in closed:
            if old := self.orders.pop(key, None):
                self.markets.pop(key, None)
                self.chases.pop(key, None)
                self._side(old).remove(old)
        # Last update time can differ from queue priority, including at startup.
        for order in sorted(active, key=lambda o: o.priority):
            side = self._side(order)
            old = self.orders.get(order.id)
            if old and old.priority != order.priority:
                side.remove(old)
            side.add(order)
            self.orders[order.id] = order
            if order.kind == 'market' and order.mode != 'cash' and order.price:
                self.markets[order.id] = order
            elif order.source == '34':
                self.chases[order.id] = order
        self.sequence = sequence

    def depth(self, limit: int) -> dict[str, list[tuple[int, int, int]]]:
        return {'bids': self.bids.depth(limit), 'asks': self.asks.depth(limit)}


def _makers(taker: Order, book: Iterable[Order] | OrderBook) -> Iterable[Order]:
    if taker.kind == 'rpi':
        # Price verification and outward rounding happen at admission.
        return ()
    if isinstance(book, OrderBook):
        opposite = book.opposite(taker)
        extra = book.improvement(taker)
        if extra and extra.prices:
            # merge() is stable. Organic orders precede RPI at equal prices,
            # even if the RPI order has an earlier timestamp.
            candidates = merge(opposite, extra, key=lambda o: o.price if taker.buying else -o.price)
            return takewhile(lambda o: crosses(taker, o), candidates)
        return takewhile(lambda o: crosses(taker, o), opposite)
    return sorted(
        (o for o in book if (taker.rpi_access or o.kind != 'rpi') and crosses(taker, o)),
        key=lambda o: (o.price if taker.buying else -o.price, o.kind == 'rpi', o.priority),
    )


def plan(taker: Order, book: Iterable[Order] | OrderBook, lot: int) -> Plan:
    """Plan all effects up front so failed FOK and post-only cannot mutate the book."""
    validate_kind(taker)
    actions: list[Match] = []
    fills = 0
    left = taker.remaining
    budget = taker.budget
    reason = ''
    for maker in _makers(taker, book):
        if left <= 0:
            break
        if taker.kind == 'post_only':
            return Plan((), 'post_only')
        size = min(left, maker.remaining)
        if taker.budget:
            size = min(size, budget * UNIT // (maker.price * lot) * lot)
            if not size:
                return Plan(tuple(actions))
        if maker.main_uid == taker.main_uid:
            if taker.stp != 'cancel_taker':
                actions.append(Match(maker, 0))
            if taker.stp != 'cancel_maker':
                reason = 'self_trade'
                break
            continue
        # Trigger the cap only if another actual execution would be needed.
        # Self-trade cancellations and untouched depth are not fills.
        if fills == MAX_MATCHES:
            return Plan(() if taker.kind == 'fok' else tuple(actions), 'match_limit')
        actions.append(Match(maker, size))
        fills += 1
        left -= size
        if taker.budget:
            budget -= multiply(maker.price, size)
            if budget < multiply(maker.price, lot):
                return Plan(tuple(actions))
    if left and taker.kind == 'fok':
        return Plan((), 'fok')
    immediate = taker.kind in ('ioc', 'optimal_limit_ioc') or (
        taker.kind == 'market' and (taker.mode == 'cash' or not taker.price)
    )
    incomplete = (left or budget) and immediate
    return Plan(tuple(actions), reason or ('unfilled' if incomplete else ''))


def depth(orders: Iterable[Order], limit: int = 20) -> dict[str, list[tuple[int, int, int]]]:
    """Return price, aggregated open size and order count for each level."""
    levels: dict[str, dict[int, tuple[int, int]]] = {'bids': {}, 'asks': {}}
    for order in orders:
        if order.active and order.kind != 'rpi':
            prices = levels['bids' if order.buying else 'asks']
            quantity, count = prices.get(order.price, (0, 0))
            prices[order.price] = (quantity + order.remaining, count + 1)
    return {
        key: [(p, *prices[p]) for p in sorted(prices, reverse=key == 'bids')[:limit]]
        for key, prices in levels.items()
    }
