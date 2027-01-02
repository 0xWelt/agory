"""Exact quantities and immutable records shared by storage and matching."""

import re
from dataclasses import dataclass


UNIT = 100_000_000
NUMBER = re.compile(r'([0-9]{1,16})(?:\.([0-9]{1,8})0*)?')


class ExchangeError(ValueError):
    def __init__(self, code: str, message: str, *, sub_code: str = '') -> None:
        self.code = code
        self.sub_code = sub_code
        super().__init__(message)


def fixed(value: str, *, zero: bool = False) -> int:
    """Parse an unsigned decimal without rounding through a float."""
    match = NUMBER.fullmatch(value) if isinstance(value, str) and len(value) <= 40 else None
    if not match:
        raise ExchangeError('51000', 'Expected up to eight decimal places')
    whole, fraction = match.groups('')
    result = int(whole) * UNIT + int(fraction.ljust(8, '0'))
    if not zero and not result:
        raise ExchangeError('51000', 'Expected a positive value')
    return result


def fmt(value: int) -> str:
    whole, fraction = divmod(abs(value), UNIT)
    if not fraction:
        return str(-whole if value < 0 else whole)
    sign = '-' if value < 0 else ''
    return f'{sign}{whole}.{fraction:08d}'.rstrip('0')


def multiply(price: int, size: int) -> int:
    result, remainder = divmod(price * size, UNIT)
    if remainder:
        raise ExchangeError('51000', 'Notional exceeds settlement precision')
    return result


@dataclass(frozen=True, slots=True)
class RpiRules:
    makers: tuple[str, ...]
    levels: int = 4
    bps: int = 20
    limit: int = 0
    excluded: tuple[str, ...] = ()
    delay_ms: int = 0


@dataclass(frozen=True, slots=True)
class PreQuote:
    """Local USDT spot listing terms. Prices must lie on the pair's tick grid."""

    end: int
    max_buy: str
    min_sell: str


OPEN_WINDOW = 5 * 60 * 1000


@dataclass(frozen=True, slots=True)
class Opening:
    end: int
    buy: int
    sell: int
    stage: str = 'collect'

    @property
    def due(self) -> int | None:
        if self.stage == 'collect':
            return self.end
        return self.end + OPEN_WINDOW if self.stage == 'guard' else None


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    base: str
    quote: str
    tick: int
    lot: int
    minimum: int
    maker: int
    taker: int
    enabled: bool = True
    swap: bool = False
    listed: int | None = None
    initial_limit: int = UNIT // 50
    rpi: RpiRules | None = None
    depth_protection: bool = False
    limit_amount: int = 0
    market_amount: int = 0
    opening: Opening | None = None

    def __post_init__(self) -> None:
        if self.depth_protection and not (self.swap and self.enabled):
            raise ValueError('Depth protection needs an enabled perpetual')
        if self.base == self.quote or self.minimum % self.lot:
            raise ExchangeError('51000', 'Invalid pair or minimum size')
        multiply(self.tick, self.lot)
        if not 0 < self.initial_limit < UNIT:
            raise ExchangeError('51000', 'Invalid initial price limit')
        if not 0 <= min(self.maker, self.taker) <= max(self.maker, self.taker) < UNIT:
            raise ExchangeError('51000', 'Invalid fee rate')

    @property
    def collecting(self) -> bool:
        return self.opening is not None and self.opening.stage == 'collect'

    @property
    def continuous_start(self) -> int | None:
        return self.opening.end if self.opening else self.listed

    def amount_cap(self, *, market: bool) -> int:
        limit = self.market_amount if market else self.limit_amount
        if self.opening and self.opening.stage == 'guard':
            return min(limit or 10_000 * UNIT, 10_000 * UNIT)
        return limit

    def limit_size(self, price: int, quantity: int) -> int:
        """Maximum complete lots within both the available size and single order cap."""
        cap = self.amount_cap(market=False)
        if cap:
            quantity = min(quantity, cap * UNIT // price)
        return quantity - quantity % self.lot if quantity >= self.minimum else 0

    def check_amount(self, value: int, *, market: bool) -> None:
        cap = self.amount_cap(market=market)
        if cap and value > cap:
            raise ExchangeError('51185', f'The maximum value allowed per order is {fmt(cap)} USD')

    def require_trading(self, kind: str = '') -> None:
        if self.collecting and kind != 'limit':
            raise ExchangeError(
                '51196', 'You can only place limit orders during the pre-quote phase.'
            )
        if self.depth_protection and kind != 'post_only':
            raise ExchangeError(
                '54012',
                'Due to insufficient order book depth, we are now taking measures to protect your positions. '
                'Currently, you can only cancel orders, add margin to your positions, and place post-only orders. '
                'Your positions will not be liquidated. Trade will resume once order book depth returns to a safe level.',
            )

    def validate(self, price: int, size: int) -> None:
        if not self.enabled:
            raise ExchangeError('51022', 'Market suspended')
        if price <= 0 or price % self.tick:
            raise ExchangeError('51000', 'Invalid tick size')
        if size < self.minimum:
            raise ExchangeError('51020', 'Invalid order size')
        if size % self.lot:
            raise ExchangeError('51121', 'Invalid order size')


@dataclass(frozen=True, slots=True)
class Account:
    name: str
    enabled: bool = True
    level: str = '2'
    spot_fee_type: str = '0'
    stp_mode: str = 'cancel_maker'
    master: str = ''
    vip: int = 0

    @property
    def main_uid(self) -> str:
        return self.master or self.name

    @property
    def fee_type(self) -> str:
        return self.spot_fee_type if self.level == '1' else '0'

    def require_futures(self) -> None:
        if self.level == '1':
            raise ExchangeError('51010', 'Request unsupported under current account mode')


@dataclass(frozen=True, slots=True)
class SubAccount:
    name: str
    created: int
    label: str
    transfer_out: bool = False


@dataclass(frozen=True, slots=True)
class Balance:
    owner: str
    currency: str
    available: int = 0
    frozen: int = 0

    @property
    def total(self) -> int:
        return self.available + self.frozen


@dataclass(frozen=True, slots=True)
class Movement:
    owner: str
    currency: str
    available: int = 0
    frozen: int = 0


@dataclass(frozen=True, slots=True)
class Bill:
    id: str
    time: int
    reason: str
    reference: str
    owner: str
    currency: str
    available_change: int
    frozen_change: int
    available: int
    frozen: int


@dataclass(frozen=True, slots=True)
class Receipt:
    first_seq: int
    last_seq: int
    order_id: str = ''


@dataclass(frozen=True, slots=True)
class Execution:
    id: str
    symbol: str
    time: int
    price: int
    size: int
    side: str
    rpi: bool = False

    @property
    def notional(self) -> int:
        return multiply(self.price, self.size)


@dataclass(frozen=True, slots=True)
class Trade(Execution):
    """An execution on the public order book."""


@dataclass(frozen=True, slots=True)
class HedgeOffset(Execution):
    """One side of an internal liquidation transfer at the mark."""

    @property
    def notional(self) -> int:
        # The mark can be between ticks. Both legs use the same integer amount.
        return self.price * self.size // UNIT


@dataclass(frozen=True, slots=True)
class MoveContext:
    mode: str
    pos_side: str
    subtype: str


@dataclass(frozen=True, slots=True)
class Fill:
    id: str
    trade_id: str
    order_id: str
    owner: str
    symbol: str
    side: str
    price: int
    size: int
    time: int
    maker: bool | None
    fee: int
    fee_ccy: str
    pnl: int = 0
    rpi: bool = False
    move: MoveContext | None = None

    @property
    def execution_type(self) -> str:
        if self.maker is None:
            return ''
        return 'M' if self.maker else 'T'
