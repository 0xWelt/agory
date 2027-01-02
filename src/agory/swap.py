"""Linear USDT perpetuals. One contract represents one unit of the base asset."""

from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import islice
from typing import TYPE_CHECKING

from agory import bands, caa, iceberg, market_orders, tiers, twap
from agory.book import MAX_MATCHES, Order, plan
from agory.conditions import Trigger
from agory.history import DAY
from agory.ledger import CLEARING, FEES, INSURANCE, Ledger
from agory.models import (
    UNIT,
    ExchangeError,
    HedgeOffset,
    Instrument,
    Movement,
    Receipt,
    fixed,
    fmt,
    multiply,
)
from agory.swap_prices import MAX_AGE, MAX_RATE, RATE, IndexTrade, observe, prices


if TYPE_CHECKING:
    from agory.book import Plan
    from agory.exchange import Exchange
    from agory.models import Execution, Trade

INTERVAL = 8 * 3600 * 1000
CCY = 'USDT'


@dataclass(frozen=True, slots=True)
class Funding:
    next_time: int
    interest: int = RATE


@dataclass(frozen=True, slots=True)
class Status:
    symbol: str
    index_price: int
    mark_price: int
    funding_rate: int
    next_funding_time: int
    time: int
    valid: bool
    basis: int = 0


@dataclass(frozen=True, slots=True)
class PositionMode:
    value: str


@dataclass(frozen=True, slots=True)
class Leverage:
    value: int | str


@dataclass(frozen=True, slots=True)
class Position:
    owner: str
    symbol: str
    mode: str
    pos_side: str
    leverage: int | str
    size: int = 0
    cost: int = 0
    margin: int = 0
    realized_pnl: int = 0
    funding: int = 0
    updated: int = 0
    mark_price: int = 0
    upl: int = 0
    mmr: int = 0
    margin_ratio: int = 0
    opened: int = 0
    id: str = ''
    fees: int = 0
    peak: int = 0
    penalty: int = 0
    close_rate: int = 0

    @property
    def requirement(self) -> int:
        """Margin at the current mark plus the fee to close this leg."""
        if not self.close_rate:
            return self.mmr
        rate = tiers.current(self.symbol, self.size).maintenance + self.close_rate
        return ceil_div(self.mark_price * abs(self.size) * rate, UNIT**2)

    @property
    def avg_price(self) -> int:
        return self.cost * UNIT // abs(self.size) if self.size else 0

    @property
    def key(self) -> str:
        return key(self.owner, self.symbol, self.mode, self.pos_side)


@dataclass(slots=True)
class _Valuation:
    """Transient figures for one risk pass. Keep the stored position immutable."""

    row: Position
    mark_price: int
    upl: int
    mmr: int
    close_rate: int
    requirement: int
    margin_ratio: int = 0

    def snapshot(self) -> Position:
        return replace(
            self.row,
            mark_price=self.mark_price,
            upl=self.upl,
            mmr=self.mmr,
            close_rate=self.close_rate,
            margin_ratio=self.margin_ratio,
        )


def key(owner: str, symbol: str, mode: str, pos_side: str) -> str:
    if mode not in ('cross', 'isolated') or pos_side not in ('net', 'long', 'short'):
        raise ExchangeError('51000', 'Invalid margin mode or position side')
    return ':'.join((owner, symbol, mode, pos_side))


def save(ex: Ledger, p: Position) -> None:
    ex.store.put(p.key, p, owner=p.owner, symbol=p.symbol, active=bool(p.size))


def ceil_div(n: int, d: int) -> int:
    return -(-n // d)


def leverage_units(value: int | str) -> int:
    """Old journal entries store whole multiples as integers, fractions use decimal text."""
    return value * UNIT if isinstance(value, int) else fixed(value, zero=True)


def leverage_value(value: int | str) -> int | str:
    if isinstance(value, bool):
        raise ExchangeError('51000', 'Invalid leverage')
    units = leverage_units(value)
    if units < UNIT // 100:
        raise ExchangeError('59105', 'Leverage must be at least 0.01')
    if units > 100 * UNIT:
        raise ExchangeError('59102', 'Leverage exceeds the maximum')
    return fmt(units) if units % UNIT else units // UNIT


def initial_margin(cost: int, leverage: int | str) -> int:
    if isinstance(leverage, int):
        return ceil_div(cost, leverage)
    return ceil_div(cost * UNIT, leverage_units(leverage))


def projected_margin(p: Position, leverage: int | str) -> int:
    """Retain manually added isolated collateral across a leverage change."""
    extra = max(0, p.margin - initial_margin(p.cost, p.leverage)) if p.mode == 'isolated' else 0
    return initial_margin(p.cost, leverage) + extra


@dataclass(frozen=True, slots=True)
class FundingRate:
    id: str
    symbol: str
    time: int
    funding_rate: int
    index_price: int
    mark_price: int
    basis: int


@dataclass(frozen=True, slots=True)
class FundingEntry:
    id: str
    owner: str
    symbol: str
    mode: str
    pos_side: str
    time: int
    funding_rate: int
    size: int
    mark_price: int
    amount: int
    insurance: int


@dataclass(frozen=True, slots=True)
class PositionClose:
    id: str
    owner: str
    symbol: str
    mode: str
    pos_side: str
    opened: int
    time: int
    size: int
    avg_price: int
    close_price: int
    realized_pnl: int
    fee: int
    leverage: int | str
    trade_id: str
    liquidation: bool
    remaining: int
    position_id: str
    funding: int = 0
    fees: int = 0
    peak: int = 0
    penalty: int = 0


@dataclass(frozen=True, slots=True)
class DryBook:
    size: int


@dataclass(frozen=True, slots=True)
class Liquidation:
    id: str
    owner: str
    symbol: str
    mode: str
    pos_side: str
    time: int
    mark_price: int
    size: int
    filled: int
    order_id: str
    insurance: int
    state: str


class SwapLedger(Ledger):
    def funding_history(
        self, symbol: str, *, limit: int = 100, before: int | None = None
    ) -> list[FundingRate]:
        return self.store.records(FundingRate, symbol=symbol, limit=limit, before=before)

    def funding_entries(
        self, owner: str, symbol: str | None = None, *, limit: int = 100, before: int | None = None
    ) -> list[FundingEntry]:
        return self.store.records(
            FundingEntry, owner=owner, symbol=symbol, limit=limit, before=before
        )

    def position_history(
        self, owner: str, symbol: str | None = None, *, limit: int = 100, before: int | None = None
    ) -> list[PositionClose]:
        return self.store.records(
            PositionClose, owner=owner, symbol=symbol, limit=limit, before=before
        )

    def liquidations(
        self, owner: str, symbol: str | None = None, *, limit: int = 100, before: int | None = None
    ) -> list[Liquidation]:
        return self.store.records(
            Liquidation, owner=owner, symbol=symbol, limit=limit, before=before
        )

    def adjust_margin(
        self,
        owner: str,
        symbol: str,
        amount: str,
        *,
        add: bool = True,
        pos_side: str = 'net',
        command_id: str | None = None,
    ) -> Receipt:
        units = fixed(amount)

        def apply() -> str:
            self.account(owner).require_futures()
            p = self.store.get(Position, key(owner, symbol, 'isolated', pos_side))
            if not p or not p.size or not isinstance(add, bool):
                raise ExchangeError('51000', 'Expected an isolated position')
            if not add:
                self.instrument(symbol).require_trading()
            delta = units if add else -units
            if add:
                check_collateral(self, owner, units, require_mark=True)
            else:
                status = self.swap_status(symbol)
                floor = initial_margin(p.cost, p.leverage)
                if (
                    not status.valid
                    or p.margin - units + min(0, unrealized(p, status.mark_price)) < floor
                ):
                    raise ExchangeError('51008', 'Cannot release collateral')
            self._post('adjust_margin', p.key, [Movement(owner, CCY, -delta, delta)])
            save(self, replace(p, margin=p.margin + delta, updated=self.store.clock()))
            return ''

        return self.store.execute(
            owner, command_id, ['adjust_margin', symbol, pos_side, units, add], apply
        )

    def transfer(
        self,
        owner: str,
        recipient: str,
        currency: str,
        amount: str,
        *,
        command_id: str | None = None,
    ) -> Receipt:
        units = fixed(amount)

        def apply() -> str:
            self.account(owner)
            self.account(recipient)
            if owner == recipient:
                raise ExchangeError('51000', 'Expected another account')
            if currency == CCY:
                check_collateral(self, owner, units, require_mark=True)
            self._post(
                'transfer',
                str(self.store.sequence + 1),
                [Movement(owner, currency, -units), Movement(recipient, currency, units)],
            )
            return ''

        return self.store.execute(
            owner, command_id, ['transfer', recipient, currency, units], apply
        )

    def add_swap(
        self,
        symbol: str,
        *,
        tick_size: str = '0.01',
        lot_size: str = '0.000001',
        min_size: str | None = None,
        maker_fee: str = '0',
        taker_fee: str = '0',
        funding_rate: str = '0.0001',
        initial_limit: str = '0.02',
    ) -> Instrument:
        if not symbol.endswith('-USDT-SWAP') or symbol.count('-') != 2:
            raise ExchangeError('51000', 'Expected linear USDT swap')
        spot = self.instrument(symbol.removesuffix('-SWAP'))
        interest = fixed(funding_rate.removeprefix('-'), zero=True) * (
            -1 if funding_rate.startswith('-') else 1
        )
        if abs(interest) > MAX_RATE:
            raise ExchangeError('51000', 'Funding rate exceeds cap')
        market = Instrument(
            symbol,
            spot.base,
            CCY,
            fixed(tick_size),
            fixed(lot_size),
            fixed(lot_size if min_size is None else min_size),
            fixed(maker_fee, zero=True),
            fixed(taker_fee, zero=True),
            swap=True,
            listed=self.store.clock(),
            initial_limit=fixed(initial_limit),
        )
        with self.store.transaction(write=True):
            if not self.instrument(spot.symbol).enabled:
                raise ExchangeError('51000', 'Resume the spot market first')
            if self.store.get(Instrument, symbol):
                raise ExchangeError('51000', 'Instrument already exists')
            self.store.put(symbol, market, symbol=symbol)
            self.store.put(
                symbol,
                Funding((self.store.clock() // INTERVAL + 1) * INTERVAL, interest),
                symbol=symbol,
            )
        return market

    def swap_status(self, symbol: str) -> Status:
        return self._status_at(symbol, None)

    def _status_at(self, symbol: str, now: int | None) -> Status:
        schedule = self.store.get(Funding, symbol)
        if not schedule:
            raise ExchangeError('51001', 'Unknown swap')
        source = self.store.get(IndexTrade, symbol.removesuffix('-SWAP'))
        if now is None:
            now = self.store.clock()
        valid = bool(source and 0 <= now - source.time <= MAX_AGE)
        price = source.price if source and valid else 0
        mark, rate, basis = prices(self, symbol, price, now, schedule.interest)
        return Status(
            symbol,
            price,
            mark,
            rate,
            schedule.next_time,
            source.time if source else 0,
            valid,
            basis,
        )

    def position_mode(self, owner: str) -> str:
        current = self.store.get(PositionMode, owner)
        return current.value if current else 'net_mode'

    def set_position_mode(self, owner: str, mode: str, *, command_id: str | None = None) -> Receipt:
        def change() -> str:
            self.account(owner).require_futures()
            if mode not in ('net_mode', 'long_short_mode'):
                raise ExchangeError('51000', 'Invalid position mode')
            if mode == self.position_mode(owner):
                return ''
            if (
                self.store.records(Trigger, owner=owner, active=True, limit=1)
                or self.store.records(Position, owner=owner, active=True, limit=1)
                or self.store.records(Order, owner=owner, active=True, limit=1)
            ):
                raise ExchangeError(
                    '59000', 'Close positions and cancel orders before changing mode'
                )
            self.store.put(owner, PositionMode(mode), owner=owner)
            return ''

        return self.store.execute(owner, command_id, ['position_mode', mode], change)

    def leverage(self, owner: str, symbol: str, mode: str, pos_side: str = 'net') -> int | str:
        self.swap_status(symbol)
        k = key(owner, symbol, mode, 'net' if mode == 'cross' else pos_side)
        return (self.store.get(Leverage, k) or Leverage(1)).value

    def set_leverage(
        self,
        owner: str,
        symbol: str,
        leverage: int | str,
        *,
        mode: str = 'cross',
        pos_side: str = 'net',
        command_id: str | None = None,
    ) -> Receipt:
        leverage = leverage_value(leverage)

        def change() -> str:
            self.account(owner).require_futures()
            self.instrument(symbol).require_trading()
            status = self.swap_status(symbol)
            k = key(owner, symbol, mode, pos_side)
            hedge = self.position_mode(owner) == 'long_short_mode'
            if (pos_side != 'net') != (hedge and mode == 'isolated'):
                raise ExchangeError('51000', 'Invalid leverage side for this account')
            sides = ('long', 'short') if hedge and mode == 'cross' else (pos_side,)
            if any(
                o.mode == mode and o.pos_side in sides
                for o in self.store.records(Order, owner=owner, symbol=symbol, active=True)
            ):
                raise ExchangeError(
                    '59101' if mode == 'isolated' else '59107',
                    'Cancel active orders before changing leverage',
                )
            legs = [self.store.get(Position, key(owner, symbol, mode, side)) for side in sides]
            held = sum(abs(p.size) for p in legs if p)
            if held > tiers.ceiling(symbol, leverage_units(leverage)):
                raise ExchangeError('59102', 'Leverage exceeds the maximum at this position size')
            for p in legs:
                if p and p.size and leverage != p.leverage:
                    self._reprice_margin(p, leverage, status)
            self.store.put(k, Leverage(leverage), owner=owner, symbol=symbol)
            return ''

        return self.store.execute(
            owner, command_id, ['leverage', symbol, leverage, mode, pos_side], change
        )

    def _reprice_margin(self, p: Position, leverage: int | str, status: Status) -> None:
        margin = projected_margin(p, leverage)
        extra = margin - initial_margin(p.cost, leverage)
        diff = margin - p.margin
        if diff > 0:
            check_collateral(self, p.owner, diff, require_mark=True)
        if diff < 0 and (not status.valid or extra + unrealized(p, status.mark_price) < 0):
            raise ExchangeError('51008', 'Cannot release collateral')
        self._post('leverage', p.key, [Movement(p.owner, CCY, -diff, diff)])
        save(self, replace(p, margin=margin, leverage=leverage, updated=self.store.clock()))

    def positions(self, owner: str, symbol: str | None = None) -> list[Position]:
        with self.store.transaction():
            rows = self.store.records(Position, owner=owner, active=True)
            values = self._value_positions(owner, rows, {})
            return [v.snapshot() for v in values if not symbol or v.row.symbol == symbol]

    def _value_positions(
        self,
        owner: str,
        rows: list[Position],
        marks: dict[str, tuple[int, int, int]],
    ) -> list[_Valuation]:
        """Share a mark only within an unchanged snapshot and clock millisecond."""
        values = []
        cross = []
        for p in rows:
            now = self.store.clock()
            cached = marks.get(p.symbol)
            if not cached or cached[0] != now:
                cached = (
                    now,
                    self._status_at(p.symbol, now).mark_price,
                    self.instrument(p.symbol).taker,
                )
                marks[p.symbol] = cached
            _, mark, close_rate = cached
            upl = unrealized(p, mark) if mark else 0
            rate = tiers.current(p.symbol, p.size).maintenance
            notional = mark * abs(p.size)
            mmr = ceil_div(notional * rate, UNIT**2)
            required = ceil_div(notional * (rate + close_rate), UNIT**2) if close_rate else mmr
            value = _Valuation(p, mark, upl, mmr, close_rate, required)
            if p.mode == 'cross':
                cross.append(value)
            elif required:
                value.margin_ratio = (p.margin + upl) * UNIT // required
            values.append(value)
        if cross and all(v.mark_price for v in cross):
            equity = self.balance(owner, CCY).available + sum(v.row.margin + v.upl for v in cross)
            maintenance = sum(v.requirement for v in cross)
            shared = equity * UNIT // maintenance if maintenance else 0
            for v in cross:
                v.margin_ratio = shared
        return values


def unrealized(p: Position, mark: int) -> int:
    delta = mark * abs(p.size) // UNIT - p.cost
    return delta if p.size > 0 else -delta


def retained(p: Position, now: int) -> bool:
    """A flat position keeps its ID for 30 days after the last full close."""
    return bool(p.id) and (p.size != 0 or now <= p.updated + 30 * DAY)


def position(ex: Ledger, o: Order) -> Position:
    k = key(o.owner, o.symbol, o.mode, o.pos_side)
    p = ex.store.get(Position, k)
    if p and p.size:
        return p
    lev_key = key(o.owner, o.symbol, o.mode, 'net') if o.mode == 'cross' else k
    lev = ex.store.get(Leverage, lev_key) or Leverage(1)
    prior_id = p.id if p and retained(p, ex.store.clock()) else ''
    return Position(o.owner, o.symbol, o.mode, o.pos_side, lev.value, id=prior_id)


def closing(p: Position, o: Order) -> bool:
    return bool(p.size) and (p.size < 0) == o.buying


def free_collateral(ex: SwapLedger, owner: str) -> int:
    """USDT available for new orders after reserving losses on cross positions."""
    cross = [p for p in ex.positions(owner) if p.mode == 'cross']
    if any(not p.mark_price for p in cross):
        return 0
    return max(0, ex.balance(owner, CCY).available + collateral_adjustment(cross))


def collateral_adjustment(cross: list[Position]) -> int:
    return sum(min(0, p.upl, p.margin + p.upl - p.requirement) for p in cross)


def check_collateral(ex: Ledger, owner: str, funds: int, *, require_mark: bool = False) -> None:
    # The shared USDT wallet must also back losses when buying spot or
    # moving collateral to an isolated position.
    if isinstance(ex, SwapLedger):
        cross = [p for p in ex.positions(owner) if p.mode == 'cross']
        if require_mark and any(not p.mark_price for p in cross):
            raise ExchangeError('51008', 'Missing fresh cross mark')
        deficit = collateral_adjustment(cross)
        if deficit and ex.balance(owner, CCY).available + deficit < funds:
            raise ExchangeError('51008', 'Insufficient cross collateral', sub_code='1001')


def _check_reduction(p: Position, order: Order, others: list[Order]) -> None:
    close = closing(p, order)
    required = order.reduce_only or (
        p.pos_side != 'net' and (p.pos_side == 'short') == order.buying
    )
    editing = order.amend_result == '0'
    if required and not p.size:
        raise ExchangeError('51521' if editing else '51169', 'No position to reduce')
    if required and not close:
        raise ExchangeError(
            '51522' if editing else '51170', 'Reduce-only order would increase the position'
        )
    locked = sum(r.remaining for r in others if closing(p, r))
    if required and locked + order.remaining > abs(p.size):
        raise ExchangeError('51171' if editing else '51112', 'Insufficient unreserved position')
    if close and others and locked + order.remaining > abs(p.size):
        if any(o.reduce_only and closing(p, o) for o in others):
            raise ExchangeError(
                '51171' if editing else '51206', 'Cancel competing orders before reversal'
            )
        raise ExchangeError('51112', 'Cancel competing orders before reversal')
    if locked > abs(p.size):
        raise ExchangeError('51112', 'Pending reversal')


def margin_cost(
    market: Instrument, order: Order, plan: Plan, leverage: int | str, to_close: int
) -> int:
    # Only charge executable quantities for orders that cancel the remainder. Sweep each
    # level at its own price, closing the old exposure before opening the rest.
    value = 0
    fees = 0
    for action in plan.actions:
        reduction = min(to_close, action.size)
        to_close -= reduction
        opened = multiply(action.maker.price, action.size - reduction)
        value += opened
        fees += opened * market.taker // UNIT
    if not plan.cancel_reason:
        resting = multiply(order.price, max(0, order.remaining - plan.filled - to_close))
        value += resting
        fees += resting * market.maker // UNIT
    return initial_margin(value, leverage) + fees


def _check_tier(ex: SwapLedger, p: Position, order: Order, active: list[Order], plan: Plan) -> None:
    if closing(p, order) and order.remaining <= abs(p.size):
        return
    legs = [p]
    if p.mode == 'cross' and p.pos_side != 'net':
        opposite = 'short' if p.pos_side == 'long' else 'long'
        other = ex.store.get(Position, key(p.owner, p.symbol, p.mode, opposite))
        if other:
            legs.append(other)
    cancelled = {match.maker.id for match in plan.actions if match.cancel_maker}
    pending = [v for v in active if v.id != order.id and v.id not in cancelled]
    used = tiers.exposure(legs, pending, p.mode, p.pos_side, order.buying)
    if used + order.remaining > tiers.ceiling(p.symbol, leverage_units(p.leverage)):
        tiers.reject(order)


def reserve(ex: SwapLedger, market: Instrument, order: Order, plan: Plan) -> Order:
    status = ex.swap_status(market.symbol)
    fund(ex, status, ex.store.clock())
    p = position(ex, order)
    active = ex.store.records(Order, owner=p.owner, symbol=p.symbol, active=True)
    if (p.pos_side == 'net') != (ex.position_mode(p.owner) == 'net_mode'):
        raise ExchangeError('51000', 'Cannot mix net and hedge modes')
    others = [
        r for r in active if (r.mode, r.pos_side) == (p.mode, p.pos_side) and r.id != order.id
    ]
    _check_reduction(p, order, others)
    _check_tier(ex, p, order, active, plan)
    close = closing(p, order)
    if not status.valid and (not close or order.remaining > abs(p.size)):
        raise ExchangeError('51008', 'A fresh spot index is required to increase exposure')
    funds = margin_cost(market, order, plan, p.leverage, abs(p.size) if close else 0)
    if funds:
        check_collateral(ex, order.owner, funds, require_mark=True)
        if ex.balance(order.owner, CCY).available < funds:
            raise ExchangeError('51008', 'Insufficient margin', sub_code='1001')
    ex._post('reserve', order.id, [Movement(p.owner, CCY, -funds, funds)])
    return replace(order, held=funds, leverage=p.leverage)


def release(ex: Ledger, market: Instrument, order: Order) -> Order:
    ex._post('release', order.id, [Movement(order.owner, market.quote, order.held, -order.held)])
    return replace(order, held=0)


def absorb(ex: Ledger, p: Position, loss: int, reference: str) -> tuple[Position, int]:
    """Consume only eligible collateral. Return uncovered debt for a balanced posting."""
    if p.mode == 'cross':
        loss = max(0, loss - ex.balance(p.owner, CCY).available)
    used = min(loss, p.margin)
    p = replace(p, margin=p.margin - used)
    loss -= used
    if used:
        ex._post('margin_loss', reference, [Movement(p.owner, CCY, used, -used)])
    if loss and p.mode == 'cross':
        for other in ex.store.records(Position, owner=p.owner, active=True):
            if other.mode != 'cross' or other.key == p.key:
                continue
            used = min(loss, other.margin)
            if used:
                ex._post('margin_loss', reference, [Movement(p.owner, CCY, used, -used)])
                save(ex, replace(other, margin=other.margin - used))
                loss -= used
    return p, loss


def clearance_rate(symbol: str, mark: int, quantity: int) -> int:
    """Keep both fixed-point factors until the cumulative quantity is known."""
    return mark * tiers.current(symbol, quantity).maintenance


class InsolventOrderError(ExchangeError):
    def __init__(self, order: Order) -> None:
        super().__init__('51008', 'Execution exceeds bankruptcy price')
        self.order_id = order.id
        self.owner = order.owner


def cancel_for_close(ex: Ledger, position: Position, child: Order, now: int) -> None:
    # The executing strategy will finalize once its child has settled.
    for item in ex.store.records(
        Trigger, owner=position.owner, symbol=position.symbol, active=True
    ):
        if not (item.cancel_on_close or item.full_close) or item.id == child.algo_id:
            continue
        if item.mode != position.mode or item.pos_side != position.pos_side:
            continue
        updated = replace(item, state='canceled', updated=now, request='', amendment='')
        ex.store.put(item.id, updated, owner=item.owner, symbol=item.symbol, active=False)


def pay(ex: Ledger, market: Instrument, o: Order, t: Execution, rate: int, penalty: int) -> Order:
    p = position(ex, o)
    closed = min(t.size, abs(p.size)) if closing(p, o) else 0
    opened = t.size - closed
    basis = p.cost * closed // abs(p.size) if closed else 0
    released = p.margin * closed // abs(p.size) if closed else 0
    notional = t.notional
    closing_value = notional if closed == t.size else multiply(t.price, closed)
    pnl = (closing_value - basis) * (-1 if o.buying else 1)
    fee = notional * rate // UNIT
    value = multiply(t.price, opened)
    cost = p.cost - basis + value
    margin = (
        initial_margin(cost, p.leverage) - initial_margin(p.cost - basis, p.leverage)
        if opened
        else 0
    )
    size = p.size + (t.size if o.buying else -t.size)
    updated = replace(
        p,
        size=size,
        cost=cost,
        margin=p.margin - released,
        realized_pnl=0 if closed and opened else p.realized_pnl + pnl,
        fees=value * rate // UNIT if closed and opened else p.fees + fee,
        penalty=0 if closed and opened else p.penalty + penalty,
        peak=abs(size) if closed and opened else max(abs(size), p.peak),
        opened=t.time if not p.size or (closed and opened) else p.opened,
        id=p.id or str(ex.store.sequence + 1),
        funding=0 if closed and opened else p.funding,
        updated=t.time,
    )
    charges = fee + penalty
    updated, debt = absorb(
        ex, updated, max(0, charges - pnl - released - value * rate // UNIT), t.id
    )
    if debt and not o.liquidation:
        raise InsolventOrderError(o)
    remaining = o.remaining - t.size
    # Keep enough for the resting remainder. Market orders retain their unused
    # reservation until the final fill or cancellation.
    consumed = min(o.held, margin + value * rate // UNIT)
    if not remaining:
        consumed = o.held
    ex._post(
        'liquidation' if o.liquidation else 'swap_trade',
        t.id,
        [
            Movement(
                p.owner,
                CCY,
                consumed + released - margin + pnl - charges + debt,
                margin - released - consumed,
            ),
            Movement(CLEARING, CCY, -pnl),
            # Only net liquidation proceeds or an actual shortfall reach the fund.
            Movement(INSURANCE, CCY, charges - debt) if o.liquidation else Movement(FEES, CCY, fee),
        ],
    )
    if closed:
        event = PositionClose(
            str(ex.store.sequence + 1),
            p.owner,
            p.symbol,
            p.mode,
            p.pos_side,
            p.opened,
            t.time,
            closed if p.size > 0 else -closed,
            p.avg_price,
            t.price,
            pnl,
            fee - value * rate // UNIT,
            p.leverage,
            t.id,
            bool(o.liquidation),
            abs(p.size) - closed,
            p.id,
            p.funding,
            p.fees + fee - value * rate // UNIT,
            p.peak,
            p.penalty + penalty,
        )
        ex.store.put(event.id, event, owner=p.owner, symbol=p.symbol)
    if closed and closed == abs(p.size):
        cancel_for_close(ex, p, o, t.time)
        clear_dry_book(ex, p)
    save(ex, replace(updated, margin=updated.margin + margin))
    return replace(
        o, held=o.held - consumed, fee=o.fee + fee, fee_ccy=market.quote, pnl=o.pnl + pnl
    )


def settle(
    ex: SwapLedger, market: Instrument, maker: Order, taker: Order, trade: Trade, clearance: int = 0
) -> tuple[Order, Order]:
    # Reject any new exposure that would already fail maintenance at the
    # local mark. A stale mark permits paired reductions only.
    status = ex.swap_status(market.symbol)
    for order in (maker, taker):
        p = position(ex, order)
        if closing(p, order) and trade.size <= abs(p.size):
            continue
        if order.reduce_only or (p.pos_side != 'net' and (p.pos_side == 'short') == order.buying):
            raise InsolventOrderError(order)
        if not status.valid:
            raise ExchangeError('51008', 'A fresh spot index is required to increase exposure')
    observe(ex, market, maker, taker, trade)
    # One mark and tier per sweep. Split fills must not add rounding dust.
    penalty = 0
    if clearance:
        penalty = ceil_div((taker.filled + trade.size) * clearance, UNIT**2) - ceil_div(
            taker.filled * clearance, UNIT**2
        )
    return settle_side(ex, market, maker, trade, market.maker), settle_side(
        ex, market, taker, trade, market.taker, penalty
    )


def settle_side(
    ex: SwapLedger, market: Instrument, order: Order, trade: Trade, rate: int, penalty: int = 0
) -> Order:
    p = position(ex, order)
    opening = not closing(p, order) or trade.size > abs(p.size)
    paid = pay(ex, market, order, trade, rate, penalty)
    if opening:
        positions = ex.positions(order.owner)
        current = next(item for item in positions if item.key == p.key)
        # A resting maker can predate a risk schedule change. Recheck fills
        # inside the sweep savepoint so reductions remain available after upgrades.
        held = abs(current.size)
        if p.mode == 'cross' and p.pos_side != 'net':
            held = sum(abs(v.size) for v in positions if v.symbol == p.symbol and v.mode == p.mode)
        if _breached(ex, current, positions) or held > tiers.ceiling(
            p.symbol, leverage_units(p.leverage)
        ):
            raise InsolventOrderError(order)
    return paid


def fund(ex: SwapLedger, status: Status, now: int) -> None:
    if now < status.next_funding_time:
        return
    schedule = ex.store.get(Funding, status.symbol)
    if not schedule:
        raise ExchangeError('51001', 'Unknown swap')
    ex.store.put(
        status.symbol,
        replace(schedule, next_time=(now // INTERVAL + 1) * INTERVAL),
        symbol=status.symbol,
    )
    if not status.valid or now - status.next_funding_time > MAX_AGE:
        return
    history = FundingRate(
        str(ex.store.sequence + 1),
        status.symbol,
        status.next_funding_time,
        status.funding_rate,
        status.index_price,
        status.mark_price,
        status.basis,
    )
    ex.store.put(history.id, history, symbol=status.symbol)
    # Round cumulative notionals per side, so splitting one side across
    # multiple accounts cannot leave a funding imbalance in clearing.
    carried = {True: 0, False: 0}
    for previous in ex.store.records(Position, symbol=status.symbol, active=True):
        p = ex.store.get(Position, previous.key) or previous
        long = p.size > 0
        amount, carried[long] = divmod(
            status.mark_price * abs(p.size) * abs(status.funding_rate) + carried[long], UNIT**2
        )
        if long == (status.funding_rate > 0):
            amount = -amount
        if not amount:
            continue
        if p.mode == 'isolated':
            change = max(-p.margin, amount)
            debt = change - amount
            p = replace(p, margin=p.margin + change)
            move = Movement(p.owner, CCY, 0, change)
        else:
            p, debt = absorb(ex, p, max(0, -amount), p.key)
            move = Movement(p.owner, CCY, amount + debt)
        entry = FundingEntry(
            str(ex.store.sequence + 1),
            p.owner,
            p.symbol,
            p.mode,
            p.pos_side,
            status.next_funding_time,
            status.funding_rate,
            p.size,
            status.mark_price,
            amount,
            debt,
        )
        ex.store.put(entry.id, entry, owner=p.owner, symbol=p.symbol)
        ex._post(
            'funding',
            entry.id,
            [move, Movement(CLEARING, CCY, -amount), Movement(INSURANCE, CCY, -debt)],
        )
        save(ex, replace(p, funding=p.funding + amount, updated=now))


def clear_dry_book(ex: Ledger, p: Position) -> None:
    dry = ex.store.get(DryBook, p.key)
    if dry and dry.size:
        ex.store.put(p.key, DryBook(0), owner=p.owner, symbol=p.symbol, active=False)


def liquidation_event(
    ex: Exchange, p: Position, now: int, filled: int, order_id: str, insurance: int
) -> None:
    state = 'filled' if filled == abs(p.size) else 'partial' if filled else 'no_liquidity'
    if not filled:
        dry = ex.store.get(DryBook, p.key)
        if dry and dry.size == p.size:
            return
        ex.store.put(p.key, DryBook(p.size), owner=p.owner, symbol=p.symbol)
    else:
        clear_dry_book(ex, p)
    event = Liquidation(
        str(ex.store.sequence + 1),
        p.owner,
        p.symbol,
        p.mode,
        p.pos_side,
        now,
        p.mark_price,
        p.size,
        filled,
        order_id,
        insurance,
        state,
    )
    ex.store.put(event.id, event, owner=p.owner, symbol=p.symbol)


def _breached(ex: Ledger, p: Position, positions: list[Position]) -> bool:
    if p.margin_ratio != UNIT:
        return p.margin_ratio < UNIT
    # Enough collateral for just one more atom displays as 100% after truncation.
    if p.mode == 'isolated':
        return p.margin + p.upl <= p.requirement
    cross = [leg for leg in positions if leg.mode == 'cross']
    equity = ex.balance(p.owner, CCY).available + sum(leg.margin + leg.upl for leg in cross)
    return equity <= sum(leg.requirement for leg in cross)


def _at_risk(ex: Exchange, identity: Position) -> list[Position]:
    # A previous sweep can have changed this leg, another market or the account.
    positions = ex.positions(identity.owner)
    if identity.mode == 'cross':
        group = [leg for leg in positions if leg.mode == 'cross']
    else:
        group = [leg for leg in positions if leg.key == identity.key]
    if not group or not all(leg.mark_price for leg in group):
        return []
    if _breached(ex, group[0], positions):
        # Retain every leg in the account's equity calculation. Only unprotected
        # markets are eligible for a liquidation order.
        return [leg for leg in group if not ex.instrument(leg.symbol).depth_protection]
    for leg in group:
        clear_dry_book(ex, leg)
    return []


def _depth(ex: Exchange, leg: Position) -> int:
    """Local opposing depth in marked quote units within the match budget."""
    book = ex.store.book(leg.symbol)
    side = book.bids if leg.size > 0 else book.asks
    main_uid = ex.account(leg.owner).main_uid
    quantities = (o.remaining for o in side if o.main_uid != main_uid)
    return sum(islice(quantities, MAX_MATCHES)) * leg.mark_price


def cancel_for_risk(ex: Ledger, p: Position, order: Order | Trigger) -> bool:
    """Select only orders in scope for this pre-liquidation pass."""
    if p.mode == 'isolated':
        return (order.mode, order.symbol, order.pos_side) == (p.mode, p.symbol, p.pos_side)
    if order.mode == 'cross':
        return True
    if order.mode == 'cash':
        if isinstance(order, Trigger):
            return False
        market = ex.instrument(order.symbol)
        return (market.quote if order.buying else market.base) == CCY
    # Cross risk must not remove an isolated exit. Hedge-mode opening
    # stop-loss orders are the exception to retaining isolated strategies.
    if isinstance(order, Trigger):
        return (
            order.pos_side in ('long', 'short')
            and (order.pos_side == 'long') == (order.side == 'buy')
            and any(leg.name == 'sl' for leg in order.stops)
        )
    return _isolated_opening(ex, order)


def _isolated_opening(ex: Ledger, order: Order) -> bool:
    if order.kind not in ('limit', 'post_only', 'rpi') or order.reduce_only:
        return False
    if order.algo_id:
        parent = ex.store.get(Trigger, order.algo_id)
        if parent and parent.active:
            return False
    if order.pos_side != 'net':
        return order.buying == (order.pos_side == 'long')
    leg = position(ex, order)
    return not closing(leg, order) or order.remaining > abs(leg.size)


def liquidate(ex: Exchange, p: Position, now: int) -> None:
    if not _at_risk(ex, p):
        return
    ex._cancel_for_risk(p, now)
    if p.mode == 'cross' and p.pos_side != 'net':
        _offset_hedges(ex, p.owner, now)
    # One step at a time. A fill can change both the shared ratio and the
    # liquidity ranking. Never follow new or reversed exposure in this pass.
    group = _at_risk(ex, p)
    remaining = {leg.key: leg.size for leg in group}
    while group and remaining:
        eligible = [
            leg
            for leg in group
            if (cap := remaining.get(leg.key))
            and (leg.size > 0) == (cap > 0)
            and abs(leg.size) <= abs(cap)
        ]
        if not eligible:
            return
        current = (
            eligible[0]
            if len(eligible) == 1
            else max(eligible, key=lambda r: (_depth(ex, r), r.key))
        )
        market = ex.instrument(current.symbol)
        size = abs(current.size)
        quantity = tiers.reduction(market, size)
        if _reduce(ex, market, current, now, quantity) and quantity < size:
            remaining[current.key] = (size - quantity) * (1 if current.size > 0 else -1)
        else:
            del remaining[current.key]
        if remaining:
            group = _at_risk(ex, p)


def _liquidation_order(ex: Exchange, p: Position, now: int, quantity: int) -> Order:
    seq = ex.store.sequence + 1
    return Order(
        str(seq),
        p.owner,
        p.symbol,
        'sell' if p.size > 0 else 'buy',
        0,
        quantity,
        seq,
        now,
        now,
        'market',
        mode=p.mode,
        pos_side=p.pos_side,
        reduce_only=True,
        leverage=p.leverage,
        master=ex.account(p.owner).master,
        liquidation='partial' if quantity < abs(p.size) else True,
    )


def _offset_hedges(ex: Exchange, owner: str, now: int) -> None:
    """Retire matched cross legs before exposing any residual to the book."""
    legs = ex.positions(owner)
    pairs = {leg.symbol for leg in legs if leg.mode == 'cross' and leg.pos_side == 'long'} & {
        leg.symbol for leg in legs if leg.mode == 'cross' and leg.pos_side == 'short'
    }
    for symbol in sorted(pairs):
        if ex.instrument(symbol).depth_protection:
            continue
        # Each pair changes shared equity and the collateral left on other legs.
        cross = [leg for leg in ex.positions(owner) if leg.mode == 'cross']
        if (
            not cross
            or not all(leg.mark_price for leg in cross)
            or not _breached(ex, cross[0], cross)
        ):
            return
        pair = [leg for leg in cross if leg.symbol == symbol]
        quantity = min(abs(leg.size) for leg in pair)
        mark = pair[0].mark_price
        market = ex.instrument(symbol)
        penalty = ceil_div(quantity * clearance_rate(symbol, mark, quantity), UNIT**2)

        # The pair is one atomic transfer. Release the winning leg first so
        # its proceeds cover the other leg instead of drawing on the fund.
        for leg in sorted(pair, key=lambda r: r.upl * UNIT // abs(r.size), reverse=True):
            order = _liquidation_order(ex, leg, now, quantity)
            ex._save(order)
            fill = HedgeOffset(str(ex.store.sequence + 1), symbol, now, mark, quantity, order.side)
            ex.store.put(fill.id, fill, owner=owner, symbol=symbol)
            before = ex.balance(INSURANCE, CCY).total
            paid = pay(ex, market, order, fill, market.taker, penalty)
            ex._record_fill(order, paid, fill, maker=None, exits=None)
            liquidation_event(
                ex, leg, now, quantity, order.id, max(0, before - ex.balance(INSURANCE, CCY).total)
            )


def _reduce(ex: Exchange, market: Instrument, p: Position, now: int, quantity: int) -> bool:
    """A dry book or a partial execution leaves the next attempt to a later tick."""
    order = _liquidation_order(ex, p, now, quantity)
    # A resting close may have lost its collateral since placement. Remove
    # that maker and replan without replaying any earlier fills in this sweep.
    while True:
        matched = plan(order, ex.store.book(p.symbol), market.lot)
        if not matched.filled:
            liquidation_event(ex, p, now, 0, '', 0)
            return False
        before = ex.balance(INSURANCE, CCY).total
        ex.store.db.execute('SAVEPOINT liquidation')
        try:
            first = ex.store.sequence
            ex._execute(market, order, matched, liquidation_mark=p.mark_price)
        except InsolventOrderError as error:
            ex.store.db.execute('ROLLBACK TO liquidation')
            ex._cancel(ex.get_order(error.owner, error.order_id), 'insufficient_margin')
        else:
            liquidation_event(
                ex,
                p,
                now,
                matched.filled,
                order.id,
                max(0, before - ex.balance(INSURANCE, CCY).total),
            )
            ex._check_triggers(first)
            return matched.filled == quantity
        finally:
            ex.store.db.execute('RELEASE liquidation')


def _check_positions(ex: Exchange, now: int) -> None:
    grouped: defaultdict[str, list[Position]] = defaultdict(list)
    for row in ex.store.records(Position, active=True):
        grouped[row.owner].append(row)
    if not grouped:
        return
    dry = {
        row[0]
        for row in ex.store.db.execute("SELECT key FROM latest WHERE kind='DryBook' AND active=1")
    }
    marks: dict[str, tuple[int, int, int]] = {}
    changed = False
    for owner in sorted(grouped):
        # A sweep can change later owners' positions and the mark itself.
        if changed:
            rows = ex.store.records(Position, owner=owner, active=True)
            marks.clear()
        else:
            rows = grouped[owner]
        values = ex._value_positions(owner, rows, marks)
        valid = all(v.mark_price for v in values if v.row.mode == 'cross')
        handled_cross = False
        for v in values:
            if v.mark_price and (v.row.mode == 'isolated' or valid) and v.margin_ratio <= UNIT:
                if v.row.mode == 'cross':
                    if handled_cross:
                        continue
                    handled_cross = True
                liquidate(ex, v.snapshot(), now)
                changed = True
            elif v.margin_ratio > UNIT and (changed or (dry and v.row.key in dry)):
                clear_dry_book(ex, v.row)


def tick(ex: Exchange) -> Receipt:
    next_reprice = None
    now = 0

    def run() -> str:
        nonlocal next_reprice, now
        now = ex.store.clock()
        if ex.store.next_opening is not None and ex.store.next_opening <= now:
            ex._open_due(now)
        caa.expire(ex, now)
        next_reprice = twap.run(ex, now)
        iceberg.run(ex, now)
        for market in ex.store.records(Instrument):
            bands.sample(ex, market, now)
            if market.swap:
                fund(ex, ex.swap_status(market.symbol), now)
                if market.depth_protection:
                    continue
                retry = market_orders.follow(ex, market, now, ex.last_reprice)
                if retry is not None and (next_reprice is None or retry < next_reprice):
                    next_reprice = retry
        ex._check_triggers()
        _check_positions(ex, now)
        return ''

    result = ex.store.execute('@engine', None, ['tick'], run)
    ex.last_reprice = now
    ex.next_reprice = next_reprice
    return result
